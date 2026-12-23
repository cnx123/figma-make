"""把最近一次生成的代码落到 preview-run、构建、并做像素对比 (一条命令跑完整闭环)。

    python scripts/render_check.py
    # 换设计稿回归:
    $env:SRC_FILES="uploads\\mcp_e2e_files_admin.json"; $env:DIFF_DESIGN="uploads\\test-admin.png"
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
RUN = ROOT / "uploads" / "preview-run"
SRC = ROOT / "uploads" / (os.getenv("SRC_FILES_NAME") or "mcp_e2e_files.json")

data = json.load(open(SRC, encoding="utf-8"))
comp_dir = RUN / "src" / "components"
if comp_dir.exists():
    shutil.rmtree(comp_dir)
comp_dir.mkdir(parents=True)
for path, content in data["files"].items():
    fp = RUN / path.lstrip("/").replace("/", os.sep)
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(content, encoding="utf-8")
print(f"[i] copied {len(data['files'])} files")

r = subprocess.run(
    ["pnpm", "exec", "vite", "build"], cwd=str(RUN), shell=True,
    capture_output=True, text=True, encoding="utf-8", errors="replace",
)
tail = [ln for ln in (r.stdout or "").splitlines() if ln.strip()][-3:]
print("\n".join(tail))
if r.returncode != 0:
    print(r.stderr[-2000:])
    sys.exit(1)

r2 = subprocess.run(
    [sys.executable, str(ROOT / "scripts" / "visual_diff.py")],
    cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
    env={**os.environ, "PYTHONPATH": str(ROOT)},
)
out = r2.stdout or ""
keep = [ln for ln in out.splitlines() if ("MAE" in ln or "占比" in ln or "Δ=" in ln or "设计稿内容区" in ln or "root " in ln)]
print("\n".join(keep))
