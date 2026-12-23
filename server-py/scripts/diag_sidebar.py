"""调试浅色侧边栏判据: 打印候选边界的贯穿率/色差/底色占比"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.design_analyzer import _detect_content, _dominant  # noqa: E402

img = sys.argv[1] if len(sys.argv) > 1 else "test-admin2.png"
arr = np.asarray(Image.open(ROOT / "uploads" / img).convert("RGB")).astype(np.int16)
left, top, right, bottom = _detect_content(arr)
content = arr[top:bottom + 1, left:right + 1]
h, w, _ = content.shape
print(f"content {w}x{h}")

weights = np.array([0.299, 0.587, 0.114])
lum = content.astype(np.float32) @ weights
edge = np.abs(np.diff(lum, axis=1))
full = (edge > 1.5).mean(axis=0)

lo, hi = max(80, int(w * 0.07)), min(int(w * 0.30), w - 2)
print(f"scan {lo}..{hi}")
rows = []
for x in range(lo, hi):
    left_med = float(np.median(lum[:, :x]))
    right_med = float(np.median(lum[:, x + 1:]))
    color, share = _dominant(content[:, :x])
    rows.append((full[x], left_med - right_med, share, x, color))
rows.sort(reverse=True)
for f, d, s, x, c in rows[:8]:
    print(f"x={x:5d} full={f:.3f} delta={d:+7.2f} share={s:.3f} bg={c}")

print("\n逐列 full 采样(每 20px):", [(x, round(float(full[x]), 2)) for x in range(lo, hi, 20)])
