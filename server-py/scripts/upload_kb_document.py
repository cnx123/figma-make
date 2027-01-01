# -*- coding: utf-8 -*-
"""上传任意 Word 文档到本地知识库接口并记录耗时 (用于大文件 RAG 入库压测)。

接口为后台异步入库: POST 立即返回 202 + jobId, 脚本轮询 /api/knowledge/jobs/{jobId}
直到任务完成/失败, 记录上传响应耗时、端到端入库耗时与最终文档信息。

用法:
    .venv\\Scripts\\python.exe scripts\\upload_kb_document.py --file ..\\test-data\\xxx.docx --out ..\\test-data\\upload_result.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import requests

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:7002")
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--timeout", type=int, default=7200)
    parser.add_argument("--poll-interval", type=float, default=1.0)
    parser.add_argument("--username", default="admin", help="管理员账号 (上传知识库需要管理员权限)")
    parser.add_argument("--password", default="123456", help="管理员密码")
    args = parser.parse_args()

    path = args.file.resolve()

    def new_session() -> requests.Session:
        s = requests.Session()
        s.trust_env = False  # 忽略系统代理
        return s

    session = new_session()
    # 先登录获取访问令牌 (知识库上传/进度接口仅管理员可用)
    login_resp = session.post(
        f"{args.base}/api/auth/login",
        json={"username": args.username, "password": args.password},
        timeout=(10, 30),
    )
    if login_resp.status_code != 200:
        print(json.dumps({
            "status": login_resp.status_code,
            "error": f"登录失败: {login_resp.text[:300]}",
        }, ensure_ascii=False, indent=2), flush=True)
        return 1
    token = login_resp.json().get("token") or ""
    session.headers["Authorization"] = f"Bearer {token}"
    t0 = time.time()
    with path.open("rb") as fh:
        files = {"file": (path.name, fh, DOCX_MIME or "application/octet-stream")}
        resp = session.post(f"{args.base}/api/knowledge/documents", files=files, timeout=(30, 120))
    upload_elapsed = time.time() - t0
    result = {
        "acceptedStatus": resp.status_code,
        "uploadSeconds": round(upload_elapsed, 3),
        "file": str(path),
        "fileSizeBytes": path.stat().st_size,
    }
    try:
        body = resp.json()
    except ValueError:
        body = {"raw": resp.text[:1000]}
    result["acceptedResponse"] = body
    if resp.status_code >= 400 or not isinstance(body, dict) or not (body.get("job") or {}).get("jobId"):
        result["status"] = resp.status_code
        result["elapsedSeconds"] = round(time.time() - t0, 2)
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return 1

    job = body["job"]
    job_id = job["jobId"]
    result["jobId"] = job_id
    last_stage = None
    progress_samples: list[dict] = []
    deadline = t0 + args.timeout
    final_job = job
    consecutive_errors = 0
    while True:
        try:
            job_resp = session.get(f"{args.base}/api/knowledge/jobs/{job_id}", timeout=(5, 30))
        except requests.RequestException as exc:
            # 长任务入库期间服务端可能短时阻塞/关闭空闲连接 (RemoteDisconnected 等),
            # 单次轮询失败不应终止等待: 重建连接并继续轮询, 连续失败过多才放弃。
            consecutive_errors += 1
            if consecutive_errors > 30:
                result["status"] = 503
                result["error"] = f"轮询入库任务连续失败 {consecutive_errors} 次: {exc}"
                break
            print(
                f"[{time.time() - t0:6.1f}s] poll retry {consecutive_errors}/30: {exc!r}",
                flush=True,
            )
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass
            session = new_session()
            session.headers["Authorization"] = f"Bearer {token}"
            if time.time() > deadline:
                result["status"] = 504
                result["error"] = f"等待入库超时 ({args.timeout}s)"
                break
            time.sleep(max(0.2, args.poll_interval))
            continue
        consecutive_errors = 0
        if job_resp.status_code != 200:
            result["status"] = job_resp.status_code
            result["error"] = f"查询入库任务失败: HTTP {job_resp.status_code} {job_resp.text[:300]}"
            break
        final_job = job_resp.json().get("job") or final_job
        status = final_job.get("status")
        stage_key = (status, int(final_job.get("totalChunks") or 0) // 50000)
        if stage_key != last_stage:
            last_stage = stage_key
            progress_samples.append({
                "t": round(time.time() - t0, 1),
                "status": status,
                "progress": final_job.get("progress"),
                "processedChunks": final_job.get("processedChunks"),
                "totalChunks": final_job.get("totalChunks"),
                "etaSeconds": final_job.get("etaSeconds"),
            })
            print(
                f"[{time.time() - t0:6.1f}s] status={status} progress={final_job.get('progress')}% "
                f"chunks={final_job.get('processedChunks')}/{final_job.get('totalChunks')} "
                f"eta={final_job.get('etaSeconds')} msg={final_job.get('message')}",
                flush=True,
            )
        if status == "completed":
            result["status"] = 201
            result["document"] = final_job.get("document")
            result["documentId"] = (final_job.get("document") or {}).get("id")
            break
        if status == "failed":
            result["status"] = 500
            result["error"] = final_job.get("error") or final_job.get("message")
            break
        if time.time() > deadline:
            result["status"] = 504
            result["error"] = f"等待入库超时 ({args.timeout}s)"
            break
        time.sleep(max(0.2, args.poll_interval))

    result["elapsedSeconds"] = round(time.time() - t0, 2)
    result["finalJob"] = {
        key: final_job.get(key)
        for key in (
            "jobId", "status", "progress", "message", "processedChunks", "totalChunks",
            "error", "startedAt", "finishedAt", "elapsedMs",
        )
    }
    result["progressSamples"] = progress_samples
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if result.get("status") == 201 else 1


if __name__ == "__main__":
    sys.exit(main())