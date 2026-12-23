"""验证表格卡的视觉读取: roles / skeleton 列数行数 / 视觉得到的表头与数据"""
import asyncio
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.design_analyzer import analyze  # noqa: E402
from app.vision_analyzer import analyze_vision, apply_vision  # noqa: E402

img = sys.argv[1] if len(sys.argv) > 1 else "test-admin2.png"
path = ROOT / "uploads" / img
bp = analyze(path)
vis = asyncio.run(analyze_vision(path, bp))
apply_vision(bp, vis)
print("roles:", vis.get("_roles"))
print("pageTitle:", vis.get("pageTitle"), "| nav:", [n.get("label") for n in vis.get("nav") or []])
for cid, r in (vis.get("regions") or {}).items():
    if r.get("role") == "table":
        print(f"\n[{cid}] title={r.get('title')} action={r.get('action')} footer={r.get('footer')}")
        print("headers:", r.get("headers"))
        for row in r.get("rows") or []:
            print("  ", row)
