"""知识库问答工作流 (LangGraph):
用户提问 -> 语义扩充优化/关键词提取 -> 语义向量化 -> 关键字 + 向量混合检索 -> 排序取 TOP3 -> 整合并选出最优秀片段生成回答

与设计稿生成 / 对话式改代码流程并列, 仅在聊天框选中某个知识库文档后触发,
只做知识库检索问答, 不改动已有项目代码。
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from . import knowledge_base as kb
from .llm import get_structured_model
from .retry import with_retry

logger = logging.getLogger("server.knowledge_flow")

TOP_K_CANDIDATES = 12
TOP_K_RESULTS = 3


class KnowledgeState(TypedDict, total=False):
    messages: list
    question: str
    skillPrompt: str
    docId: str
    docName: str
    docIds: list[str]
    docNames: list[str]
    # 当前登录用户有权访问的文档 ID (由 /api/chat 鉴权后传入, 检索只能在授权范围内召回)
    authorizedDocIds: list[str]
    username: str
    expandedQuery: str
    keywords: list[str]
    queryVector: list[float]
    candidates: list[dict]
    topChunks: list[dict]
    kbExpand: dict
    kbVectorize: dict
    kbRetrieve: dict
    kbRank: dict
    kbAnswer: dict
    reply: dict


class KbQueryPlan(BaseModel):
    expandedQuery: str = Field(description="语义明确、完整、适合知识库向量检索的中文查询")
    keywords: list[str] = Field(default_factory=list, description="3~5 个核心检索关键词")


class KbAnswerResult(BaseModel):
    answer: str = Field(description="只基于 TOP3 知识库片段给出的最终中文回答；若片段不足则明确说明未找到")
    bestChunk: int = Field(description="最相关、最优秀的片段编号 (1~3)，没有可用片段时为 0")
    usedChunks: list[int] = Field(default_factory=list, description="回答实际依据的片段编号列表 (1~3)")
    confidence: str = Field(default="medium", description="置信度: high / medium / low")


KB_EXPAND_SYSTEM_PROMPT = """你是企业知识库的检索查询优化助手。
请把用户的口语化提问改写成语义明确、完整、适合向量检索的查询：
1. 结合最近对话补全指代和省略的信息；
2. 把模糊、不明确的表达转成清晰明确的书面对应（例如「迟到了会怎样」->「员工上班迟到超过一定时间如何处理」）；
3. 保留关键实体、时间、条件，不改变用户原始意图，不编造任何事实；
4. 同时提取 3~5 个最核心的检索关键词。
必须严格通过函数调用输出 expandedQuery 与 keywords。"""

KB_ANSWER_SYSTEM_PROMPT = """你是严谨的企业知识库问答助手。
你会收到用户原始问题、语义优化后的检索问题，以及从所选知识库文档中检索并排序得到的 TOP3 最相关片段。
请严格按要求作答：
1. 只能依据 TOP3 片段里的信息回答，禁止编造片段之外的内容，也禁止补充知识库没有的通用常识；
2. 先判断哪个片段最能直接回答问题（bestChunk，1~3），再综合它和其他相关片段整合出准确、清晰的中文回答；
3. 如果多个片段内容有冲突，以最直接、最具体回答问题的片段为准；
4. 如果片段不足以回答问题，bestChunk 返回 0、usedChunks 返回空数组，answer 明确说明知识库中没有找到足够信息，并指出缺少哪方面内容；
5. answer 只输出给用户看的回答正文，要简洁直接，条目较多时分点列出；禁止在回答末尾或任何位置附加「依据：片段 X」「来源」「参考片段」「注：」等引用标注或补充说明；
6. 必须严格通过函数调用返回结构化结果。"""


def _message_text(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return " ".join(
            str(part.get("text") or "") for part in content if isinstance(part, dict)
        ).strip()
    return ""


def _last_user_question(messages: list) -> str:
    for message in reversed(messages or []):
        if isinstance(message, dict) and message.get("role") == "user":
            text = _message_text(message)
            if text:
                return text
    return ""


def _history_text(messages: list, limit: int = 6) -> str:
    """最近几轮对话 (不包含最后一条用户提问), 用于补全问题里的指代"""
    rows: list[str] = []
    for message in (messages or [])[:-1][-limit:]:
        if not isinstance(message, dict):
            continue
        text = _message_text(message)[:200]
        if not text:
            continue
        label = "用户" if message.get("role") == "user" else "助手"
        rows.append(f"{label}: {text}")
    return "\n".join(rows) or "(无历史对话)"


def _fallback_expand(question: str) -> tuple[str, list[str]]:
    """模型不可用时的兜底: 用原问题检索, 简单抽取关键词"""
    cleaned = re.sub(
        r"(请问|帮我|帮忙|麻烦|我想知道|我想问一下|我想问|一下|那个|这个|怎么|怎样|如何|吗|呢|？|\?)",
        " ",
        question,
    )
    tokens = [t for t in re.split(r"[\s，,。.!！、；;：:]+", cleaned) if len(t) >= 2]
    return question.strip(), tokens[:5]


async def kb_expand_node(state: KnowledgeState) -> dict:
    """1. 查询语义扩充优化: 把不明确的提问转成更明确、适合检索的语义"""
    question = _last_user_question(state.get("messages") or [])
    history = _history_text(state.get("messages") or [])
    logger.info("--- [KB] 语义扩充开始: %s ---", question[:80])

    expanded = question
    keywords: list[str] = []
    try:
        model = get_structured_model(KbQueryPlan)
        prompt = f"""【最近对话】
{history}

【用户最新提问】
{question}

请将用户最新提问扩充优化为语义明确的检索查询，并提取核心关键词。"""
        result = await with_retry(
            model,
            [SystemMessage(content=KB_EXPAND_SYSTEM_PROMPT), HumanMessage(content=prompt)],
            max_retries=2,
        )
        plan = result.model_dump() if hasattr(result, "model_dump") else dict(result)
        expanded = str(plan.get("expandedQuery") or "").strip() or question
        keywords = [str(k).strip() for k in (plan.get("keywords") or []) if str(k).strip()][:5]
    except Exception as error:  # noqa: BLE001
        logger.warning("[KB] 语义扩充失败, 使用原文兜底: %s", error)
        expanded, keywords = _fallback_expand(question)

    logger.info("✅ [KB] 语义优化: %s | 关键词: %s", expanded[:100], keywords)
    return {
        "question": question,
        "expandedQuery": expanded,
        "keywords": keywords,
        "kbExpand": {
            "original": question,
            "expanded": expanded,
            "keywords": keywords,
        },
    }


async def kb_vectorize_node(state: KnowledgeState) -> dict:
    """2. 语义向量化: 用本地中文向量模型把优化后的查询转成向量"""
    query = (state.get("expandedQuery") or state.get("question") or "").strip()
    logger.info("--- [KB] 语义向量化开始: %s ---", query[:80])
    vector = await asyncio.to_thread(kb.get_embeddings().embed_query, query)
    return {
        "queryVector": vector,
        "kbVectorize": {
            "query": query,
            "model": kb.EMBEDDING_MODEL_NAME,
            "dimension": len(vector),
        },
    }


def _state_doc_refs(state: KnowledgeState) -> tuple[list[str], list[str]]:
    """兼容单文档与多文档字段, 返回去重后的 (docIds, docNames)"""
    raw_ids: list[str] = []
    for value in list(state.get("docIds") or []) + [state.get("docId") or ""]:
        text = str(value or "").strip()
        if text and text not in raw_ids:
            raw_ids.append(text)
    raw_names: list[str] = []
    for idx, value in enumerate(list(state.get("docNames") or [])):
        text = str(value or "").strip()
        if text and text not in raw_names:
            raw_names.append(text)
    single_name = str(state.get("docName") or "").strip()
    if single_name and single_name not in raw_names:
        raw_names.append(single_name)
    for idx in range(len(raw_names), len(raw_ids)):
        raw_names.append(raw_ids[idx])
    return raw_ids, raw_names[: len(raw_ids)]


def _doc_display(names: list[str]) -> str:
    clean = [n for n in (names or []) if n]
    if not clean:
        return "所选知识库"
    return "、".join(f"《{n}》" for n in clean)


async def kb_retrieve_node(state: KnowledgeState) -> dict:
    """3. 关键字 + 向量混合检索: 在选中的一篇或多篇知识库文档范围内同时按语义相似度和 BM25 关键词召回片段"""
    vector = state.get("queryVector") or []
    doc_ids, doc_names = _state_doc_refs(state)
    # 权限兜底: 仅允许检索当前用户已授权的文档, 未授权文档即使被传入也不会参与召回
    authorized = state.get("authorizedDocIds")
    if authorized is not None:
        allowed = {str(item).strip() for item in authorized if str(item or "").strip()}
        filtered = [(doc_id, name) for doc_id, name in zip(doc_ids, doc_names) if doc_id in allowed]
        doc_ids = [doc_id for doc_id, _ in filtered]
        doc_names = [name for _, name in filtered]
    query = (state.get("expandedQuery") or state.get("question") or "").strip()
    keywords = state.get("keywords") or []
    # 多文档时按文档数量扩大候选池, 避免某篇文档被其他文档挤掉
    candidate_limit = min(40, max(TOP_K_CANDIDATES, TOP_K_CANDIDATES * max(1, len(doc_ids))))
    logger.info(
        "--- [KB] 混合检索开始: docs=%s | query=%s | keywords=%s ---",
        " / ".join(f"{n}({i})" for n, i in zip(doc_names, doc_ids)) or "-",
        query[:80],
        keywords,
    )
    if doc_ids:
        hits = await asyncio.to_thread(
            kb.hybrid_search,
            query,
            keywords,
            top_k=candidate_limit,
            query_vector=vector,
            doc_ids=doc_ids,
        )
    else:
        # 没有任何已授权文档: 绝不回退成全库检索
        logger.warning("[KB] 当前用户无可检索的已授权文档, 返回空结果")
        hits = []
    return {
        "candidates": hits,
        "kbRetrieve": {
            "docId": doc_ids[0] if doc_ids else "",
            "docName": "、".join(doc_names),
            "docIds": doc_ids,
            "docNames": doc_names,
            "hitCount": len(hits),
            "topK": candidate_limit,
            "mode": "hybrid",
            "keywordCount": len(keywords),
        },
    }


def _clean_query(text: str) -> str:
    return re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", "", (text or "").lower())


def _bigrams(text: str) -> set[str]:
    clean = _clean_query(text)
    if len(clean) < 2:
        return {clean} if clean else set()
    return {clean[i:i + 2] for i in range(len(clean) - 1)}


def _lexical_overlap(text: str, keywords: list[str], question: str) -> float:
    """关键词命中率 + 问题字符二元组覆盖率, 用于和向量相似度一起排序"""
    haystack = (text or "").lower()
    if not haystack:
        return 0.0
    kws = [str(k).strip().lower() for k in keywords if len(str(k).strip()) >= 2]
    keyword_cov = 0.0
    if kws:
        total = sum(len(k) for k in kws)
        hit = sum(len(k) for k in kws if k in haystack)
        keyword_cov = hit / total if total else 0.0
    grams = _bigrams(question)
    bigram_cov = 0.0
    if grams:
        hay_clean = _clean_query(haystack)
        bigram_cov = sum(1 for g in grams if g in hay_clean) / len(grams)
    return keyword_cov * 0.55 + bigram_cov * 0.45


async def kb_rank_node(state: KnowledgeState) -> dict:
    """4. 排序筛选 TOP3: 直接采用混合检索融合分 (向量 + BM25 关键词 + 关键词覆盖), 选出最精确的 3 个片段"""
    candidates = list(state.get("candidates") or [])
    keywords = state.get("keywords") or []
    question = state.get("question") or ""
    for item in candidates:
        if item.get("hybridScore") is not None:
            rank_score = float(item.get("hybridScore") or 0.0)
            item["lexicalScore"] = round(float(item.get("keywordScore") or 0.0), 4)
        else:
            # 兼容旧候选格式 (仅向量分数)
            score = float(item.get("score") or 0.0)
            lexical = _lexical_overlap(str(item.get("text") or ""), keywords, question)
            item["lexicalScore"] = round(lexical, 4)
            rank_score = score * 0.78 + lexical * 0.22
        item["rankScore"] = round(rank_score, 4)
        item["score"] = item["rankScore"]
    candidates.sort(
        key=lambda c: (float(c.get("rankScore") or 0.0), float(c.get("vectorScore") or 0.0)),
        reverse=True,
    )

    # 同一片段只保留一次, 选出 TOP3
    top_chunks: list[dict] = []
    seen: set[tuple] = set()
    for item in candidates:
        key = (item.get("docId"), item.get("chunkIndex"))
        if key in seen:
            continue
        seen.add(key)
        ranked = dict(item)
        ranked["rank"] = len(top_chunks) + 1
        top_chunks.append(ranked)
        if len(top_chunks) >= TOP_K_RESULTS:
            break

    logger.info(
        "✅ [KB] 排序完成: 候选 %d -> TOP%d | scores=%s",
        len(candidates),
        len(top_chunks),
        [c.get("rankScore") for c in top_chunks],
    )
    return {
        "topChunks": top_chunks,
        "kbRank": {
            "candidateCount": len(candidates),
            "topK": len(top_chunks),
            "items": [
                {
                    "rank": c.get("rank"),
                    "chunkIndex": c.get("chunkIndex"),
                    "docId": c.get("docId"),
                    "docName": c.get("docName"),
                    "score": c.get("score"),
                    "rankScore": c.get("rankScore"),
                    "vectorScore": c.get("vectorScore"),
                    "bm25Score": c.get("bm25Score"),
                    "keywordScore": c.get("keywordScore"),
                    "preview": (str(c.get("text") or "").replace("\n", " "))[:80],
                }
                for c in top_chunks
            ],
        },
    }


def _format_chunk_block(chunks: list[dict]) -> str:
    blocks: list[str] = []
    for idx, chunk in enumerate(chunks, start=1):
        text = str(chunk.get("text") or "").strip()
        score = chunk.get("score")
        rank_score = chunk.get("rankScore")
        doc_name = chunk.get("docName") or "未知文档"
        blocks.append(
            f"[片段{idx}] 来源文档: 《{doc_name}》 | 相似度: {score} | 综合排序分: {rank_score} | 第 {chunk.get('chunkIndex')} 段\n{text}"
        )
    return "\n\n".join(blocks)


def _strip_answer_suffix(text: str) -> str:
    """去掉回答末尾模型自行附加的依据/来源/注等引用或补充说明"""
    lines = [line for line in (text or "").replace("\r\n", "\n").split("\n")]
    marker_re = re.compile(
        r"^\s*(?:[-*•]\s*)?(?:\*\*)?(?:依据|引用|来源|参考片段|参考资料|参考|注|备注|补充说明|说明|片段依据)(?:\*\*)?\s*[：:]"
    )
    inline_re = re.compile(
        r"\s*[（(]\s*(?:依据|引用|来源|参考|注|备注)\s*[：:][^）)]*[）)]\s*$"
    )
    while lines:
        while lines and not lines[-1].strip():
            lines.pop()
        if not lines:
            break
        last = lines[-1].strip()
        if marker_re.match(last):
            lines.pop()
            continue
        stripped = inline_re.sub("", lines[-1]).rstrip()
        if stripped != lines[-1].rstrip():
            lines[-1] = stripped
            continue
        # 模型可能在正文末尾另起一句「注：...」/「依据：...」
        tail_removed = re.sub(
            r"\s*(?:注|依据|来源|参考|补充说明)\s*[：:][^。！？\n]*[。！？]?\s*$",
            "",
            lines[-1],
        ).rstrip()
        if tail_removed != lines[-1].rstrip():
            if tail_removed:
                lines[-1] = tail_removed
                continue
            lines.pop()
            continue
        break
    return "\n".join(lines).strip()


def _fallback_answer(doc_name: str, chunks: list[dict]) -> tuple[str, int, list[int]]:
    top = chunks[0]
    top_doc = str(top.get("docName") or doc_name or "所选知识库")
    text = str(top.get("text") or "").strip()
    answer = f"根据知识库《{top_doc}》中检索到的最相关内容：\n{text}"
    return answer, 1, [1]


async def kb_integrate_node(state: KnowledgeState) -> dict:
    """5. 内容整合 + 选出最优秀片段: 整合多知识库 TOP3 片段, 由模型判断最相关片段并生成最终回答"""
    top_chunks = state.get("topChunks") or []
    question = state.get("question") or ""
    expanded = state.get("expandedQuery") or question
    doc_ids, doc_names = _state_doc_refs(state)
    if not doc_names and top_chunks:
        doc_names = [str(c.get("docName")) for c in top_chunks if c.get("docName")]
    doc_display = _doc_display(doc_names)
    doc_name = "、".join(doc_names) if doc_names else "所选知识库"
    logger.info("--- [KB] 内容整合开始: TOP%d 片段 | 文档: %s ---", len(top_chunks), doc_display)

    if not top_chunks:
        answer = (
            f"在所选知识库{doc_display}中没有检索到与这个问题相关的内容。"
            "可以尝试换个更明确的问法，或确认这些文档中是否包含相关信息。"
        )
        kb_answer = {
            "answer": answer,
            "bestChunk": 0,
            "usedChunks": [],
            "confidence": "low",
            "sources": [],
        }
        return {"kbAnswer": kb_answer, "reply": {"text": answer}}

    prompt = f"""【所选知识库文档】
{doc_display}

【用户原始问题】
{question}
{str(state.get("skillPrompt") or "").strip()}

【语义优化后的检索问题】
{expanded}

【跨所选知识库检索并排序后的 TOP{len(top_chunks)} 片段】
{_format_chunk_block(top_chunks)}

请综合以上来自所选知识库的片段，选出最能回答用户问题的最优秀片段，并给出最终回答。"""

    answer = ""
    best_chunk = 1
    used_chunks: list[int] = [1]
    confidence = "medium"
    try:
        model = get_structured_model(KbAnswerResult)
        result = await with_retry(
            model,
            [SystemMessage(content=KB_ANSWER_SYSTEM_PROMPT), HumanMessage(content=prompt)],
            max_retries=2,
        )
        data = result.model_dump() if hasattr(result, "model_dump") else dict(result)
        answer = str(data.get("answer") or "").strip()
        raw_best = data.get("bestChunk")
        try:
            best = int(raw_best)
        except (TypeError, ValueError):
            best = 0
        used = []
        for idx in data.get("usedChunks") or []:
            try:
                value = int(idx)
            except (TypeError, ValueError):
                continue
            if 1 <= value <= len(top_chunks) and value not in used:
                used.append(value)
        if 1 <= best <= len(top_chunks):
            best_chunk = best
        elif used:
            best_chunk = used[0]
        else:
            best_chunk = 0
        used_chunks = used or ([best_chunk] if best_chunk else [])
        confidence = str(data.get("confidence") or "medium").lower()
        if confidence not in {"high", "medium", "low"}:
            confidence = "medium"
    except Exception as error:  # noqa: BLE001
        logger.warning("[KB] 整合生成回答失败, 使用最相关片段兜底: %s", error)

    if not answer:
        answer, best_chunk, used_chunks = _fallback_answer(doc_name, top_chunks)
        confidence = "low"

    answer = _strip_answer_suffix(answer)
    if not answer:
        answer, best_chunk, used_chunks = _fallback_answer(doc_name, top_chunks)
        answer = _strip_answer_suffix(answer)

    if best_chunk == 0 and not used_chunks:
        used_chunks = []
    elif not used_chunks:
        used_chunks = [best_chunk]

    sources = []
    for idx in used_chunks or ([best_chunk] if best_chunk else []):
        if 1 <= idx <= len(top_chunks):
            chunk = top_chunks[idx - 1]
            sources.append({
                "rank": idx,
                "chunkIndex": chunk.get("chunkIndex"),
                "docName": chunk.get("docName") or doc_name,
                "score": chunk.get("score"),
                "preview": (str(chunk.get("text") or "").replace("\n", " "))[:80],
            })

    logger.info(
        "✅ [KB] 回答生成完成: bestChunk=%s used=%s confidence=%s",
        best_chunk,
        used_chunks,
        confidence,
    )
    return {
        "kbAnswer": {
            "answer": answer,
            "bestChunk": best_chunk,
            "usedChunks": used_chunks,
            "confidence": confidence,
            "sources": sources,
        },
        "reply": {"text": answer},
    }


def build_knowledge_agent():
    builder = StateGraph(KnowledgeState)
    builder.add_node("kbExpandNode", kb_expand_node)
    builder.add_node("kbVectorizeNode", kb_vectorize_node)
    builder.add_node("kbRetrieveNode", kb_retrieve_node)
    builder.add_node("kbRankNode", kb_rank_node)
    builder.add_node("kbIntegrateNode", kb_integrate_node)

    builder.add_edge(START, "kbExpandNode")
    builder.add_edge("kbExpandNode", "kbVectorizeNode")
    builder.add_edge("kbVectorizeNode", "kbRetrieveNode")
    builder.add_edge("kbRetrieveNode", "kbRankNode")
    builder.add_edge("kbRankNode", "kbIntegrateNode")
    builder.add_edge("kbIntegrateNode", END)
    return builder.compile()


knowledge_agent = build_knowledge_agent()