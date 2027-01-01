"""POST /api/chat — LangGraph SSE 流式接口 (事件契约与原版一致)
路由: 消息带图片附件 -> MCP 工作流 (社区 code design MCP 解析 + DeepSeek 生成)
      带已有项目文件 -> 对话式修改工作流 (意图判断 + 增量改代码 + 运行检查)
      消息说「重新创建 / 换一个应用 / 从零做」-> 忽略旧文件, 从零跑标准流程
      纯文本 -> Traditional 主流程
"""
import asyncio
import json
import logging
import re
import urllib.request
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from .. import knowledge_base as kb
from ..config import EDIT_NODE_HANDLERS, KNOWLEDGE_NODE_HANDLERS, MCP_NODE_HANDLERS, NODE_HANDLERS, UPLOAD_DIR
from ..edit_flow import edit_agent
from ..graph import traditional_agent
from ..knowledge_flow import knowledge_agent
from ..mcp_flow import mcp_agent
from ..normalizer import normalize_file_map
from ..skills import build_skill_prompt
from .auth import get_optional_user

logger = logging.getLogger("server.chat")
router = APIRouter()

FIGMA_URL_REGEX = re.compile(
    r"https?://([\w.-]+\.)?figma\.com/(file|design|proto|board)/[\w-]+", re.IGNORECASE
)
SAFE_NAME_REGEX = re.compile(r"^[\w.-]+$")

# 「重新创建一个 / 换一个应用 / 从零再来」说明要重跑标准流程, 不能基于旧代码增量改
NEW_BUILD_REGEX = re.compile(
    r"重新(创建|生成|做|搭建|构建|设计|实现|来一|出)"
    r"|重新(走|跑|执行|开始)(一遍|流程|标准流程)?"
    r"|重做|重来"
    r"|再来一(个|版|套)"
    r"|再生成一(个|版|套)"
    r"|换一(个|款|套)(应用|项目|页面|设计|界面|后台)"
    r"|(新建|创建|做一个)(一)?(个|款|套)?(新的)?(应用|项目|页面|网站|后台)"
    r"|从零(开始|创建|做|生成)"
    r"|清空(后)?(重新|再)?(创建|生成|走|做)"
    r"|\b(start over|from scratch|create (a )?new|rebuild it)\b",
    re.IGNORECASE,
)


def _wants_new_build(text: str | None) -> bool:
    return bool(NEW_BUILD_REGEX.search(text or ""))


class ChatRequest(BaseModel):
    messages: list[dict]
    threadId: str | None = None
    mockConfig: dict[str, bool] | None = None
    # 已有项目文件 {路径: 代码}, 用于对话式修改
    files: dict[str, str] | None = None
    # 选中的知识库文档(支持多选): 传入后走知识库问答工作流 (语义扩充 -> 混合检索 -> TOP3 -> 整合回答)
    # 兼容旧版单文档字段 knowledgeDocId / knowledgeDocName
    knowledgeDocId: str | None = None
    knowledgeDocName: str | None = None
    knowledgeDocIds: list[str] | None = None
    knowledgeDocNames: list[str] | None = None
    # 选中的技能(内置或自定义): 把技能里的专业流程提示词注入对应工作流的提示词
    skillIds: list[str] | None = None


def _extract_image_urls(messages: list[dict]) -> list[str]:
    """从最后一条用户消息提取图片附件 URL"""
    if not messages:
        return []
    attachments = messages[-1].get("attachments") or []
    return [
        a["url"] for a in attachments
        if isinstance(a, dict) and a.get("type") == "image" and a.get("url")
    ][:3]


def _node_events(handler: dict, node_output: dict) -> list[dict]:
    """节点输出 -> SSE 事件列表 (verifyNode 会一次推 files + verify 两个事件)"""
    pairs = handler.get("events") or [(handler.get("type"), handler.get("key"))]
    return [
        {"type": event_type, "data": node_output[key]}
        for event_type, key in pairs
        if event_type and key and key in node_output
    ]


def _resolve_image_paths(urls: list[str]) -> list[str]:
    """URL -> 本地文件路径 (本地上传直接命中; 远程 URL 下载到 uploads)"""
    paths: list[str] = []
    for url in urls:
        name = url.split("?")[0].rsplit("/", 1)[-1]
        if not SAFE_NAME_REGEX.match(name):
            raise ValueError(f"非法图片文件名: {name}")
        local = UPLOAD_DIR / name
        if not local.exists():
            if not url.startswith("http"):
                raise ValueError(f"图片不存在: {url}")
            logger.info("⬇️ 下载远程设计稿: %s", url)
            with urllib.request.urlopen(url, timeout=60) as resp:  # noqa: S310
                local.write_bytes(resp.read())
        paths.append(str(local))
    return paths


@router.post("/api/chat")
async def chat(body: ChatRequest, user: dict | None = Depends(get_optional_user)):
    messages = body.messages
    thread_id = body.threadId or "default-thread"
    mock_config = body.mockConfig

    # 知识库检索权限校验: 未登录 401; 普通用户检索未授权文档 403 (管理员始终可用)
    requested_kb_ids: list[str] = []
    for raw_id in [*(body.knowledgeDocIds or []), *([body.knowledgeDocId] if body.knowledgeDocId else [])]:
        doc_id = str(raw_id or "").strip()
        if doc_id and doc_id not in requested_kb_ids:
            requested_kb_ids.append(doc_id)
    authorized_kb_ids: list[str] = []
    if requested_kb_ids:
        if not user:
            raise HTTPException(status_code=401, detail="请先登录后再使用知识库检索")
        allowed = set(kb.accessible_doc_ids(user))
        denied = [doc_id for doc_id in requested_kb_ids if doc_id not in allowed]
        if denied:
            logger.warning(
                "[KB Auth] 用户 %s 无权检索知识库文档: %s",
                user.get("username"), ", ".join(denied),
            )
            raise HTTPException(
                status_code=403,
                detail="无权限检索所选知识库内容，请联系管理员开通该知识库的访问权限",
            )
        authorized_kb_ids = list(requested_kb_ids)

    # 每次请求使用独立的 checkpoint 线程: 前端刷新后会复用同一个 threadId (如 project-xxx-v1),
    # 若共用 LangGraph 线程, 上一次运行的 pagesCode/componentsCode 会按 path reducer 与本次合并,
    # 把旧项目的页面/组件混进新项目。这里只给 checkpointer 加 run 后缀, 基础 threadId 仍用于日志与项目记忆。
    run_thread_id = f"{thread_id}-run-{uuid.uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": run_thread_id}}

    logger.info("💬 Chat request received. ThreadId: %s (run=%s)", thread_id, run_thread_id)

    last_content = ""
    if messages:
        last = messages[-1].get("content")
        if isinstance(last, str):
            last_content = last
        elif isinstance(last, list):
            last_content = " ".join(
                part.get("text", "") for part in last if isinstance(part, dict)
            )
    is_figma = bool(FIGMA_URL_REGEX.search(last_content))
    image_urls = _extract_image_urls(messages)

    async def event_stream():
        yield ": keep-alive\n\n"
        try:
            # 选中的技能 -> 专业流程提示词块 (未选为空字符串, 对所有流程无影响)
            skill_ids = [str(raw).strip() for raw in (body.skillIds or []) if str(raw or "").strip()]
            skill_prompt = await asyncio.to_thread(build_skill_prompt, skill_ids)
            if skill_prompt:
                logger.info("🧩 已启用技能: %s", ", ".join(dict.fromkeys(skill_ids)))

            kb_ids: list[str] = []
            for raw_id in [*(body.knowledgeDocIds or []), *([body.knowledgeDocId] if body.knowledgeDocId else [])]:
                doc_id = str(raw_id or "").strip()
                if doc_id and doc_id not in kb_ids:
                    kb_ids.append(doc_id)
            if kb_ids:
                # ===== 知识库问答工作流: 语义扩充 -> 向量化 -> 关键字+向量混合检索 -> TOP3 排序 -> 整合回答 =====
                raw_names = list(body.knowledgeDocNames or [])
                if not raw_names and body.knowledgeDocName:
                    raw_names = [body.knowledgeDocName]
                kb_names: list[str] = []
                for idx, doc_id in enumerate(kb_ids):
                    raw_name = str(raw_names[idx]).strip() if idx < len(raw_names) and raw_names[idx] else ""
                    kb_names.append(raw_name or doc_id)
                logger.info(
                    "📚 知识库问答工作流启动: docs=%s",
                    " / ".join(f"{name} ({doc_id})" for name, doc_id in zip(kb_names, kb_ids)),
                )
                input_state = {
                    "messages": messages,
                    "docIds": kb_ids,
                    "docNames": kb_names,
                    "docId": kb_ids[0],
                    "docName": "、".join(kb_names),
                    "skillPrompt": skill_prompt,
                    # 权限兜底: 检索节点只允许在当前用户已授权的文档范围内召回
                    "authorizedDocIds": authorized_kb_ids,
                    "username": (user or {}).get("username") or "",
                }
                async for chunk in knowledge_agent.astream(input_state, stream_mode="updates"):
                    for node_name, node_output in chunk.items():
                        handler = KNOWLEDGE_NODE_HANDLERS.get(node_name)
                        if not handler or not isinstance(node_output, dict):
                            continue
                        for event in _node_events(handler, node_output):
                            yield f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"
                yield f"data: {json.dumps({'type': 'done'})}\n\n"
                return

            if image_urls:
                # ===== MCP 工作流: 社区 code design MCP 解析 -> DeepSeek 生成 =====
                image_paths = await asyncio.to_thread(_resolve_image_paths, image_urls)
                logger.info("🖼️ MCP 工作流启动, 设计稿 %d 张: %s", len(image_paths), image_paths)
                input_state = {
                    "messages": messages,
                    "textPrompt": last_content.strip(),
                    "imagePaths": image_paths,
                    "skillPrompt": skill_prompt,
                }
                async for chunk in mcp_agent.astream(input_state, config, stream_mode="updates"):
                    for node_name, node_output in chunk.items():
                        handler = MCP_NODE_HANDLERS.get(node_name)
                        if not handler or not isinstance(node_output, dict):
                            continue
                        for event in _node_events(handler, node_output):
                            yield f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"
                yield f"data: {json.dumps({'type': 'done'})}\n\n"
                return

            if is_figma:
                payload = {
                    "type": "error",
                    "data": {
                        "message": "Figma 直连流程尚未移植到 Python 后端（二期计划）。请上传设计稿图片走 MCP 工作流，或使用文字描述走标准流程。"
                    },
                }
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                return

            # ===== 对话式修改: 带上已有项目文件 + 历史对话 -> 增量改代码 =====
            # 但用户明确说「重新创建/换一个」时, 忽略旧文件, 从零重跑标准流程
            existing_files = normalize_file_map({k: v for k, v in (body.files or {}).items()
                                               if isinstance(v, str)})
            if _wants_new_build(last_content):
                existing_files = {}
                logger.info("🆕 检测到重新创建意图, 忽略旧文件, 走标准流程")
            if existing_files and any(k.startswith("/src/") for k in existing_files):
                memory_key = re.sub(r"-v\d+$", "", thread_id) or thread_id
                logger.info("✏️ 对话式修改启动: %d 个文件, thread=%s",
                            len(existing_files), thread_id)
                input_state = {
                    "messages": messages,
                    "textPrompt": last_content.strip(),
                    "files": {"files": existing_files, "stats": {"totalFiles": len(existing_files)}},
                    "memoryKey": memory_key,
                    "skillPrompt": skill_prompt,
                }
                async for chunk in edit_agent.astream(input_state, config, stream_mode="updates"):
                    for node_name, node_output in chunk.items():
                        handler = EDIT_NODE_HANDLERS.get(node_name)
                        if not handler or not isinstance(node_output, dict):
                            continue
                        for event in _node_events(handler, node_output):
                            yield f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"
                yield f"data: {json.dumps({'type': 'done'})}\n\n"
                return

            input_state = {"messages": messages, "skillPrompt": skill_prompt}
            if mock_config:
                input_state["mockConfig"] = mock_config
                logger.info("🎭 Mock config: %s", mock_config)

            async for chunk in traditional_agent.astream(input_state, config, stream_mode="updates"):
                for node_name, node_output in chunk.items():
                    handler = NODE_HANDLERS.get(node_name)
                    if not handler or not isinstance(node_output, dict):
                        continue
                    # 事件契约与原版一致: { type, data }
                    for event in _node_events(handler, node_output):
                        yield f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"

            yield f"data: {json.dumps({'type': 'done'})}\n\n"
        except Exception as error:  # noqa: BLE001
            logger.exception("Stream Error")
            payload = {"type": "error", "data": {"message": str(error)}}
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )