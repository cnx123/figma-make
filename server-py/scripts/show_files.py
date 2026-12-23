import json
import sys

path = r"C:\Users\w11\Desktop\duyi-figma-make\server-py\uploads\mcp_e2e_files.json"
d = json.load(open(path, encoding="utf-8"))
print("top-level type:", type(d).__name__, list(d)[:5] if isinstance(d, dict) else len(d))
files = d.get("files") if isinstance(d, dict) else d
if isinstance(files, dict):
    files = [{"path": k, "content": v} for k, v in files.items()]
print("files type:", type(files).__name__, len(files))
targets = sys.argv[1:] or ["/src/pages/DashboardPage.vue"]
for f in files:
    if not isinstance(f, dict):
        print("skip non-dict:", str(f)[:60])
        continue
    if f.get("path") in targets:
        print("=" * 24, f["path"])
        print(f["content"])