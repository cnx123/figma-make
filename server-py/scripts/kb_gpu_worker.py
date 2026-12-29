# -*- coding: utf-8 -*-
"""知识库本地 GPU Worker (Windows DirectML).

用途:
    线上 ECS 只负责解析/切片/写 Chroma 和 BM25 索引, 文档向量化交给本机 Windows GPU。
    Worker 主动向 ECS 发起 HTTPS 请求拉取窗口任务, 不要求本机有公网 IP 或开放入站端口。

启动:
    cd server-py
    .venv\\Scripts\\python.exe scripts\\kb_gpu_worker.py

环境变量 (server-py/.env 或命令行参数):
    KB_WORKER_SERVER   ECS 地址, 如 https://47.116.61.68
    KB_WORKER_TOKEN    与 ECS 的 KNOWLEDGE_WORKER_TOKEN 一致
    KB_WORKER_ID       可选, 默认使用主机名
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import requests
from dotenv import load_dotenv

SERVER_DIR = Path(__file__).resolve().parent.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))
load_dotenv(SERVER_DIR / ".env")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def _log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def _quantize_int8(vectors: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """按行对称量化到 int8, 并返回每行 1/||q|| (余弦相似度中逐行 scale 会抵消)."""
    arr = np.asarray(vectors, dtype=np.float32)
    max_abs = np.max(np.abs(arr), axis=1, keepdims=True)
    scale = np.where(max_abs > 1e-8, max_abs / 127.0, 1.0)
    codes = np.rint(arr / scale).clip(-127, 127).astype(np.int8)
    q = codes.astype(np.float32)
    norms = np.sqrt(np.sum(q * q, axis=1))
    inv = np.zeros_like(norms, dtype=np.float32)
    np.divide(1.0, norms, out=inv, where=norms > 1e-6)
    return np.ascontiguousarray(codes, dtype=np.int8), np.ascontiguousarray(inv, dtype="<f4")


def main() -> int:
    parser = argparse.ArgumentParser(description="知识库本地 GPU Worker (DirectML)")
    parser.add_argument("--server", default=os.getenv("KB_WORKER_SERVER") or os.getenv("KNOWLEDGE_WORKER_SERVER") or "")
    parser.add_argument("--token", default=os.getenv("KB_WORKER_TOKEN") or os.getenv("KNOWLEDGE_WORKER_TOKEN") or "")
    parser.add_argument("--worker-id", default=os.getenv("KB_WORKER_ID") or socket.gethostname())
    parser.add_argument("--poll-interval", type=float, default=0.5)
    parser.add_argument("--max-tasks", type=int, default=0, help="处理多少个窗口后退出, 0=持续运行")
    parser.add_argument("--once", action="store_true", help="只处理一个窗口 (等价 --max-tasks 1)")
    parser.add_argument("--cacert", default=os.getenv("KB_WORKER_CACERT") or "", help="可选: 自签证书 CA 路径; 不传则忽略证书校验")
    args = parser.parse_args()

    server = (args.server or "").strip().rstrip("/")
    token = (args.token or "").strip()
    if not server:
        _log("缺少 KB_WORKER_SERVER (例如 https://47.116.61.68), 请在 server-py/.env 配置或传 --server")
        return 2
    if not token:
        _log("缺少 KB_WORKER_TOKEN, 请在 server-py/.env 配置或传 --token")
        return 2
    if args.once:
        args.max_tasks = 1

    verify: bool | str = args.cacert if args.cacert else False
    if verify is False:
        try:
            import urllib3

            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        except Exception:  # noqa: BLE001
            pass

    from app.knowledge_base import EMBEDDING_MODEL_NAME, VECTOR_DIM, ensure_model_files
    from app.knowledge_embed_dml import DmlFp16Embedder

    t_init = time.perf_counter()
    model_dir = ensure_model_files()
    try:
        embedder = DmlFp16Embedder(model_dir, hidden_size=VECTOR_DIM)
    except Exception as error:  # noqa: BLE001
        _log(f"DirectML GPU 初始化失败: {error}")
        _log("请确认本机已安装 onnxruntime-directml 并使用 server-py/.venv 运行")
        return 3
    _log(
        f"模型已加载: {EMBEDDING_MODEL_NAME} | 维度={VECTOR_DIM} | "
        f"providers={embedder.providers} | 耗时 {time.perf_counter() - t_init:.2f}s"
    )
    device_text = "DirectML GPU (DmlExecutionProvider)"

    session = requests.Session()
    session.trust_env = False  # 忽略系统代理, 直连 ECS
    upload_session = requests.Session()
    upload_session.trust_env = False
    headers = {"X-KB-Worker-Token": token}
    base = server

    # 本地构建的紧凑索引副本 (与线上同步的 int8 向量文件一致), 默认保留在本地缓存目录
    local_index_root = Path(
        os.getenv("KB_LOCAL_INDEX_DIR")
        or (Path(os.getenv("LOCALAPPDATA") or str(Path.home() / ".local" / "share"))
            / "duyi-figma-make" / "worker-index-cache")
    )
    try:
        local_index_root.mkdir(parents=True, exist_ok=True)
        for stale in list(local_index_root.glob(".tmp-*")):
            shutil.rmtree(stale, ignore_errors=True)
    except OSError:
        pass
    local_index_enabled = os.getenv("KB_WORKER_LOCAL_INDEX", "1").strip().lower() in ("1", "true", "yes", "on")
    local_sinks: dict[str, dict] = {}

    def local_index_append(task: dict, codes: np.ndarray, inv: np.ndarray) -> None:
        """把量化后的窗口写入本地紧凑索引文件, 完成时原子落盘 (真正在本地构建索引)."""
        if not local_index_enabled:
            return
        doc_id = str(task.get("documentId") or "")
        total = int(task.get("totalChunks") or 0)
        dim = int(task.get("dim") or VECTOR_DIM)
        start = int(task.get("start") or 0)
        count = int(codes.shape[0])
        if not doc_id or total <= 0 or count <= 0:
            return
        try:
            sink = local_sinks.get(doc_id)
            if sink is None:
                tmp_dir = local_index_root / f".tmp-{doc_id}-{uuid.uuid4().hex[:8]}"
                tmp_dir.mkdir(parents=True, exist_ok=False)
                vec_f = open(tmp_dir / "vectors.i8", "wb+")
                inv_f = open(tmp_dir / "inv_norms.f32", "wb+")
                vec_f.truncate(total * dim)
                inv_f.truncate(total * 4)
                sink = {
                    "docId": doc_id,
                    "docName": str(task.get("documentName") or doc_id),
                    "total": total,
                    "dim": dim,
                    "tmpDir": tmp_dir,
                    "vec": vec_f,
                    "inv": inv_f,
                    "written": 0,
                    "windows": 0,
                    "t0": time.perf_counter(),
                }
                local_sinks[doc_id] = sink
            sink["vec"].seek(start * dim)
            sink["vec"].write(np.ascontiguousarray(codes, dtype=np.int8).tobytes())
            sink["inv"].seek(start * 4)
            sink["inv"].write(np.ascontiguousarray(inv, dtype="<f4").tobytes())
            sink["written"] += count
            sink["windows"] += 1
            if sink["written"] >= sink["total"]:
                sink["vec"].flush()
                sink["inv"].flush()
                os.fsync(sink["vec"].fileno())
                os.fsync(sink["inv"].fileno())
                sink["vec"].close()
                sink["inv"].close()
                meta = {
                    "docId": doc_id,
                    "docName": sink["docName"],
                    "chunkCount": sink["total"],
                    "dim": sink["dim"],
                    "encoding": "int8-row-v1",
                    "version": 1,
                    "createdAt": int(time.time() * 1000),
                    "builtBy": "windows-gpu-worker",
                }
                (sink["tmpDir"] / "meta.json").write_text(
                    json.dumps(meta, ensure_ascii=False), encoding="utf-8"
                )
                target = local_index_root / doc_id
                old = local_index_root / f".old-{doc_id}-{uuid.uuid4().hex[:8]}"
                if target.exists():
                    os.replace(target, old)
                os.replace(sink["tmpDir"], target)
                shutil.rmtree(old, ignore_errors=True)
                local_sinks.pop(doc_id, None)
                size_mb = (target / "vectors.i8").stat().st_size / 1e6
                _log(
                    f"本地紧凑索引构建完成: doc={doc_id} | 片段={sink['total']:,} | "
                    f"向量={size_mb:.1f}MB | 耗时 {time.perf_counter() - sink['t0']:.1f}s | {target}"
                )
        except Exception as error:  # noqa: BLE001
            sink = local_sinks.pop(doc_id, None)
            if sink is not None:
                for handle in (sink.get("vec"), sink.get("inv")):
                    try:
                        if handle is not None:
                            handle.close()
                    except Exception:  # noqa: BLE001
                        pass
                shutil.rmtree(sink.get("tmpDir"), ignore_errors=True)
            _log(f"本地紧凑索引写入失败 (不影响线上同步): doc={doc_id} error={error}")

    def heartbeat() -> bool:
        try:
            resp = session.post(
                f"{base}/api/knowledge/worker/heartbeat",
                json={"workerId": args.worker_id, "device": device_text, "model": EMBEDDING_MODEL_NAME},
                headers=headers,
                timeout=(5, 15),
                verify=verify,
            )
            if resp.status_code == 401:
                _log("Worker 认证失败: KB_WORKER_TOKEN 与在线 ECS 的 KNOWLEDGE_WORKER_TOKEN 不一致")
                return False
            resp.raise_for_status()
            return True
        except requests.RequestException as error:
            _log(f"连接 ECS 失败: {error}")
            return False

    # 启动时先确认 ECS 可达、token 正确
    ok = False
    for _ in range(3):
        if heartbeat():
            ok = True
            break
        time.sleep(1.0)
    if not ok:
        _log("无法连接 ECS, Worker 退出")
        return 4
    _log(f"已连接 ECS: {base} | workerId={args.worker_id} | 等待入库任务...")

    processed_tasks = 0
    failures = 0
    last_net_log = 0.0
    upload_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kb-upload")
    pending_uploads: list = []

    def post_result(task_id: str, body: bytes, http_session: requests.Session) -> bool:
        url = f"{base}/api/knowledge/worker/result/{task_id}"
        last_error: Exception | None = None
        for attempt in range(1, 7):
            try:
                resp = http_session.post(
                    url,
                    data=body,
                    headers={**headers, "Content-Type": "application/octet-stream"},
                    timeout=(10, 180),
                    verify=verify,
                )
                if resp.status_code == 200:
                    return True
                if 400 <= resp.status_code < 500:
                    _log(f"ECS 拒绝向量结果: HTTP {resp.status_code} {resp.text[:200]}")
                    return False
                raise requests.RequestException(f"HTTP {resp.status_code}")
            except requests.RequestException as error:
                last_error = error
                wait = min(8.0, 0.8 * attempt)
                _log(f"回传向量失败 ({attempt}/6): {error}; {wait:.1f}s 后重试")
                time.sleep(wait)
        _log(f"回传向量最终失败: {last_error}")
        return False

    def upload_and_log(task_id: str, body: bytes, meta: dict) -> bool:
        t_upload = time.perf_counter()
        uploaded = post_result(task_id, body, upload_session)
        upload_seconds = time.perf_counter() - t_upload
        if not uploaded:
            try:
                upload_session.post(
                    f"{base}/api/knowledge/worker/fail/{task_id}",
                    json={"error": "本地 GPU Worker 回传向量失败"},
                    headers=headers,
                    timeout=(5, 15),
                    verify=verify,
                )
            except requests.RequestException:
                pass
            return False
        rate = (len(body) / 1e6) / max(upload_seconds, 1e-3)
        _log(
            f"窗口 {meta['window']}/{meta['totalWindows']} 回传完成 | "
            f"{start_or(meta['start']) + meta['count']:,}/{meta['totalChunks']:,} 片段 | "
            f"{len(body) / 1e6:.1f}MB/{upload_seconds:.2f}s ({rate:.2f}MB/s)"
        )
        return True

    def start_or(value: int) -> int:
        return int(value or 0)

    def drain_uploads(wait_all: bool = False, max_pending: int = 2) -> None:
        nonlocal failures
        while pending_uploads and (wait_all or len(pending_uploads) > max_pending):
            future = pending_uploads.pop(0)
            if not future.result():
                failures += 1

    while True:
        try:
            lease_resp = session.post(
                f"{base}/api/knowledge/worker/lease",
                json={"workerId": args.worker_id, "device": device_text, "model": EMBEDDING_MODEL_NAME},
                headers=headers,
                timeout=(10, 30),
                verify=verify,
            )
            if lease_resp.status_code == 401:
                _log("Worker 认证失败: KB_WORKER_TOKEN 与 ECS 不一致")
                return 2
            lease_resp.raise_for_status()
            task = (lease_resp.json() or {}).get("task")
        except requests.RequestException as error:
            now = time.time()
            if now - last_net_log >= 5.0:
                _log(f"拉取任务连接异常, 继续重试: {error}")
                last_net_log = now
            time.sleep(1.0)
            continue

        if not task:
            if args.max_tasks > 0:
                drain_uploads(wait_all=True)
                _log("当前没有待处理任务")
                return 0 if failures == 0 else 1
            time.sleep(max(0.1, args.poll_interval))
            continue

        task_id = str(task.get("taskId") or "")
        if not task_id:
            time.sleep(0.5)
            continue
        texts = task.get("texts") or []
        expected_dim = int(task.get("dim") or VECTOR_DIM)
        window_index = int(task.get("windowIndex") or 0)
        total_windows = int(task.get("totalWindows") or 0)
        start = int(task.get("start") or 0)
        total_chunks = int(task.get("totalChunks") or 0)
        count = len(texts)
        encoding = str(task.get("encoding") or "float16")

        t0 = time.perf_counter()
        try:
            vectors = embedder.embed_texts(texts)
            if vectors.ndim != 2 or vectors.shape[0] != count or vectors.shape[1] != expected_dim:
                raise RuntimeError(
                    f"向量形状异常: {tuple(vectors.shape)}, 期望 ({count}, {expected_dim})"
                )
            gpu_seconds = max(0.001, time.perf_counter() - t0)
            encode_t0 = time.perf_counter()
            if encoding == "int8":
                codes, inv_norms = _quantize_int8(vectors)
                local_index_append(task, codes, inv_norms)
                body = codes.tobytes() + inv_norms.tobytes()
            else:
                body = np.ascontiguousarray(vectors, dtype="<f2").tobytes()
            encode_seconds = time.perf_counter() - encode_t0

            if encoding == "int8":
                # 回传与下一窗口 GPU 推理并行 (单上传线程保证窗口顺序, 最多积压 2 个窗口)
                meta = {
                    "window": window_index + 1,
                    "totalWindows": total_windows,
                    "start": start,
                    "count": count,
                    "totalChunks": total_chunks,
                }
                pending_uploads.append(upload_executor.submit(upload_and_log, task_id, body, meta))
                drain_uploads(max_pending=2)
                processed_tasks += 1
                speed = count / gpu_seconds
                _log(
                    f"窗口 {window_index + 1}/{total_windows} | {start + count:,}/{total_chunks:,} 片段 | "
                    f"GPU {gpu_seconds:.2f}s ({speed:.0f} 片段/s) | 量化/本地索引 {encode_seconds:.2f}s | 回传已排队"
                )
            else:
                t_upload = time.perf_counter()
                uploaded = post_result(task_id, body, session)
                upload_seconds = time.perf_counter() - t_upload
                if not uploaded:
                    failures += 1
                    try:
                        session.post(
                            f"{base}/api/knowledge/worker/fail/{task_id}",
                            json={"error": "本地 GPU Worker 回传向量失败"},
                            headers=headers,
                            timeout=(5, 15),
                            verify=verify,
                        )
                    except requests.RequestException:
                        pass
                    continue
                processed_tasks += 1
                speed = count / gpu_seconds
                _log(
                    f"窗口 {window_index + 1}/{total_windows} | {start + count:,}/{total_chunks:,} 片段 | "
                    f"GPU {gpu_seconds:.2f}s ({speed:.0f} 片段/s) | 回传 {len(body) / 1e6:.1f}MB/{upload_seconds:.2f}s"
                )
        except Exception as error:  # noqa: BLE001
            failures += 1
            _log(f"窗口 {window_index + 1}/{total_windows} 向量化失败: {error}")
            try:
                session.post(
                    f"{base}/api/knowledge/worker/fail/{task_id}",
                    json={"error": str(error)},
                    headers=headers,
                    timeout=(5, 15),
                    verify=verify,
                )
            except requests.RequestException:
                pass

        if args.max_tasks > 0 and processed_tasks >= args.max_tasks:
            drain_uploads(wait_all=True)
            _log(f"已完成 {processed_tasks} 个窗口, 按要求退出")
            return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())