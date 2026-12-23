import json

from app.design_analyzer import analyze

bp = analyze(r"C:\Users\w11\Desktop\duyi-figma-make\server-py\uploads\test-design.png")
print("headerBands (content 坐标):")
for b in bp["headerBands"]:
    print(f"  y={b['y']} h={b['h']} x={b['x']} w={b['w']} ~{b['fontSize']}px")
print("\nsidebarBands (侧边栏内坐标):")
for b in bp["sidebarBands"]:
    print(f"  y={b['y']} h={b['h']} x={b['x']} w={b['w']} ~{b['fontSize']}px")