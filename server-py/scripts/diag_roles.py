import asyncio
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.design_analyzer import analyze  # noqa: E402
from app.mcp_client import _merge_blueprint  # noqa: E402
from app.vision_analyzer import analyze_vision, apply_vision  # noqa: E402

img = sys.argv[1] if len(sys.argv) > 1 else "test-admin2.png"
raw = analyze(ROOT / "uploads" / img)
bp = _merge_blueprint({}, raw)["blueprint"]


async def main():
    vis = await analyze_vision(ROOT / "uploads" / img, bp)
    apply_vision(bp, vis)
    print("roles:", {k: v.get("role") for k, v in (vis.get("regions") or {}).items()})
    for c in bp["cards"]:
        v = c.get("vision") or {}
        print(f"{c['id']:6} layout={c.get('layout'):10} role={v.get('role')} text={v.get('text')!r} keys={list(v)[:6]}")


asyncio.run(main())
