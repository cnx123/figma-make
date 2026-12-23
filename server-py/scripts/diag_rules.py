"""探测表格卡的水平分隔线强度: 每行亮度与底色之差"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.design_analyzer import analyze  # noqa: E402

img = sys.argv[1] if len(sys.argv) > 1 else "test-admin2.png"
idx = int(sys.argv[2]) if len(sys.argv) > 2 else -1
bp = analyze(ROOT / "uploads" / img)
cp = bp["crop"]
arr = np.asarray(Image.open(ROOT / "uploads" / img).convert("RGB")).astype(np.int16)
content = arr[cp["top"]:cp["top"] + bp["canvas"]["height"], cp["left"]:cp["left"] + bp["canvas"]["width"]]
card = bp["cards"][idx]
reg = content[card["y"]:card["y"] + card["h"], card["x"]:card["x"] + card["w"]]
weights = np.array([0.299, 0.587, 0.114])
lum = reg.astype(np.float32) @ weights
base = float(np.median(lum))
print(f"{card['id']} {card['w']}x{card['h']} base={base:.1f}")
row = lum.mean(axis=1)
for y in range(0, card["h"], 1):
    d = base - row[y]
    frac = float(((base - lum[y]) > 2.5).mean())
    if d > 1.2:
        print(f"  y={y:4d} d={d:6.2f} frac={frac:.3f}")
