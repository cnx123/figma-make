"""端到端真实链路测试: 上传设计稿 -> MCP 解析 -> DeepSeek 生成 -> files 事件

支持环境变量覆盖 (便于换一张设计稿回归):
    E2E_IMAGE=uploads\\test-admin.png
    E2E_PROMPT="精准还原这个后台管理系统首页"
    E2E_OUT_NAME=mcp_e2e_files_admin.json
"""
import json
import os
import sys
import time
from pathlib import Path

import httpx

BASE = Path(__file__).resolve().parent.parent
API = "http://localhost:7002"
IMAGE = Path(os.getenv("E2E_IMAGE") or (BASE / "uploads" / "test-design.png"))
PROMPT = os.getenv("E2E_PROMPT") or "精准还原这个数据分析仪表盘设计稿，布局、颜色、文案尽量与设计稿完全一致"
OUT_NAME = os.getenv("E2E_OUT_NAME") or "mcp_e2e_files.json"


def main():
    t0 = time.time()
    with httpx.Client(timeout=httpx.Timeout(600, connect=15)) as client:
        # 1. 上传
        with IMAGE.open("rb") as f:
            resp = client.post(f"{API}/api/upload/image", files={"file": (IMAGE.name, f, "image/png")})
        resp.raise_for_status()
        upload = resp.json()
        print(f"[{time.time()-t0:.1f}s] UPLOAD ok: {upload['url']} ({upload['size']} bytes)", flush=True)

        # 2. chat (MCP 工作流)
        body = {
            "messages": [{
                "role": "user",
                "content": PROMPT,
                "attachments": [{"type": "image", "url": upload["url"]}],
            }],
            "threadId": f"mcp-e2e-{int(t0)}",
        }
        events = []
        files_payload = None
        with client.stream("POST", f"{API}/api/chat", json=body) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if not line.startswith("data: "):
                    continue
                event = json.loads(line[6:])
                etype = event.get("type")
                events.append(etype)
                if etype == "files":
                    files_payload = event.get("data") or {}
                    stats = files_payload.get("stats") or {}
                    print(f"[{time.time()-t0:.1f}s] FILES: {stats.get('totalFiles')} files", flush=True)
                elif etype == "error":
                    print(f"[{time.time()-t0:.1f}s] ERROR: {event.get('data')}", flush=True)
                elif etype == "done":
                    print(f"[{time.time()-t0:.1f}s] DONE", flush=True)
                else:
                    data = event.get("data") or {}
                    brief = json.dumps(data, ensure_ascii=False)[:220]
                    print(f"[{time.time()-t0:.1f}s] {etype}: {brief}", flush=True)

        print("\nevent sequence:", " -> ".join(events), flush=True)
        if files_payload:
            files = files_payload.get("files") or {}
            out = BASE / "uploads" / OUT_NAME
            out.write_text(json.dumps(files_payload, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"\nsaved {len(files)} files -> {out}", flush=True)
            for path, content in sorted(files.items()):
                if path.startswith("/src/"):
                    ok = "<template>" in content if path.endswith(".vue") else True
                    print(f"  {path}  ({len(content)} chars){'  [SFC OK]' if ok and path.endswith('.vue') else ''}", flush=True)
            # 基本断言
            vue_files = [p for p in files if p.endswith(".vue") and p.startswith("/src/")]
            assert any(p.startswith("/src/pages/") for p in vue_files), "缺少页面文件"
            assert "/src/router.ts" in files and "/src/styles.css" in files, "缺少 router/styles"
            assert all("<template>" in files[p] for p in vue_files if p != "/src/App.vue" or True), "SFC 不完整"
            print("\n✅ E2E PASS", flush=True)
        else:
            print("\n❌ E2E FAIL: no files event", flush=True)
            sys.exit(1)


if __name__ == "__main__":
    main()