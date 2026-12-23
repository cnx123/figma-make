import sys
import json

sys.stdout.reconfigure(encoding="utf-8")
from app.design_analyzer import analyze  # noqa: E402

bp = analyze(r"uploads\test-design.png")
print("canvas ", bp["canvas"])
print("crop   ", bp["crop"])
print("content", bp["content"])
print("sidebar", bp["sidebar"])
print("topbar ", bp["topbar"])
print("accent ", bp["accent"])
print("--- cards ---")
for c in bp["cards"]:
    sws = [(s["hex"], s["x"], s["y"], s["w"], s["h"]) for s in c["swatches"]]
    print(
        f"{c['id']:6s} ({c['x']:4d},{c['y']:4d}) {c['w']:4d}x{c['h']:3d} "
        f"bg={c['bg']:8s} layout={c['layout']:14s} bands={len(c['bands'])} "
        f"texts={len(c['texts'])}"
    )
    if sws:
        print("        swatches:", sws)
    for b in c["bands"][:5]:
        print(f"        band y={b['y']:3d} h={b['h']:3d} x={b['x']:3d} w={b['w']:3d} fs={b['fontSize']} kind={b['kind']}")
