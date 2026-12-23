import json
import sys

sys.stdout.reconfigure(encoding="utf-8")
d = json.load(open("uploads/mcp_e2e_files.json", encoding="utf-8"))
want = sys.argv[1:] or ["/src/pages/DashboardPage.vue"]
for k in want:
    print("=" * 20, k)
    print(d["files"].get(k, "<missing>"))
