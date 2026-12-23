import numpy as np
from PIL import Image
from scipy import ndimage

img = Image.open(r"C:\Users\w11\Desktop\duyi-figma-make\server-py\uploads\test-design.png").convert("RGB")
arr = np.asarray(img).astype(np.int16)
content = arr[66:1248, 60:1822]
main = content[:, 292:]
bg = np.array([244, 244, 246])
diff = np.abs(main - bg).sum(axis=2)
mask = diff > 9
mask = ndimage.binary_closing(mask, structure=np.ones((5, 5)))
mask = ndimage.binary_opening(mask, structure=np.ones((3, 3)))
labels, n = ndimage.label(mask)
total = main.shape[0] * main.shape[1]
print("main", main.shape, "labels", n)
rows = []
for idx, sl in enumerate(ndimage.find_objects(labels), start=1):
    if sl is None:
        continue
    ys, xs = sl
    hh, ww = ys.stop - ys.start, xs.stop - xs.start
    fill = (labels[sl] == idx).mean()
    rows.append((hh * ww, xs.start, ys.start, ww, hh, fill))
rows.sort(reverse=True)
for area, x, y, w, h, fill in rows[:14]:
    print(f"  x={x+292} y={y} w={w} h={h} area={area/total:.4f} fill={fill:.2f}")