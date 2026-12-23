"""诊断：设计稿底部灰带边界 + 卡片内部色块结构。"""
import sys
from collections import Counter

import numpy as np
from PIL import Image

sys.stdout.reconfigure(encoding="utf-8")

img = Image.open(r"uploads\visual\design.png").convert("RGB")
a = np.asarray(img, dtype=np.uint8)
H, W, _ = a.shape
print("design.png", W, "x", H)

print("\n=== 底部逐行主色（x=400..1700 采样） ===")
for y in range(H - 1, H - 80, -4):
    row = a[y, 400:1700]
    c = Counter(map(tuple, row[::7]))
    top = c.most_common(2)
    print(f"y={y:5d} " + "  ".join(f"#{r:02X}{g:02X}{b:02X}x{n}" for (r, g, b), n in top))

print("\n=== 卡片3 内部（326,237,336x101）===")
x0, y0, w, h = 326, 237, 336, 101
patch = a[y0 : y0 + h, x0 : x0 + w]
c = Counter(map(tuple, patch.reshape(-1, 3)[::3]))
for (r, g, b), n in c.most_common(8):
    print(f"  #{r:02X}{g:02X}{b:02X}  {n/ (patch.shape[0]*patch.shape[1]/3) * 100:5.1f}%")

print("\n=== 卡片4（686,237,331x101）===")
x0 = 686
patch = a[y0 : y0 + h, x0 : x0 + w]
c = Counter(map(tuple, patch.reshape(-1, 3)[::3]))
for (r, g, b), n in c.most_common(8):
    print(f"  #{r:02X}{g:02X}{b:02X}  {n/(patch.shape[0]*patch.shape[1]/3)*100:5.1f}%")

print("\n=== 高饱和像素在卡片3/4 内的分布 ===")
for name, (x0, hh) in {"card3": (326, 336), "card4": (686, 331)}.items():
    patch = a[237 : 237 + 101, x0 : x0 + hh].astype(int)
    mx = patch.max(axis=2)
    mn = patch.min(axis=2)
    sat = (mx - mn)
    mask = sat > 60
    ys, xs = np.nonzero(mask)
    if len(xs):
        print(
            f"  {name}: 高饱和像素 {len(xs)} 个, x范围 {xs.min()}~{xs.max()}, "
            f"y范围 {ys.min()}~{ys.max()}"
        )
        cols = Counter(map(tuple, patch[mask][::5]))
        for (r, g, b), n in cols.most_common(6):
            print(f"      #{r:02X}{g:02X}{b:02X} x{n}")
    else:
        print(f"  {name}: 无")

print("\n=== 环形图卡片8（1257,361,470x332）色块 ===")
patch = a[361 : 361 + 332, 1257 : 1257 + 470].astype(int)
mx = patch.max(axis=2)
mn = patch.min(axis=2)
mask = (mx - mn) > 60
cols = Counter(map(tuple, patch[mask][::11]))
for (r, g, b), n in cols.most_common(10):
    print(f"  #{r:02X}{g:02X}{b:02X} x{n}")
