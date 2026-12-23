"""渲染生成的 Vue 代码并做像素级 / 几何级还原度校验。

用法：
    # 1) 先把预览项目构建好：preview-run 里 vite build
    # 2) 运行本脚本
    python scripts/visual_diff.py

输出：
    uploads/visual/render.png      实际渲染截图 (1762x1182)
    uploads/visual/design.png      设计稿裁掉外框后的对照图
    uploads/visual/side_by_side.png 左右并排
    uploads/visual/diff.png        差异热力图
    控制台打印几何 & 颜色比对表 + 总体误差指标
"""

from __future__ import annotations

import http.server
import json
import os
import socketserver
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "uploads" / "preview-run" / "dist"
OUT = Path(os.getenv("DIFF_OUT") or (ROOT / "uploads" / "visual"))
DESIGN = Path(os.getenv("DIFF_DESIGN") or (ROOT / "uploads" / "test-design.png"))
PORT = 5176

# 设计稿实测真值（外框裁剪后坐标系）
CROP = (60, 66, 1822, 1248)  # left, top, right, bottom


def serve() -> socketserver.TCPServer:
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(  # noqa: E731
        *a, directory=str(DIST), **kw
    )
    socketserver.TCPServer.allow_reuse_address = True
    httpd = socketserver.TCPServer(("127.0.0.1", PORT), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


JS_PROBE = r"""
() => {
  const pick = (el) => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return {
      tag: el.tagName.toLowerCase(),
      cls: (el.className && el.className.baseVal !== undefined ? el.className.baseVal : el.className) || '',
      x: Math.round(r.x), y: Math.round(r.y),
      w: Math.round(r.width), h: Math.round(r.height),
      bg: cs.backgroundColor, radius: cs.borderRadius, fs: cs.fontSize,
    };
  };
  const all = [...document.querySelectorAll('body *')];
  const boxes = all
    .map(pick)
    .filter(b => b.w > 40 && b.h > 30)
    .sort((a, b) => b.w * b.h - a.w * a.h)
    .slice(0, 40);
  const root = document.querySelector('#app > *');
  return {
    viewport: { w: innerWidth, h: innerHeight },
    scroll: { w: document.documentElement.scrollWidth, h: document.documentElement.scrollHeight },
    root: root ? pick(root) : null,
    boxes,
    text: document.body.innerText.slice(0, 400),
  };
}
"""


def main() -> int:
    if not (DIST / "index.html").exists():
        print(f"[x] 未找到构建产物：{DIST}\\index.html，请先 vite build")
        return 1
    OUT.mkdir(parents=True, exist_ok=True)

    # 用像素解析器算出设计稿的真实内容区 (与外框/画布留白无关)
    sys.path.insert(0, str(ROOT))
    from app.design_analyzer import analyze  # noqa: PLC0415

    bp = analyze(str(DESIGN))
    crop = bp["crop"]
    W, H = bp["canvas"]["width"], bp["canvas"]["height"]
    box = (crop["left"], crop["top"], crop["left"] + W, crop["top"] + H)
    print(f"[i] 设计稿内容区 {W}x{H} crop={box}")

    httpd = serve()
    print(f"[i] static server on http://127.0.0.1:{PORT}")

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
        page.goto(f"http://127.0.0.1:{PORT}/", wait_until="load")
        # 等 Tailwind CDN 生效（任意元素出现非默认宽度）
        try:
            page.wait_for_function(
                "() => { const e = document.querySelector('#app > *');"
                " if (!e) return false;"
                " return e.getBoundingClientRect().width > 100; }",
                timeout=20000,
            )
            page.wait_for_timeout(1200)
        except Exception as exc:  # noqa: BLE001
            print(f"[!] 等待渲染超时: {exc}")

        info = page.evaluate(JS_PROBE)
        page.screenshot(path=str(OUT / "render.png"), full_page=True)
        browser.close()

    httpd.shutdown()

    print("\n=== 渲染探针 ===")
    print(f"viewport={info['viewport']} scroll={info['scroll']}")
    if info["root"]:
        r = info["root"]
        print(f"root {r['tag']} {r['w']}x{r['h']} bg={r['bg']}")
    print("\n=== 面积最大的 20 个盒子 ===")
    for b in info["boxes"][:20]:
        print(
            f"  {b['tag']:6s} x={b['x']:5d} y={b['y']:5d} {b['w']:5d}x{b['h']:5d} "
            f"bg={b['bg']:22s} r={b['radius']:8s} {b['cls'][:60]}"
        )

    # ---- 像素对比 ----
    design_full = Image.open(DESIGN).convert("RGB")
    design = design_full.crop(box)
    if design.size != (W, H):
        design = design.resize((W, H), Image.LANCZOS)
    design.save(OUT / "design.png")

    render = Image.open(OUT / "render.png").convert("RGB")
    if render.size != (W, H):
        canvas = Image.new("RGB", (W, H), (244, 244, 246))
        canvas.paste(render.crop((0, 0, min(W, render.size[0]), min(H, render.size[1]))), (0, 0))
        render = canvas
    render.save(OUT / "render.png")

    a = np.asarray(design, dtype=np.int16)
    b = np.asarray(render, dtype=np.int16)
    h = min(a.shape[0], b.shape[0])
    w = min(a.shape[1], b.shape[1])
    a, b = a[:h, :w], b[:h, :w]

    diff = np.abs(a - b).mean(axis=2)
    mae = float(diff.mean())
    print("\n=== 像素误差 ===")
    print(f"尺寸 design={design.size} render={render.size} 对比区={w}x{h}")
    print(f"平均绝对误差 MAE = {mae:.2f} / 255  ({mae / 255 * 100:.2f}%)")
    for thr in (10, 20, 40, 60):
        print(f"  单像素色差 > {thr:3d} 的占比: {(diff > thr).mean() * 100:5.2f}%")

    # 关键区域采样对比 (按蓝图几何取点, 不硬编码分辨率)
    sb_w = (bp.get("sidebar") or {}).get("width") or int(W * 0.16)
    top_h = (bp.get("topbar") or {}).get("height") or int(H * 0.08)
    cards = bp.get("cards") or []
    regions = {
        "页面底色(底部空白)": (
            int(W * 0.35), max(0, H - int(H * 0.03)), int(W * 0.4), H - 2,
        ),
        "侧边栏": (12, int(H * 0.5), sb_w - 40, int(H * 0.5) + 80),
        "顶栏": (sb_w + int(W * 0.25), 20, sb_w + int(W * 0.3), top_h - 30),
    }
    for card in cards:
        if card["w"] * card["h"] < W * H * 0.004:
            continue
        cx, cy, cw, chh = card["x"], card["y"], card["w"], card["h"]
        regions[f"{card['id']}({cw}x{chh})"] = (
            cx + int(cw * 0.55), cy + int(chh * 0.35), cx + int(cw * 0.75), cy + int(chh * 0.55),
        )
    print("\n=== 关键区域取色对比 ===")
    for name, (x1, y1, x2, y2) in regions.items():
        x1, x2 = max(0, min(x1, W - 2)), max(0, min(x2, W))
        y1, y2 = max(0, min(y1, H - 2)), max(0, min(y2, H))
        if x2 - x1 < 2 or y2 - y1 < 2:
            continue
        ca = a[y1:y2, x1:x2].reshape(-1, 3).mean(axis=0).astype(int)
        cb = b[y1:y2, x1:x2].reshape(-1, 3).mean(axis=0).astype(int)
        d = int(np.abs(ca - cb).max())
        flag = "OK " if d <= 8 else ("!! " if d > 25 else "~  ")
        print(
            f"  {flag}{name:20s} 设计稿=#{ca[0]:02X}{ca[1]:02X}{ca[2]:02X} "
            f"渲染=#{cb[0]:02X}{cb[1]:02X}{cb[2]:02X} Δ={d}"
        )

    # 并排 + 热力图
    sbs = Image.new("RGB", (W * 2 + 24, H), (30, 30, 30))
    sbs.paste(design, (0, 0))
    sbs.paste(render, (W + 24, 0))
    sbs.save(OUT / "side_by_side.png")

    heat = np.zeros((h, w, 3), dtype=np.uint8)
    heat[..., 0] = np.clip(diff * 3, 0, 255)
    heat[..., 1] = np.clip(diff * 0.6, 0, 255)
    Image.fromarray(heat).save(OUT / "diff.png")

    print(f"\n[i] 产物目录：{OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
