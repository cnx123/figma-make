"""DeepSeek 视觉语义层 (基于 deepseek-flash 的图像理解)

为什么需要这一层
----------------
`design_analyzer` 是纯像素测量: 它能测出"这里有一块 336×101 的白卡、里面有两行 16px/21px
文字、左边有个 54×55 的绿色圆角块", 但测不出"这块卡写的是总收入 ¥128,560 ↑12.5%"。
one-shot-ui MCP 自带的 OCR 对中文几乎不可用(整行合并成乱码、字号全错), 语义只能交给
文本模型猜 —— 于是菜单被写成"数据概览/报表中心/用户分析", 蓝色主按钮配上"选择日期"的文案。

这一层把像素蓝图里的每个区域当成一个**槽位**(card1..cardN), 让视觉模型只负责**填文字**,
不参与任何几何/颜色/布局决策。槽位 id 一一对应, 所以文案不可能再错位到别的卡片上。

调用格式为 OpenAI 兼容的 content block 数组, 见 DeepSeek 文档「图像理解」。
"""
import asyncio
import base64
import json
import logging
import os
import re
import tempfile
import uuid
from pathlib import Path

from . import config as _config  # noqa: F401  确保 .env 已加载 (DEEPSEEK_API_KEY / VISION_MODEL)
from .layout_builder import _group_rows, _px, detect_nav

logger = logging.getLogger("server.vision")


def _model_name() -> str:
    return os.getenv("VISION_MODEL", "deepseek-flash")


_client = None
_client_key: str | None = None


def _get_client():
    global _client, _client_key
    key = os.getenv("DEEPSEEK_API_KEY", "")
    if _client is None or _client_key != key:
        from openai import OpenAI

        _client = OpenAI(
            api_key=key,
            base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
            timeout=180.0,
            max_retries=2,
        )
        _client_key = key
    return _client


# ==================== 槽位角色 ====================
def _region_roles(blueprint: dict) -> dict[str, str]:
    """把像素蓝图里的卡片分成 5 类角色, 决定向模型问哪些字段"""
    cards = blueprint.get("cards") or []
    top_h = _px((blueprint.get("topbar") or {}).get("height"))
    header_bands = blueprint.get("headerBands") or []
    button_ids: set[str] = set()
    for row in _group_rows(cards) if cards else []:
        row_y = row[0]["y"] - top_h
        row_h = max(c["h"] for c in row)
        if any(row_y - 14 <= (b["y"] - top_h) <= row_y + row_h for b in header_bands):
            button_ids = {c["id"] for c in row}
            break
    roles: dict[str, str] = {}
    for card in cards:
        cid = card["id"]
        chart = card.get("chartArea") or {}
        if cid in button_ids:
            roles[cid] = "button"
        elif card.get("layout") == "table":
            roles[cid] = "table"
        elif card.get("layout") == "list-icon":
            roles[cid] = "list"
        elif card.get("layout") == "icon-left":
            # 指标卡左侧的圆形图标块会被误当成图形区, 必须优先按 icon-left 判
            roles[cid] = "metric"
        elif card.get("layout") == "chart" or chart.get("form") == "circle":
            roles[cid] = "chart"
        else:
            roles[cid] = "text"
    return roles


def _skeleton(blueprint: dict, roles: dict[str, str]) -> dict:
    """生成"待填文字"的 JSON 骨架 —— 结构由像素决定, 模型只填值"""
    cards = {c["id"]: c for c in (blueprint.get("cards") or [])}
    nav_count, _h, _g = detect_nav(blueprint)

    def region(cid: str) -> dict:
        role = roles.get(cid, "text")
        if role == "button":
            return {"role": "button", "text": ""}
        if role == "metric":
            return {"role": "metric", "title": "", "value": "", "delta": "", "deltaNote": "", "footnote": ""}
        if role == "chart":
            chart = (cards.get(cid) or {}).get("chartArea") or {}
            if chart.get("form") == "circle":
                return {
                    "role": "chart", "chartType": "donut", "title": "", "control": "", "badge": "",
                    "centerValue": "", "centerLabel": "", "legend": [], "footnote": "",
                }
            return {
                "role": "chart", "chartType": "line", "title": "", "control": "", "badge": "",
                "axisTop": "", "axisBottom": "", "legend": [], "highlights": [], "footnote": "",
            }
        if role == "table":
            grid = (cards.get(cid) or {}).get("grid") or {}
            cols = max(4, min(len(grid.get("columns") or []), 8))
            rows = max(2, min((grid.get("rows") or 5) - 1, 8))   # 去掉表头那一条
            return {
                "role": "table", "title": "", "action": "",
                "headers": [""] * cols,
                "rows": [[""] * cols for _ in range(rows)],
                "footer": "",
            }
        if role == "list":
            n = max(1, len(cards.get(cid, {}).get("swatches") or []) or 4)
            return {
                "role": "list", "title": "", "action": "",
                "items": [{"title": "", "subtitle": "", "time": ""} for _ in range(n)],
            }
        return {"role": "text", "title": "", "lines": []}

    return {
        "brand": {"name": "", "tagline": ""},
        # 留够冗余槽位: 侧边栏行带测不准时会少数, 让模型按图里真实可见的项数填, 空的再丢掉
        "nav": [{"label": "", "selected": False} for _ in range(max(nav_count, 7))],
        "topbar": {"searchPlaceholder": "", "userName": "", "userRole": ""},
        "pageTitle": "",
        "pageSubtitle": "",
        "upgrade": {"title": "", "desc": "", "cta": ""},
        "regions": {cid: region(cid) for cid in cards},
    }


def _regions_brief(blueprint: dict, roles: dict[str, str]) -> str:
    """给模型看的区域清单 (人话, 帮助它定位)"""
    cards = blueprint.get("cards") or []
    top_h = _px((blueprint.get("topbar") or {}).get("height"))
    content = blueprint.get("content") or {}
    main_x = _px(content.get("x"))
    label = {"button": "按钮", "metric": "指标卡", "chart": "图表卡", "list": "文字列表卡",
             "table": "数据表格卡", "text": "普通卡片"}
    lines: list[str] = []
    for row in _group_rows(cards) if cards else []:
        y = row[0]["y"] - top_h
        parts = [
            f"{c['id']}(x'={c['x'] - main_x}, {c['w']}×{c['h']}px, 底{c['bg']}, {label.get(roles.get(c['id'], 'text'))})"
            for c in row
        ]
        lines.append(f"  y'={y}: " + " | ".join(parts))
    return "\n".join(lines)


PROMPT_TMPL = """你是资深 UI 还原工程师。这是一张产品界面设计稿截图，我同时给出了从该图**像素测量**得到的区域清单。

【任务】
把图中**真实可见的文字**逐区域照抄，填进我给的 JSON 骨架。

【铁律】
1. **只填骨架里已有的字段，不许增删键、不许改 key 名、不许改数组长度**。
2. 文字一律照抄原文（含中文、数字、货币符号、百分号、箭头）。**不要翻译、不要润色、不要编造**。
3. 看不清楚或该位置为空，就保留空字符串 ""（数组可留 []）。**绝不允许猜一个看起来合理的值**。
4. `selected` / `nav` 的顺序严格按图中从上到下；选中项 selected 填 true，其余 false。
5. metric 卡的 `value` 是那个**大字主数值**（金额/数量/百分比），`delta` 是右上角带箭头的小涨幅（如 ↑12.5%），
   `deltaNote` 是涨幅旁边的灰色小字（如 较上月，没有就留空）。不要把它们互相弄混。
6. chart 卡分两种，按骨架里的 chartType 填：
   - line：`control` 是卡片右上角下拉框文字；`badge` 是胶囊标签；`axisTop`/`axisBottom` 是 Y 轴最高/最低刻度；
     `legend` 是图例文字数组；`highlights` 是数据点浮层文字（按图中行序，如 ["6月","¥18,560"]）。
   - donut：`control` 是右上角下拉框；`centerValue` 是环心的主数值、`centerLabel` 是环心数值下方的小字；
     `legend` 是环形图例的每一项文字（含名称与百分比，按图中从上到下，如 ["自然搜索 35%"]）。
7. list 卡：`action` 是标题右侧的操作链接（如 查看全部）；`items` 按图中从上到下逐行填，每行 title 是主文案、
   subtitle 是次要说明、time 是行尾的相对时间。
8. 若区域内只有英文品牌名/型号，按原样保留。
9. table 卡（数据表格）：`headers` 是表头那一行从左到右的每一列文字；`rows` 是数据行，每行都是与 headers
   **等长**的字符串数组，逐格照抄（状态标签只抄文字如「正常」「禁用」，不要抄底色）；`title` 是表格卡片标题，
   `action` 是标题右侧的操作/筛选控件文字，`footer` 是表格底部的汇总或分页文字（如「共 12,846 条」），没有就留空。
   表格有几行数据就填几行，宁可少填也不要编造不存在的行。

【区域清单（坐标相对主内容区左上角）】
{regions}

【页面其它部分】
- 画布 {total_w}×{total_h}px，左侧浅色/深色侧边栏（宽 {sb_w}px，约 {nav_count} 个菜单项 + 顶部品牌区 + 可能的底部升级卡片，
  **菜单项数量以图中实际可见为准**，多于 {nav_count} 个也要逐个照抄，不要截断）
- 顶部白色顶栏（高 {top_h}px）：左侧搜索框、右侧用户名/角色
- 内容区最上方是页面大标题 + 副标题，右侧并排 {btn_count} 个按钮

【待填 JSON 骨架（原样复制结构后填值）】
{skeleton}

只输出填好的 JSON，不要任何解释、不要 markdown 代码块。"""


def _data_url(image_path: Path) -> str:
    raw = image_path.read_bytes()
    suffix = image_path.suffix.lower().lstrip(".")
    mime = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "webp": "webp", "gif": "gif"}.get(suffix, "png")
    return f"data:image/{mime};base64,{base64.b64encode(raw).decode()}"


def _close_json(text: str) -> str:
    """把被切断的 JSON 补全: 补未闭合的字符串 + 按栈补 ]} 。模型偶尔会在数组中途 stop。"""
    stack: list[str] = []
    in_str = esc = False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack:
            stack.pop()
    if in_str:
        text += '"'
    return text + "".join(reversed(stack))


def _parse_json(text: str) -> dict:
    """模型偶尔会加 ```json 围栏, 或者把 JSON 截断; 这里做一次容错提取"""
    body = (text or "").strip()
    if body.startswith("```"):
        body = re.sub(r"^```[a-zA-Z]*\s*", "", body)
        body = re.sub(r"\s*```$", "", body).strip()
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        pass
    start = body.find("{")
    if start < 0:
        raise ValueError("模型输出里没有 JSON 对象")
    frag = body[start:]
    for candidate in (frag, _close_json(frag)):
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    # 最后一搏: 从后往前找能解析的右花括号, 丢掉后面残缺的区域
    for cut in range(len(frag) - 1, max(len(frag) - 3000, 0), -1):
        if frag[cut] != "}":
            continue
        try:
            return json.loads(frag[:cut + 1])
        except json.JSONDecodeError:
            continue
    raise ValueError("模型输出的 JSON 无法修复")


def _call_vision(image_path: Path, prompt: str) -> dict:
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
        max_tokens=8192,
    )
    text = resp.choices[0].message.content or ""
    usage = getattr(resp, "usage", None)
    logger.info(
        "[Vision] %s 返回 %d chars, tokens=%s, finish=%s",
        _model_name(), len(text), getattr(usage, "total_tokens", "-"),
        getattr(resp.choices[0], "finish_reason", "-"),
    )
    try:
        return _parse_json(text)
    except ValueError:
        logger.warning("[Vision] JSON 修复失败, 尾部 240 字符: %r", text[-240:])
        raise


def _merge(skeleton: dict, got: dict) -> dict:
    """只接受骨架里声明过的字段, 类型不符就回落骨架默认值 (防止模型乱改结构)"""

    def walk(skel, val):
        if isinstance(skel, dict):
            src = val if isinstance(val, dict) else {}
            return {k: walk(v, src.get(k)) for k, v in skel.items()}
        if isinstance(skel, list):
            src = val if isinstance(val, list) else []
            if skel and isinstance(skel[0], dict):
                # 数组长度以骨架为准; 模型多给的丢掉, 少给的补空
                return [walk(skel[0], src[i] if i < len(src) else {}) for i in range(len(skel))]
            if skel and isinstance(skel[0], list):     # 表格 rows: [[..],[..]]
                return [walk(skel[0], src[i] if i < len(src) else []) for i in range(len(skel))]
            return [x for x in src if isinstance(x, str)]
        if isinstance(skel, bool):
            return bool(val) if isinstance(val, bool) else skel
        if isinstance(skel, str):
            return val.strip() if isinstance(val, str) else skel
        return skel

    return walk(skeleton, got)


GLOBAL_PROMPT_TMPL = """你是资深 UI 还原工程师。这是一张产品界面设计稿截图，我同时给出了从该图**像素测量**得到的整体结构。
本次**只需要读页面级文案**（不需要读任何卡片内部的内容，卡片会单独看）。

【任务】
把图中**真实可见的文字**照抄进我给的空 JSON。

【铁律】
1. **只填骨架里已有的字段，不许增删键、不许改 key 名、不许改数组长度**。
2. 文字一律照抄原文（含中文、数字、符号）。**不要翻译、不要润色、不要编造**。
3. 看不清楚或该位置为空，就保留空字符串 ""（数组可留 []）。**绝不允许猜一个看起来合理的值**。
4. `nav`：左侧导航条的菜单项，从上到下逐个填 label；当前高亮/选中的那一项 selected 填 true，其余 false。
   **图里有几项就填几项**，骨架多留的槽位留空字符串即可。
5. `brand`：导航条顶部产品名 + 下方小字副标题。`upgrade`：导航条底部那块卡片（没有就全留空）。
6. `topbar`：顶栏搜索框的占位文字、右侧用户名、用户名下方角色。
7. `pageTitle`/`pageSubtitle`：内容区最上方的大标题与副标题。

【页面结构（像素测量，坐标相对主内容区左上角）】
{regions}

【页面其它部分】
- 画布 {total_w}×{total_h}px，左侧侧边栏宽 {sb_w}px
- 顶部顶栏高 {top_h}px
- 内容区最上方是页面大标题 + 副标题，右侧并排 {btn_count} 个按钮

【待填 JSON 骨架（原样复制结构后填值）】
{skeleton}

只输出填好的 JSON，不要任何解释、不要 markdown 代码块。"""

CARD_PROMPT_TMPL = """这是一张后台界面设计稿里**单独裁下来的一块区域**（{w}×{h}px，{label}），不是整页。
请只读这块区域里的文字，照抄进下面的 JSON 骨架。

【铁律】
1. **只填骨架里已有的字段，不许增删键、不许改 key 名、不许改数组长度**。
2. 文字逐字照抄（含中文、数字、货币符号、百分号、箭头），不翻译、不润色、不编造。
3. 看不清就留空字符串 ""，**绝不猜**。区域里确实没有的字段一律留空。
4. metric 卡：`value` 是大字主数值，`delta` 是带箭头的小涨幅（如 ↑12.5%），`deltaNote` 是涨幅旁的灰色小字。
   不要把涨幅当主数值，也不要把标签当数值。
5. chart 卡：按 chartType 填 —— line 填 control/badge/axisTop/axisBottom/legend/highlights；
   donut 填 control/centerValue/centerLabel/legend（每项含名称与百分比）。
6. list 卡：items 按从上到下逐行，title 主文案 / subtitle 次要说明 / time 行尾相对时间。
7. table 卡：`headers` 是表头从左到右每一列；`rows` 是数据行，每行长度必须等于 headers 长度；
   状态标签只抄文字（正常/禁用），不抄底色；表格有几行数据就填几行，不许只填前几行。
8. button 卡：`text` 就是按钮上的文字。

【这块区域在页面中的位置】它宽 {w}px、高 {h}px，内部像素结构如下：
{inner}

【待填 JSON 骨架】
{skeleton}

只输出填好的 JSON，不要任何解释、不要 markdown 代码块。"""


def _crop_card(image_path: Path, blueprint: dict, card: dict) -> Path | None:
    """把某张卡片单独裁出来放大 —— 整图 1880px 会被模型缩到 1300px，小字全糊；
    单卡裁剪后短边补足, 模型是在"放大镜"下读数, 精度明显更高。"""
    from PIL import Image

    crop = blueprint.get("crop") or {}
    left = int(crop.get("left") or 0)
    top = int(crop.get("top") or 0)
    box = (
        left + int(card["x"]), top + int(card["y"]),
        left + int(card["x"]) + int(card["w"]), top + int(card["y"]) + int(card["h"]),
    )
    try:
        with Image.open(image_path) as img:
            sub = img.convert("RGB").crop(box)
            # 门槛不能设太高: 按钮卡常只有 160~200px 宽, 门槛 240 会把整排按钮跳过,
            # 按钮文案就退化成"按角色猜文案池", 于是出现「刷新数据」和「新增用户」互换
            if sub.width < 96 or sub.height < 28:
                return None
            if sub.width < 900:                      # 放大到 900px 宽, 让 12~14px 小字也清晰
                scale = 900 / sub.width
                sub = sub.resize(
                    (int(sub.width * scale), int(sub.height * scale)), Image.LANCZOS
                )
            out = Path(tempfile.gettempdir()) / f"design_card_{card['id']}_{uuid.uuid4().hex[:8]}.png"
            sub.save(out)
            return out
    except Exception as error:  # noqa: BLE001
        logger.warning("[Vision] 裁剪 %s 失败: %s", card.get("id"), error)
        return None


async def _read_card(sem: asyncio.Semaphore, image_path: Path, blueprint: dict,
                     card: dict, role: str) -> tuple[str, dict]:
    """单卡识读: 一次只问一张卡, 输出短、不会截断, 分辨率也更高"""
    async with sem:
        skeleton = _region_skeleton(blueprint, card, role)
        if not skeleton:
            return card["id"], {}
        tmp = await asyncio.to_thread(_crop_card, image_path, blueprint, card)
        if tmp is None:
            return card["id"], {}
        label = {"button": "按钮", "metric": "指标卡", "chart": "图表卡",
                 "list": "文字列表卡", "table": "数据表格卡", "text": "普通卡片"}.get(role, "卡片")
        prompt = CARD_PROMPT_TMPL.format(
            w=_px(card.get("w")), h=_px(card.get("h")), label=label,
            inner=_card_inner_brief(card) or "（无）",
            skeleton=json.dumps(skeleton, ensure_ascii=False, indent=2),
        )
        try:
            got = await asyncio.to_thread(_call_vision, tmp, prompt)
            return card["id"], _merge(skeleton, got)
        except Exception as error:  # noqa: BLE001
            logger.warning("[Vision] 卡片 %s 识读失败: %s", card.get("id"), error)
            return card["id"], {}
        finally:
            tmp.unlink(missing_ok=True)


def _card_inner_brief(card: dict) -> str:
    """给单卡识读用的极简结构提示 (只讲这块里有什么, 不涉及布局决策)"""
    layout = card.get("layout") or ""
    grid = card.get("grid") or {}
    bands = card.get("bands") or []
    sw = card.get("swatches") or []
    bits = [f"骨架类型 {layout}"]
    if grid:
        bits.append(f"{len(grid.get('columns') or [])} 列、{grid.get('rows')} 行分隔线")
    if bands:
        sizes = "/".join(str(b.get("fontSize")) for b in bands if b.get("fontSize"))
        bits.append(f"{len(bands)} 条文字行, 字号依次 {sizes}px")
    if sw:
        bits.append(f"{len(sw)} 个彩色块 ({'/'.join(s['hex'] for s in sw[:4])})")
    return "; ".join(bits)


def _region_skeleton(blueprint: dict, card: dict, role: str) -> dict:
    """单卡骨架: 复用整页骨架里该卡的模板, 只保留这一张"""
    full = _skeleton(blueprint, {card["id"]: role})
    return (full.get("regions") or {}).get(card["id"]) or {}


async def analyze_vision(image_path: str | Path, blueprint: dict) -> dict:
    """看图取语义。任何失败都返回 {} —— 视觉是增强, 不能阻断主链路。

    分两段读, 而不是一次读完整页:
      1) 整图读"页面级"字段(品牌/菜单/顶栏/大标题) —— 输出很短, 不会被截断;
      2) 每张卡片单独裁剪放大后各读一次 —— 小字看得清, 也不会因为输出过长而半路 stop。
    早年一次性读全页, 模型输出到第 6、7 张卡就被截断, JSON 一坏整条链就退回"猜文案"。
    """
    if os.getenv("VISION_ENABLED", "true").lower() in ("0", "false", "no"):
        return {}
    path = Path(image_path)
    if not path.is_file():
        logger.warning("[Vision] 图片不存在: %s", path)
        return {}
    roles = _region_roles(blueprint)
    canvas = blueprint.get("canvas") or {}
    sidebar = blueprint.get("sidebar") or {}
    topbar = blueprint.get("topbar") or {}
    nav_count, _h, _g = detect_nav(blueprint)
    btn_count = sum(1 for r in roles.values() if r == "button")

    # ---------- 1) 页面级文案 ----------
    global_skel = _skeleton(blueprint, roles)
    global_skel = {k: v for k, v in global_skel.items() if k != "regions"}
    prompt = GLOBAL_PROMPT_TMPL.format(
        regions=_regions_brief(blueprint, roles),
        total_w=_px(canvas.get("width")),
        total_h=_px(canvas.get("height")),
        sb_w=_px(sidebar.get("width")),
        nav_count=nav_count,
        top_h=_px(topbar.get("height")),
        btn_count=btn_count,
        skeleton=json.dumps(global_skel, ensure_ascii=False, indent=2),
    )
    got: dict = {}
    for attempt in range(2):
        try:
            got = await asyncio.to_thread(_call_vision, path, prompt)
            break
        except Exception as error:  # noqa: BLE001
            logger.warning("[Vision] 页面级识读第 %d 次失败: %s", attempt + 1, error)

    # ---------- 2) 逐卡识读 ----------
    cards = blueprint.get("cards") or []
    sem = asyncio.Semaphore(3)
    results = await asyncio.gather(*[
        _read_card(sem, path, blueprint, card, roles.get(card["id"], "text"))
        for card in cards
    ])
    regions = {cid: data for cid, data in results if data}

    merged = _merge(global_skel, got)
    merged["regions"] = regions
    # 骨架留了冗余槽位, 这里把模型没填的丢掉并让 table 的列对齐
    merged["nav"] = [n for n in (merged.get("nav") or []) if (n.get("label") or "").strip()]
    for reg in regions.values():
        if reg.get("role") == "table":
            headers = reg.get("headers") or []
            keep = [i for i, h in enumerate(headers) if (h or "").strip()]
            if keep and len(keep) < len(headers):
                reg["headers"] = [headers[i] for i in keep]
                reg["rows"] = [[(row[i] if i < len(row) else "") for i in keep]
                               for row in (reg.get("rows") or [])]
    if not merged["nav"] and not regions:
        logger.warning("[Vision] 两段识读都没拿到内容, 退回纯像素语义")
        return {}
    merged["_model"] = _model_name()
    merged["_roles"] = roles
    logger.info(
        "[Vision] 完成: 页面级字段 %d 个, 卡片 %d/%d 张读到内容",
        sum(1 for k, v in merged.items() if isinstance(v, str) and v.strip()),
        len(regions), len(cards),
    )
    return merged


def apply_vision(blueprint: dict, vision: dict) -> None:
    """把视觉结果挂到蓝图与每张卡片上, 供布局生成器与组件生成器直接取用"""
    if not vision:
        return
    blueprint["vision"] = vision
    regions = vision.get("regions") or {}
    for card in blueprint.get("cards") or []:
        got = regions.get(card["id"])
        if got:
            card["vision"] = got
    for band in blueprint.get("headerBands") or []:
        pass  # 标题区文案走 vision.pageTitle/pageSubtitle, 不挂行带


def vision_summary(vision: dict) -> dict:
    """给前端思维链展示的精简摘要"""
    if not vision:
        return {"enabled": False}
    regions = vision.get("regions") or {}
    header = vision.get("header") or {}
    header_buttons = [b.get("text") for b in (header.get("buttons") or []) if b.get("text")]
    return {
        "enabled": True,
        "model": vision.get("_model"),
        "nav": [n.get("label") for n in (vision.get("nav") or []) if n.get("label")],
        "pageTitle": vision.get("pageTitle"),
        "pageSubtitle": vision.get("pageSubtitle"),
        "buttons": header_buttons or [
            f"{cid}:{r.get('text')}" for cid, r in regions.items()
            if r.get("role") == "button" and r.get("text")
        ],
        "metrics": [
            f"{cid}:{r.get('title')} {r.get('value')} {r.get('delta')}".strip()
            for cid, r in regions.items() if r.get("role") == "metric"
        ],
        "regionCount": len(regions),
    }
