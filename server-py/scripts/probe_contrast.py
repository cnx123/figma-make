"""量一下极简设计稿里"卡片 vs 页面底"的真实色差, 决定检测阈值。"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
img = Image.open(ROOT / "uploads" / (sys.argv[1] if len(sys.argv) > 1 else "test-admin.png")).convert("RGB")
arr = np.asarray(img).astype(np.int16)
h, w, _ = arr.shape
print("size", w, h)

# 采样几个位置 (按 1880x1254 的比例估算)
pts = {
    "页面底-右下角空白": (0.95, 0.97),
    "页面底-卡片间隙": (0.42, 0.30),
    "指标卡中心": (0.22, 0.28),
    "指标卡2中心": (0.40, 0.28),
    "表格卡中心": (0.50, 0.60),
    "侧边栏中心": (0.06, 0.60),
    "顶栏中心": (0.50, 0.04),
}
for name, (fx, fy) in pts.items():
    x, y = int(w * fx), int(h * fy)
    print(f"{name:16s} ({x},{y}) = {tuple(int(v) for v in arr[y, x])}")

# 逐行/列的方差, 看哪里是间隙
lum = arr.astype(np.float32) @ np.array([0.299, 0.587, 0.114])
print("\nlum 分位:", np.percentile(lum, [1, 5, 25, 50, 75, 95, 99]).round(1))

# 一行的亮度剖面 (中部)
row = lum[int(h * 0.28)]
print("\ny=28% 行的亮度采样(每 40px):", [int(row[x]) for x in range(0, w, 40)][:46])
col = lum[:, int(w * 0.22)]
print("x=22% 列的亮度采样(每 30px):", [int(col[y]) for y in range(0, h, 30)][:42])
