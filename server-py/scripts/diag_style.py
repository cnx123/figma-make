"""打印解析器新测出来的字号/颜色/间距, 用于人工核对"""
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.design_analyzer import analyze  # noqa: E402

img = sys.argv[1] if len(sys.argv) > 1 else "test-design.png"
bp = analyze(ROOT / "uploads" / img)
print(f"== {img} ==  page.bg {bp['page']['bg']}  accent {bp['accent']}")
print("spacing:", json.dumps(bp.get("spacing"), ensure_ascii=False))
print("\nheaderBands:")
for b in bp.get("headerBands") or []:
    segs = " | ".join(
        f"{s['fontSize']}px {s['color']}{'B' if s['bold'] else ''} x={s['x']} w={s['w']}"
        for s in b.get("segments") or []
    )
    print(f"  y={b['y']:3d} h={b['h']:2d} fs={b.get('fontSize')}  {segs}")
for c in bp["cards"]:
    print(f"\n[{c['id']}] {c['w']}x{c['h']} bg={c['bg']} layout={c['layout']} padding={c.get('padding')}")
    for b in c["bands"]:
        segs = " | ".join(
            f"{s['fontSize']}px {s['color']}{'B' if s['bold'] else ''} w={s['w']}"
            for s in b.get("segments") or []
        )
        print(f"   y={b['y']:3d} h={b['h']:2d} fs={b.get('fontSize')}  {segs}")
