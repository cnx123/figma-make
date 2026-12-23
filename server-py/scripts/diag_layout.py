"""诊断2: 裁出设计稿真实内容区 + 量化主色 + 检测几何结构"""
from collections import Counter

import numpy as np
from PIL import Image

BASE = r"C:\Users\w11\Desktop\duyi-figma-make\server-py"
img = Image.open(BASE + r"\uploads\test-design.png").convert("RGB")
arr = np.asarray(img).astype(np.int16)
h, w, _ = arr.shape
print(f"image {w}x{h}")

# --- 1. 找内容边界: 外框色 = 四角均值, 判断每行/列是否"整行近似外框色" ---
corner = np.median(np.concatenate([arr[0, :20], arr[-1, :20], arr[:20, 0], arr[-20:, 0]]), axis=0)
print("frame color:", corner)
diff = np.abs(arr - corner).sum(axis=2)
row_is_frame = (diff < 12).mean(axis=1) > 0.92
col_is_frame = (diff < 12).mean(axis=0) > 0.92
ys = np.where(~row_is_frame)[0]
xs = np.where(~col_is_frame)[0]
top, bottom = (ys[0], ys[-1]) if len(ys) else (0, h - 1)
left, right = (xs[0], xs[-1]) if len(xs) else (0, w - 1)
print(f"content bbox: x[{left},{right}] y[{top},{bottom}]  -> {right-left+1}x{bottom-top+1}")
print(f"frame thickness: left={left} right={w-1-right} top={top} bottom={h-1-bottom}")

content = arr[top:bottom + 1, left:right + 1]
ch, cw, _ = content.shape

# --- 2. 颜色量化: 量化到 4 级 (16) 后再统计, 合并近似色 ---
q = (content // 4 * 4)
flat = q.reshape(-1, 3)
c = Counter(map(tuple, flat))
total = flat.shape[0]
print(f"\n=== content palette (quantized, area share) {cw}x{ch} ===")
for color, n in c.most_common(14):
    print(f"  #{color[0]:02X}{color[1]:02X}{color[2]:02X}  {n/total*100:5.2f}%")

# --- 3. 垂直结构: 每列的主色 (取该列众数), 找侧边栏/内容区边界 ---
print("\n=== column structure (dominant color per column, sampled) ===")
prev = None
for x in range(0, cw, 1):
    col = q[:, x]
    cc = Counter(map(tuple, col)).most_common(1)[0][0]
    if prev is None or (np.abs(np.array(cc) - np.array(prev)).sum() > 24):
        print(f"  x={x:4d} -> #{cc[0]:02X}{cc[1]:02X}{cc[2]:02X}")
        prev = cc

# --- 4. 行结构 ---
print("\n=== row structure (dominant color per row, transitions) ===")
prev = None
for y in range(0, ch, 1):
    row = q[y]
    cc = Counter(map(tuple, row)).most_common(1)[0][0]
    if prev is None or (np.abs(np.array(cc) - np.array(prev)).sum() > 24):
        print(f"  y={y:4d} -> #{cc[0]:02X}{cc[1]:02X}{cc[2]:02X}")
        prev = cc