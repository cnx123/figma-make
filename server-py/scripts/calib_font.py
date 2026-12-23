"""校准: 已知行高的文字行带里, 连通域高度中位数与真实字号的比例"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.design_analyzer import analyze  # noqa: E402

img = sys.argv[1] if len(sys.argv) > 1 else "test-design.png"
bp = analyze(ROOT / "uploads" / img)
cp = bp["crop"]
arr = np.asarray(Image.open(ROOT / "uploads" / img).convert("RGB")).astype(np.int16)
C = arr[cp["top"]:cp["top"] + bp["canvas"]["height"], cp["left"]:cp["left"] + bp["canvas"]["width"]]
W = np.array([0.299, 0.587, 0.114])


def glyphs(region):
    lum = region.astype(np.float32) @ W
    base = float(np.median(lum))
    mask = ndimage.binary_opening(lum < base - 45, structure=np.ones((1, 3)))
    lab, n = ndimage.label(mask)
    hs, ws, fs = [], [], []
    for sl in ndimage.find_objects(lab):
        if sl is None:
            continue
        hh = sl[0].stop - sl[0].start
        ww = sl[1].stop - sl[1].start
        if hh < 4 or ww < 2:
            continue
        area = (lab[sl] > 0).sum()
        hs.append(hh); ws.append(ww); fs.append(area / (hh * ww))
    if not hs:
        return None
    return dict(h=int(np.median(hs)), hmax=int(max(hs)), w=int(np.median(ws)),
                fill=round(float(np.mean(fs)), 2), n=len(hs))


print("== headerBands (页面标题区) ==")
for b in bp.get("headerBands") or []:
    reg = C[b["y"]:b["y"] + b["h"], b["x"]:b["x"] + b["w"]]
    g = glyphs(reg)
    if g:
        print(f"  band h={b['h']:3d} 报fs={b['fontSize']:3d}  glyph={g}  比例 h/glyph={b['h']/max(g['h'],1):.2f}")

print("\n== 卡片内最粗/最细的行 ==")
for c in bp["cards"]:
    reg = C[c["y"]:c["y"] + c["h"], c["x"]:c["x"] + c["w"]]
    for b in c["bands"][:4]:
        sub = reg[b["y"]:b["y"] + b["h"], b["x"]:b["x"] + b["w"]]
        g = glyphs(sub)
        if g:
            print(f"  {c['id']} band h={b['h']:3d} fs={b['fontSize']:3d} gyph_h={g['h']:3d} "
                  f"h/gyph={b['h']/max(g['h'],1):.2f} fill={g['fill']} n={g['n']} w={g['w']}")
