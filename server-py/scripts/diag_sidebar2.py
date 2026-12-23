"""比较"侧边栏竖条"与"主内容区"的行均值稳定性, 找更可靠的浅色侧边栏判据"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.design_analyzer import _detect_content  # noqa: E402

img = sys.argv[1] if len(sys.argv) > 1 else "test-admin2.png"
arr = np.asarray(Image.open(ROOT / "uploads" / img).convert("RGB")).astype(np.int16)
l, t, r, b = _detect_content(arr)
c = arr[t:b + 1, l:r + 1]
h, w, _ = c.shape
weights = np.array([0.299, 0.587, 0.114])
lum = c.astype(np.float32) @ weights
print(f"content {w}x{h}")
print("x    rowstd  colstd  full  diff_median  sat_ratio")
for x in [180, 200, 220, 240, 252, 260, 265, 270, 300, 330, 400, 500]:
    if x >= w:
        continue
    L = lum[:, :x]
    R = lum[:, x:]
    row_std = float(L.mean(axis=1).std())
    col_std = float(L.mean(axis=0).std())
    d = np.abs(np.diff(lum, axis=1))
    full = float((d[:, max(0, x - 1)] > 1.5).mean())
    dm = float(np.median(L) - np.median(R))
    # 高饱和像素比例 (选中菜单项、图标)
    sub = c[:, :x].astype(np.float32)
    mx = sub.max(axis=2)
    mn = sub.min(axis=2)
    sat = float(((mx - mn) / np.maximum(mx, 1) > 0.25).mean())
    print(f"{x:4d} {row_std:7.2f} {col_std:7.2f} {full:5.2f} {dm:+11.2f} {sat:9.3f}")
