"""验证视觉语义层: 像素蓝图 -> 槽位骨架 -> flash 填字 -> 合并结果"""
import asyncio
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.design_analyzer import analyze  # noqa: E402
from app.vision_analyzer import analyze_vision, apply_vision, vision_summary  # noqa: E402

IMG = ROOT / "uploads" / "test-design.png"

bp = analyze(str(IMG))
x = bp
if isinstance(x, tuple):
    bp = x[0]
bp = bp.get("blueprint") or bp
print("cards:", [(c["id"], c.get("layout")) for c in bp.get("cards") or []])


async def main() -> None:
    v = await analyze_vision(IMG, bp)
    print("\n=== summary ===")
    print(json.dumps(vision_summary(v), ensure_ascii=False, indent=2))
    print("\n=== regions ===")
    print(json.dumps(v.get("regions") or {}, ensure_ascii=False, indent=2))
    print("\n=== brand/topbar/upgrade ===")
    print(json.dumps({k: v.get(k) for k in ("brand", "topbar", "upgrade", "pageTitle", "pageSubtitle")},
                     ensure_ascii=False, indent=2))
    apply_vision(bp, v)
    print("\ncard3.vision:", json.dumps((bp.get("cards") or [])[2].get("vision"), ensure_ascii=False))


asyncio.run(main())
