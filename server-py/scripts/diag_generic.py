"""诊断像素解析: 侧边栏 / 页面底 / 卡片框 是否识别正确"""
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.design_analyzer import analyze  # noqa: E402

img = sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "uploads" / "test-admin.png")
bp = analyze(img)
print(f"canvas {bp['canvas']}  crop {bp['crop']}")
print(f"page.bg {bp['page']['bg']}  accent {bp['accent']}")
print(f"sidebar {bp['sidebar']}")
print(f"topbar  {bp['topbar']}")
print(f"content {bp['content']}")
print(f"palette {[c['hex'] for c in bp['palette'][:8]]}")
print(f"\ncards ({len(bp['cards'])}):")
for c in bp["cards"]:
    print(f"  {c['id']} ({c['x']},{c['y']}) {c['w']}x{c['h']} bg={c['bg']} fill={c['solid']} {c['shape']} layout={c.get('layout')}")
print(f"\nheaderBands {[(b['y'], b['h'], b.get('fontSize')) for b in bp['headerBands']]}")
print(f"sidebarBands {[(b['y'], b['h'], b.get('fontSize')) for b in bp['sidebarBands']]}")
