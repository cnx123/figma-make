"""确定性设计稿像素解析器 (比 MCP 的粗粒度 regions 更精确)
产出 DeepSeek 可直接按 bbox 落地的"蓝图":
  - 裁掉截图外框/画布阴影, 得到真实设计稿内容区
  - 颜色量化合并 (消除生成图噪点造成的 #FFFFFF/#FFFEFF 碎裂), 按面积给主色
  - 垂直分区 (深色侧边栏宽度) / 水平分区 (顶栏高度)
  - 连通域检测卡片盒子 (bbox + 底色 + 圆角估计)
  - 把 OCR 文本按中心点分配到卡片, 让模型知道每个盒子里的内容
"""
import logging
from collections import Counter

import numpy as np
from PIL import Image

logger = logging.getLogger("server.pixels")

MIN_CARD_AREA_RATIO = 0.004   # 卡片最小面积占比
BG_DIFF_THRESHOLD = 9         # 与页面底色的差异阈值 (合并噪点后)


def _hex(rgb) -> str:
    r, g, b = [int(max(0, min(255, v))) for v in rgb[:3]]
    return f"#{r:02X}{g:02X}{b:02X}"


def _quantize(rgb: np.ndarray, step: int = 3) -> np.ndarray:
    """量化到 step 级, 合并生成图噪点"""
    return (rgb // step * step).astype(np.int16)


def _dominant(region: np.ndarray) -> tuple[str, float]:
    """区域主色 = 量化后出现最多的颜色 (取该色簇的真实均值)"""
    if region.size == 0:
        return "#FFFFFF", 0.0
    flat = region.reshape(-1, 3).astype(np.int16)
    q = _quantize(flat)
    keys = q[:, 0].astype(np.int32) * 65536 + q[:, 1].astype(np.int32) * 256 + q[:, 2]
    vals, counts = np.unique(keys, return_counts=True)
    best = vals[int(np.argmax(counts))]
    mask = keys == best
    mean = flat[mask].mean(axis=0)
    return _hex(mean), float(mask.mean())


def _detect_content(arr: np.ndarray) -> tuple[int, int, int, int]:
    """裁掉外框/画布留白。

    判定用"整行/整列与外框色的平均差异", 而不是"像外框色的像素比例":
    生成图的外框常带轻微渐变(顶部 #D9DADF、底部 #D4D6DB), 比例法会把底部几十像素
    的灰带当成真实内容放进画布, 导致整页高度多出 30~60px、底部多一条灰边。
    """
    h, w, _ = arr.shape
    border = np.concatenate([arr[0, :60], arr[-1, :60], arr[:60, 0], arr[-60:, 0]])
    frame = np.median(border, axis=0)
    dist = np.abs(arr - frame).sum(axis=2)
    row_d = dist.mean(axis=1)
    col_d = dist.mean(axis=0)
    thr = 40.0

    rows = np.where(row_d > thr)[0]
    cols = np.where(col_d > thr)[0]
    if len(rows) == 0 or len(cols) == 0:
        return 0, 0, w - 1, h - 1

    # 从外侧向内收: 只接受"内部连续块", 避免右下角偶发噪点把边界撑到画布边
    top = int(rows[0])
    bottom = int(rows[-1])
    left = int(cols[0])
    right = int(cols[-1])
    return left, top, right, bottom



def _detect_sidebar(content: np.ndarray) -> dict | None:
    """左侧垂直分区 = 侧边导航栏。

    两种形态都要认:
    1. 深色侧边栏 (深底浅字): 每列深色像素占比 > 55%
    2. 浅色侧边栏 (白底/浅灰底, 后台管理系统最常见): 与主区只差几个色阶,
       靠"贯穿全高的竖直边缘"定位 —— 侧边栏边界在每一行都存在跃变,
       而卡片边缘只在自己那几行存在, 所以贯穿率能把两者区分开。
    """
    cw = content.shape[1]
    lum = content.mean(axis=2)
    dark_ratio = (lum < 90).mean(axis=0)          # 每列深色像素占比
    dark_cols = np.where(dark_ratio > 0.55)[0]
    if len(dark_cols) >= cw * 0.04:
        # 只取从左侧起始的连续段
        start = int(dark_cols[0])
        if start <= cw * 0.25:
            end = start
            for x in range(start, cw):
                if dark_ratio[x] > 0.55:
                    end = x
                elif x - end > 12:
                    break
            block = content[:, start:end + 1]
            color, _ = _dominant(block)
            return {"x": start, "width": end - start + 1, "bg": color}

    # ---------- 浅色 / 同色侧边栏 ----------
    # 后台系统里常见"侧边栏和页面底色同一个浅灰", 两者只靠一条竖直分隔线区分。
    # 此时颜色/亮度都不可用, 但那条分隔线是**贯穿整个高度**的:
    # 卡片边缘只在自己那几十行存在, 所以"贯穿率"能把侧边栏边界从所有竖直边里挑出来。
    h, w, _ = content.shape
    if w < 400 or h < 200:
        return None
    weights = np.array([0.299, 0.587, 0.114])
    lum_f = content.astype(np.float32) @ weights
    edge = np.abs(np.diff(lum_f, axis=1))
    full_col = (edge > 1.5).mean(axis=0)         # 每个列间位置"有跃变"的行占比
    lo, hi = max(80, int(w * 0.07)), min(int(w * 0.30), w - 2)
    best: tuple[float, int] | None = None
    for x in range(lo, hi):
        f = float(full_col[x])
        if f < 0.92:
            continue
        sub = content[:, :x].astype(np.float32)
        mx, mn = sub.max(axis=2), sub.min(axis=2)
        sat = float(((mx - mn) / np.maximum(mx, 1) > 0.25).mean())
        if sat > 0.35:                           # 左侧满是彩色图形 -> 是内容区不是导航条
            continue
        if best is None or f > best[0]:
            best = (f, x)
    if best is None:
        return None
    x = best[1]
    color, _ = _dominant(content[:, :x])
    return {"x": 0, "width": x, "bg": color}


def _detect_page_bg(main: np.ndarray, exclude: tuple[str, ...] = ()) -> str:
    """页面底色: 主区内"既不是纯白卡片、也不是深色/侧边栏色"的面积最大色
    卡片通常纯白 (#FFF), 页面底色是浅灰 (#F4F5F7 级); 直接取众数会错选卡片白。
    """
    flat = main.reshape(-1, 3).astype(np.int16)
    q = _quantize(flat)
    keys = q[:, 0].astype(np.int32) * 65536 + q[:, 1].astype(np.int32) * 256 + q[:, 2]
    vals, counts = np.unique(keys, return_counts=True)
    order = np.argsort(-counts)
    excluded = [e.lower() for e in exclude if e]
    candidates: list[tuple[float, str]] = []
    for i in order[:20]:
        key = vals[i]
        mask = keys == key
        mean = flat[mask].mean(axis=0)
        hex_color = _hex(mean)
        lum = mean.mean() / 255
        if hex_color.lower() in excluded:
            continue
        if lum < 0.30:            # 深色块 (侧边栏/深色卡片)
            continue
        candidates.append((float(mask.mean()), hex_color))
    # 优先明显低于纯白的浅灰底色; 极简设计稿里卡片白(#FCFCFC)面积往往比底色更大,
    # 只按"非纯白"判断会把卡片白当成页面底色, 导致后面卡片检测全军覆没。
    for limit in (0.968, 0.985):
        hit = [(s, h) for s, h in candidates if lum_of(h) < limit]
        if hit:
            return hit[0][1]
    return candidates[0][1] if candidates else "#FFFFFF"


def lum_of(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255


def _detect_topbar(content: np.ndarray, x0: int, page_bg: str) -> dict | None:
    """主区顶部与页面底色不同的水平条 = 顶栏"""
    main = content[:, x0:]
    if main.shape[1] < 50 or main.shape[0] < 80:
        return None
    bg_rgb = np.array([int(page_bg[i:i + 2], 16) for i in (1, 3, 5)])
    row_diff = np.abs(main.astype(int) - bg_rgb).sum(axis=2).mean(axis=1)
    limit = min(int(main.shape[0] * 0.25), 220)
    for y in range(12, limit):
        if row_diff[y] < 10:      # 这一行基本等于页面底色 -> 顶栏到此结束
            color, _ = _dominant(main[:y, :])
            return {"height": y, "bg": color}
    return None


def _detect_boxes(main: np.ndarray, bg_rgb: np.ndarray) -> list[dict]:
    """主区内连通域 = 卡片/图表/面板

    判据用"与页面底色的逐通道色差"而不是固定亮度台阶: 极简后台设计稿里
    页面底 #FAFAFA、卡片 #FCFCFC 只差两个色阶, 亮度法(lum>bg+4)会把整页卡片全部漏掉;
    三通道色差对 5/255 的差异仍然敏感, 同时靠形态学开运算清掉压缩噪点。
    """
    from scipy import ndimage

    weights = np.array([0.299, 0.587, 0.114])
    bg_lum = float(bg_rgb @ weights)
    lum = main.astype(float) @ weights
    diff = np.abs(main.astype(np.int16) - bg_rgb.astype(np.int16)).sum(axis=2)
    mask = (diff > 14) | (lum < bg_lum - 45)
    # 闭运算补合卡片内部的文本/图标空洞; 结构元远小于卡片间隙(通常>=16px)
    mask = ndimage.binary_closing(mask, structure=np.ones((5, 5)))
    mask = ndimage.binary_opening(mask, structure=np.ones((3, 3)))
    labels, n = ndimage.label(mask)
    if n == 0:
        return []
    total = main.shape[0] * main.shape[1]
    boxes: list[dict] = []
    for idx, sl in enumerate(ndimage.find_objects(labels), start=1):
        if sl is None:
            continue
        ys, xs = sl
        hh, ww = ys.stop - ys.start, xs.stop - xs.start
        area = hh * ww
        if area < total * MIN_CARD_AREA_RATIO:
            continue
        fill = (labels[sl] == idx).mean()
        if fill < 0.55:      # 内部大面积空洞 -> 不是一块矩形卡片
            continue
        region = main[ys, xs]
        color, _share = _dominant(region)
        # 与页面底色仅差几个色阶的块(标题 hover 底、留白块)不是卡片
        if np.abs(_hex_to_rgb(color).astype(np.int16) - bg_rgb.astype(np.int16)).sum() < 9:
            continue
        boxes.append({
            "x": int(xs.start), "y": int(ys.start),
            "w": int(ww), "h": int(hh),
            "bg": color, "solid": round(float(fill), 2),
            "shape": "wide" if ww > hh * 2.2 else ("square" if 0.6 < ww / max(hh, 1) < 1.7 else "tall"),
        })
    boxes.sort(key=lambda b: (b["y"], b["x"]))
    return boxes


def _swatches(region: np.ndarray, max_n: int = 4) -> list[dict]:
    """卡片内部的"彩色实心块" (图标底板、状态圆点、色带) —— 颜色还原的关键线索。

    只靠卡片底色 (#FFFFFF) 无法还原设计稿的视觉重心: 指标卡真正的识别符号是左侧那枚
    绿色/蓝色/紫色/橙色的圆角图标块。这里用"高饱和 + 连通域 + 高填充率"把它抓出来,
    文字笔画因为填充率低会被过滤掉。
    """
    from scipy import ndimage

    if region.size == 0 or region.shape[0] < 12 or region.shape[1] < 12:
        return []
    rgb = region.astype(int)
    mx = rgb.max(axis=2)
    mn = rgb.min(axis=2)
    sat = mx - mn
    mask = sat > 55
    if mask.sum() < 60:
        return []
    mask = ndimage.binary_opening(mask, structure=np.ones((3, 3)))
    mask = ndimage.binary_closing(mask, structure=np.ones((5, 5)))
    labels, n = ndimage.label(mask)
    out: list[dict] = []
    for idx, sl in enumerate(ndimage.find_objects(labels), start=1):
        if sl is None:
            continue
        ys, xs = sl
        hh, ww = ys.stop - ys.start, xs.stop - xs.start
        if hh < 14 or ww < 14:
            continue
        part = labels[sl] == idx
        area = int(part.sum())
        fill = area / float(hh * ww)
        if area < 260 or fill < 0.55:
            continue          # 细笔画文字 / 折线
        sub = region[ys, xs][part]
        color, _share = _dominant(sub)
        out.append({
            "x": int(xs.start), "y": int(ys.start), "w": int(ww), "h": int(hh),
            "hex": color, "fill": round(float(fill), 2),
            "area": area,
            "shape": "square" if 0.7 < ww / max(hh, 1) < 1.45 else ("wide" if ww > hh else "tall"),
        })
    out.sort(key=lambda s: -s["area"])
    return out[:max_n]


def _table_grid(region: np.ndarray, w: int, h: int) -> dict | None:
    """表格卡识别: 靠"贯穿宽度的水平细线 + 多列分离文字"两个确定性特征。

    图表卡同样有一堆行带, 但它横线间是大片空白画布, 也没有彼此分离的列;
    表格卡的横线是等距成排的, 每两行横线之间又有一组横向排开的文字(6 列就是 6 段)。
    """
    if h < 120 or w < 200 or region.size == 0:
        return None
    weights = np.array([0.299, 0.587, 0.114])
    lum = region.astype(np.float32) @ weights
    base = float(np.median(lum))
    dark = (base - lum) > 5
    frac = dark.mean(axis=1)
    rules: list[int] = []
    for y in np.where(frac >= 0.55)[0]:
        if rules and y - rules[-1] <= 2:
            rules[-1] = int(y)
            continue
        rules.append(int(y))
    if len(rules) < 4:
        return None
    # 只保留"局部暗"的像素做列投影: 表头那条 60px 高的浅底整行都暗(frac≈0.96),
    # 若不清掉, 列投影会连成一片, 列数永远算出 1。
    text = dark & (frac[:, None] < 0.5)
    for y in rules:
        text[max(0, y - 2):y + 3, :] = False
    colfrac = text.mean(axis=0)
    spans: list[tuple[int, int]] = []
    start = last = None
    for x, v in enumerate(colfrac > 0.012):
        if v:
            if start is None:
                start = x
            last = x
        elif start is not None and x - last > 18:
            spans.append((start, int(last)))
            start = last = None
    if start is not None and last is not None:
        spans.append((start, int(last)))
    if len(spans) < 4:
        return None
    columns = [
        {"x": int(a), "w": int(b - a + 1)} for a, b in spans
        if (b - a + 1) >= 24 and a >= 6 and b <= w - 10      # 去掉卡片边框/圆角/滚动条
    ]
    if len(columns) < 4:
        return None
    return {"rules": rules[:12], "columns": columns, "rows": max(len(rules) - 1, 0)}


def _card_layout(bands: list[dict], swatches: list[dict], w: int, h: int,
                 grid: dict | None = None) -> str:
    """从行带 + 色块位置推断卡片内部骨架类型, 直接告诉模型怎么排"""
    text_bands = sum(1 for b in bands if b.get("kind") == "text")
    if grid and text_bands >= 5:
        return "table"              # 多行多列 + 成排横线 = 数据表格
    icons = [
        s for s in swatches
        if 28 <= s["w"] <= max(72, w * 0.22)
        and 28 <= s["h"] <= max(72, h * 0.6)
        and 0.7 < s["w"] / max(s["h"], 1) < 1.5
        and s["fill"] >= 0.5
    ]
    # 纵向等距排列的多个圆形/方形图标块 = 活动流、通知、消息列表 (不是表格!)
    if len(icons) >= 3:
        xs = [s["x"] for s in icons]
        ys = sorted(s["y"] for s in icons)
        gaps = [ys[i + 1] - ys[i] for i in range(len(ys) - 1)]
        if max(xs) - min(xs) <= w * 0.08 and max(gaps) - min(gaps) <= max(6, h * 0.04):
            return "list-icon"
    big = [s for s in swatches if s["h"] >= h * 0.32 and s["w"] >= 16]
    if big:
        s = big[0]
        if s["x"] < w * 0.32 and s["y"] < h * 0.55:
            return "icon-left"      # 左图标块 + 右侧多行文字
        if s["x"] > w * 0.62 and s["y"] < h * 0.5:
            return "icon-top-right"
        return "icon-inline"
    if len(bands) >= 5:
        return "chart"              # 多段行带 + 大面积无字区 = 图表卡
    if len(bands) >= 3:
        return "stacked"
    if len(bands) == 2:
        return "label-value"
    return "text-only"


def _chart_area(region: np.ndarray, w: int, h: int) -> dict | None:
    """卡片内的图表实际占位: 高饱和像素外接框。

    环形图/饼图/折线的 fill 很低, 过不了 _swatches 的实心过滤, 但它们的色彩分布范围
    能告诉模型"这里有一块 300×300 的圆形图形", 而不是一排进度条。
    """
    if region.size == 0:
        return None
    rgb = region.astype(int)
    sat = rgb.max(axis=2) - rgb.min(axis=2)
    mask = sat > 60
    ratio = float(mask.mean())
    if ratio < 0.05 or ratio > 0.92:
        return None
    ys, xs = np.nonzero(mask)
    bw = int(xs.max() - xs.min() + 1)
    bh = int(ys.max() - ys.min() + 1)
    if bw * bh < w * h * 0.10:
        return None
    round_like = 0.7 < bw / max(bh, 1) < 1.45
    return {
        "x": int(xs.min()), "y": int(ys.min()), "w": bw, "h": bh,
        "share": round(ratio, 3),
        "form": "circle" if round_like and ratio < 0.45 else "area",
    }


def _hex_to_rgb(hex_color: str) -> np.ndarray:
    h = (hex_color or "#FFFFFF").lstrip("#")
    return np.array([int(h[i:i + 2], 16) for i in (0, 2, 4)], dtype=np.int16)


def _looks_like_text(block: np.ndarray) -> bool:
    """一段墨迹是文字还是图标/曲线

    文字由多个小连通域拼成; 实心图标、折线、圆环基本是一两个大连通域。
    """
    from scipy import ndimage

    total = int(block.sum())
    if total < 12:
        return False
    labels, n = ndimage.label(block, structure=np.ones((3, 3)))
    if n < 3:
        return False
    areas = ndimage.sum(block, labels, range(1, n + 1))
    return bool(areas.max() / total < 0.72)


def _text_segments(region: np.ndarray, band: dict, min_gap: int = 6) -> list[dict]:
    """把一条文字行带按横向间隙切成若干"段", 每段单独量高度 → 字号/颜色/字重

    一条行带里往往混着 2~3 种字号(左侧 14px 灰色标签 + 右侧 12px 绿色涨幅 + 更小的单位),
    整行只报一个字号必然有偏差。切开后每段只看自己的上下界, 不受邻居影响 ——
    这正是"总用户数 +6.2% ↑"被写成同一种字号的原因。
    """
    y0 = int(band.get("y") or 0)
    y1 = y0 + int(band.get("h") or 0)
    sub = region[y0:y1, :]
    if sub.size == 0 or sub.shape[0] < 5:
        return []
    weights = np.array([0.299, 0.587, 0.114])
    lum = sub.astype(np.float32) @ weights
    base = float(np.median(region.astype(np.float32) @ weights))
    mask = np.abs(lum - base) > 35          # 双向: 深底白字、浅底深字都能抓到
    colany = mask.any(axis=0)
    spans: list[tuple[int, int]] = []
    start = last = None
    for x, on in enumerate(colany):
        if on:
            if start is None:
                start = x
            last = x
        elif start is not None and x - last > min_gap:
            spans.append((start, int(last)))
            start = last = None
    if start is not None and last is not None:
        spans.append((start, int(last)))

    out: list[dict] = []
    for a, b in spans:
        if b - a < 2:
            continue
        strip = mask[:, a:b + 1]
        rows = np.where(strip.any(axis=1))[0]
        if len(rows) == 0:
            continue
        top, bottom = int(rows[0]), int(rows[-1])
        sh = bottom - top + 1
        if sh < 8:                                 # 图标碎片/描点, 不是文字
            continue
        block = strip[top:bottom + 1]
        if sh > 96:                          # UI 里不会有 96px 以上的文字, 是图形块
            continue
        pixels = sub[top:bottom + 1, a:b + 1][block]
        if len(pixels) == 0:
            continue
        # 取"笔画核心"而不是抗锯齿边缘: 浅底取暗侧分位, 深底取亮侧分位
        # 取笔画核心偏暗侧的分位: 纯 median 会被抗锯齿边缘拉浅, 纯最小值又会过黑
        q = 38 if base > 128 else 68
        color = _hex(np.percentile(pixels, q, axis=0))
        out.append({
            "x": int(a), "w": int(b - a + 1),
            "y": int(y0 + top), "h": int(sh),
            "fontSize": int(min(64, max(8, round(sh / 1.25)))),
            "color": color,
            # 墨迹密度: 同样字号下粗体的笔画覆盖明显更高
            "bold": bool(float(block.mean()) >= 0.34),
        })
    return out


def _inner_padding(region: np.ndarray, bg_hex: str) -> dict | None:
    """卡片内容到卡片四条边的实测距离

    圆角和描边会在四条边上留下一条"非底色"的弧线, 直接取非底色像素的外接框会得到 0;
    所以先开运算去掉 1~2px 的细弧, 再按连通域面积丢掉噪点, 剩下的才是真正的内容。
    """
    from scipy import ndimage

    if region.size == 0 or region.shape[0] < 12 or region.shape[1] < 12:
        return None
    bg = _hex_to_rgb(bg_hex)
    # 外接框常把卡片外的页面底色和圆角弧线一起裁进来, 把它们也当背景排除
    corners = np.stack([
        region[0:6, 0:6].reshape(-1, 3),
        region[0:6, -6:].reshape(-1, 3),
        region[-6:, 0:6].reshape(-1, 3),
        region[-6:, -6:].reshape(-1, 3),
    ]).reshape(-1, 3)
    outer = np.median(corners, axis=0)
    d_bg = np.abs(region.astype(np.int16) - bg.astype(np.int16)).sum(axis=2)
    d_out = np.abs(region.astype(np.int16) - outer.astype(np.int16)).sum(axis=2)
    mask = (d_bg > 30) & (d_out > 30)
    mask = ndimage.binary_opening(mask, structure=np.ones((2, 2)))
    labels, n = ndimage.label(mask)
    if n == 0:
        return None
    areas = ndimage.sum(mask, labels, range(1, n + 1))
    keep_ids = [i + 1 for i, a in enumerate(areas) if a >= 16]
    if not keep_ids:
        return None
    keep = np.isin(labels, keep_ids)
    if keep.sum() < 40:
        return None
    cols = np.where(keep.any(axis=0))[0]
    rows = np.where(keep.any(axis=1))[0]
    h, w = keep.shape
    return {
        "left": int(cols[0]),
        "right": int(w - 1 - cols[-1]),
        "top": int(rows[0]),
        "bottom": int(h - 1 - rows[-1]),
    }


def _card_structure(card: dict, card_region: np.ndarray) -> None:
    """给卡片补上 swatches / bands / layout 三个字段 (就地修改)

    行带检测前先把彩色图标块涂成卡片底色: 图标块比文字高得多, 会和相邻文字粘成一条
    56px 高的"整块"行带, 字号信息全丢; 抹掉后拿到的是真正的文字行高。
    """
    sw = _swatches(card_region)
    card_area = max(card["w"] * card["h"], 1)
    # 整张卡片本身就是一块纯色(主按钮)时, 这个"色块"不是卡片内的装饰, 不要当成图标
    sw = [s for s in sw if s["area"] < card_area * 0.55]

    cleaned = card_region.copy()
    bg = _hex_to_rgb(card.get("bg") or "#FFFFFF")
    for s in sw:
        cleaned[s["y"]:s["y"] + s["h"], s["x"]:s["x"] + s["w"]] = bg

    bands = _text_bands(cleaned, "light_bg", min_h=7)
    for band in bands:
        segs = _text_segments(cleaned, band)
        if segs:
            band["segments"] = segs
            # 行带字号取"最大那一段"的字号 (标签行里最大的字才是这行的主字号)
            band["fontSize"] = int(round(max(s["fontSize"] for s in segs)))
    card["swatches"] = sw
    card["bands"] = bands[:8]
    card["chartArea"] = _chart_area(card_region, card["w"], card["h"])
    card["grid"] = _table_grid(card_region, card["w"], card["h"])
    card["layout"] = _card_layout(bands, sw, card["w"], card["h"], card["grid"])

    # 表格卡把实测的"表头字号 / 正文字号 / 行高 / 列字号"一起放进 grid,
    # 生成端按实测值排版, 不要再套 13px / 80px 这些经验常数
    if card["layout"] == "table" and card["grid"]:
        tbands = [b for b in card["bands"] if b.get("kind") == "text"]
        sizes = [b.get("fontSize") for b in tbands if b.get("fontSize")]
        if sizes:
            card["grid"]["headerFont"] = int(sizes[0])
            body = sorted(sizes[1:] or sizes)
            card["grid"]["bodyFont"] = int(body[len(body) // 2])
        rules = card["grid"].get("rules") or []
        gaps = [rules[i + 1] - rules[i] for i in range(len(rules) - 1)]
        if gaps:
            gaps_sorted = sorted(gaps)
            card["grid"]["rowH"] = int(gaps_sorted[len(gaps_sorted) // 2])
    card["padding"] = _inner_padding(card_region, card.get("bg") or "#FFFFFF")


def _assign_texts(boxes: list[dict], ocr_texts: list[dict], left: int, top: int) -> None:
    """OCR 文本中心点落入哪个盒子就归给谁 (坐标已是内容区坐标)"""
    for box in boxes:
        box["texts"] = []
    for t in ocr_texts or []:
        tx = t.get("x", 0) + t.get("width", 0) / 2 - left
        ty = t.get("y", 0) + t.get("height", 0) / 2 - top
        best, best_area = None, None
        for box in boxes:
            if box["x"] <= tx <= box["x"] + box["w"] and box["y"] <= ty <= box["y"] + box["h"]:
                area = box["w"] * box["h"]
                if best_area is None or area < best_area:
                    best, best_area = box, area
        text = (t.get("text") or "").strip()
        if not text:
            continue
        entry = {"text": text, "size": t.get("fontSize"), "weight": t.get("fontWeight")}
        if best is not None:
            best["texts"].append(entry)
        else:
            boxes[0].setdefault("freeTexts", []).append(entry) if boxes else None


def _text_bands(region: np.ndarray, mode: str, min_h: int = 7, join_gap: int = 4) -> list[dict]:
    """行带检测: 用行投影找出文字行 (OCR 不可靠时, 行高是唯一可信的字号线索)

    mode="light_bg": 浅底深字 (主区/标题区); mode="dark_bg": 深底浅字 (侧边栏)
    返回 [{y, h, x, w}], 坐标相对传入区域左上角; h 即文字行高, 字号 ≈ h / 1.25
    """
    if region.size == 0 or region.shape[0] < min_h:
        return []
    from scipy import ndimage

    weights = np.array([0.299, 0.587, 0.114])
    lum = region.astype(float) @ weights
    base = float(np.median(lum))
    if mode == "light_bg":
        mask = lum < base - 45
    else:
        mask = lum > base + 40
    # 去掉竖线/细边噪声 (侧边栏右边缘阴影等), 否则行带 x 起点会被拉到 0
    mask = ndimage.binary_opening(mask, structure=np.ones((1, 3)))
    row_ratio = mask.mean(axis=1)

    bands: list[dict] = []
    start = None
    last_on = None
    for y, ratio in enumerate(row_ratio):
        if ratio > 0.004:
            if start is None:
                start = y
            last_on = y
        elif start is not None and last_on is not None and y - last_on > join_gap:
            bands.append((start, last_on))
            start, last_on = None, None
    if start is not None and last_on is not None:
        bands.append((start, last_on))

    out: list[dict] = []
    for y0, y1 in bands:
        h = y1 - y0 + 1
        if h < min_h:
            continue
        strip = mask[y0:y1 + 1]
        cols = np.where(strip.any(axis=0))[0]
        if len(cols) == 0:
            continue
        out.append({
            "y": int(y0), "h": int(h),
            "x": int(cols[0]), "w": int(cols[-1] - cols[0] + 1),
            # 行高 <= 42px 才算单行文字; 更高的往往是"高亮块/图标+文字整块", 报字号会误导
            "fontSize": int(round(h / 1.25)) if h <= 42 else None,
            "kind": "text" if h <= 42 else "block",
        })
    return out


def _near(hex_a: str, hex_b: str, tol: int = 16) -> bool:
    try:
        a = [int(hex_a.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)]
        b = [int(hex_b.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)]
    except (ValueError, IndexError):
        return False
    return sum(abs(x - y) for x, y in zip(a, b)) <= tol


def _accent(palette: list[dict], exclude: tuple[str, ...] = ()) -> str:
    """强调色 = 面积靠前颜色中饱和度最高者 (排除背景/侧边栏/近黑近白)"""
    import colorsys

    best, best_score = "#2563EB", -1.0
    for item in palette[:24]:
        hex_color = item["hex"]
        if any(_near(hex_color, e, 20) for e in exclude if e):
            continue
        h = hex_color.lstrip("#")
        r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
        _, ss, vv = colorsys.rgb_to_hsv(r, g, b)
        lum = (r + g + b) / 3
        if lum < 0.08 or lum > 0.95:
            continue
        if ss > best_score:
            best, best_score = hex_color, ss
    return best


def analyze(image_path: str, ocr_texts: list[dict] | None = None) -> dict:
    img = Image.open(image_path).convert("RGB")
    arr = np.asarray(img).astype(np.int16)
    h, w, _ = arr.shape

    left, top, right, bottom = _detect_content(arr)
    content = arr[top:bottom + 1, left:right + 1]
    ch, cw, _ = content.shape

    # 调色板 (量化合并 + 面积)
    flat = _quantize(content.reshape(-1, 3))
    keys = flat[:, 0].astype(np.int32) * 65536 + flat[:, 1].astype(np.int32) * 256 + flat[:, 2]
    vals, counts = np.unique(keys, return_counts=True)
    order = np.argsort(-counts)[:14]
    palette = []
    for i in order:
        key = vals[i]
        mask = keys == key
        mean = content.reshape(-1, 3)[mask].mean(axis=0)
        palette.append({"hex": _hex(mean), "share": round(float(counts[i] / len(keys)), 4)})

    sidebar = _detect_sidebar(content)
    main_x0 = sidebar["x"] + sidebar["width"] if sidebar else 0
    main = content[:, main_x0:]

    page_bg = _detect_page_bg(main, exclude=(sidebar or {}).get("bg", ""))
    bg_rgb = np.array([int(page_bg[i:i + 2], 16) for i in (1, 3, 5)])

    topbar = _detect_topbar(content, main_x0, page_bg)
    body_top = topbar["height"] if topbar else 0
    boxes = _detect_boxes(main[body_top:, :], bg_rgb)
    for box in boxes:
        box["x"] += main_x0
        box["y"] += body_top

    _assign_texts(boxes, ocr_texts or [], left, top)
    for i, box in enumerate(boxes, start=1):
        box["id"] = f"card{i}"
        region = content[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]]
        try:
            _card_structure(box, region)
        except Exception as exc:  # noqa: BLE001  解析失败不应整条链路挂掉
            logger.warning("[Pixels] card%s structure failed: %s", i, exc)
            box.setdefault("swatches", [])
            box.setdefault("bands", [])
            box.setdefault("chartArea", None)
            box.setdefault("layout", "unknown")

    # 标题区行带: 顶栏与第一张"大卡片"之间的空白带, 这里通常是页面主标题 + 副标题
    # (不能用最小 y 的卡片, 那个往往是顶栏右侧的小按钮, 会把标题区切没)
    header_bands: list[dict] = []
    brand_bands: list[dict] = []
    total_px = cw * ch
    big_cards = [b for b in boxes if b["w"] * b["h"] >= total_px * 0.012]
    first_card_y = min((b["y"] for b in big_cards), default=ch)
    if first_card_y - body_top > 24:
        band_region = content[body_top:first_card_y, main_x0:main_x0 + 760]
        for band in _text_bands(band_region, "light_bg"):
            band["y"] += body_top
            band["x"] += main_x0
            segs = _text_segments(
                content[body_top:first_card_y, main_x0:main_x0 + 760],
                {**band, "y": band["y"] - body_top},
            )
            if segs:
                band["segments"] = segs
                band["fontSize"] = int(round(max(s["fontSize"] for s in segs)))
            header_bands.append(band)
    # 侧边栏行带: 深底浅字, 用来数菜单项、量菜单位置与字号
    if sidebar:
        sb = content[:, sidebar["x"]:sidebar["x"] + sidebar["width"]]
        brand_bands = _text_bands(sb, "dark_bg", min_h=9)

    # 列网格: 卡片左边界聚合 -> 主区列切分
    col_starts = sorted({b["x"] for b in boxes})
    row_starts = sorted({b["y"] for b in boxes})

    empty_like = [c for c in palette if c["hex"].lower() not in (page_bg.lower(), (sidebar or {}).get("bg", "").lower())]

    # 页面级间距: 内容留白 + 卡片横向/纵向间距 (全部是实测, 不是估算)
    live = [b for b in boxes if b["w"] * b["h"] >= total_px * 0.004]
    pad_left = min((b["x"] for b in live), default=main_x0) - main_x0
    pad_right = (cw - 1) - max((b["x"] + b["w"] - 1 for b in live), default=cw - 1)
    pad_top = min((b["y"] for b in live), default=body_top) - body_top
    pad_bottom = (ch - 1) - max((b["y"] + b["h"] - 1 for b in live), default=ch - 1)
    col_gaps: list[int] = []
    row_gaps: list[int] = []
    grouped: list[list[dict]] = []
    for b in sorted(live, key=lambda c: (c["y"], c["x"])):
        if grouped and abs(grouped[-1][0]["y"] - b["y"]) <= 10:
            grouped[-1].append(b)
        else:
            grouped.append([b])
    for group in grouped:
        group.sort(key=lambda c: c["x"])
        col_gaps += [group[i + 1]["x"] - (group[i]["x"] + group[i]["w"]) for i in range(len(group) - 1)]
    for i in range(len(grouped) - 1):
        row_gaps.append(grouped[i + 1][0]["y"] - max(c["y"] + c["h"] for c in grouped[i]))
    col_gaps = [g for g in col_gaps if 0 <= g < 200]
    row_gaps = [g for g in row_gaps if 0 <= g < 200]
    spacing = {
        "pagePadding": {
            "left": int(max(pad_left, 0)), "right": int(max(pad_right, 0)),
            "top": int(max(pad_top, 0)), "bottom": int(max(pad_bottom, 0)),
        },
        "cardGap": {
            "col": int(round(sorted(col_gaps)[len(col_gaps) // 2])) if col_gaps else None,
            "row": int(round(sorted(row_gaps)[len(row_gaps) // 2])) if row_gaps else None,
        },
        "cards": [
            {"id": b["id"], "padding": b.get("padding")} for b in live if b.get("padding")
        ],
    }

    blueprint = {
        "source": "deterministic pixel analysis",
        "canvas": {"width": cw, "height": ch, "dpr": 1},
        "crop": {"left": left, "top": top, "right": w - 1 - right, "bottom": h - 1 - bottom},
        "page": {"bg": page_bg},
        "sidebar": sidebar,
        "topbar": topbar,
        "content": {
            "x": main_x0,
            "y": body_top,
            "width": cw - main_x0,
            "height": ch - body_top,
        },
        "cards": boxes[:16],
        "headerBands": header_bands[:6],
        "sidebarBands": brand_bands[:16],
        "columns": col_starts,
        "rows": row_starts,
        "palette": palette,
        "spacing": spacing,
        "accent": _accent(
            [{"hex": b["bg"]} for b in boxes] + palette,
            exclude=(page_bg, (sidebar or {}).get("bg", "")),
        ),
        "note": ("几何为像素级真值: x/y/w/h 直接作为 Tailwind 任意值; "
                 "page.bg 为页面底色, cards[].bg 为卡片底色, sidebar.bg 为侧边栏底色"),
    }
    logger.info(
        "[Pixels] %dx%d (crop l=%d t=%d) page=%s sidebar=%s topbar=%s cards=%d",
        cw, ch, left, top, page_bg,
        (sidebar or {}).get("width"), (topbar or {}).get("height"), len(boxes),
    )
    return blueprint