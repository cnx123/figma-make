import json

from app.design_analyzer import analyze

bp = analyze(r"C:\Users\w11\Desktop\duyi-figma-make\server-py\uploads\test-design.png")
meta = {k: v for k, v in bp.items() if k not in ("palette", "cards")}
print(json.dumps(meta, ensure_ascii=False, indent=1))
print("\npalette:", [(c["hex"], c["share"]) for c in bp["palette"][:8]])
print("\ncards:", len(bp["cards"]))
for c in bp["cards"]:
    texts = [t["text"][:16] for t in c.get("texts", [])][:4]
    print(f"  ({c['x']},{c['y']}) {c['w']}x{c['h']} bg={c['bg']} fill={c['solid']} {c['shape']} texts={texts}")