# -*- coding: utf-8 -*-
"""大文件知识库 RAG 检索效率评测 (直接复用后端 knowledge_base 的真实检索实现)。

评测内容:
1. 向量模型加载与单条 Query 向量化耗时 (bge-small-zh-v1.5, ONNX/CPU)
2. 纯向量检索耗时 vs 混合检索 (向量 + BM25 + 关键词覆盖) 耗时
3. 稀疏索引 (BM25 统计) 冷构建耗时: 上传/入库后首次提问需要全量扫描片段重建, 进程重启后同理
4. 热查询 P50 / 平均 / P95 / 最大耗时
5. 对 14 个已知答案的问题 (埋点唯一事实) 计算 Recall@1 / Recall@3 / Recall@12 与问题命中率

用法 (在 server-py 下, 与后端共用同一份本地知识库目录):
    .venv\\Scripts\\python.exe scripts\\bench_kb_large_doc.py --doc-id doc-xxx --out ..\\test-data\\bench_result.json
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import knowledge_base as kb  # noqa: E402

PHASE_MARK = "[bench]"

# 模拟知识库问答 kb_expand_node 由大模型扩充出的检索关键词 (只含问题侧线索, 不含答案数字)
KEYWORDS_BY_ID = {
    "N01": ["一线城市", "住宿费", "报销上限", "差旅费"],
    "N02": ["带薪年假", "年假天数", "入职年限"],
    "N03": ["星云智脑 Pro 2", "峰值算力", "典型功耗", "边缘推理网关"],
    "N04": ["凤凰计划", "总预算", "终验日期", "项目经理"],
    "N05": ["客服热线 95100", "人工响应时间", "VIP 客户"],
    "N06": ["VPN", "双因子认证令牌", "更换周期", "密码长度"],
    "N07": ["加班打车", "打车费用", "单次上限", "加班餐补"],
    "N08": ["星云数据中台", "专业版", "年订阅费"],
    "N09": ["新员工入职培训", "培训时长", "转正考核"],
    "N10": ["广州南沙数据中心", "标准机柜", "PUE"],
    "N11": ["华南城投集团", "星云巡检宝", "巡检效率"],
    "N12": ["单笔采购", "供应商比价", "采购委员会"],
    "N13": ["2026 年度", "研发投入预算", "营业收入占比"],
    "N14": ["竞业限制", "核心技术人员", "竞业限制补偿金"],
}


def log(msg: str) -> None:
    print(f"{PHASE_MARK} {msg}", flush=True)


def summarize(values: list[float]) -> dict[str, float]:
    if not values:
        return {}
    ordered = sorted(values)
    p95_idx = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
    return {
        "n": len(values),
        "mean": round(statistics.fmean(values), 2),
        "p50": round(statistics.median(values), 2),
        "p95": round(ordered[p95_idx], 2),
        "max": round(max(values), 2),
        "min": round(min(values), 2),
    }


def expected_hit(text: str, expected: list[list[str]]) -> bool:
    return all(any(term in text for term in group) for group in expected)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--doc-id", required=True)
    parser.add_argument("--needles", type=Path, default=ROOT.parent / "test-data" / "rag_needles.json")
    parser.add_argument("--out", type=Path, default=ROOT.parent / "test-data" / "bench_result.json")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--top-k", type=int, default=12, help="与知识库问答 kb_retrieve 节点的候选池一致")
    args = parser.parse_args()

    qa: list[dict[str, Any]] = json.loads(args.needles.read_text(encoding="utf-8"))
    doc_id = args.doc_id
    top_k = args.top_k
    result: dict[str, Any] = {"docId": doc_id, "topK": top_k, "runs": args.runs}

    # -------- 0. 打开向量库 & 拉取目标文档片段 (用于定位埋点片段 + 计算全量拉取耗时) --------
    t0 = time.perf_counter()
    coll = kb.get_collection()
    total_count = coll.count()
    result["collectionCount"] = total_count
    log(f"向量库打开: {time.perf_counter() - t0:.3f}s, collection.count()={total_count}")

    t0 = time.perf_counter()
    got = kb._fetch_all_rows(coll, where={"docId": doc_id}, include=["documents", "metadatas"])
    fetch_ms = (time.perf_counter() - t0) * 1000
    ids = got.get("ids") or []
    docs = got.get("documents") or []
    metas = got.get("metadatas") or []
    chunk_text: dict[int, str] = {}
    for text, meta in zip(docs, metas):
        meta = meta or {}
        if text:
            chunk_text[int(meta.get("chunkIndex") or 0)] = text
    # 新入库数据不在 Chroma 保存 documents 全文, 原文从持久化稀疏索引 texts.bin 定位
    if not chunk_text:
        sparse_doc = kb._get_or_load_sparse_doc(doc_id)
        if sparse_doc is not None:
            raw_texts = (sparse_doc.path / "texts.bin").read_bytes()
            offsets = sparse_doc.text_offsets
            for local_pos, ci in enumerate(sparse_doc.chunk_indices.tolist()):
                start = int(offsets[local_pos])
                end = int(offsets[local_pos + 1])
                chunk_text[int(ci)] = raw_texts[start:end].decode("utf-8", errors="replace") if end > start else ""
    result["docChunkCount"] = len(ids)
    result["fetchAllChunksMs"] = round(fetch_ms, 1)
    log(f"拉取目标文档全部片段: {len(ids)} 条, {fetch_ms:.1f}ms")

    needle_chunk: dict[str, int | None] = {}
    for item in qa:
        probe = item["needle_text"][:40]
        needle_chunk[item["id"]] = next((idx for idx, text in chunk_text.items() if probe in text), None)
    result["needleChunkIndex"] = needle_chunk
    missing = [k for k, v in needle_chunk.items() if v is None]
    log(f"埋点片段定位: 成功 {len(qa) - len(missing)}/{len(qa)}, 缺失={missing}")

    # -------- 1. 向量模型加载 + 单条查询向量化 --------
    embedder = kb.get_embeddings()
    t0 = time.perf_counter()
    embedder.embed_query("预热查询")
    model_load_s = time.perf_counter() - t0
    result["modelLoadSeconds"] = round(model_load_s, 3)
    log(f"向量模型首次加载+预热查询: {model_load_s:.3f}s")

    # -------- 2. 冷启动混合检索 (清空内存稀疏索引缓存, 等价于入库后/重启后首次提问) --------
    q0 = qa[0]["question"]
    kb.reset_sparse_caches()
    t0 = time.perf_counter()
    cold_hits = kb.hybrid_search(q0, [], doc_id=doc_id, top_k=top_k, doc_ids=[doc_id])
    cold_hybrid_s = time.perf_counter() - t0
    result["coldHybridFirstQuerySeconds"] = round(cold_hybrid_s, 3)
    log(f"冷启动首次混合检索 (加载持久化 BM25 稀疏索引): {cold_hybrid_s:.3f}s, hits={len(cold_hits)}")

    # 单独量化稀疏索引冷加载耗时 (清空内存缓存后从磁盘加载, 不触发切词)
    kb.reset_sparse_caches()
    t0 = time.perf_counter()
    cold_view = kb._get_sparse_index([doc_id])
    sparse_load_s = time.perf_counter() - t0
    result["coldSparseIndexLoadSeconds"] = round(sparse_load_s, 3)
    result["coldSparseIndexChunks"] = cold_view.total_chunks
    log(f"BM25 稀疏索引冷加载 (持久化文件 -> 内存): {sparse_load_s:.3f}s, chunks={cold_view.total_chunks}")

    # -------- 3. Chroma 查询各子步骤拆解 --------
    vec0 = embedder.embed_query(q0)
    decom: dict[str, float] = {}
    t0 = time.perf_counter()
    gen = coll.get(where={"docId": doc_id}, include=[])
    decom["chromaGetIdsForCountMs"] = round((time.perf_counter() - t0) * 1000, 1)
    t0 = time.perf_counter()
    coll.query(query_embeddings=[vec0], n_results=top_k, include=["metadatas", "distances"],
               where={"docId": doc_id})
    decom["chromaQueryWithWhereMs"] = round((time.perf_counter() - t0) * 1000, 1)
    t0 = time.perf_counter()
    coll.query(query_embeddings=[vec0], n_results=top_k, include=["metadatas", "distances"])
    decom["chromaQueryWholeCollectionMs"] = round((time.perf_counter() - t0) * 1000, 1)
    result["chromaDecomposition"] = decom
    log(f"Chroma 子步骤: {decom}")

    # -------- 4. 逐题评测: 耗时 + 召回 --------
    embed_ms: list[float] = []
    vector_ms: list[float] = []
    hybrid_ms: list[float] = []
    per_query: list[dict[str, Any]] = []
    cold_bm25_done = True

    for round_idx in range(args.runs):
        for item in qa:
            q = item["question"]
            keywords = [w for w in (item.get("keywords") or KEYWORDS_BY_ID.get(item["id"], [])) if w]

            t0 = time.perf_counter()
            vec = embedder.embed_query(q)
            e_ms = (time.perf_counter() - t0) * 1000

            t0 = time.perf_counter()
            vec_hits = kb.search_by_vector(vec, top_k=top_k, doc_ids=[doc_id])
            v_ms = (time.perf_counter() - t0) * 1000

            t0 = time.perf_counter()
            hits = kb.hybrid_search(q, keywords, doc_id=doc_id, top_k=top_k, query_vector=vec, doc_ids=[doc_id])
            h_ms = (time.perf_counter() - t0) * 1000

            embed_ms.append(e_ms)
            vector_ms.append(v_ms)
            hybrid_ms.append(h_ms)

            if round_idx == 0:
                rec = _recall_for(item, hits, needle_chunk.get(item["id"]), top_k)
                dense_rec = _recall_for(item, vec_hits, needle_chunk.get(item["id"]), top_k)
                rec.update({
                    "id": item["id"], "question": q, "embedMs": round(e_ms, 1),
                    "vectorOnlyMs": round(v_ms, 1), "hybridMs": round(h_ms, 1),
                    "denseNeedleRank": dense_rec["needleRank"],
                    "denseAnswerInTop3": dense_rec["answerInTop3"],
                    "denseTop1Preview": dense_rec["top1Preview"],
                })
                per_query.append(rec)
        log(f"第 {round_idx + 1}/{args.runs} 轮完成")

    result["timingsMs"] = {
        "embedQuery": summarize(embed_ms),
        "vectorSearch": summarize(vector_ms),
        "hybridSearch": summarize(hybrid_ms),
    }
    result["perQuery"] = per_query
    total = len(per_query)
    result["recall"] = {
        "top1": round(sum(1 for r in per_query if r["needleRank"] == 1) / total, 4),
        "top3": round(sum(1 for r in per_query if r["needleRank"] is not None and r["needleRank"] <= 3) / total, 4),
        "topK": round(sum(1 for r in per_query if r["needleRank"] is not None and r["needleRank"] <= top_k) / total, 4),
        "answerKeywordTop1": round(sum(1 for r in per_query if r["answerInTop1"]) / total, 4),
        "answerKeywordTop3": round(sum(1 for r in per_query if r["answerInTop3"]) / total, 4),
        "denseOnlyNeedleTop3": round(sum(1 for r in per_query if r["denseNeedleRank"] is not None and r["denseNeedleRank"] <= 3) / total, 4),
        "denseOnlyNeedleTopK": round(sum(1 for r in per_query if r["denseNeedleRank"] is not None and r["denseNeedleRank"] <= top_k) / total, 4),
        "denseOnlyAnswerKeywordTop3": round(sum(1 for r in per_query if r["denseAnswerInTop3"]) / total, 4),
    }
    log(f"耗时汇总(ms): {json.dumps(result['timingsMs'], ensure_ascii=False)}")
    log(f"召回汇总: {json.dumps(result['recall'], ensure_ascii=False)}")

    # -------- 5. 整库范围检索 (不限定 docId, 模拟直接选全部文档) 的一次冷/热查询耗时 --------
    kb.reset_sparse_caches()
    t0 = time.perf_counter()
    all_hits = kb.hybrid_search(q0, [], doc_ids=None, top_k=12)
    all_docs_ms = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    kb.hybrid_search(qa[1]["question"], [], doc_ids=None, top_k=12)
    all_docs_warm_ms = (time.perf_counter() - t0) * 1000
    result["wholeCollectionHybrid"] = {
        "firstMsWithColdSparseLoad": round(all_docs_ms, 1),
        "warmMs": round(all_docs_warm_ms, 1),
        "hits": len(all_hits),
    }
    log(f"整库范围混合检索: 首次(冷加载稀疏索引) {all_docs_ms:.1f}ms, 热 {all_docs_warm_ms:.1f}ms")

    try:
        import psutil
        rss = psutil.Process().memory_info().rss / 1024 / 1024
        result["benchProcessRssMB"] = round(rss, 1)
    except Exception:  # noqa: BLE001
        pass

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"结果已写入: {args.out}")

    print("\n================ 每题结果 ================", flush=True)
    for r in per_query:
        print(
            f"{r['id']} | rank={r['needleRank']} | top1答案={r['answerInTop1']} top3答案={r['answerInTop3']} "
            f"| embed={r['embedMs']}ms vec={r['vectorOnlyMs']}ms hybrid={r['hybridMs']}ms | {r['question']}",
            flush=True,
        )
    return 0


def _recall_for(item: dict[str, Any], hits: list[dict[str, Any]], needle_idx: int | None, top_k: int) -> dict[str, Any]:
    rank = None
    for pos, h in enumerate(hits, start=1):
        if needle_idx is not None and int(h.get("chunkIndex") or -1) == needle_idx:
            rank = pos
            break
    expected = item.get("expected") or []
    top1_text = str(hits[0].get("text") or "") if hits else ""
    top3_text = "\n".join(str(h.get("text") or "") for h in hits[:3])
    topk_text = "\n".join(str(h.get("text") or "") for h in hits[:top_k])
    return {
        "needleRank": rank,
        "answerInTop1": expected_hit(top1_text, expected),
        "answerInTop3": expected_hit(top3_text, expected),
        "answerInTopK": expected_hit(topk_text, expected),
        "top1Chunk": hits[0].get("chunkIndex") if hits else None,
        "top1Score": hits[0].get("score") if hits else None,
        "top1Preview": (top1_text.replace("\n", " "))[:100],
    }


if __name__ == "__main__":
    sys.exit(main())