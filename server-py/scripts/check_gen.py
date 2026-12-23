import json
import re
import sys

name = sys.argv[1] if len(sys.argv) > 1 else "mcp_e2e_admin5.json"
d = json.load(open(f"uploads/{name}", encoding="utf-8"))["files"]
t = d.get("/src/components/UserTableCard.vue", "")
dates = re.findall(r"\d{4}-\d{2}-\d{2}", t)
print("table 行数(按日期计数):", len(dates))
print("表头字号:", re.findall(r"text-\[(\d+)px\] text-\[#6B7280\]", t))
n = d.get("/src/components/SideNav.vue", "")
m = re.search(r"navLabels = \[(.*?)\]", n)
print("nav labels:", m.group(1) if m else "NOT FOUND")
b = d.get("/pages/../src/pages/DashboardPage.vue", "")
