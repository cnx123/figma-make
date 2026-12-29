"""大文件知识库 BM25 稀疏索引的持久化与检索。

背景:
    旧实现把每篇文档所有片段的 ``Counter`` 词频常驻内存 (``_sparse_cache``), 入库/删除/重建
    或服务重启后缓存为空, 首次提问必须把 Chroma 里的全部片段重新拉出来切词 (10MB 文档约
    9.3 万片段), 实测需要 ~9 秒。这里把每篇文档的稀疏统计落盘为一份紧凑的倒排索引:

    sparse/<docId>/
        meta.json            文档元信息、格式版本、片段数、总词数、vocab 大小等
        doc_len.npy          每个片段 token 数 (uint32)
        chunk_index.npy      每个片段在文档内的 chunkIndex (int32)
        text_offsets.npy     片段文本在 texts.bin 中的字节偏移 (int64, N+1)
        texts.bin            片段原文 UTF-8 拼接 (按需随机读取, 冷加载不读入内存)
        vocab.bin            词典: 按 token UTF-8 字节序升序排列, 以 \n 分隔
        posting_offsets.npy  每个 token 的 postings 区间 (int64, V+1)
        posting_chunks.npy   倒排: 片段在文档内的本地位置 (uint32)
        posting_tf.npy       倒排: 该 token 在片段中的词频 (uint16, 超过 65535 时用 uint32)

    冷启动时只需读取几个 numpy 数组和词典文件 (10MB 文档约 0.1~0.3s), 不需要再从 Chroma
    分页取 9 万行, 也不需要重新切词; 词典用有序字节列表二分查找查询词, 不构建 Python dict。
    查询时只访问查询词对应的 postings, BM25 公式与旧实现保持逐项一致。
"""
from __future__ import annotations

import bisect
import json
import logging
import math
import os
import re
import shutil
import threading
import time
import uuid
from array import array
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger("server.knowledge")

SPARSE_FORMAT_VERSION = 1
MIN_SPARSE_FORMAT_VERSION = 1

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+")

# 打包 key: [ token_id:24bit | chunk_pos:24bit | tf:16bit ] (共 64 bit)
_TID_BITS = 24
_CHUNK_BITS = 24
_TF_BITS = 16
_TID_SHIFT = _CHUNK_BITS + _TF_BITS
_CHUNK_SHIFT = _TF_BITS
_CHUNK_MASK = (1 << _CHUNK_BITS) - 1
_TF_MASK = (1 << _TF_BITS) - 1
_LOW_MASK = (1 << _TID_SHIFT) - 1
_MAX_TID = (1 << _TID_BITS) - 1
_MAX_CHUNKS = (1 << _CHUNK_BITS) - 1
_MAX_TF = (1 << _TF_BITS) - 1


class SparseBuildCancelled(RuntimeError):
    """后台稀疏索引构建被取消 (例如入库失败/被清理)"""


def tokenize_for_bm25(text: str) -> list[str]:
    """中文按二元组切词(不依赖额外分词库), 英文/数字按单词, 适合中英文混合文档的关键词检索"""
    tokens: list[str] = []
    for match in _TOKEN_RE.finditer((text or "").lower()):
        seg = match.group(0)
        if seg[0].isascii():
            tokens.append(seg)
        elif len(seg) == 1:
            tokens.append(seg)
        else:
            tokens.extend(seg[i:i + 2] for i in range(len(seg) - 1))
    return tokens


_SPARSE_FS_LOCK = threading.Lock()


def _atomic_replace_dir(tmp_dir: Path, target_dir: Path) -> None:
    """把构建完成的临时目录替换为正式目录 (Windows 下先移走旧目录)"""
    backup: Path | None = None
    with _SPARSE_FS_LOCK:
        if target_dir.exists():
            backup = target_dir.with_name(f".old-{target_dir.name}-{uuid.uuid4().hex[:8]}")
            try:
                os.replace(target_dir, backup)
            except OSError:
                shutil.rmtree(target_dir, ignore_errors=True)
                backup = None
        try:
            os.replace(tmp_dir, target_dir)
        except Exception:
            # 回滚旧目录, 避免丢失已有索引
            if backup is not None and backup.exists() and not target_dir.exists():
                try:
                    os.replace(backup, target_dir)
                except OSError:
                    pass
            raise
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)


def build_sparse_artifacts(
    sparse_root: Path,
    doc_id: str,
    doc_name: str,
    chunk_indices: list[int],
    texts: list[str],
    cancel_event: threading.Event | None = None,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """根据文档片段构建并落盘稀疏索引, 返回构建摘要。

    chunk_indices 与 texts 一一对应, 顺序即旧实现按 (chunkIndex) 排序后的顺序。
    """
    if len(chunk_indices) != len(texts):
        raise ValueError("chunk_indices 与 texts 数量不一致")
    count = len(texts)
    if count > _MAX_CHUNKS:
        raise ValueError(f"文档片段数 {count} 超过稀疏索引上限 {_MAX_CHUNKS}")
    sparse_root.mkdir(parents=True, exist_ok=True)
    target_dir = sparse_root / doc_id
    tmp_dir = sparse_root / f".tmp-{doc_id}-{uuid.uuid4().hex[:8]}"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    t0 = time.perf_counter()
    vocab_list: list[str] = []
    vocab_map: dict[str, int] = {}
    packed = array("Q")
    doc_len_arr = array("I")
    chunk_index_arr = array("i")
    text_offsets_arr = array("Q", [0])
    text_buf = bytearray()
    total_tokens = 0

    def check_cancel() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise SparseBuildCancelled("稀疏索引构建已取消")

    try:
        for local_pos, (chunk_index, text) in enumerate(zip(chunk_indices, texts)):
            if (local_pos & 0xFF) == 0:
                check_cancel()
                if progress_cb is not None:
                    try:
                        progress_cb({"status": "sparse", "processedChunks": local_pos, "totalChunks": count})
                    except Exception:  # noqa: BLE001
                        pass
            raw_text = text or ""
            encoded = raw_text.encode("utf-8")
            text_buf.extend(encoded)
            text_offsets_arr.append(len(text_buf))
            try:
                chunk_index_arr.append(int(chunk_index))
            except (TypeError, ValueError):
                chunk_index_arr.append(local_pos)

            tokens = tokenize_for_bm25(raw_text)
            token_len = len(tokens)
            doc_len_arr.append(token_len)
            total_tokens += token_len
            if not token_len:
                continue
            counts = Counter(tokens)
            for token, tf in counts.items():
                tid = vocab_map.get(token)
                if tid is None:
                    tid = len(vocab_list)
                    if tid > _MAX_TID:
                        raise ValueError("词典 token 数量超过稀疏索引上限")
                    vocab_map[token] = tid
                    vocab_list.append(token)
                if tf > _MAX_TF:
                    # 极端情况 (单片段同一 token 出现超 6.5 万次) 直接拒绝, 由调用方回退旧构建
                    raise ValueError(f"片段 {local_pos} 的词频 {tf} 超过稀疏索引上限")
                packed.append((tid << _TID_SHIFT) | (local_pos << _CHUNK_SHIFT) | tf)

        check_cancel()
        t_tokenize = time.perf_counter()

        vocab_size = len(vocab_list)
        if vocab_size:
            sorted_ids = sorted(range(vocab_size), key=vocab_list.__getitem__)
            sorted_vocab = [vocab_list[i] for i in sorted_ids]
            remap = np.empty(vocab_size, dtype=np.int64)
            remap[np.asarray(sorted_ids, dtype=np.int64)] = np.arange(vocab_size, dtype=np.int64)
        else:
            sorted_vocab = []
            remap = np.empty(0, dtype=np.int64)

        keys = np.frombuffer(packed, dtype=np.uint64).copy()
        del packed
        if keys.size and vocab_size:
            old_tids = (keys >> np.uint64(_TID_SHIFT)).astype(np.int64)
            keys = ((remap[old_tids].astype(np.uint64) << np.uint64(_TID_SHIFT))
                    | (keys & np.uint64(_LOW_MASK)))
            del old_tids
        keys.sort()
        t_sort = time.perf_counter()

        if keys.size:
            tids = keys >> np.uint64(_TID_SHIFT)
            counts_per_token = np.bincount(tids.view(np.int64), minlength=vocab_size)
            posting_offsets = np.zeros(vocab_size + 1, dtype=np.int64)
            np.cumsum(counts_per_token, out=posting_offsets[1:])
            posting_chunks = ((keys >> np.uint64(_CHUNK_SHIFT)) & np.uint64(_CHUNK_MASK)).astype(np.uint32)
            tf_raw = keys & np.uint64(_TF_MASK)
            max_tf = int(tf_raw.max()) if tf_raw.size else 0
            tf_dtype = "uint16" if max_tf <= 0xFFFF else "uint32"
            posting_tf = tf_raw.astype(np.uint16 if tf_dtype == "uint16" else np.uint32)
            del tids, counts_per_token, tf_raw
        else:
            posting_offsets = np.zeros(vocab_size + 1, dtype=np.int64)
            posting_chunks = np.zeros(0, dtype=np.uint32)
            posting_tf = np.zeros(0, dtype=np.uint16)
            tf_dtype = "uint16"
        posting_count = int(keys.size)
        del keys

        doc_len_np = np.frombuffer(doc_len_arr, dtype=np.uint32).copy()
        chunk_index_np = np.frombuffer(chunk_index_arr, dtype=np.int32).copy()
        text_offsets_np = np.frombuffer(text_offsets_arr, dtype=np.uint64).astype(np.int64)

        np.save(tmp_dir / "doc_len.npy", doc_len_np)
        np.save(tmp_dir / "chunk_index.npy", chunk_index_np)
        np.save(tmp_dir / "text_offsets.npy", text_offsets_np)
        (tmp_dir / "texts.bin").write_bytes(bytes(text_buf))
        (tmp_dir / "vocab.bin").write_bytes(b"\n".join(t.encode("utf-8") for t in sorted_vocab))
        np.save(tmp_dir / "posting_offsets.npy", posting_offsets)
        np.save(tmp_dir / "posting_chunks.npy", posting_chunks)
        np.save(tmp_dir / "posting_tf.npy", posting_tf)

        avgdl = (total_tokens / count) if count else 0.0
        meta = {
            "version": SPARSE_FORMAT_VERSION,
            "docId": doc_id,
            "docName": doc_name,
            "chunkCount": count,
            "totalTokens": total_tokens,
            "avgdl": avgdl,
            "vocabSize": vocab_size,
            "postingCount": posting_count,
            "tfDtype": tf_dtype,
            "createdAt": int(time.time() * 1000),
        }
        (tmp_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

        check_cancel()
        _atomic_replace_dir(tmp_dir, target_dir)
        t_done = time.perf_counter()
        meta["buildSeconds"] = round(t_done - t0, 3)
        meta["tokenizeSortSeconds"] = round(t_sort - t0, 3)
        meta["saveSeconds"] = round(t_done - t_sort, 3)
        logger.info(
            "[Knowledge] 稀疏索引构建完成: %s | 片段 %d | 词典 %d | postings %d | 切词 %.1fs | 排序 %.1fs | 写盘 %.1fs | 总计 %.1fs",
            doc_id, count, vocab_size, posting_count,
            t_tokenize - t0, t_sort - t_tokenize, t_done - t_sort, t_done - t0,
        )
        return meta
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


class SparseDocIndex:
    """单篇文档的持久化稀疏索引 (数组一次性读入内存, 文本按需随机读取)"""

    def __init__(self, path: Path, meta: dict[str, Any]):
        self.path = path
        self.meta = meta
        self.doc_id = str(meta.get("docId") or path.name)
        self.doc_name = str(meta.get("docName") or self.doc_id)
        self.chunk_count = int(meta.get("chunkCount") or 0)
        self.total_tokens = int(meta.get("totalTokens") or 0)
        self.vocab_size = int(meta.get("vocabSize") or 0)
        self.posting_count = int(meta.get("postingCount") or 0)
        self.tf_dtype = str(meta.get("tfDtype") or "uint16")

        self.doc_len = np.load(path / "doc_len.npy", allow_pickle=False)
        self.chunk_indices = np.load(path / "chunk_index.npy", allow_pickle=False)
        self.text_offsets = np.load(path / "text_offsets.npy", allow_pickle=False)
        self.posting_offsets = np.load(path / "posting_offsets.npy", allow_pickle=False)
        self.posting_chunks = np.load(path / "posting_chunks.npy", allow_pickle=False)
        self.posting_tf = np.load(path / "posting_tf.npy", allow_pickle=False)
        if int(self.doc_len.shape[0]) != self.chunk_count:
            raise ValueError("稀疏索引 doc_len 长度与 meta 不一致")
        if int(self.chunk_indices.shape[0]) != self.chunk_count:
            raise ValueError("稀疏索引 chunk_index 长度与 meta 不一致")
        if int(self.text_offsets.shape[0]) != self.chunk_count + 1:
            raise ValueError("稀疏索引 text_offsets 长度与 meta 不一致")
        if int(self.posting_offsets.shape[0]) != self.vocab_size + 1:
            raise ValueError("稀疏索引 posting_offsets 长度与 meta 不一致")
        if int(self.posting_chunks.shape[0]) != self.posting_count or int(self.posting_tf.shape[0]) != self.posting_count:
            raise ValueError("稀疏索引 postings 长度与 meta 不一致")

        self._vocab_raw = (path / "vocab.bin").read_bytes()
        self._vocab: list[bytes] | None = None
        self._contiguous = bool(
            self.chunk_count == 0
            or (
                int(self.chunk_indices[0]) == 0
                and int(self.chunk_indices[-1]) == self.chunk_count - 1
                and bool(np.all(self.chunk_indices == np.arange(self.chunk_count, dtype=np.int32)))
            )
        )
        self._chunk_pos: dict[int, int] | None = None

    @classmethod
    def load(cls, path: Path) -> "SparseDocIndex":
        meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
        version = int(meta.get("version") or 0)
        if version < MIN_SPARSE_FORMAT_VERSION or version > SPARSE_FORMAT_VERSION:
            raise ValueError(f"不支持的稀疏索引版本: {version}")
        return cls(path, meta)

    def vocab(self) -> list[bytes]:
        if self._vocab is None:
            self._vocab = self._vocab_raw.split(b"\n") if self._vocab_raw else []
        return self._vocab

    def lookup(self, token: str) -> int:
        vocab = self.vocab()
        if not vocab:
            return -1
        key = token.encode("utf-8")
        pos = bisect.bisect_left(vocab, key)
        if pos < len(vocab) and vocab[pos] == key:
            return pos
        return -1

    def local_pos(self, chunk_index: Any) -> int | None:
        try:
            ci = int(chunk_index)
        except (TypeError, ValueError):
            ci = 0
        if self._contiguous:
            return ci if 0 <= ci < self.chunk_count else None
        if self._chunk_pos is None:
            self._chunk_pos = {int(v): i for i, v in enumerate(self.chunk_indices.tolist())}
        return self._chunk_pos.get(ci)

    def get_text(self, local_pos: int) -> str:
        start = int(self.text_offsets[local_pos])
        end = int(self.text_offsets[local_pos + 1])
        if end <= start:
            return ""
        # 按需随机读取, 不长期持有文件句柄 (Windows 下删除/重建目录不会被占用锁住)
        with open(self.path / "texts.bin", "rb") as fp:
            fp.seek(start)
            raw = fp.read(end - start)
        return raw.decode("utf-8", errors="replace")

    def get_item(self, local_pos: int) -> dict[str, Any]:
        ci = int(self.chunk_indices[local_pos])
        return {
            "id": f"{self.doc_id}:{ci}",
            "docId": self.doc_id,
            "docName": self.doc_name,
            "chunkIndex": ci,
            "text": self.get_text(local_pos),
        }

    def close(self) -> None:
        """释放可能持有的资源 (文本目前按需打开, 无长期句柄)"""
        return None


class SparseIndexView:
    """一篇或多篇文档组合后的稀疏检索视图 (按 docId 升序拼接, 等价旧 corpus 排序)"""

    def __init__(self, docs: list[SparseDocIndex]):
        self.docs = docs
        self.segments: list[tuple[int, SparseDocIndex]] = []
        self._doc_map: dict[str, tuple[int, SparseDocIndex]] = {}
        offset = 0
        total_tokens = 0
        for doc in docs:
            self.segments.append((offset, doc))
            self._doc_map[doc.doc_id] = (offset, doc)
            offset += doc.chunk_count
            total_tokens += doc.total_tokens
        self.total_chunks = offset
        self.total_tokens = total_tokens
        self.avgdl = (total_tokens / offset) if offset else 0.0

    def locate_key(self, doc_id: Any, chunk_index: Any) -> int | None:
        if doc_id is None:
            return None
        entry = self._doc_map.get(str(doc_id))
        if entry is None:
            return None
        offset, doc = entry
        local = doc.local_pos(chunk_index)
        if local is None:
            return None
        return offset + local

    def get_item(self, global_idx: int) -> dict[str, Any] | None:
        if global_idx < 0 or global_idx >= self.total_chunks:
            return None
        # 文档数量通常很少 (几篇), 线性定位足够快
        for offset, doc in reversed(self.segments):
            if global_idx >= offset:
                local = global_idx - offset
                if 0 <= local < doc.chunk_count:
                    return doc.get_item(local)
                return None
        return None

    def _posting_matches(self, term: str) -> tuple[int, list[tuple[int, SparseDocIndex, int, int]]]:
        matches: list[tuple[int, SparseDocIndex, int, int]] = []
        df = 0
        for offset, doc in self.segments:
            tid = doc.lookup(term)
            if tid < 0:
                continue
            start = int(doc.posting_offsets[tid])
            end = int(doc.posting_offsets[tid + 1])
            if end > start:
                matches.append((offset, doc, start, end))
                df += end - start
        return df, matches

    def bm25_scores(self, query_terms: Counter) -> np.ndarray:
        """返回与旧 _bm25_scores 等价的全局分数数组 (长度 total_chunks, float64)"""
        scores = np.zeros(self.total_chunks, dtype=np.float64)
        if not query_terms or self.total_chunks == 0:
            return scores
        total_docs = self.total_chunks
        avgdl = self.avgdl
        if avgdl <= 0:
            return scores
        k1 = 1.5
        b = 0.75
        for term, qtf in query_terms.items():
            df, matches = self._posting_matches(term)
            if df == 0:
                continue
            idf = math.log(1.0 + (total_docs - df + 0.5) / (df + 0.5))
            qtf_idf = qtf * idf
            for offset, doc, start, end in matches:
                local = doc.posting_chunks[start:end]
                tf = doc.posting_tf[start:end].astype(np.float64)
                dl = doc.doc_len[local].astype(np.float64)
                denom = tf + k1 * (1.0 - b + b * (dl / avgdl))
                contribution = qtf_idf * (tf * (k1 + 1.0) / denom)
                scores[offset + local.astype(np.intp)] += contribution
        return scores