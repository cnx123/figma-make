"""运行检查自测: 拿一份端到端产物落到预览工程跑 vite build,
可选地人为制造语法错误, 验证「报错 -> 模型修复 -> 重跑通过」闭环。

    python scripts/test_verify.py                  # 干净文件, 应首轮通过
    python scripts/test_verify.py --break          # 注入语法错误, 应自动修复
    python scripts/test_verify.py --file uploads/mcp_e2e_admin9.json --break
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.runtime_verifier import verify_and_fix  # noqa: E402


def break_page(files: dict[str, str]) -> str:
    """把首页 <template> 后插一个未闭合 div, 制造 'Element is missing end tag'"""
    target = next((p for p in files if p.startswith("/src/pages/")), None)
    if not target:
        return ""
    files[target] = files[target].replace("<template>", "<template>\n  <div>", 1)
    return target


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", default="uploads/mcp_e2e_admin10.json")
    parser.add_argument("--break", dest="broken", action="store_true")
    args = parser.parse_args()

    payload = json.loads((ROOT / args.file).read_text(encoding="utf-8"))
    files: dict[str, str] = dict(payload["files"])
    if args.broken:
        target = break_page(files)
        print(f"[i] 已注入语法错误: {target}")

    summary, updated = await verify_and_fix(files)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("[i] 落盘文件数:", len(updated))
    sys.exit(0 if summary["ok"] else 1)


if __name__ == "__main__":
    asyncio.run(main())
