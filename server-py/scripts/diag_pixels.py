"""诊断: 设计稿真实像素 vs MCP 解析结果 (颜色/几何/缩放)"""
import json
from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image

BASE = Path(r"C:\Users\w11\Desktop\duyi-figma-make\server-py")
img = Image.open(BASE / "uploads" / "test-design.png").convert("RGB")
arr = np.asarray(img)
h, w, _ = arr.shape
print(f"image: {w}x{h}")

# 1. 边缘色 (判断是否有截图外框)
print("corner colors:", arr[0, 0], arr[0, -1], arr[-1, 0], arr[-1, -1])
print("row0 unique:", len(np.unique(arr[0].reshape(-1, 3), axis=0)))
print("col0 unique:", len(np.unique(arr[:, 0].reshape(-1, 3), axis=0)))

# 2. 全图主色 (面积占比)
flat = arr.reshape(-1, 3)
c = Counter(map(tuple, flat[::7]))
total = sum(c.values())
print("\ntop colors (full image):")
for color, n in c.most_common(8):
    print(f"  #{color[0]:02X}{color[1]:02X}{color[2]:02X}  {n/total*100:5.2f}%")

# 3. 中心区域主色 (排除外框)
cy0, cy1 = int(h * 0.08), int(h * 0.92)
cx0, cx1 = int(w * 0.08), int(w * 0.92)
inner = arr[cy0:cy1, cx0:cx1].reshape(-1, 3)
c2 = Counter(map(tuple, inner[::3]))
t2 = sum(c2.values())
print(f"\ntop colors (inner {cx1-cx0}x{cy1-cy0}):")
for color, n in c2.most_common(8):
    print(f"  #{color[0]:02X}{color[1]:02X}{color[2]:02X}  {n/t2*100:5.2f}%")

# 4. 检测左侧深色侧边栏: 逐列统计深色像素占比
dark = (arr.sum(axis=2) < 200)
col_dark = dark.mean(axis=0)
print("\ndark-pixel ratio by column (first 40 cols with >0.5):",
      [i for i in range(w) if col_dark[i] > 0.5][:5],
      "... last:", [i for i in range(w) if col_dark[i] > 0.5][-5:])

# 5. 顶栏/行的水平边界: 逐行颜色变化点
row_uniform = [len(np.unique(arr[y].reshape(-1, 3), axis=0)) for y in range(h)]
print("\nrow with fewest unique colors (likely solid bar):",
      sorted(range(h), key=lambda y: row_uniform[y])[:5])

# 6. 1px 特征线检测 (判断 dpr: 1x 时细线多为 1px 宽)
gray = arr.mean(axis=2)
edges = np.abs(np.diff(gray, axis=1)) > 30
run_lengths = []
for y in range(0, h, 3):
    xs = np.where(edges[y])[0]
    if len(xs):
        gaps = np.diff(xs)
        run_lengths.extend(gaps[gaps > 0][:5].tolist())
if run_lengths:
    print("\nedge-gap median:", float(np.median(run_lengths)))

print("\n=== MCP claims ===")
mcp = json.loads((BASE / "uploads" / "mcp_full.json").read_text(encoding="utf-8"))
ex = mcp["extract"]
print("mcp background:", ex["background"])
print("mcp dpr:", ex["scale"])
print("mcp canvas:", ex["image"])
print("mcp top colors:", [c["hex"] for c in ex["colors"][:6]])