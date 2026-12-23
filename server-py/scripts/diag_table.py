"""打印每张卡的 layout / grid(表格列) / bands, 用于验证表格识别"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.design_analyzer import analyze  # noqa: E402

img = sys.argv[1] if len(sys.argv) > 1 else "test-admin2.png"
bp = analyze(ROOT / "uploads" / img)
print(f"{img}  cards={len(bp['cards'])}")
for c in bp["cards"]:
    g = c.get("grid")
    txt = sum(1 for b in c.get("bands") or [] if b.get("kind") == "text")
    gs = f"rules={len(g['rules'])} rows={g['rows']} cols={len(g['columns'])}" if g else "-"
    print(f"{c['id']:6s} {c['w']:4d}x{c['h']:<4d} layout={c['layout']:<11s} "
          f"textBands={txt:2d} {gs}")
    if g:
        print("        columns:", [(x["x"], x["w"]) for x in g["columns"]])
