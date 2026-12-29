"""知识库远程 GPU Worker: 云端负责解析/切片/写库, 本地 Windows DirectML GPU 负责文档向量化.

云端 (ECS) 开启 KNOWLEDGE_WORKER_ENABLED=1 后, 文档入库不再用云端 CPU 跑 embedding,
而是把切好的片段按窗口放入内存队列; 本地 Windows Worker 主动通过 HTTPS 拉取任务、
调用 DirectML GPU 向量化后回传 float16 向量, 云端再写入 Chroma。

协议 (全部在 /api/knowledge/worker/*, 需 X-KB-Worker-Token):
- POST heartbeat: Worker 心跳 (也用于判断 Worker 是否在线)
- POST lease: 领取一个待向量化的窗口任务
- POST result/{taskId}: 回传 float16 小端原始向量字节
- POST fail/{taskId}: 上报失败

注意: 任务队列与入库任务一样存在内存中; 云端重启后未完成任务由 cleanup_orphans 清理。
"""
from __future__ import annotations

import hmac
import logging
import os
import threading
import time
import uuid
from typing import Any, Callable, Iterator

import numpy as np

logger = logging.getLogger("server.knowledge")

WORKER_ENABLED = (os.getenv("KNOWLEDGE_WORKER_ENABLED", "").strip().lower() in ("1", "true", "yes", "on"))
WORKER_TOKEN = (os.getenv("KNOWLEDGE_WORKER_TOKEN") or "").strip()
WORKER_WINDOW_SIZE = max(256, min(8192, int(os.getenv("KNOWLEDGE_WORKER_WINDOW_SIZE", "4096"))))
WORKER_LEASE_SECONDS = max(15.0, float(os.getenv("KNOWLEDGE_WORKER_LEASE_SECONDS", "120")))
WORKER_TASK_TIMEOUT = max(30.0, float(os.getenv("KNOWLEDGE_WORKER_TASK_TIMEOUT", "240")))
WORKER_ONLINE_GRACE = max(5.0, float(os.getenv("KNOWLEDGE_WORKER_ONLINE_GRACE", "30")))
# 紧凑索引模式: Worker 回传 int8 量化向量 + 每行归一化因子, 线上不再写 Chroma HNSW
COMPACT_INDEX_ENABLED = (os.getenv("KNOWLEDGE_COMPACT_INDEX", "1").strip().lower() in ("1", "true", "yes", "on"))

_cond = threading.Condition(threading.RLock())
_tasks: dict[str, dict[str, Any]] = {}
_sessions: dict[str, list[str]] = {}
_last_seen = 0.0
_worker_info: dict[str, Any] = {}


def enabled() -> bool:
    return WORKER_ENABLED


def compact_index_enabled() -> bool:
    return COMPACT_INDEX_ENABLED


def verify_token(supplied: str | None) -> bool:
    if not WORKER_TOKEN or not supplied:
        return False
    return hmac.compare_digest(str(supplied), WORKER_TOKEN)


def touch_worker(worker_id: str | None = None, device: str | None = None, model: str | None = None) -> None:
    global _last_seen
    with _cond:
        _last_seen = time.time()
        if worker_id:
            _worker_info["workerId"] = str(worker_id)[:120]
        if device:
            _worker_info["device"] = str(device)[:80]
        if model:
            _worker_info["model"] = str(model)[:120]
        _worker_info["lastSeenAt"] = _last_seen


def worker_status() -> dict[str, Any]:
    with _cond:
        now = time.time()
        age = (now - _last_seen) if _last_seen else None
        online = bool(WORKER_ENABLED and age is not None and age <= WORKER_ONLINE_GRACE)
        pending = sum(1 for t in _tasks.values() if t.get("status") in ("pending", "leased"))
        return {
            "enabled": WORKER_ENABLED,
            "configured": bool(WORKER_TOKEN),
            "online": online,
            "lastSeenSecondsAgo": round(age, 1) if age is not None else None,
            "workerId": _worker_info.get("workerId"),
            "device": _worker_info.get("device"),
            "model": _worker_info.get("model"),
            "pendingTasks": pending,
            "windowSize": WORKER_WINDOW_SIZE,
            "compactIndex": bool(COMPACT_INDEX_ENABLED),
        }


def ensure_available() -> None:
    """入库前快速检查 Worker 是否在线, 不在线直接失败并给出明确提示."""
    if not WORKER_ENABLED:
        return
    if not WORKER_TOKEN:
        raise RuntimeError("云端未配置 KNOWLEDGE_WORKER_TOKEN，无法使用本地 GPU Worker")
    status = worker_status()
    if not status["online"]:
        raise RuntimeError(
            "本地 GPU Worker 未在线：请先在 Windows 本机启动 "
            "server-py/scripts/kb_gpu_worker.py，再重新上传文档"
        )


def create_session(
    doc_id: str,
    doc_name: str,
    chunks: list[str],
    dim: int,
    encoding: str | None = None,
) -> "RemoteEmbedSession":
    session_id = f"emb-{uuid.uuid4().hex[:10]}"
    encoding = encoding or ("int8" if COMPACT_INDEX_ENABLED else "float16")
    if encoding not in ("float16", "int8"):
        raise ValueError(f"不支持的向量回传编码: {encoding}")
    window_size = WORKER_WINDOW_SIZE
    total = len(chunks)
    total_windows = max(1, (total + window_size - 1) // window_size)
    task_ids: list[str] = []
    with _cond:
        for index in range(total_windows):
            start = index * window_size
            texts = chunks[start:start + window_size]
            task_id = f"{session_id}-{index}"
            task = {
                "taskId": task_id,
                "sessionId": session_id,
                "docId": doc_id,
                "docName": doc_name,
                "windowIndex": index,
                "totalWindows": total_windows,
                "start": start,
                "count": len(texts),
                "totalChunks": total,
                "dim": int(dim),
                "encoding": encoding,
                "texts": texts,
                "status": "pending",
                "leaseUntil": 0.0,
                "workerId": None,
                "createdAt": time.time(),
                "result": None,
                "error": None,
            }
            _tasks[task_id] = task
            task_ids.append(task_id)
        _sessions[session_id] = task_ids
    logger.info(
        "[Knowledge] 创建 GPU Worker 向量化会话: session=%s doc=%s 片段=%d 窗口=%d (每窗 %d) 编码=%s",
        session_id, doc_id, total, total_windows, window_size, encoding,
    )
    return RemoteEmbedSession(session_id, task_ids, total)


def lease_task(worker_id: str | None = None, device: str | None = None, model: str | None = None) -> dict[str, Any] | None:
    """Worker 领取一个待处理窗口; 过期租约会自动重新放回队列."""
    touch_worker(worker_id=worker_id, device=device, model=model)
    now = time.time()
    with _cond:
        for task in _tasks.values():
            if task["status"] == "pending" or (
                task["status"] == "leased" and float(task.get("leaseUntil") or 0) <= now
            ):
                task["status"] = "leased"
                task["leaseUntil"] = now + WORKER_LEASE_SECONDS
                task["workerId"] = worker_id or "worker"
                return {
                    "taskId": task["taskId"],
                    "documentId": task["docId"],
                    "documentName": task["docName"],
                    "windowIndex": task["windowIndex"],
                    "totalWindows": task["totalWindows"],
                    "start": task["start"],
                    "count": task["count"],
                    "totalChunks": task["totalChunks"],
                    "dim": task["dim"],
                    "encoding": task["encoding"],
                    "texts": task["texts"],
                }
    return None


def _mark_failed_locked(task: dict[str, Any], message: str) -> None:
    task["status"] = "failed"
    task["error"] = message
    task["texts"] = None
    task["result"] = None
    _cond.notify_all()


def submit_result(task_id: str, raw: bytes) -> dict[str, Any]:
    with _cond:
        task = _tasks.get(task_id)
        if task is None:
            return {"ok": False, "error": "任务不存在或已过期"}
        if task["status"] == "done":
            return {"ok": True, "duplicate": True}
        count = int(task["count"])
        dim = int(task["dim"])
        encoding = str(task.get("encoding") or "float16")
        if encoding == "int8":
            expected = count * dim + count * 4
            if len(raw) != expected:
                message = f"向量字节数异常: 期望 {expected} (int8+归一化因子), 实际 {len(raw)}"
                _mark_failed_locked(task, message)
                return {"ok": False, "error": message}
            try:
                codes = np.frombuffer(raw, dtype=np.int8, count=count * dim).reshape(count, dim).copy()
                inv_norms = np.frombuffer(raw, dtype="<f4", offset=count * dim, count=count).astype(np.float32).copy()
            except Exception as error:  # noqa: BLE001
                message = f"向量解析失败: {error}"
                _mark_failed_locked(task, message)
                return {"ok": False, "error": message}
            if not np.isfinite(inv_norms).all() or (inv_norms < 0).any():
                _mark_failed_locked(task, "向量归一化因子非法")
                return {"ok": False, "error": "向量归一化因子非法"}
            task["result"] = {
                "encoding": "int8",
                "codes": np.ascontiguousarray(codes, dtype=np.int8),
                "invNorms": np.ascontiguousarray(inv_norms, dtype=np.float32),
            }
        else:
            expected = count * dim * 2
            if len(raw) != expected:
                message = f"向量字节数异常: 期望 {expected} (float16), 实际 {len(raw)}"
                _mark_failed_locked(task, message)
                return {"ok": False, "error": message}
            try:
                vectors = np.frombuffer(raw, dtype="<f2").reshape(count, dim).astype(np.float32)
            except Exception as error:  # noqa: BLE001
                message = f"向量解析失败: {error}"
                _mark_failed_locked(task, message)
                return {"ok": False, "error": message}
            if not np.isfinite(vectors).all():
                _mark_failed_locked(task, "向量包含 NaN/Inf")
                return {"ok": False, "error": "向量包含 NaN/Inf"}
            task["result"] = np.ascontiguousarray(vectors, dtype=np.float32)
        task["status"] = "done"
        task["texts"] = None
        task["finishedAt"] = time.time()
        _cond.notify_all()
        return {"ok": True}


def submit_error(task_id: str, error: str) -> dict[str, Any]:
    with _cond:
        task = _tasks.get(task_id)
        if task is None:
            return {"ok": False, "error": "任务不存在或已过期"}
        _mark_failed_locked(task, (error or "Worker 向量化失败")[:500])
        return {"ok": True}


class RemoteEmbedSession:
    """一次文档入库的远程向量化会话, 按窗口顺序 yield (起始下标, 向量矩阵)."""

    def __init__(self, session_id: str, task_ids: list[str], total_chunks: int) -> None:
        self.session_id = session_id
        self.task_ids = task_ids
        self.total_chunks = total_chunks

    def iter_windows(
        self,
        progress_cb: Callable[[int], None] | None = None,
    ) -> Iterator[tuple[int, np.ndarray]]:
        done = 0
        try:
            for task_id in self.task_ids:
                with _cond:
                    task = _tasks.get(task_id)
                    if task is None:
                        raise RuntimeError("GPU Worker 向量化任务丢失")
                    deadline = time.monotonic() + WORKER_TASK_TIMEOUT
                    while task["status"] not in ("done", "failed"):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            _mark_failed_locked(task, "等待本地 GPU Worker 返回向量超时")
                            break
                        _cond.wait(timeout=min(remaining, 1.0))
                    if task["status"] != "done" or task.get("result") is None:
                        message = task.get("error") or "本地 GPU Worker 向量化失败"
                        _tasks.pop(task_id, None)
                        raise RuntimeError(message)
                    vectors = task.pop("result")
                    start = int(task["start"])
                    count = int(task["count"])
                    _tasks.pop(task_id, None)
                done += count
                if progress_cb is not None:
                    progress_cb(done)
                yield start, vectors
        finally:
            self.close()

    def close(self) -> None:
        with _cond:
            ids = _sessions.pop(self.session_id, [])
            for task_id in ids:
                task = _tasks.pop(task_id, None)
                if task is not None:
                    task["texts"] = None
                    task["result"] = None
            _cond.notify_all()