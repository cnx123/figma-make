"""取样确认: 关键位置的真实颜色与卡片边界"""
import numpy as np
from PIL import Image

BASE = r"C:\Users\w11\Desktop\duyi-figma-make\server-py"
arr = np.asarray(Image.open(BASE + r"\uploads\test-design.png").convert("RGB")).astype(int)

pts = {
    "page bg (主区空白 900,300)": (300, 900),
    "page bg (右上 1700,300)": (300, 1700),
    "page bg (底部 800,1150)": (1150, 800),
    "topbar (900,50)": (50, 900),
    "sidebar (150,600)": (600, 150),
    "sidebar (150,50)": (50, 150),
    "card1 (300,150)": (150, 300),
    "chart card (700,600)": (600, 700),
    "right card (1500,400)": (400, 1500),
}
for name, (y, x) in pts.items():
    r, g, b = arr[y, x]
    print(f"{name:28s} #{r:02X}{g:02X}{b:02X}  rgb{tuple(arr[y,x])}")

# 主区内 page bg 与 card 白的精确差
region = arr[400:1050, 350:1200].reshape(-1, 3)
vals, counts = np.unique(region, axis=0, return_counts=True)
order = np.argsort(-counts)[:6]
print("\n主区 350-1200 x 400-1050 主色:")
for i in order:
    r, g, b = vals[i]
    print(f"  #{r:02X}{g:02X}{b:02X} {counts[i]/len(region)*100:5.2f}%")