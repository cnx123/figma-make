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
import os
import socket
import sys
import time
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
    headers = {"X-KB-Worker-Token": token}
    base = server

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

    def post_result(task_id: str, body: bytes) -> bool:
        url = f"{base}/api/knowledge/worker/result/{task_id}"
        last_error: Exception | None = None
        for attempt in range(1, 7):
            try:
                resp = session.post(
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
            consecutive_errors = 0
            continue

        if not task:
            if args.max_tasks > 0:
                _log("当前没有待处理任务")
                return 0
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

        t0 = time.perf_counter()
        try:
            vectors = embedder.embed_texts(texts)
            if vectors.ndim != 2 or vectors.shape[0] != count or vectors.shape[1] != expected_dim:
                raise RuntimeError(
                    f"向量形状异常: {tuple(vectors.shape)}, 期望 ({count}, {expected_dim})"
                )
            gpu_seconds = max(0.001, time.perf_counter() - t0)
            body = np.ascontiguousarray(vectors, dtype="<f2").tobytes()
            t_upload = time.perf_counter()
            uploaded = post_result(task_id, body)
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
            _log(f"已完成 {processed_tasks} 个窗口, 按要求退出")
            return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())