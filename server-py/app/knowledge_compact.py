"""知识库紧凑向量索引: 本地 GPU Worker 量化构建, 线上流式接收并直接检索.

设计原因:
- 19MB 文档的 Chroma 持久化目录约 600MB (向量本体 440MB+), Windows 上行实测约 1MB/s,
  直接拷贝完整 Chroma 目录需要 10 分钟以上, 抵消本地构建 HNSW 的收益;
- Chroma 1.5.9 走 Rust 持久化后端, data_level0.bin 不是可安全跨平台量化/裁剪的格式。
因此本地 Windows Worker 将 512 维向量按行量化为 int8 并计算 L2 归一化因子, 构建成紧凑
索引文件后按窗口流式同步给 ECS; ECS 不再执行 Chroma HNSW 写库, 检索时在内存中用精确
余弦扫描读取该索引。旧文档继续保留原有 Chroma 集合, 检索时两路结果合并。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger("server.knowledge")

INDEX_VERSION = 1
INDEX_ENCODING = "int8-row-v1"
_COMPACT_ENABLED = os.getenv("KNOWLEDGE_COMPACT_INDEX", "1").strip().lower() in ("1", "true", "yes", "on")
_CACHE_MAX_DOCS = max(1, int(os.getenv("KNOWLEDGE_COMPACT_CACHE_DOCS", "2")))
_MATRIX_BLOCK_ROWS = 32768

_cache_lock = threading.RLock()
_cache: "OrderedDict[str, CompactIndex]" = OrderedDict()


def enabled() -> bool:
    return _COMPACT_ENABLED


class CompactWriter:
    """按窗口顺序写入 int8 向量 + float32 归一化因子, 完成后原子切换为目标目录."""

    def __init__(self, root: Path, doc_id: str, doc_name: str, total_chunks: int, dim: int) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.doc_id = doc_id
        self.doc_name = doc_name
        self.total_chunks = int(total_chunks)
        self.dim = int(dim)
        self.tmp_dir = self.root / f".tmp-{doc_id}-{uuid.uuid4().hex[:8]}"
        self.tmp_dir.mkdir(parents=True, exist_ok=False)
        self.vectors_path = self.tmp_dir / "vectors.i8"
        self.inv_path = self.tmp_dir / "inv_norms.f32"
        self._vectors = open(self.vectors_path, "wb+")
        self._inv = open(self.inv_path, "wb+")
        self._vectors.truncate(self.total_chunks * self.dim)
        self._inv.truncate(self.total_chunks * 4)
        self.written_chunks = 0
        self.write_seconds = 0.0

    def append(self, start: int, codes: np.ndarray, inv_norms: np.ndarray) -> int:
        codes_arr = np.ascontiguousarray(codes, dtype=np.int8)
        inv_arr = np.ascontiguousarray(inv_norms, dtype="<f4")
        if codes_arr.ndim != 2 or codes_arr.shape[1] != self.dim:
            raise RuntimeError(f"紧凑索引向量形状异常: {tuple(codes_arr.shape)}, 维度应为 {self.dim}")
        count = int(codes_arr.shape[0])
        if inv_arr.shape[0] != count:
            raise RuntimeError("紧凑索引归一化因子数量与向量数量不一致")
        if start < 0 or start + count > self.total_chunks:
            raise RuntimeError(f"紧凑索引写入越界: start={start} count={count} total={self.total_chunks}")
        if not np.isfinite(inv_arr).all() or (inv_arr < 0).any():
            raise RuntimeError("紧凑索引归一化因子包含非法值")
        t0 = time.perf_counter()
        self._vectors.seek(int(start) * self.dim)
        self._vectors.write(codes_arr.tobytes())
        self._inv.seek(int(start) * 4)
        self._inv.write(inv_arr.tobytes())
        self.written_chunks += count
        self.write_seconds += time.perf_counter() - t0
        return count

    def finish(self) -> dict[str, Any]:
        if self.written_chunks != self.total_chunks:
            raise RuntimeError(
                f"紧凑索引未写完: 已写入 {self.written_chunks} / {self.total_chunks} 片段"
            )
        self._vectors.flush()
        self._inv.flush()
        os.fsync(self._vectors.fileno())
        os.fsync(self._inv.fileno())
        self._vectors.close()
        self._inv.close()
        meta = {
            "docId": self.doc_id,
            "docName": self.doc_name,
            "chunkCount": self.total_chunks,
            "dim": self.dim,
            "encoding": INDEX_ENCODING,
            "version": INDEX_VERSION,
            "createdAt": int(time.time() * 1000),
        }
        (self.tmp_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        target = self.root / self.doc_id
        old = self.root / f".old-{self.doc_id}-{uuid.uuid4().hex[:8]}"
        if target.exists():
            os.replace(target, old)
        os.replace(self.tmp_dir, target)
        if old.exists():
            shutil.rmtree(old, ignore_errors=True)
        return meta

    def abort(self) -> None:
        for handle in (getattr(self, "_vectors", None), getattr(self, "_inv", None)):
            try:
                if handle is not None:
                    handle.close()
            except Exception:  # noqa: BLE001
                pass
        shutil.rmtree(self.tmp_dir, ignore_errors=True)


class CompactIndex:
    """内存中的 int8 向量索引: 加载时还原为已按行归一化的 float32 单位向量矩阵."""

    def __init__(self, doc_dir: Path) -> None:
        meta_path = doc_dir / "meta.json"
        if not meta_path.exists():
            raise FileNotFoundError(f"紧凑索引元信息不存在: {meta_path}")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("encoding") != INDEX_ENCODING:
            raise RuntimeError(f"不支持的紧凑索引编码: {meta.get('encoding')}")
        self.doc_id = str(meta.get("docId") or doc_dir.name)
        self.chunk_count = int(meta.get("chunkCount") or 0)
        self.dim = int(meta.get("dim") or 0)
        if self.chunk_count <= 0 or self.dim <= 0:
            raise RuntimeError("紧凑索引 meta 异常")
        vectors_path = doc_dir / "vectors.i8"
        inv_path = doc_dir / "inv_norms.f32"
        expected_bytes = self.chunk_count * self.dim
        if not vectors_path.exists() or vectors_path.stat().st_size != expected_bytes:
            raise RuntimeError("紧凑索引 vectors.i8 大小与 meta 不一致")
        if not inv_path.exists() or inv_path.stat().st_size != self.chunk_count * 4:
            raise RuntimeError("紧凑索引 inv_norms.f32 大小与 meta 不一致")
        t0 = time.perf_counter()
        codes = np.memmap(vectors_path, dtype=np.int8, mode="r", shape=(self.chunk_count, self.dim))
        inv = np.fromfile(inv_path, dtype="<f4", count=self.chunk_count).astype(np.float32)
        matrix = np.empty((self.chunk_count, self.dim), dtype=np.float32)
        for start in range(0, self.chunk_count, _MATRIX_BLOCK_ROWS):
            end = min(self.chunk_count, start + _MATRIX_BLOCK_ROWS)
            block = np.asarray(codes[start:end], dtype=np.float32)
            block *= inv[start:end, None]
            matrix[start:end] = block
        del codes
        self.matrix = matrix
        self.load_seconds = round(time.perf_counter() - t0, 3)

    def search(self, query_unit: np.ndarray, top_k: int) -> list[tuple[int, float]]:
        n = self.chunk_count
        k = max(1, min(int(top_k), n))
        scores = self.matrix @ query_unit
        if k < n:
            idx = np.argpartition(-scores, k - 1)[:k]
            idx = idx[np.argsort(-scores[idx], kind="stable")]
        else:
            idx = np.argsort(-scores, kind="stable")[:k]
        return [(int(i), float(scores[i])) for i in idx]


def normalize_query(query_vector: list[float] | np.ndarray) -> np.ndarray | None:
    query = np.asarray(query_vector, dtype=np.float32)
    if query.ndim != 1 or query.size == 0:
        return None
    norm = float(np.linalg.norm(query))
    if not np.isfinite(norm) or norm <= 1e-8:
        return None
    return np.ascontiguousarray(query / norm, dtype=np.float32)


def _evict_locked(doc_id: str) -> None:
    _cache.pop(doc_id, None)


def evict(doc_id: str) -> None:
    with _cache_lock:
        _evict_locked(str(doc_id))


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def load_index(root: Path, doc_id: str, chunk_count: int | None = None) -> CompactIndex:
    doc_id = str(doc_id)
    with _cache_lock:
        cached = _cache.get(doc_id)
        if cached is not None:
            if chunk_count is None or cached.chunk_count == int(chunk_count):
                _cache.move_to_end(doc_id)
                return cached
            _cache.pop(doc_id, None)
        doc_dir = Path(root) / doc_id
        t0 = time.perf_counter()
        index = CompactIndex(doc_dir)
        if chunk_count is not None and index.chunk_count != int(chunk_count):
            raise RuntimeError(
                f"紧凑索引片段数与清单不一致: index={index.chunk_count} manifest={int(chunk_count)}"
            )
        index.load_seconds = round(time.perf_counter() - t0, 3)
        _cache[doc_id] = index
        while len(_cache) > _CACHE_MAX_DOCS:
            _cache.popitem(last=False)
        logger.info(
            "[Knowledge] 紧凑向量索引已加载: doc=%s 片段=%d 维度=%d 耗时 %.2fs 缓存=%d",
            doc_id, index.chunk_count, index.dim, index.load_seconds, len(_cache),
        )
        return index


def remove_doc(root: Path, doc_id: str) -> bool:
    evict(doc_id)
    target = Path(root) / str(doc_id)
    if not target.exists():
        return False
    for attempt in range(4):
        try:
            shutil.rmtree(target)
            return True
        except OSError:
            if attempt == 3:
                logger.warning("[Knowledge] 删除紧凑索引目录失败 (忽略): %s", target)
            else:
                time.sleep(0.05)
    return False


def cleanup_orphans(root: Path, known_doc_ids: set[str]) -> list[str]:
    """清理残留临时目录与清单中不存在的紧凑索引目录 (以及对应内存缓存)"""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    removed: list[str] = []
    for entry in list(root.iterdir()):
        if not entry.is_dir():
            continue
        name = entry.name
        if name.startswith("."):
            shutil.rmtree(entry, ignore_errors=True)
            continue
        if name not in known_doc_ids:
            evict(name)
            shutil.rmtree(entry, ignore_errors=True)
            removed.append(name)
    with _cache_lock:
        for doc_id in list(_cache.keys()):
            if doc_id not in known_doc_ids:
                _cache.pop(doc_id, None)
    if removed:
        logger.info("[Knowledge] 已清理孤儿紧凑索引目录: %s", removed)
    return removed


def preload_docs(root: Path, docs: list[dict[str, Any]]) -> dict[str, Any]:
    t0 = time.perf_counter()
    warmed = 0
    for doc in docs:
        doc_id = str(doc.get("id") or "")
        if not doc_id or doc.get("vectorStore") != "compact-int8":
            continue
        try:
            load_index(root, doc_id, int(doc.get("chunkCount") or 0))
            warmed += 1
        except Exception as error:  # noqa: BLE001
            logger.warning("[Knowledge] 预热紧凑向量索引失败 %s: %s", doc_id, error)
    return {"documents": warmed, "seconds": round(time.perf_counter() - t0, 3)}


def search_docs(
    root: Path,
    docs: list[dict[str, Any]],
    query_vector: list[float],
    top_k: int,
) -> list[dict[str, Any]]:
    query_unit = normalize_query(query_vector)
    if query_unit is None or top_k <= 0:
        return []
    hits: list[dict[str, Any]] = []
    for doc in docs:
        doc_id = str(doc.get("id") or "")
        chunk_count = int(doc.get("chunkCount") or 0)
        if not doc_id or chunk_count <= 0:
            continue
        try:
            index = load_index(root, doc_id, chunk_count)
        except Exception as error:  # noqa: BLE001
            logger.warning("[Knowledge] 读取紧凑向量索引失败 %s: %s", doc_id, error)
            continue
        for chunk_index, score in index.search(query_unit, top_k):
            cosine = max(-1.0, min(1.0, float(score)))
            hits.append({
                "docId": doc_id,
                "docName": doc.get("name") or doc_id,
                "chunkIndex": int(chunk_index),
                "text": "",
                "distance": round(1.0 - cosine, 4),
                "score": round(cosine, 4),
            })
    hits.sort(key=lambda item: (-float(item.get("score") or 0.0), str(item.get("docId") or ""), int(item.get("chunkIndex") or 0)))
    return hits[: max(1, int(top_k))]
