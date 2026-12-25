"""DeepSeek Flash 视觉设计稿解析器 (布局 / 颜色 / 文字 全部交给大模型识图)

主流程 (designParseNode) 不再调用 one-shot-ui MCP 与确定性像素解析:
  1) 整图 → DeepSeek Flash (VISION_MODEL=deepseek-flash) 解析页面级布局、色板、字体、卡片网格;
  2) 裁剪放大 → 每张卡片 / 侧边栏 / 顶栏 / 页头再分别调用 DeepSeek Flash 精确读取内部布局、颜色、文字、
     图表数据、表格行列、指标数值;
  3) 把大模型输出归一化为下游可用的 blueprint + vision + designSpec, 布局壳仍按大模型给出的几何精确生成。
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import tempfile
import uuid
from pathlib import Path

from PIL import Image

from .prompts.design_vision import (
    CARD_DETAIL_PROMPT,
    GLOBAL_DESIGN_PROMPT,
    HEADER_DETAIL_PROMPT,
    SIDEBAR_DETAIL_PROMPT,
    TOPBAR_DETAIL_PROMPT,
)
from .vision_analyzer import _data_url, _get_client, _model_name, _parse_json

logger = logging.getLogger("server.design_vision")

# 已验证存在且项目内常用的 lucide-vue-next 图标白名单 (未命中统一回退, 防止生成非法 import)
ALLOWED_ICONS = {
    "House", "LayoutDashboard", "BarChart3", "BarChart2", "LineChart", "PieChart", "Activity",
    "FileText", "Files", "Folder", "List", "Grid", "Menu", "Settings", "Users", "User", "UserPlus",
    "Bell", "Search", "Calendar", "Download", "Upload", "Plus", "RefreshCw", "Filter",
    "SlidersHorizontal", "MoreHorizontal", "MessageSquare", "ShoppingBag", "ShoppingCart",
    "Gamepad2", "Star", "Heart", "Image", "Music", "Video", "Mail", "Globe", "Sparkles",
    "Rocket", "CheckCircle2", "Check", "Clock", "TrendingUp", "TrendingDown", "DollarSign",
    "CreditCard", "Package", "Target", "Zap", "Eye", "Lock", "Pencil", "Trash2",
    "ArrowUpRight", "ArrowDownRight", "ChevronDown", "ChevronRight", "ChevronLeft",
    "LogOut", "X", "Circle", "Wallet", "MessageCircle", "Send", "Repeat", "Award",
    "Shield", "Layers", "Monitor", "Smartphone", "MapPin", "Phone", "Link", "ExternalLink",
}
_ICON_ALIASES = {
    "Home": "House", "BarChart": "BarChart3", "Chart": "BarChart3", "ChartLine": "Activity",
    "LineChart": "Activity", "Edit": "Pencil", "Trash": "Trash2", "CheckCircle": "CheckCircle2",
    "UserGroup": "Users", "Group": "Users", "Gear": "Settings", "MagnifyingGlass": "Search",
    "FilterAlt": "Filter", "ArrowRight": "ChevronRight", "ArrowLeft": "ChevronLeft",
}
_CSS_COLORS = {
    "white": "#FFFFFF", "black": "#000000", "transparent": "#FFFFFF", "red": "#EF4444",
    "blue": "#3B82F6", "green": "#22C55E", "gray": "#6B7280", "grey": "#6B7280",
    "purple": "#8B5CF6", "orange": "#F97316", "yellow": "#EAB308", "pink": "#EC4899",
}
_HEX_RE = re.compile(r"#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b")
_RGB_RE = re.compile(r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})")


def safe_icon(name, fallback: str = "Sparkles") -> str:
    raw = re.sub(r"[^A-Za-z0-9]", "", str(name or "")).strip()
    if not raw:
        return fallback
    raw = _ICON_ALIASES.get(raw, raw)
    if raw in ALLOWED_ICONS:
        return raw
    # 忽略大小写再匹配一次
    lowered = {k.lower(): k for k in ALLOWED_ICONS}
    return lowered.get(raw.lower(), fallback)


def safe_hex(value, default: str = "#FFFFFF") -> str:
    text = str(value or "").strip()
    if not text:
        return default
    hit = _HEX_RE.search(text)
    if hit:
        raw = hit.group(1)
        if len(raw) == 3:
            raw = "".join(ch * 2 for ch in raw)
        return "#" + raw.upper()
    rgb = _RGB_RE.search(text)
    if rgb:
        try:
            r, g, b = (max(0, min(255, int(x))) for x in rgb.groups())
            return f"#{r:02X}{g:02X}{b:02X}"
        except ValueError:
            pass
    low = text.lower()
    if low in _CSS_COLORS:
        return _CSS_COLORS[low]
    for word, hex_color in _CSS_COLORS.items():
        if word in low:
            return hex_color
    return default


def _num(value, default: float = 0.0) -> float:
    try:
        if isinstance(value, str):
            value = value.strip().rstrip("px%")
        number = float(value)
        if math.isnan(number) or math.isinf(number):
            return default
        return number
    except (TypeError, ValueError):
        return default


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _ratio(value, default: float = 0.0) -> float:
    number = _num(value, default)
    if number > 1.5:
        number = number / 100.0
    return _clamp(number, 0.0, 1.0)


def _hex_luminance(hex_color: str) -> float:
    h = (hex_color or "#FFFFFF").lstrip("#")
    try:
        r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return 1.0
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255


def _pick_accent(palette: list[dict], layout: dict, cards: list[dict]) -> str:
    for role in ("primary", "accent", "brand"):
        for item in palette:
            if str(item.get("role") or "").lower() == role and item.get("hex"):
                return safe_hex(item["hex"], "#3F4EEB")
    header = layout.get("header") or {}
    for btn in header.get("buttons") or []:
        if btn.get("primary") and btn.get("background"):
            return safe_hex(btn["background"], "#3F4EEB")
    sidebar = layout.get("sidebar") or {}
    for btn in (sidebar.get("nav") or []):
        if btn.get("selected") and btn.get("background"):
            return safe_hex(btn["background"], "#3F4EEB")
    for card in cards:
        for hex_color in card.get("colors") or []:
            color = safe_hex(hex_color, "")
            if color and color not in ("#FFFFFF", "#000000", "#F3F4F6", "#F4F5F7"):
                return color
    return "#3F4EEB"


# ==================== 视觉调用 ====================
async def _call_vision_json(image_path: Path, prompt: str, max_tokens: int = 4096) -> dict:
    def _sync() -> dict:
        resp = _get_client().chat.completions.create(
            model=_model_name(),
            messages=[{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": _data_url(image_path), "detail": "original"}},
                ],
            }],
            response_format={"type": "json_object"},
            max_tokens=max_tokens,
            temperature=0.1,
            # 关闭深度思考: 识图解析要的是快速、稳定、可复现的 JSON, 思考 token 会挤占输出配额
            extra_body={"thinking": {"type": "disabled"}},
        )
        text = resp.choices[0].message.content or ""
        usage = getattr(resp, "usage", None)
        logger.info(
            "[DesignVision] %s 返回 %d chars, tokens=%s, finish=%s",
            _model_name(), len(text), getattr(usage, "total_tokens", "-"),
            getattr(resp.choices[0], "finish_reason", "-"),
        )
        return _parse_json(text)

    return await asyncio.to_thread(_sync)


async def _call_with_retry(image_path: Path, prompt: str, max_tokens: int, label: str) -> dict:
    last_error: Exception | None = None
    for attempt in range(1, 3):
        try:
            return await _call_vision_json(image_path, prompt, max_tokens)
        except Exception as error:  # noqa: BLE001
            last_error = error
            logger.warning("[DesignVision] %s 第 %d 次解析失败: %s", label, attempt, error)
    raise RuntimeError(f"DeepSeek 视觉解析失败({label}): {last_error}")


def _crop_image(image_path: Path, box: tuple[int, int, int, int], label: str,
                max_long_edge: int = 1400) -> Path | None:
    """裁剪并适度放大局部区域, 让小字和细节在视觉模型中更清晰"""
    try:
        with Image.open(image_path) as img:
            rgb = img.convert("RGB")
            w, h = rgb.size
            left = max(0, min(box[0], w - 1))
            top = max(0, min(box[1], h - 1))
            right = max(left + 1, min(box[2], w))
            bottom = max(top + 1, min(box[3], h))
            if right - left < 12 or bottom - top < 12:
                return None
            sub = rgb.crop((left, top, right, bottom))
            edge = max(sub.width, sub.height)
            if edge < max_long_edge:
                scale = min(max_long_edge / edge, 2.6)
                if scale > 1.05:
                    sub = sub.resize(
                        (max(1, int(round(sub.width * scale))), max(1, int(round(sub.height * scale)))),
                        Image.LANCZOS,
                    )
            out = Path(tempfile.gettempdir()) / f"design_vision_{label}_{uuid.uuid4().hex[:8]}.png"
            sub.save(out)
            return out
    except Exception as error:  # noqa: BLE001
        logger.warning("[DesignVision] 裁剪 %s 失败: %s", label, error)
        return None


def _bbox_from(raw, W: int, H: int) -> tuple[int, int, int, int] | None:
    """解析模型返回的 bbox: 兼容 0~1 归一化与 px 两种写法, 返回 px (x,y,w,h)"""
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        vals = [_num(v) for v in raw]
        x, y, w, h = vals
        if w <= 0 or h <= 0:
            # 兼容 [x1, y1, x2, y2] 写法
            x1, y1, x2, y2 = vals
            x, y, w, h = x1, y1, x2 - x1, y2 - y1
        raw = {"x": x, "y": y, "w": w, "h": h}
    if not isinstance(raw, dict):
        return None
    x, y, w, h = _num(raw.get("x")), _num(raw.get("y")), _num(raw.get("w")), _num(raw.get("h"))
    if w <= 0 or h <= 0:
        return None
    # 模型偶尔不遵守归一化, 直接给了像素; 做一次温和兼容
    pixel_like = (w > 1.05 or h > 1.05 or x > 1.05 or y > 1.05)
    if pixel_like and w <= W * 1.05 and h <= H * 1.05:
        px_x, px_y, px_w, px_h = x, y, w, h
    else:
        px_x, px_y, px_w, px_h = x * W, y * H, w * W, h * H
    if px_w > W * 1.05 or px_h > H * 1.05:
        px_x, px_y, px_w, px_h = x * W, y * H, w * W, h * H
    px_x = int(round(_clamp(px_x, 0, W)))
    px_y = int(round(_clamp(px_y, 0, H)))
    px_w = int(round(_clamp(px_w, 20, W - px_x)))
    px_h = int(round(_clamp(px_h, 16, H - px_y)))
    return px_x, px_y, px_w, px_h


def _iou(a: dict, b: dict) -> float:
    ax2, ay2 = a["x"] + a["w"], a["y"] + a["h"]
    bx2, by2 = b["x"] + b["w"], b["y"] + b["h"]
    ix, iy = max(0, min(ax2, bx2) - max(a["x"], b["x"])), max(0, min(ay2, by2) - max(a["y"], b["y"]))
    inter = ix * iy
    if not inter:
        return 0.0
    union = a["w"] * a["h"] + b["w"] * b["h"] - inter
    return inter / union if union else 0.0


# ==================== 类型归一化 & 文本提取 ====================
def _norm_kind(value) -> str:
    text = str(value or "").strip().lower()
    if "metric" in text or "kpi" in text or "stat" in text or "指标" in text or "数据卡" in text:
        return "metric"
    if "chart" in text or "graph" in text or "图" in text:
        return "chart"
    if "table" in text or "表格" in text:
        return "table"
    if "list" in text or "activity" in text or "feed" in text or "列表" in text:
        return "list"
    if "button" in text or "按钮" in text:
        return "button"
    if "form" in text or "表单" in text:
        return "form"
    if "gallery" in text or "grid" in text or "gallery" in text:
        return "gallery"
    return "text"


def _collect_texts(value, out: list[str]) -> None:
    if isinstance(value, str):
        text = value.strip()
        if text:
            out.append(text)
    elif isinstance(value, list):
        for item in value:
            _collect_texts(item, out)
    elif isinstance(value, dict):
        for key in ("text", "label", "value", "delta", "deltaNote", "title", "subtitle", "name",
                    "control", "badge", "axisUnit", "centerValue", "centerLabel", "footer", "action", "time"):
            if key in value:
                _collect_texts(value[key], out)


def _dedupe_strings(items: list) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


# ==================== 规范化各项 JSON ====================
def _normalize_palette(raw_palette) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for item in raw_palette or []:
        if isinstance(item, str):
            color, role, usage = safe_hex(item, ""), "", ""
        elif isinstance(item, dict):
            color = safe_hex(item.get("hex") or item.get("color"), "")
            role = str(item.get("role") or "").strip()
            usage = str(item.get("usage") or "").strip()
        else:
            continue
        if color and color not in seen:
            seen.add(color)
            out.append({"hex": color, "role": role, "usage": usage})
    return out[:12]


def _normalize_cards_global(raw_cards, W: int, H: int, sidebar_w: int, topbar_h: int) -> list[dict]:
    cards: list[dict] = []
    for index, raw in enumerate(raw_cards or []):
        if not isinstance(raw, dict):
            continue
        box = _bbox_from(raw.get("bbox") or raw, W, H)
        if not box:
            continue
        x, y, w, h = box
        if w < 36 or h < 28 or (w * h) < W * H * 0.0018:
            continue
        center_x = x + w / 2
        # 排除被误认成卡片的侧边栏/顶栏内部元素
        if sidebar_w and center_x < sidebar_w * 0.98:
            continue
        if topbar_h and y + h <= topbar_h + 4:
            continue
        raw_texts: list[str] = []
        _collect_texts(raw.get("texts") if isinstance(raw.get("texts"), list) else [], raw_texts)
        card = {
            "x": x, "y": y, "w": w, "h": h,
            "kind": _norm_kind(raw.get("kind")),
            "background": safe_hex(raw.get("background") or raw.get("bg"), "#FFFFFF"),
            "borderRadius": int(_clamp(_num(raw.get("borderRadius"), 16), 0, 48)),
            "title": str(raw.get("title") or "").strip(),
            "summary": str(raw.get("summary") or "").strip(),
            "texts": _dedupe_strings(raw_texts),
            "colors": [safe_hex(c, "") for c in (raw.get("colors") or []) if safe_hex(c, "")],
            "_order": index,
        }
        if any(_iou(card, existing) > 0.72 for existing in cards):
            continue
        cards.append(card)
    cards.sort(key=lambda c: (c["y"], c["x"]))
    return cards[:16]


def _normalize_card_spec(raw: dict, fallback: dict) -> dict:
    """清洗 DeepSeek 单卡解析 JSON, 保证所有下游字段类型安全"""
    src = raw if isinstance(raw, dict) else {}
    spec: dict = {}

    kind = _norm_kind(src.get("kind") or fallback.get("kind"))
    spec["kind"] = kind
    spec["layout"] = str(src.get("layout") or fallback.get("summary") or "").strip()
    spec["title"] = str(src.get("title") or fallback.get("title") or "").strip()
    spec["background"] = safe_hex(src.get("background"), fallback.get("background") or "#FFFFFF")
    spec["borderRadius"] = int(_clamp(_num(src.get("borderRadius"), fallback.get("borderRadius", 16)), 0, 48))
    spec["padding"] = int(_clamp(_num(src.get("padding"), 24), 0, 96))
    spec["notes"] = str(src.get("notes") or "").strip()

    colors: list[dict] = []
    for item in src.get("colors") or []:
        if isinstance(item, dict):
            color = safe_hex(item.get("hex") or item.get("color"), "")
            if color:
                colors.append({"hex": color, "usage": str(item.get("usage") or "").strip()})
        else:
            color = safe_hex(item, "")
            if color:
                colors.append({"hex": color, "usage": ""})
    spec["colors"] = colors[:10]

    # metrics
    metrics: list[dict] = []
    for item in src.get("metrics") or []:
        if not isinstance(item, dict):
            continue
        metrics.append({
            "label": str(item.get("label") or "").strip(),
            "value": str(item.get("value") or "").strip(),
            "delta": str(item.get("delta") or "").strip(),
            "deltaNote": str(item.get("deltaNote") or "").strip(),
            "icon": safe_icon(item.get("icon"), "Sparkles"),
            "iconBg": safe_hex(item.get("iconBg"), "#3F4EEB"),
            "iconColor": safe_hex(item.get("iconColor"), "#FFFFFF"),
            "valueSize": int(_clamp(_num(item.get("valueSize"), 30), 16, 64)),
            "deltaColor": safe_hex(item.get("deltaColor"), "#16A34A"),
        })
    if metrics:
        spec["metrics"] = metrics

    # chart
    raw_chart = src.get("chart")
    if isinstance(raw_chart, dict) and raw_chart.get("type") not in (None, "", "none"):
        chart: dict = {
            "type": str(raw_chart.get("type") or "line").lower().strip(),
            "title": str(raw_chart.get("title") or "").strip(),
            "control": str(raw_chart.get("control") or "").strip(),
            "badge": str(raw_chart.get("badge") or "").strip(),
            "axisUnit": str(raw_chart.get("axisUnit") or "").strip(),
            "axisY": [str(x).strip() for x in (raw_chart.get("axisY") or []) if str(x).strip()][:10],
            "axisX": [str(x).strip() for x in (raw_chart.get("axisX") or []) if str(x).strip()][:16],
            "legend": [
                {"name": str(x.get("name") or "").strip(), "color": safe_hex(x.get("color"), "#3F4EEB")}
                for x in (raw_chart.get("legend") or []) if isinstance(x, dict)
            ][:10],
            "series": [
                {
                    "name": str(x.get("name") or "").strip(),
                    "color": safe_hex(x.get("color"), "#3F4EEB"),
                    "data": [_num(v, 0.0) for v in (x.get("data") or [])][:20],
                }
                for x in (raw_chart.get("series") or []) if isinstance(x, dict)
            ][:6],
            "highlights": [
                {"label": str(x.get("label") or "").strip(), "value": str(x.get("value") or "").strip(),
                 "index": int(_clamp(_num(x.get("index"), 0), 0, 19))}
                for x in (raw_chart.get("highlights") or []) if isinstance(x, dict)
            ][:4],
        }
        donut_raw = raw_chart.get("donut")
        if isinstance(donut_raw, dict):
            chart["donut"] = {
                "centerValue": str(donut_raw.get("centerValue") or "").strip(),
                "centerLabel": str(donut_raw.get("centerLabel") or "").strip(),
                "segments": [
                    {
                        "name": str(x.get("name") or "").strip(),
                        "value": _num(x.get("value"), 0.0),
                        "color": safe_hex(x.get("color"), "#3F4EEB"),
                    }
                    for x in (donut_raw.get("segments") or []) if isinstance(x, dict)
                ][:10],
            }
        spec["chart"] = chart

    # table
    raw_table = src.get("table")
    if isinstance(raw_table, dict) and (raw_table.get("headers") or raw_table.get("rows")):
        headers = [str(x or "").strip() for x in (raw_table.get("headers") or [])][:10]
        rows = []
        for row in raw_table.get("rows") or []:
            if isinstance(row, list):
                cells = [str(c or "").strip() for c in row][:len(headers) or 10]
                if headers and len(cells) < len(headers):
                    cells += [""] * (len(headers) - len(cells))
                if any(cells):
                    rows.append(cells)
        spec["table"] = {
            "title": str(raw_table.get("title") or "").strip(),
            "action": str(raw_table.get("action") or "").strip(),
            "headers": headers,
            "rows": rows[:20],
            "footer": str(raw_table.get("footer") or "").strip(),
        }

    # list
    raw_list = src.get("list")
    if isinstance(raw_list, dict) and raw_list.get("items"):
        list_items = []
        for it in raw_list.get("items") or []:
            if not isinstance(it, dict):
                continue
            title = str(it.get("title") or "").strip()
            subtitle = str(it.get("subtitle") or "").strip()
            time_text = str(it.get("time") or "").strip()
            if not (title or subtitle or time_text):
                continue  # 截图底部被裁切的空行, 直接丢弃
            list_items.append({
                "title": title,
                "subtitle": subtitle,
                "time": time_text,
                "icon": safe_icon(it.get("icon"), "Sparkles"),
                "iconBg": safe_hex(it.get("iconBg"), "#3F4EEB"),
            })
        if list_items:
            spec["list"] = {
                "title": str(raw_list.get("title") or "").strip(),
                "action": str(raw_list.get("action") or "").strip(),
                "items": list_items[:12],
            }

    # texts
    texts: list[dict] = []
    for item in src.get("texts") or []:
        if isinstance(item, str):
            if item.strip():
                texts.append({"text": item.strip()})
        elif isinstance(item, dict) and str(item.get("text") or "").strip():
            texts.append({
                "text": str(item.get("text")).strip(),
                "role": str(item.get("role") or "").strip(),
                "fontSize": int(_clamp(_num(item.get("fontSize"), 15), 9, 72)),
                "fontWeight": int(_clamp(_num(item.get("fontWeight"), 500), 100, 900)),
                "color": safe_hex(item.get("color"), "#121522"),
            })
    spec["texts"] = texts[:40]

    # elements
    elements: list[dict] = []
    for item in src.get("elements") or []:
        if not isinstance(item, dict):
            continue
        el: dict = {
            "type": str(item.get("type") or "text").strip().lower(),
            "text": str(item.get("text") or "").strip(),
        }
        for key in ("x", "y", "w", "h"):
            el[key] = round(_ratio(item.get(key), 0.0), 3)
        for key in ("fontSize", "fontWeight", "borderRadius"):
            if item.get(key) is not None:
                el[key] = int(_clamp(_num(item.get(key), 0), 0, 900))
        if item.get("color"):
            el["color"] = safe_hex(item["color"], "#121522")
        if item.get("background"):
            el["background"] = safe_hex(item["background"], "#FFFFFF")
        if item.get("borderColor"):
            el["borderColor"] = safe_hex(item["borderColor"], "#E5E7EB")
        if item.get("align"):
            el["align"] = str(item.get("align")).strip().lower()
        if item.get("icon"):
            el["icon"] = safe_icon(item["icon"], "Sparkles")
        elements.append(el)
    spec["elements"] = elements[:40]

    # 所有文字 (用于文案校验 / 兼容旧字段)
    all_texts: list[str] = []
    if fallback.get("texts"):
        all_texts.extend(fallback["texts"])
    _collect_texts(spec.get("texts"), all_texts)
    _collect_texts(spec.get("metrics"), all_texts)
    _collect_texts(spec.get("chart"), all_texts)
    _collect_texts(spec.get("table"), all_texts)
    _collect_texts(spec.get("list"), all_texts)
    _collect_texts(spec.get("elements"), all_texts)
    spec["allTexts"] = _dedupe_strings(all_texts)
    return spec


def _normalize_sidebar(raw: dict, fallback: dict) -> dict:
    src = raw if isinstance(raw, dict) else {}
    base = fallback if isinstance(fallback, dict) else {}
    nav_raw = src.get("nav") or base.get("nav") or []
    nav: list[dict] = []
    for index, item in enumerate(nav_raw):
        if isinstance(item, str):
            nav.append({"label": item.strip(), "selected": index == 0, "icon": ""})
        elif isinstance(item, dict) and str(item.get("label") or "").strip():
            nav.append({
                "label": str(item.get("label")).strip(),
                "selected": bool(item.get("selected")),
                "icon": safe_icon(item.get("icon"), ["LayoutDashboard", "Folder", "FileText", "Settings"][index % 4]),
            })
    if nav and not any(n["selected"] for n in nav):
        nav[0]["selected"] = True
    brand_raw = src.get("brand") or base.get("brand") or {}
    upgrade_raw = src.get("upgrade") or base.get("upgrade") or {}
    brand = {
        "name": str(brand_raw.get("name") or "").strip(),
        "tagline": str(brand_raw.get("tagline") or "").strip(),
        "logoIcon": safe_icon(brand_raw.get("logoIcon") or brand_raw.get("icon"), "Sparkles"),
        "logoBg": safe_hex(brand_raw.get("logoBg") or brand_raw.get("logoBackground"), "#3F4EEB"),
        "logoColor": safe_hex(brand_raw.get("logoColor"), "#FFFFFF"),
    }
    upgrade = {
        "present": bool(upgrade_raw.get("present", bool(upgrade_raw.get("title") or upgrade_raw.get("cta")))),
        "title": str(upgrade_raw.get("title") or "").strip(),
        "desc": str(upgrade_raw.get("desc") or "").strip(),
        "cta": str(upgrade_raw.get("cta") or "").strip(),
        "background": safe_hex(upgrade_raw.get("background"), "#1C2040"),
        "borderColor": safe_hex(upgrade_raw.get("borderColor"), ""),
        "accentColor": safe_hex(upgrade_raw.get("accentColor"), ""),
        "icon": safe_icon(upgrade_raw.get("icon"), "Rocket"),
    }
    background = safe_hex(src.get("background") or base.get("background"), "#121530")
    on_dark = _hex_luminance(background) < 0.5
    return {
        "background": background,
        "textColor": safe_hex(src.get("textColor"), "#FFFFFF" if on_dark else "#121530"),
        "mutedTextColor": safe_hex(src.get("mutedTextColor"), "#8A8FA8" if on_dark else "#6B7280"),
        "activeBackground": safe_hex(src.get("activeBackground"), "#3F4EEB"),
        "navItemHeight": int(_clamp(_num(src.get("navItemHeight"), 46), 32, 80)),
        "navGap": int(_clamp(_num(src.get("navGap"), 12), 0, 40)),
        "brand": brand,
        "nav": nav[:14],
        "upgrade": upgrade,
        "brandTaglineColor": "#8A8FA8" if on_dark else "#6B7280",
        "brandNameColor": "#FFFFFF" if on_dark else "#121530",
    }


def _normalize_topbar(raw: dict, fallback: dict) -> dict:
    src = raw if isinstance(raw, dict) else {}
    base = fallback if isinstance(fallback, dict) else {}
    background = safe_hex(src.get("background") or base.get("background"), "#FFFFFF")
    return {
        "background": background,
        "searchPlaceholder": str(src.get("searchPlaceholder") or base.get("searchPlaceholder") or "").strip(),
        "userName": str(src.get("userName") or base.get("userName") or "").strip(),
        "userRole": str(src.get("userRole") or base.get("userRole") or "").strip(),
        "userNameColor": safe_hex(src.get("userNameColor"), "#121522"),
        "userRoleColor": safe_hex(src.get("userRoleColor"), "#8A8F9E"),
        "avatarColor": safe_hex(src.get("avatarColor"), "#3F4EEB"),
        "searchIcon": safe_icon(src.get("searchIcon"), "Search"),
        "hasNotification": bool(src.get("hasNotification", True)),
        "notificationColor": safe_hex(src.get("notificationColor"), "#EF4444"),
        "extraTexts": _dedupe_strings(src.get("extraTexts") or []),
    }


def _normalize_header(raw: dict, fallback: dict, crop_box: tuple[int, int, int, int]) -> dict:
    src = raw if isinstance(raw, dict) else {}
    base = fallback if isinstance(fallback, dict) else {}
    cx, cy, cw, ch = crop_box
    buttons_raw = src.get("buttons") if "buttons" in src else (base.get("buttons") or [])
    buttons: list[dict] = []
    for index, btn in enumerate(buttons_raw or []):
        if not isinstance(btn, dict):
            continue
        box = btn.get("box") if isinstance(btn.get("box"), dict) else None
        if box:
            bx = cx + _ratio(box.get("x")) * cw
            by = cy + _ratio(box.get("y")) * ch
            bw = max(56.0, _ratio(box.get("w")) * cw)
            bh = max(32.0, _ratio(box.get("h")) * ch)
        else:
            bw, bh, bx, by = 0.0, 0.0, 0.0, 0.0
        background = safe_hex(btn.get("background"), "#FFFFFF")
        primary = btn.get("primary")
        if not isinstance(primary, bool):
            primary = _hex_luminance(background) < 0.82 and background.upper() not in ("#FFFFFF", "#F9FAFB", "#F8FAFC")
        buttons.append({
            "text": str(btn.get("text") or "").strip(),
            "primary": primary,
            "background": background,
            "textColor": safe_hex(btn.get("textColor"), "#FFFFFF" if primary else "#121530"),
            "borderColor": safe_hex(btn.get("borderColor"), "" if primary else "#E5E7EB"),
            "borderRadius": int(_clamp(_num(btn.get("borderRadius"), 12), 4, 24)),
            "icon": safe_icon(btn.get("icon") or btn.get("text"), "ChevronRight"),
            "x": int(round(bx)), "y": int(round(by)),
            "w": int(round(bw)), "h": int(round(bh)),
        })
    title = str(src.get("title") or base.get("title") or "").strip()
    subtitle = str(src.get("subtitle") or base.get("subtitle") or "").strip()
    title_color = safe_hex(src.get("titleColor") or base.get("titleColor"), "#121522")
    subtitle_color = safe_hex(src.get("subtitleColor") or base.get("subtitleColor"), "#7A8194")
    return {
        "present": bool(title or subtitle or buttons),
        "title": title,
        "subtitle": subtitle,
        "titleColor": title_color,
        "subtitleColor": subtitle_color,
        "titleSize": int(_clamp(_num(src.get("titleSize") or base.get("titleSize"), 32), 18, 64)),
        "subtitleSize": int(_clamp(_num(src.get("subtitleSize") or base.get("subtitleSize"), 15), 10, 28)),
        "titleWeight": int(_clamp(_num(src.get("titleWeight"), 700), 400, 800)),
        "buttons": buttons[:4],
    }


# ==================== 组装 blueprint / vision ====================
def _region_from_spec(card: dict) -> dict:
    """将 DeepSeek 卡片 spec 映射为旧 vision.regions 字段 (供 _card_text_desc 与布局壳使用)"""
    spec = card.get("spec") or {}
    kind = spec.get("kind") or card.get("kind") or "text"
    if kind == "metric":
        metric = (spec.get("metrics") or [{}])[0]
        return {
            "role": "metric",
            "title": metric.get("label") or spec.get("title") or "",
            "value": metric.get("value") or "",
            "delta": metric.get("delta") or "",
            "deltaNote": metric.get("deltaNote") or "",
            "footnote": "",
        }
    if kind == "chart":
        chart = spec.get("chart") or {}
        ctype = str(chart.get("type") or "line").lower()
        is_donut = ctype in ("donut", "pie", "doughnut", "ring")
        legend = [x.get("name") for x in chart.get("legend") or [] if x.get("name")]
        out = {
            "role": "chart",
            "chartType": "donut" if is_donut else "line",
            "title": chart.get("title") or spec.get("title") or "",
            "control": chart.get("control") or "",
            "badge": chart.get("badge") or "",
            "footnote": "",
        }
        if is_donut:
            donut = chart.get("donut") or {}
            segs = donut.get("segments") or []
            out["centerValue"] = donut.get("centerValue") or ""
            out["centerLabel"] = donut.get("centerLabel") or ""
            out["legend"] = legend or [
                f"{s.get('name') or ''} {int(_num(s.get('value'), 0))}%" for s in segs
            ]
        else:
            axis_y = chart.get("axisY") or []
            out["axisTop"] = axis_y[0] if axis_y else ""
            out["axisBottom"] = axis_y[-1] if len(axis_y) > 1 else ""
            out["legend"] = legend
            highlights = []
            for hi in chart.get("highlights") or []:
                if hi.get("label"):
                    highlights.append(str(hi["label"]))
                if hi.get("value"):
                    highlights.append(str(hi["value"]))
            out["highlights"] = highlights
        return out
    if kind == "table":
        table = spec.get("table") or {}
        return {
            "role": "table",
            "title": table.get("title") or spec.get("title") or "",
            "action": table.get("action") or "",
            "headers": table.get("headers") or [],
            "rows": table.get("rows") or [],
            "footer": table.get("footer") or "",
        }
    if kind == "list":
        lst = spec.get("list") or {}
        items = [
            {"title": it.get("title") or "", "subtitle": it.get("subtitle") or "", "time": it.get("time") or ""}
            for it in (lst.get("items") or [])
        ]
        return {
            "role": "list",
            "title": lst.get("title") or spec.get("title") or "",
            "action": lst.get("action") or "",
            "items": items,
        }
    if kind == "button":
        text = " ".join(t.get("text") or "" for t in (spec.get("texts") or []) if t.get("text")).strip()
        return {"role": "button", "text": text[:40]}
    lines = [
        str(t.get("text") or "").strip() for t in (spec.get("texts") or [])
        if isinstance(t, dict) and str(t.get("text") or "").strip()
    ]
    return {"role": "text", "title": spec.get("title") or "", "lines": lines[:16]}


def _build_blueprint(
    W: int, H: int, layout: dict, palette: list[dict], typography: dict, cards: list[dict],
    sidebar: dict, topbar: dict, header: dict,
) -> tuple[dict, dict]:
    has_sidebar = bool(sidebar.get("present", False)) and not (
        sidebar.get("widthRatio") is None and not sidebar.get("background")
    )
    sb_w = 0
    if has_sidebar:
        ratio = _ratio(sidebar.get("widthRatio"), 0.17)
        sb_w = int(round(_clamp(ratio * W, 140, W * 0.32)))
    has_topbar = bool(topbar.get("present", False))
    top_h = 0
    if has_topbar:
        top_h = int(round(_clamp(_ratio(topbar.get("heightRatio"), 0.07) * H, 44, H * 0.2)))
    main_x = sb_w
    main_w = max(1, W - sb_w)

    # 页头位置: 优先使用大模型给出的 bbox, 没有则按顶栏下方留白推算
    header_px: dict = {}
    if header and header.get("present"):
        raw_box = header.get("bboxRaw")
        if isinstance(raw_box, (tuple, list)) and len(raw_box) == 4:
            hx, hy, hw, hh = (int(round(_num(v))) for v in raw_box)
        else:
            hbox = _bbox_from(raw_box, W, H)
            if hbox:
                hx, hy, hw, hh = hbox
            else:
                hx = main_x + int(round(main_w * 0.02))
                hy = top_h + int(round(H * 0.025))
                hw = main_w - int(round(main_w * 0.04))
                hh = int(round(max(56, header.get("titleSize", 32) * 1.9)))
        title_sz = _num(header.get("titleSize"), 32) or 32
        sub_sz = _num(header.get("subtitleSize"), 15) or 15
        needed_h = title_sz * 1.32 + ((10 + sub_sz * 1.45) if header.get("subtitle") else 0)
        btn_h = max([_num(b.get("h"), 0) for b in (header.get("buttons") or [])] or [0])
        hh = int(round(max(hh, needed_h, btn_h, 64)))
        hh = int(min(hh, max(64, H - hy)))
        header_px = {**header, "x": hx, "y": hy, "w": hw, "h": hh}

    page_bg = safe_hex((layout.get("page") or {}).get("background"), "#F3F4F6")
    accent = _pick_accent(palette, layout, cards)

    legacy_cards: list[dict] = []
    for index, card in enumerate(cards, start=1):
        cid = f"card{index}"
        card["id"] = cid
        region = _region_from_spec(card)
        card["vision"] = region
        card["bg"] = card.get("background") or "#FFFFFF"
        card["layout"] = card.get("kind") or "text"
        card["padding"] = int((card.get("spec") or {}).get("padding") or 24)
        legacy_cards.append({
            "id": cid,
            "x": card["x"], "y": card["y"], "w": card["w"], "h": card["h"],
            "bg": card["bg"],
            "solid": 1,
            "shape": "wide" if card["w"] > card["h"] * 2.2 else ("square" if 0.6 < card["w"] / max(card["h"], 1) < 1.7 else "tall"),
            "layout": card["layout"],
            "borderRadius": card.get("borderRadius", 16),
            "padding": card["padding"],
            "vision": region,
            "spec": card.get("spec") or {},
            "colors": card.get("colors") or [],
            "texts": [{"t": text, "size": 14} for text in ((card.get("spec") or {}).get("allTexts") or card.get("texts") or [])[:12]],
        })

    header_buttons = header_px.get("buttons") or []
    # 页头按钮未给 bbox 时按右对齐推算位置(仅用于布局信息, 页面壳直接按 flex 排布)
    cursor_right = (header_px.get("x", main_x) + header_px.get("w", main_w)) if header_px else main_x + main_w
    for btn in reversed(header_buttons):
        if not btn.get("w") or not btn.get("h"):
            text_w = len(btn.get("text") or "") * 16
            btn["w"] = int(max(96, min(220, text_w + 56)))
            btn["h"] = int(max(40, min(64, (header_px.get("h") or 64) - 12)))
        if not btn.get("x"):
            btn["x"] = int(max(main_x + 12, cursor_right - btn["w"]))
        if not btn.get("y"):
            base_y = header_px.get("y", top_h + 20)
            btn["y"] = int(base_y + max(0, ((header_px.get("h") or btn["h"]) - btn["h"]) / 2))
        cursor_right = min(cursor_right, btn["x"]) - 12

    blueprint: dict = {
        "source": f"DeepSeek Flash 视觉设计稿解析 ({_model_name()})",
        "canvas": {"width": W, "height": H, "dpr": 1},
        "crop": {"left": 0, "top": 0, "right": 0, "bottom": 0},
        "page": {"bg": page_bg},
        "sidebar": {"x": 0, "width": sb_w, "bg": sidebar.get("background") or "#121530"} if has_sidebar else None,
        "topbar": {"height": top_h, "bg": topbar.get("background") or "#FFFFFF"} if has_topbar else None,
        "content": {"x": main_x, "y": top_h, "width": main_w, "height": max(1, H - top_h)},
        "cards": legacy_cards,
        "header": header_px or None,
        "headerBands": [],
        "sidebarBands": [],
        "palette": palette,
        "typography": typography,
        "spacing": {
            "pagePadding": {
                "left": int(round(min((c["x"] for c in legacy_cards), default=header_px.get("x", main_x + 24)) - main_x)),
                "right": int(round(max(0, main_x + main_w - max(
                    [c["x"] + c["w"] for c in legacy_cards] + [header_px.get("x", 0) + header_px.get("w", 0)]
                )))),
            },
            "cardGap": {},
        },
        "accent": accent,
        "sidebarMeta": sidebar if has_sidebar else None,
        "topbarMeta": topbar if has_topbar else None,
        "typographyMeta": typography,
        "note": "几何/颜色/文字均来自 DeepSeek Flash 视觉解析, 所有 px 与 hex 为唯一还原依据",
    }

    vision: dict = {
        "_model": _model_name(),
        "brand": sidebar.get("brand") or {},
        "nav": sidebar.get("nav") or [],
        "upgrade": sidebar.get("upgrade") or {},
        "topbar": {
            "searchPlaceholder": topbar.get("searchPlaceholder") or "",
            "userName": topbar.get("userName") or "",
            "userRole": topbar.get("userRole") or "",
        },
        "pageTitle": header_px.get("title") or "",
        "pageSubtitle": header_px.get("subtitle") or "",
        "header": header_px or None,
        "regions": {c["id"]: c.get("vision") or {} for c in legacy_cards},
        "cards": [
            {
                "id": c["id"], "kind": c.get("kind"), "title": (c.get("spec") or {}).get("title") or c.get("title"),
                "background": c.get("bg"), "spec": c.get("spec") or {},
            }
            for c in legacy_cards
        ],
    }
    return blueprint, vision


# ==================== 主入口 ====================
async def parse_design_with_vision(image_paths: list[str], user_request: str = "") -> dict:
    """DeepSeek Flash 全量识图解析设计稿: 返回含 blueprint / vision / designSpec 的设计 IR"""
    if not image_paths:
        raise ValueError("设计稿流程需要至少一张图片")
    primary = Path(image_paths[0])
    if not primary.is_file():
        raise FileNotFoundError(f"设计稿图片不存在: {primary}")
    with Image.open(primary) as img:
        W, H = img.size
    logger.info("[DesignVision] 开始 DeepSeek Flash 识图解析: %s (%dx%d)", primary.name, W, H)

    # ---------- 阶段 1: 整图解析页面级布局/色板/字体/卡片清单 ----------
    global_prompt = GLOBAL_DESIGN_PROMPT.replace("<<W>>", str(W)).replace("<<H>>", str(H))
    if user_request:
        global_prompt += f"\n用户补充需求: {user_request[:300]}"
    global_spec = await _call_with_retry(primary, global_prompt, max_tokens=6144, label="整图布局")
    raw_layout = global_spec.get("layout") if isinstance(global_spec.get("layout"), dict) else {}
    layout: dict = {
        "type": str(raw_layout.get("type") or "other").strip(),
        "sidebar": raw_layout.get("sidebar") if isinstance(raw_layout.get("sidebar"), dict) else {"present": False},
        "topbar": raw_layout.get("topbar") if isinstance(raw_layout.get("topbar"), dict) else {"present": False},
        "header": {**(raw_layout.get("header") if isinstance(raw_layout.get("header"), dict) else {}),
                   "bboxRaw": (raw_layout.get("header") or {}).get("bbox") if isinstance(raw_layout.get("header"), dict) else None},
        "content": raw_layout.get("content") if isinstance(raw_layout.get("content"), dict) else {},
    }
    if "page" in global_spec and isinstance(global_spec.get("page"), dict):
        layout["page"] = global_spec["page"]
    palette = _normalize_palette(global_spec.get("palette"))
    typography = global_spec.get("typography") if isinstance(global_spec.get("typography"), dict) else {}
    page_bg = safe_hex((global_spec.get("page") or {}).get("background"), "#F3F4F6")

    sidebar_global = layout.get("sidebar") or {}
    topbar_global = layout.get("topbar") or {}
    sidebar_present = bool(sidebar_global.get("present", False))
    topbar_present = bool(topbar_global.get("present", False))
    sb_w = int(round(_clamp(_ratio(sidebar_global.get("widthRatio"), 0.17) * W, 140, W * 0.32))) if sidebar_present else 0
    top_h = int(round(_clamp(_ratio(topbar_global.get("heightRatio"), 0.07) * H, 44, H * 0.2))) if topbar_present else 0

    cards = _normalize_cards_global(global_spec.get("cards"), W, H, sb_w, top_h)
    if not cards:
        # 极端情况: 模型没给出卡片, 退化为整个主内容区作为一张文本卡, 避免空白
        cards = [{
            "x": sb_w + int((W - sb_w) * 0.03), "y": top_h + int(H * 0.04),
            "w": int((W - sb_w) * 0.94), "h": int(H * 0.7),
            "kind": "text", "background": page_bg, "borderRadius": 16,
            "title": "", "summary": "主内容区", "texts": [], "colors": [], "_order": 0,
        }]
        logger.warning("[DesignVision] 整图未解析出卡片, 使用整块主内容区兜底")

    # 预分配卡片 id: 阶段 2 裁剪解析与后续 _build_blueprint 都依赖 id 与 bbox
    for _idx, _card in enumerate(cards, start=1):
        _card["id"] = f"card{_idx}"

    # ---------- 阶段 2: 裁剪放大, 逐卡片/侧栏/顶栏/页头精确解析 ----------
    sem = asyncio.Semaphore(4)
    temp_files: list[Path] = []

    async def _card_detail(card: dict) -> dict:
        async with sem:
            try:
                box = (card["x"], card["y"], card["x"] + card["w"], card["y"] + card["h"])
                tmp = await asyncio.to_thread(_crop_image, primary, box, card["id"])
                if tmp is None:
                    return {}
                temp_files.append(tmp)
                prompt = (CARD_DETAIL_PROMPT
                          .replace("<<TITLE>>", card.get("title") or card.get("summary") or card["id"])
                          .replace("<<KIND>>", card.get("kind") or "text"))
                return await _call_with_retry(tmp, prompt, max_tokens=4096, label=f"卡片{card['id']}")
            except Exception as error:  # noqa: BLE001
                logger.warning("[DesignVision] 卡片 %s 精细解析失败, 使用整图摘要兜底: %s", card.get("id"), error)
                return {}

    async def _sidebar_detail() -> dict:
        if not sidebar_present:
            return {}
        async with sem:
            tmp = await asyncio.to_thread(_crop_image, primary, (0, 0, sb_w, H), "sidebar")
            if tmp is None:
                return {}
            temp_files.append(tmp)
            try:
                return await _call_with_retry(tmp, SIDEBAR_DETAIL_PROMPT, max_tokens=4096, label="侧边栏")
            except Exception as error:  # noqa: BLE001
                logger.warning("[DesignVision] 侧边栏精细解析失败, 使用整图结果: %s", error)
                return {}

    async def _topbar_detail() -> dict:
        if not topbar_present:
            return {}
        async with sem:
            tmp = await asyncio.to_thread(_crop_image, primary, (sb_w, 0, W, top_h), "topbar")
            if tmp is None:
                return {}
            temp_files.append(tmp)
            try:
                return await _call_with_retry(tmp, TOPBAR_DETAIL_PROMPT, max_tokens=2048, label="顶栏")
            except Exception as error:  # noqa: BLE001
                logger.warning("[DesignVision] 顶栏精细解析失败, 使用整图结果: %s", error)
                return {}

    header_spec_global = layout.get("header") or {}
    hbox = _bbox_from(header_spec_global.get("bboxRaw"), W, H)
    if header_spec_global.get("present") and not hbox:
        hbox = (sb_w + int((W - sb_w) * 0.02), top_h + int(H * 0.025), W - sb_w - int((W - sb_w) * 0.04), int(max(64, _num(header_spec_global.get("titleSize"), 32) * 1.9)))
    if hbox:
        hx, hy, hw, hh = hbox
        # 页头 bbox 只裁剪其实际文字+按钮区域, 太高的话限制在合理高度
        hb = (hx, hy, hx + hw, hy + hh)
    else:
        hb = None

    async def _header_detail() -> dict:
        if not hb:
            return {}
        async with sem:
            tmp = await asyncio.to_thread(_crop_image, primary, hb, "header")
            if tmp is None:
                return {}
            temp_files.append(tmp)
            try:
                return await _call_with_retry(tmp, HEADER_DETAIL_PROMPT, max_tokens=2048, label="页头")
            except Exception as error:  # noqa: BLE001
                logger.warning("[DesignVision] 页头精细解析失败, 使用整图结果: %s", error)
                return {}

    detail_results = await asyncio.gather(
        _sidebar_detail(), _topbar_detail(), _header_detail(),
        *[_card_detail(card) for card in cards],
        return_exceptions=True,
    )
    for tmp in temp_files:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass

    sidebar_raw, topbar_raw, header_raw = detail_results[0], detail_results[1], detail_results[2]
    card_results = detail_results[3:]
    if not isinstance(sidebar_raw, dict):
        sidebar_raw = {}
    if not isinstance(topbar_raw, dict):
        topbar_raw = {}
    if not isinstance(header_raw, dict):
        header_raw = {}
    # 注意: _crop_image 用 (left, top, right, bottom), 而 _normalize_header 的 box 归一化需要 (x, y, w, h)
    header_box_xywh = (hx, hy, hw, hh) if hbox else (0, 0, W, H)

    sidebar = _normalize_sidebar(sidebar_raw, sidebar_global)
    sidebar["present"] = sidebar_present
    sidebar["widthRatio"] = _ratio(sidebar_global.get("widthRatio"), 0.17) if sidebar_present else 0
    # 侧边栏精细解析给出背景时同步更新页面壳颜色
    if sidebar_present and sidebar_raw.get("background"):
        sidebar["background"] = safe_hex(sidebar_raw["background"], sidebar["background"])

    topbar = _normalize_topbar(topbar_raw, topbar_global)
    topbar["present"] = topbar_present
    topbar["heightRatio"] = _ratio(topbar_global.get("heightRatio"), 0.07) if topbar_present else 0
    if topbar_present and topbar_raw.get("background"):
        topbar["background"] = safe_hex(topbar_raw["background"], topbar["background"])

    header = _normalize_header(header_raw, header_spec_global, header_box_xywh)
    header["bboxRaw"] = hbox
    header["present"] = bool(header.get("present") or header_spec_global.get("present"))

    # 合并卡片精细解析
    for card, raw_spec in zip(cards, card_results):
        if not isinstance(raw_spec, dict):
            logger.warning("[DesignVision] 卡片 %s 精细解析异常返回, 使用整图摘要兜底: %r", card.get("id"), raw_spec)
            raw_spec = {}
        spec = _normalize_card_spec(raw_spec, card)
        card["spec"] = spec
        if spec.get("background"):
            card["background"] = spec["background"]
        if spec.get("borderRadius"):
            card["borderRadius"] = spec["borderRadius"]
        if spec.get("title"):
            card["title"] = spec["title"]
        if spec.get("kind"):
            card["kind"] = spec["kind"]
        if spec.get("colors"):
            card["colors"] = [c["hex"] for c in spec["colors"]]
        if spec.get("allTexts"):
            card["texts"] = spec["allTexts"]

    blueprint, vision = _build_blueprint(W, H, layout, palette, typography, cards, sidebar, topbar, header)

    regions = []
    ocr_texts = []
    all_text_lines: list[str] = []
    for c in blueprint["cards"]:
        spec = c.get("spec") or {}
        regions.append({"role": c.get("layout"), "x": c["x"], "y": c["y"], "w": c["w"], "h": c["h"]})
        for text in spec.get("allTexts") or []:
            ocr_texts.append({"text": text, "x": c["x"], "y": c["y"], "w": c["w"], "h": c["h"]})
            all_text_lines.append(text)
    for text in [header.get("title"), header.get("subtitle")] + [b.get("text") for b in header.get("buttons") or []]:
        if text:
            all_text_lines.append(str(text))
    for nav_item in sidebar.get("nav") or []:
        if nav_item.get("label"):
            all_text_lines.append(nav_item["label"])
    for key in ("searchPlaceholder", "userName", "userRole"):
        if topbar.get(key):
            all_text_lines.append(topbar[key])

    design_spec = {
        "page": {"background": blueprint["page"]["bg"]},
        "palette": palette,
        "typography": typography,
        "layout": {
            "type": layout.get("type"),
            "sidebar": {
                "present": sidebar_present,
                "width": blueprint["sidebar"]["width"] if blueprint.get("sidebar") else 0,
                "background": sidebar["background"],
                "brand": sidebar["brand"],
                "nav": sidebar["nav"],
                "upgrade": sidebar["upgrade"],
                "navItemHeight": sidebar["navItemHeight"],
                "navGap": sidebar["navGap"],
                "activeBackground": sidebar["activeBackground"],
                "textColor": sidebar["textColor"],
                "mutedTextColor": sidebar["mutedTextColor"],
            },
            "topbar": {
                "present": topbar_present,
                "height": blueprint["topbar"]["height"] if blueprint.get("topbar") else 0,
                "background": topbar["background"],
                "searchPlaceholder": topbar["searchPlaceholder"],
                "userName": topbar["userName"],
                "userRole": topbar["userRole"],
                "userNameColor": topbar["userNameColor"],
                "userRoleColor": topbar["userRoleColor"],
                "avatarColor": topbar["avatarColor"],
            },
            "header": blueprint.get("header"),
            "content": blueprint["content"],
        },
        "cards": [
            {
                "id": c["id"], "x": c["x"], "y": c["y"], "w": c["w"], "h": c["h"],
                "background": c["bg"], "kind": c["layout"], "borderRadius": c.get("borderRadius"),
                **{k: v for k, v in (c.get("spec") or {}).items() if k not in ("background", "borderRadius")},
            }
            for c in blueprint["cards"]
        ],
    }

    ir = {
        "source": blueprint["source"],
        "model": _model_name(),
        "canvas": {"width": W, "height": H},
        "palette": palette,
        "typography": typography,
        "blueprint": blueprint,
        "vision": vision,
        "designSpec": design_spec,
        "regions": regions,
        "ocrTexts": ocr_texts,
        "allTexts": _dedupe_strings(all_text_lines),
        "fontSizes": sorted({str(t.get("fontSize")) + "px" for c in blueprint["cards"]
                             for t in ((c.get("spec") or {}).get("texts") or []) if t.get("fontSize")}),
        "layoutBrief": "",
    }
    logger.info(
        "[DesignVision] 完成: 画布 %dx%d, 侧边栏 %spx, 顶栏 %spx, 卡片 %d 张, 强调色 %s, 文字 %d 段",
        W, H, blueprint["sidebar"]["width"] if blueprint.get("sidebar") else 0,
        blueprint["topbar"]["height"] if blueprint.get("topbar") else 0,
        len(blueprint["cards"]), blueprint.get("accent"), len(ir["allTexts"]),
    )
    return ir