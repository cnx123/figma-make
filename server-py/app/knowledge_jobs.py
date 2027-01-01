"""知识库文档入库后台任务: 上传后立即返回任务, 单后台线程串行执行解析/向量化/写入, 支持实时进度查询。

同一时间只跑一个入库任务 (与 knowledge_base._write_lock 的串行写库语义一致),
后续上传进入排队; 任务状态保存在内存中 (进程重启后前端刷新会重新拉取文档列表;
上次未完成的残留文件由 knowledge_base.cleanup_orphans 在启动时清理)。
"""
from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from . import knowledge_base as kb

logger = logging.getLogger("server.knowledge")

JOB_ID_RE = re.compile(r"^job-[\w-]{4,64}$")
MAX_KEEP_JOBS = 40
TERMINAL_JOB_TTL_MS = 6 * 3600 * 1000

_ACTIVE_STATUSES = ("queued", "parsing", "embedding")
_lock = threading.RLock()
_jobs: dict[str, dict[str, Any]] = {}
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kb-ingest")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _snapshot(record: dict[str, Any], queue_ahead: int = 0) -> dict[str, Any]:
    now = _now_ms()
    status = record.get("status") or "queued"
    started_at = record.get("startedAt")
    finished_at = record.get("finishedAt")
    elapsed_ms = 0
    if started_at:
        elapsed_ms = max(0, int((finished_at or now) - started_at))
    total = int(record.get("totalChunks") or 0)
    stored = int(record.get("storedChunks") or 0)
    embedded = int(record.get("embeddedChunks") or 0)
    processed = embedded if total > 0 else 0
    eta_seconds = None
    throughput = None
    if status == "embedding" and processed > 0:
        embed_started = record.get("embedStartedAt")
        if embed_started:
            embed_elapsed = max(0.001, (now - int(embed_started)) / 1000.0)
            throughput = round(processed / embed_elapsed, 1)
            if total > processed:
                eta_seconds = int(round((total - processed) / (processed / embed_elapsed)))
    return {
        "jobId": record["jobId"],
        "documentId": record.get("documentId"),
        "documentName": record.get("documentName"),
        "size": int(record.get("size") or 0),
        "status": status,
        "progress": int(record.get("progress") or 0),
        "message": record.get("message") or "",
        "embeddedChunks": embedded,
        "storedChunks": stored,
        "processedChunks": processed,
        "totalChunks": total,
        "embedEngine": record.get("embedEngine"),
        "etaSeconds": eta_seconds,
        "throughput": throughput,
        "error": record.get("error"),
        "document": record.get("document"),
        "duplicate": bool(record.get("duplicate")),
        "queuePosition": queue_ahead if status == "queued" else 0,
        "createdAt": int(record.get("createdAt") or 0),
        "startedAt": started_at,
        "updatedAt": int(record.get("updatedAt") or 0),
        "finishedAt": finished_at,
        "elapsedMs": elapsed_ms,
    }


def _queue_ahead_locked(record: dict[str, Any]) -> int:
    if record.get("status") != "queued":
        return 0
    created = int(record.get("createdAt") or 0)
    return sum(
        1 for other in _jobs.values()
        if other is not record
        and other.get("status") == "queued"
        and int(other.get("createdAt") or 0) < created
    )


def _prune_locked() -> None:
    now = _now_ms()
    terminal = [
        rec for rec in _jobs.values()
        if rec.get("status") not in _ACTIVE_STATUSES
    ]
    for rec in terminal:
        finished = int(rec.get("finishedAt") or rec.get("updatedAt") or 0)
        if now - finished > TERMINAL_JOB_TTL_MS:
            _jobs.pop(rec["jobId"], None)
    terminal = sorted(
        (rec for rec in _jobs.values() if rec.get("status") not in _ACTIVE_STATUSES),
        key=lambda rec: int(rec.get("createdAt") or 0),
    )
    overflow = len(terminal) - MAX_KEEP_JOBS
    for rec in terminal[:max(0, overflow)]:
        _jobs.pop(rec["jobId"], None)


def _apply_progress(job_id: str, payload: dict[str, Any]) -> None:
    now = _now_ms()
    with _lock:
        record = _jobs.get(job_id)
        if record is None or record.get("status") not in _ACTIVE_STATUSES:
            return
        status = payload.get("status")
        if status == "parsing":
            record["status"] = "parsing"
            record["progress"] = max(int(record.get("progress") or 0), 2)
            record["message"] = "正在解析文档结构并切分片段..."
        elif status == "embedding":
            total = int(payload.get("totalChunks") or record.get("totalChunks") or 0)
            stored = int(payload.get("storedChunks") or 0)
            embedded = int(payload.get("embeddedChunks") or 0)
            record["status"] = "embedding"
            if record.get("embedStartedAt") is None:
                record["embedStartedAt"] = now
            record["totalChunks"] = total
            record["storedChunks"] = stored
            record["embeddedChunks"] = embedded
            engine = payload.get("embedEngine")
            if engine:
                record["embedEngine"] = engine
            engine = record.get("embedEngine")
            if total > 0:
                record["progress"] = min(94, 4 + int(90 * embedded / total))
                if engine == "gpu-worker-local-index":
                    label = "正在通过本地 GPU Worker 构建并同步向量索引"
                elif engine == "gpu-worker":
                    label = "正在通过本地 GPU Worker 向量化并写入向量库"
                else:
                    label = "正在向量化并写入向量库"
                record["message"] = f"{label} {embedded:,} / {total:,} 片段"
            else:
                record["progress"] = max(int(record.get("progress") or 0), 4)
                record["message"] = "正在加载向量模型..."
        record["updatedAt"] = now


def _run_job(job_id: str, filename: str, content: bytes, doc_id: str, owner_username: str = "") -> None:
    with _lock:
        record = _jobs.get(job_id)
        if record is None:
            return
        record["status"] = "parsing"
        record["startedAt"] = _now_ms()
        record["updatedAt"] = record["startedAt"]
        record["progress"] = 2
        record["message"] = "正在解析文档结构并切分片段..."

    def on_progress(payload: dict[str, Any]) -> None:
        _apply_progress(job_id, payload)

    reused_existing: dict[str, Any] | None = None
    try:
        reused_existing = kb.find_duplicate_document(content)
        if reused_existing is not None:
            document = reused_existing
            logger.info(
                "[Knowledge] 检测到重复文档, 跳过重复入库并复用已有索引: job=%s existing=%s name=%s",
                job_id, reused_existing.get("id"), filename,
            )
        else:
            document = kb.add_document(
                filename, content, progress_cb=on_progress, doc_id=doc_id, owner_username=owner_username
            )
    except Exception as error:  # noqa: BLE001
        logger.exception("[Knowledge] 后台入库失败 job=%s file=%s", job_id, filename)
        message = str(error) or "文档解析或入库失败"
        with _lock:
            record = _jobs.get(job_id)
            if record is not None:
                record["status"] = "failed"
                record["error"] = message
                record["message"] = f"入库失败：{message}"
                record["finishedAt"] = _now_ms()
                record["updatedAt"] = record["finishedAt"]
        return

    now = _now_ms()
    with _lock:
        record = _jobs.get(job_id)
        if record is not None:
            chunk_count = int(document.get("chunkCount") or 0)
            record["status"] = "completed"
            record["progress"] = 100
            record["documentId"] = document.get("id")
            record["document"] = document
            record["totalChunks"] = chunk_count
            record["storedChunks"] = chunk_count
            record["embeddedChunks"] = chunk_count
            record["duplicate"] = reused_existing is not None
            record["message"] = (
                "该文档已上传过，无需重复上传"
                if reused_existing is not None
                else "已加入知识库"
            )
            record["finishedAt"] = now
            record["updatedAt"] = now


def submit_upload(filename: str, content: bytes, owner_username: str = "") -> dict[str, Any]:
    """创建后台入库任务 (队列串行执行) 并立即返回任务快照"""
    now = _now_ms()
    job_id = f"job-{now}-{uuid.uuid4().hex[:6]}"
    doc_id = f"doc-{now}-{uuid.uuid4().hex[:6]}"
    record: dict[str, Any] = {
        "jobId": job_id,
        "documentId": doc_id,
        "ownerUsername": str(owner_username or "").strip(),
        "documentName": kb._clean_filename(filename),
        "size": len(content),
        "status": "queued",
        "progress": 0,
        "message": "排队等待处理...",
        "embeddedChunks": 0,
        "storedChunks": 0,
        "totalChunks": 0,
        "error": None,
        "document": None,
        "duplicate": False,
        "embedEngine": None,
        "embedStartedAt": None,
        "createdAt": now,
        "startedAt": None,
        "updatedAt": now,
        "finishedAt": None,
    }
    with _lock:
        _prune_locked()
        _jobs[job_id] = record
        snapshot = _snapshot(record, _queue_ahead_locked(record))
    try:
        _executor.submit(_run_job, job_id, filename, content, doc_id, str(owner_username or "").strip())
    except Exception:
        with _lock:
            _jobs.pop(job_id, None)
        raise
    return snapshot


def get_job(job_id: str | None) -> dict[str, Any] | None:
    if not job_id or not JOB_ID_RE.match(job_id):
        return None
    with _lock:
        record = _jobs.get(job_id)
        if record is None:
            return None
        return _snapshot(record, _queue_ahead_locked(record))


def list_jobs(active_only: bool = False) -> list[dict[str, Any]]:
    with _lock:
        records = list(_jobs.values())
        snapshots = [
            _snapshot(record, _queue_ahead_locked(record))
            for record in records
            if not active_only or record.get("status") in _ACTIVE_STATUSES
        ]
    snapshots.sort(key=lambda item: int(item.get("createdAt") or 0), reverse=True)
    return snapshots