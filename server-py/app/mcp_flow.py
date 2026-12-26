"""MCP 工作流 (独立于 Traditional 主图)
设计稿图片 -> DeepSeek Flash 识图解析 (布局/颜色/文字) -> DeepSeek 规划 -> DeepSeek 并行生成 Vue3 代码 -> 组装

节点: designParseNode -> codePlanNode -> codeGenNode -> assembleNode -> postProcessNode -> verifyNode
"""
import asyncio
import json
import logging
import os
import re
from pathlib import Path
from typing import Literal, TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

try:
    from langgraph.checkpoint.memory import InMemorySaver as MemorySaver
except ImportError:
    from langgraph.checkpoint.memory import MemorySaver  # type: ignore

from .layout_builder import (
    _group_rows as _lb_group_rows,
    _px,
    build_page,
    build_sidebar,
    build_topbar,
    detect_nav,
    sanitize_component_name,
)
from .llm import get_deepseek_model, get_structured_model
from .llm_design_parser import parse_design_with_vision
from .nodes.assembly import assemble_node, post_process_node
from .nodes.verify import verify_node
from .normalizer import normalize_code_content, strip_markdown_fences
from .prompts.mcp_flow import CODE_GEN_SYSTEM_PROMPT, CODE_PLAN_SYSTEM_PROMPT
from .retry import with_retry
from .vision_analyzer import vision_summary

logger = logging.getLogger("server.mcp_flow")


class McpState(TypedDict, total=False):
    messages: list
    textPrompt: str
    skillPrompt: str
    imagePaths: list[str]
    designIR: dict
    designParse: dict
    codePlan: dict
    componentsCode: list[dict]
    pagesCode: list[dict]
    styles: dict
    app: dict
    codeGen: dict
    files: dict
    verify: dict


# ==================== 结构化 Schema (小 JSON, 避免截断) ====================
class PlanFile(BaseModel):
    path: str = Field(description="文件路径, /src/pages/Xxx.vue 或 /src/components/Xxx.vue")
    kind: Literal["page", "component"] = Field(description="文件类型")
    brief: str = Field(description="对应设计稿区域与关键内容, 不超过60字")


class PlanButton(BaseModel):
    text: str = Field(description="按钮文案, 2~5 个汉字, 如 导出报表 / 选择日期")


class CardSlot(BaseModel):
    cardId: str = Field(description="伪代码里的卡片 id, 如 card3")
    component: str | None = Field(
        default=None,
        description="渲染该卡片的组件名(不含 .vue)。连续多个卡片可由同一组件渲染, 都填该组件名; 留空则由页面内联渲染",
    )


class McpCodePlan(BaseModel):
    productName: str = Field(description="简洁中文产品名")
    designNotes: str = Field(description="全局视觉要点: 页面尺寸/底色/侧边栏/顶栏/强调色/留白, 用精确 hex 与 px")
    bodyBackground: str = Field(description="页面主背景 hex")
    primaryColor: str = Field(description="品牌主色/强调色 hex")
    pageTitle: str = Field(description="页面主标题文案, 如 上午好，Jessica")
    pageSubtitle: str = Field(description="页面副标题, 一句话问候或说明")
    topbarSearchPlaceholder: str = Field(description="顶栏搜索框占位文案")
    topbarUserName: str = Field(description="顶栏用户名")
    topbarUserRole: str = Field(description="顶栏用户角色")
    buttons: list[PlanButton] = Field(description="第一行右侧按钮文案, 按从左到右顺序, 数量与伪代码该行卡片数一致")
    navItems: list[str] = Field(description="侧边栏导航菜单文案, 数量必须严格等于伪代码声明的菜单项数")
    brandName: str = Field(description="侧边栏品牌名, 如 Nova")
    brandTagline: str = Field(description="品牌副标题, 如 数据分析平台")
    upgradeTitle: str = Field(description="侧边栏底部升级卡片标题")
    upgradeDesc: str = Field(description="升级卡片描述文案")
    upgradeCta: str = Field(description="升级卡片按钮文案")
    cards: list[CardSlot] = Field(description="每个卡片由哪个组件渲染, 必须覆盖伪代码出现的所有 cardId")
    files: list[PlanFile] = Field(description="组件文件清单(不含页面/侧边栏/顶栏), 不超过6个")


# ==================== 布局骨架推导 (像素真值 -> 人话布局指令) ====================
def _group_rows(cards: list[dict], tol: int = 10) -> list[list[dict]]:
    rows: list[list[dict]] = []
    for card in sorted(cards, key=lambda c: (c["y"], c["x"])):
        if rows and abs(rows[-1][0]["y"] - card["y"]) <= tol:
            rows[-1].append(card)
        else:
            rows.append([card])
    for row in rows:
        row.sort(key=lambda c: c["x"])
    return rows


def _card_inner_desc(card: dict) -> str:
    """卡片内部骨架描述: 新链路直接给出 DeepSeek Flash 视觉解析的卡片规范; 旧像素蓝图保留原逻辑"""
    spec = card.get("spec")
    if isinstance(spec, dict) and spec:
        useful = {
            k: spec.get(k)
            for k in ("kind", "layout", "title", "padding", "borderRadius", "colors",
                      "metrics", "chart", "table", "list", "elements", "notes")
            if spec.get(k)
        }
        return ("DeepSeek Flash 视觉解析卡片规范 (必须严格按此还原内部布局/文字/颜色/字号/图表数据, "
                "elements 的 x/y/w/h 为相对卡片左上角的 0~1 比例): "
                + json.dumps(useful, ensure_ascii=False))
    layout = card.get("layout")
    sw = card.get("swatches") or []
    bands = card.get("bands") or []
    chart = card.get("chartArea")
    if not layout and not sw and not bands and not chart:
        return ""
    w = card.get("w") or 1
    bits: list[str] = []
    if layout == "list-icon":
        ys = "/".join(str(s["y"]) for s in sw)
        hexes = "/".join(s["hex"] for s in sw)
        sample = sw[0] if sw else {}
        text_x = min((b["x"] for b in bands if b.get("kind") != "text"), default=0) or (
            int(sample.get("x", 0)) + int(sample.get("w", 0)) + 14
        )
        bits.append(
            f"list-icon → 这是【纵向列表/活动流】, 不是表格: {len(sw)} 个等距圆形图标块 "
            f"{sample.get('w')}×{sample.get('h')}px @ x={sample.get('x')}, y={ys} "
            f"(自上而下颜色 {hexes})。每行 = 左圆形彩色图标 + 右侧文字列(起点 x={text_x}) "
            f"含两行(标题 15px 深色 / 副标题 13px 淡灰) + 该行右端 12px 灰色时间; "
            f"行高约 88px, 行间 1px #EEF0F4 分隔线; 严禁画表格线/表头行"
        )
    elif layout == "icon-left" and sw:
        s = sw[0]
        bits.append(
            f"icon-left → 左侧 {s['w']}×{s['h']}px 圆角实心图标块 @ ({s['x']},{s['y']}) 颜色 {s['hex']} "
            f"(块内含白色线性图标, 图标约 {int(s['w'] * 0.45)}px)"
        )
        texts = [b for b in bands if b.get("kind") == "text"]
        if texts:
            icon_right = s["x"] + s["w"]
            # 实测文字起点偶尔会落进图标块里(抹图标时残留), 夹到图标右侧, 否则生成出来图标压字
            text_x = max(int(texts[0]["x"]), icon_right + 8)
            gap = max(0, text_x - icon_right)
            main_fs = next((b["fontSize"] for b in texts[1:3] if b.get("fontSize")), 21)
            desc = [
                f"行{i + 1} y={b['y']} 行高{b['h']}→字号约{b.get('fontSize')}px 宽≈{b['w']}px"
                for i, b in enumerate(texts[:3])
            ]
            bits.append(
                f"右侧文字列从 x={text_x} 开始(与图标间距 {gap}px), 各行左对齐: "
                + "; ".join(desc)
                + "; 第一行必须 justify-between: 左侧灰色小标签 #7A8194, 右侧绿色涨幅 #22A06B (12px, 形如 ↑12.5% 较上月); "
                "若第一行实测宽度明显大于标签本身, 说明该行右侧确实还有这个绿色涨幅标签, 必须补上; "
                "⚠️ 第二行只放该指标的主数值(金额/数量, "
                f"{main_fs}px 粗体), 百分比属于第一行右端的涨幅, 不要把涨幅当主数值"
            )
    elif chart and chart.get("form") == "circle":
        h = card.get("h") or 0
        title_band = next((b for b in bands if b.get("kind") != "block"), None)
        block = next((b for b in bands if b.get("kind") == "block"), None)
        bits.append(
            f"环形图卡 {w}×{h}px: "
            + (
                f"第1行 y={title_band['y']} 标题 字号{title_band.get('fontSize')}px, "
                "该行右端有下拉选择器 → 必须 justify-between; "
                if title_band else ""
            )
            + (
                f"下方 y={block['y']} h={block['h']} w≈{block['w']}px 是环+图例区: 左侧环形图, 右侧纵向图例列表"
                "(彩色小方块 + 名称 + 百分比, 各行等距); "
                if block else ""
            )
            + "环上每一段须沿弧线标注该段百分比, 环心放主数值大字 + 下方一行小字标签; "
            "严禁把图例放到环的上方/下方, 也不要用进度条代替环形图"
        )
    elif layout == "text-only" or (layout and not sw and not chart and w <= 340 and h <= 100):
        # 纯文字小块 = 按钮/标签。必须先判掉, 否则它的 chartArea 会让它掉进下面的
        # "折线/柱状图卡"分支, 按钮被描述成图表卡, 生成端就拿不到按钮文案
        v = card.get("vision") or {}
        text = (v.get("text") or "").strip()
        bits.append(
            f"按钮/纯文字块 → {w}×{card.get('h')}px 底色 {card['bg']}, "
            f"文案「{text or '（未读到, 按语义补一个简短中文动作词）'}」; "
            "内部只有一个居中的图标 + 文字, 不要画图形/图表/多行列表"
        )
    elif layout == "table":
        grid = card.get("grid") or {}
        cols = grid.get("columns") or []
        h = card.get("h") or 0
        rules = grid.get("rules") or []
        gaps = [rules[i + 1] - rules[i] for i in range(len(rules) - 1)]
        row_h = int(round(sum(gaps) / len(gaps))) if gaps else 0
        col_desc = ", ".join(f"x={c['x']}(宽{c['w']})" for c in cols[:8])
        # 字号/行高取解析器实测值 (不同设计稿表头 13~16px 不等), 测不到才用兜底
        hf = grid.get("headerFont") or 13
        bf = grid.get("bodyFont") or 15
        bits.append(
            f"table → 这是【数据表格】, 严禁画折线/柱状/环形图: {len(cols)} 列文本 x 起点 [{col_desc}]; "
            f"{max(len(rules) - 1, 0)} 条行分隔线(y={rules[:8]}), 行高约 {row_h}px; "
            f"结构 = 表头行(浅灰底 #F7F9FC, {hf}px #6B7280, 各列左对齐, 文字起点与数据列一致) "
            f"+ N 行数据(每行 {row_h or 80}px 高, {bf}px 文字, 底部 1px #EEF0F4 分隔线, 各列左对齐) "
            "+ 底部汇总/分页行(右对齐); 各列宽度必须按上面的 x 起点对齐, 不要均分; "
            f"⚠️ 每行高度固定为 {row_h or 80}px, 严禁用 flex-1 / justify-between 把行撑开填满卡片高度, "
            "卡片底部多出来的空间留白或放分页, 不要把行拉高"
        )
        if len(rules) >= 3:
            body_rows = max(len(rules) - 2, 0)      # 去掉表头与表格上下边框
            bits.append(
                f"⚠️ 像素实测: 该表格有 {len(cols)} 列 × {body_rows} 行数据 (由 {len(rules)} 条水平分隔线确定), "
                f"必须一格不少地渲染出来 —— 列数 {len(cols)}、数据行数 {body_rows} 是硬约束, "
                "即使【卡片文案】里列出的行数更少, 也以这里的行列数为准, 不允许为放得下而删行删列"
            )
    elif layout == "chart" or chart:
        # 折线/柱状图卡: 行带就是内部骨架, 逐行给出, 否则模型会把底部图例行挪到标题下面
        h = card.get("h") or 0
        bits.append(
            f"折线/柱状图卡: 卡片 {w}×{h}px, 内边距约 {min((b['x'] for b in bands), default=31)}px, 纵向 flex 布局"
        )
        text_bands = [b for b in bands if b.get("kind") != "block"]
        block_bands = [b for b in bands if b.get("kind") == "block"]
        for i, b in enumerate(text_bands):
            size = b.get("fontSize") or "?"
            touches_right = (b["x"] + b["w"]) >= w * 0.82
            near_left = b["x"] <= w * 0.12
            if i == 0:
                bits.append(
                    f"第1行 y={b['y']} 主标题 字号{size}px 宽≈{b['w']}px"
                    + ("(该行独占整卡宽, 说明标题右侧还有下拉/切换控件, 必须 justify-between 放一个胶囊下拉)"
                       if touches_right else "")
                )
            elif i == len(text_bands) - 1 and near_left and b.get("fontSize"):
                bits.append(
                    f"最后一行 y={b['y']} 宽≈{b['w']}px 字号{size}px → 这是【卡片底部图例行】: "
                    "整行必须 justify-center 居中排列两个元素 (左边小圆点+图例文字, 右边描边胶囊标签), "
                    "两者间距约 32px; 严禁用 justify-between 把它们拉到卡片左右两端; "
                    "胶囊标签必须出现在这一行, 严禁放到标题行右侧、也严禁做成图表内的浮动 tooltip"
                )
            else:
                fs = b.get("fontSize") or 0
                if fs >= 12:
                    bits.append(
                        f"Y 轴单位小标题 y={b['y']} 字号{fs}px x={b['x']} 宽≈{b['w']}px → "
                        "图形区左上角的一行小字(形如 收入（元）), 必须画出来"
                    )
                else:
                    bits.append(
                        f"Y 轴刻度文字 y={b['y']} 字号{fs}px x={b['x']} 宽≈{b['w']}px → "
                        "这是 Y 轴最上面的刻度(形如 40K), 据此向下等距补全全部刻度并原样写数字, "
                        "严禁改写成说明文字(如 单位:千 / 数值:万元)"
                    )
        for b in block_bands:
            bits.append(
                f"图形主体区 y={b['y']} h={b['h']} x={b['x']} w={b['w']}px → 折线/柱状绘制在此区域内"
            )
    elif sw:
        s = sw[0]
        bits.append(
            f"色块 {s['w']}×{s['h']}px @ ({s['x']},{s['y']}) 颜色 {s['hex']}"
        )
    if bands and layout not in ("icon-left",):
        texts = [b for b in bands if b.get("kind") == "text"]
        if texts:
            sizes = "/".join(str(b["fontSize"]) for b in texts if b.get("fontSize"))
            bits.append(
                f"文本行 {len(texts)} 行, 字号依次 {sizes}px, y={[b['y'] for b in texts]}"
            )
    elif bands and layout == "icon-left":
        title = next((b for b in bands if b.get("kind") == "text"), None)
        if title:
            bits.append(f"卡片标题字号约 {title.get('fontSize')}px")
    if layout == "chart":
        bits.append("图表卡: Y 轴数值从大到小自上而下(40K 在顶, 0 在底), X 轴 12 个月均分")
    return "; ".join(bits)


def _card_text_desc(card: dict) -> str:
    """把视觉模型读到的文案翻译成一句"照抄"指令 (没有视觉结果时返回空)"""
    v = card.get("vision") or {}
    role = v.get("role")
    if not role:
        return ""
    if role == "button":
        return f'按钮文案「{v.get("text") or ""}」'
    if role == "metric":
        bits = []
        if v.get("title"):
            bits.append(f'标签「{v["title"]}」')
        if v.get("value"):
            bits.append(f'主数值「{v["value"]}」')
        if v.get("delta"):
            bits.append(f'右上涨幅「{v["delta"]}」')
        if v.get("deltaNote"):
            bits.append(f'涨幅旁小字「{v["deltaNote"]}」')
        if v.get("footnote"):
            bits.append(f'底部小字「{v["footnote"]}」')
        return " / ".join(bits)
    if role == "chart":
        bits = [f'标题「{v.get("title")}」']
        if v.get("control"):
            bits.append(f'右上角下拉「{v["control"]}」')
        if v.get("badge"):
            bits.append(f'底部图例行的胶囊标签「{v["badge"]}」')
        if v.get("chartType") == "donut":
            if v.get("centerValue") or v.get("centerLabel"):
                bits.append(f'环心「{v.get("centerValue")}」+「{v.get("centerLabel")}」')
        else:
            if v.get("axisTop") or v.get("axisBottom"):
                bits.append(f'Y 轴 {v.get("axisTop")}→{v.get("axisBottom")}')
            if v.get("highlights"):
                bits.append("图内浮层「" + " ".join(v["highlights"]) + "」")
        if v.get("legend"):
            bits.append(f'图例 {len(v["legend"])} 项: ' + "，".join(v["legend"]))
        if v.get("footnote"):
            bits.append(f'底部说明「{v["footnote"]}」')
        return " / ".join(bits)
    if role == "table":
        bits = [f'标题「{v.get("title")}」'] if v.get("title") else []
        if v.get("action"):
            bits.append(f'标题右侧控件「{v["action"]}」')
        headers = [x for x in (v.get("headers") or []) if x]
        if headers:
            bits.append(f'表头 {len(headers)} 列: ' + " | ".join(headers))
        rows = [" | ".join(str(c or "") for c in row) for row in (v.get("rows") or [])]
        rows = [r for r in rows if r.strip(" |")]
        if rows:
            bits.append(f'{len(rows)} 行数据, 自上而下: ' + " ;; ".join(rows))
        if v.get("footer"):
            bits.append(f'底部汇总「{v["footer"]}」')
        return " / ".join(bits)
    if role == "list":
        bits = [f'标题「{v.get("title")}」']
        if v.get("action"):
            bits.append(f'标题右侧链接「{v["action"]}」')
        rows = [
            " | ".join(x for x in (it.get("title"), it.get("subtitle"), it.get("time")) if x)
            for it in (v.get("items") or [])
        ]
        rows = [r for r in rows if r]
        if rows:
            bits.append(f'{len(rows)} 行, 自上而下: ' + " ; ".join(rows))
        return " / ".join(bits)
    if role == "text":
        bits = [f'标题「{v.get("title")}」'] if v.get("title") else []
        lines = [x for x in (v.get("lines") or []) if x]
        if lines:
            bits.append("各行文字: " + " ; ".join(lines))
        return " / ".join(bits)
    return ""


def _layout_brief(blueprint: dict) -> str:
    """把像素蓝图翻译成模型可直接照抄的布局骨架 (全部数值来自像素测量)"""
    if not blueprint:
        return ""
    canvas = blueprint.get("canvas") or {}
    content = blueprint.get("content") or {}
    sidebar = blueprint.get("sidebar") or {}
    topbar = blueprint.get("topbar") or {}
    cards = blueprint.get("cards") or []
    header = blueprint.get("header") if isinstance(blueprint.get("header"), dict) else None
    has_header = bool(header and (header.get("title") or header.get("subtitle") or header.get("buttons")))
    page_bg = (blueprint.get("page") or {}).get("bg")
    total_w = canvas.get("width") or 0
    total_h = canvas.get("height") or 0
    main_w = content.get("width") or 0
    main_x = content.get("x") or 0
    top_h = topbar.get("height") or 0
    rows = _group_rows(cards) if cards else []
    sidebar_meta = blueprint.get("sidebarMeta") or {}

    bounds = list(cards)
    if has_header:
        bounds.append(header)
    left = min((c["x"] for c in bounds), default=main_x) - main_x
    right = main_x + main_w - max((c["x"] + c["w"] for c in bounds), default=main_x + main_w)
    pad_top = max(0, min((c["y"] for c in bounds), default=top_h) - top_h)
    pad_bottom = total_h - max((c["y"] + c["h"] for c in cards), default=total_h)

    header_bands = blueprint.get("headerBands") or []
    accent = blueprint.get("accent")

    # ---------- 1. 结构伪代码 (模型照此组装, 不要自己重新分配布局) ----------
    code = ["【页面结构伪代码 — 必须按此嵌套与尺寸组装, 不得增删层级或省略区块】"]
    code.append(f"<root w-[{total_w}px] h-[{total_h}px] flex bg-[{page_bg}]>")
    if sidebar:
        code.append(f"  <SideNav w-[{sidebar['width']}px] h-[{total_h}px] bg-[{sidebar['bg']}] />")
    code.append(f"  <main w-[{main_w}px] h-[{total_h}px] flex flex-col>")
    if topbar:
        code.append(f"    <TopBar h-[{top_h}px] bg-[{topbar['bg']}] />")
    code.append(
        f"    <content flex-col pl-[{left}px] pr-[{right}px] pt-[{pad_top}px] pb-[{pad_bottom}px]>"
    )
    prev_bottom = None
    if has_header:
        hx = int(header.get("x") or 0) - main_x
        hy = int(header.get("y") or 0) - top_h
        hw = int(header.get("w") or 0)
        hh = int(header.get("h") or 0)
        code.append(
            f"      <PageHeader x'={hx} y'={hy} w-[{hw}px] h-[{hh}px] flex justify-between>"
        )
        code.append(
            f"        <left> 主标题「{header.get('title') or ''}」字号{header.get('titleSize')}px "
            f"颜色{header.get('titleColor')} + 副标题「{header.get('subtitle') or ''}」字号{header.get('subtitleSize')}px "
            f"颜色{header.get('subtitleColor')} </left>"
        )
        btns = header.get("buttons") or []
        if btns:
            sorted_btns = sorted(btns, key=lambda b: int(b.get("x") or 0))
            gaps = [
                int(sorted_btns[i + 1].get("x") or 0) - (int(sorted_btns[i].get("x") or 0) + int(sorted_btns[i].get("w") or 0))
                for i in range(len(sorted_btns) - 1)
            ]
            btn_gap = max(0, min(gaps)) if gaps else 12
            code.append(f"        <right flex gap-[{btn_gap}px]>")
            for btn in sorted_btns:
                role = "主操作" if btn.get("primary") else "次要操作"
                code.append(
                    f"          {role}按钮「{btn.get('text') or ''}」 w-[{int(btn.get('w') or 0)}px] "
                    f"h-[{int(btn.get('h') or 0)}px] bg-[{btn.get('background')}] text-[{btn.get('textColor')}] "
                    f"border-[{btn.get('borderColor') or '无'}] rounded-[{int(btn.get('borderRadius') or 12)}px] "
                    f"icon={btn.get('icon') or '无'}"
                )
            code.append("        </right>")
        code.append("      </PageHeader>")
        prev_bottom = int(header.get("y") or 0) + int(header.get("h") or 0) - top_h

    skip_ids: set[str] = set()
    for bi, row in enumerate(rows, start=1):
        live = [c for c in row if c["id"] not in skip_ids]
        if not live:
            continue
        row_y = live[0]["y"] - top_h
        row_h = max(c["h"] for c in live)
        mt = "" if prev_bottom is None else f" mt-[{max(0, row_y - prev_bottom)}px]"
        # 该行是否有标题文字 (旧像素蓝图: headerBands 与这一行 y 重叠; 新视觉蓝图: 页头已独立渲染)
        row_bands = [] if has_header else [
            b for b in header_bands
            if row_y - 6 <= (b["y"] - top_h) <= row_y + row_h
        ]
        # 嵌套列: 下一行只有 1 张卡, 与本行某卡同宽且右边缘对齐 -> 本行该位置是纵向列
        nested: dict[str, list[dict]] = {}
        if bi < len(rows) and len(rows[bi]) == 1 and rows[bi][0]["id"] not in skip_ids:
            tail = rows[bi][0]
            anchor = next(
                (c for c in live
                 if abs(c["w"] - tail["w"]) <= 0.08 * max(c["w"], tail["w"])
                 and abs((c["x"] + c["w"]) - (tail["x"] + tail["w"])) <= 0.08 * tail["w"]),
                None,
            )
            if anchor is not None:
                nested[anchor["id"]] = [anchor, tail]
                skip_ids.add(tail["id"])

        head = "      "
        row_gaps = [
            live[k + 1]["x"] - (live[k]["x"] + live[k]["w"]) for k in range(len(live) - 1)
        ]
        row_gap = int(round(sorted(row_gaps)[len(row_gaps) // 2])) if row_gaps else 24
        if row_bands:
            sizes = [f"{b['fontSize']}px" for b in row_bands if b.get("fontSize")]
            label = " / ".join(sizes) if sizes else "按行高推断"
            code.append(
                f"{head}<!-- 行{bi} (y'={row_y}, 行高 {row_h}px): "
                f"左侧标题组(实测字号 {label}) + 右侧按钮组(gap {row_gap}px), justify-between 同一行 -->"
            )
            code.append(f"{head}<row{bi} h-[{row_h}px] flex items-start justify-between>")
        elif mt:
            gap_top = max(0, row_y - prev_bottom)
            code.append(f"{head}<!-- 行{bi} (y'={row_y}): 与上一行间距 {gap_top}px, 卡间距 {row_gap}px -->")
            code.append(f"{head}<row{bi} mt-[{gap_top}px] flex gap-[{row_gap}px]>")
        else:
            code.append(f"{head}<row{bi} flex gap-[{row_gap}px]>")
        if row_bands:
            code.append(f"{head}  <left> 主标题 + 副标题(颜色更淡) </left>")
            code.append(f"{head}  <right flex gap-[{row_gap}px]>")
            # 按钮底色是硬约束: 白色=次要操作, 强调色=主操作; 左右顺序不能颠倒
            order = []
            for card in sorted(live, key=lambda c: c["x"]):
                solid = accent and card["bg"].lower() == str(accent).lower()
                role = "主操作(强调色实心, 白字)" if solid else "次要操作(白底+浅色描边, 深色字)"
                order.append(f"{card['id']} width{card['w']} height{card['h']} bg{card['bg']} → {role}")
            code.append(
                f"{head}    <!-- 按钮左右顺序固定, 底色与角色不可对调: "
                + " | ".join(order) + " -->"
            )
        for card in live:
            if card["id"] in nested:
                stack = nested[card["id"]]
                inner = " + ".join(f"{c['id']}[{c['w']}×{c['h']}]" for c in stack)
                gap_px = stack[1]["y"] - (stack[0]["y"] + stack[0]["h"])
                code.append(
                    f"{head}  <!-- 此处为一整列, 内部纵向堆叠, 间距 {gap_px}px -->"
                )
                code.append(f"{head}  <column w-[{card['w']}px] flex-col gap-[{gap_px}px]>")
                for c in stack:
                    code.append(f"{head}    {c['id']} w-[{c['w']}px] h-[{c['h']}px] bg-[{c['bg']}]")
                code.append(f"{head}  </column>")
            else:
                code.append(f"{head}  {card['id']} w-[{card['w']}px] h-[{card['h']}px] bg-[{card['bg']}]")
        if row_bands:
            code.append(f"{head}  </right>")
        code.append(f"{head}</row{bi}>")
        prev_bottom = row_y + row_h
    code.append("    </content>")
    code.append("  </main>")
    code.append("</root>")
    if accent:
        code.append(f"强调色(实心按钮/选中项/图表主线): {accent}")

    # ---------- 2. 明细 (核对用) ----------
    detail = ["", "【逐项明细 — 坐标相对主区左上角, 用于核对上面对应元素】"]
    detail.append(
        f"画布 {total_w}×{total_h}px dpr=1; 页面底色 {page_bg}; 主区 {main_w}px; "
        f"内容区留白 左{left}/右{right}/上{pad_top}/下{pad_bottom}px"
    )
    for row in rows:
        row_y = row[0]["y"] - top_h
        parts = []
        for card in row:
            texts = " / ".join(
                (t.get("t") or "").strip() for t in (card.get("texts") or []) if (t.get("t") or "").strip()
            )
            parts.append(
                f"{card['id']}(x'={card['x'] - main_x}, {card['w']}×{card['h']}px, {card['bg']})"
                + (f" 文字: {texts[:60]}" if texts else "")
            )
        detail.append(f"  y'={row_y}: " + "; ".join(parts))
        for card in row:
            copy = _card_text_desc(card)
            if copy:
                detail.append(f"      └ {card['id']} 文案(视觉逐字读取, 必须照抄): {copy}")
            inner = _card_inner_desc(card)
            if inner:
                detail.append(f"      └ {card['id']} 内部骨架: {inner}")
    if has_header:
        detail.append(
            f"  页头(DeepSeek 视觉解析): x'={int(header.get('x') or 0) - main_x}, y'={int(header.get('y') or 0) - top_h}, "
            f"w={int(header.get('w') or 0)}px, h={int(header.get('h') or 0)}px, 标题字号{header.get('titleSize')}px "
            f"颜色{header.get('titleColor')}, 副标题字号{header.get('subtitleSize')}px 颜色{header.get('subtitleColor')}"
        )
        for btn in header.get("buttons") or []:
            detail.append(
                f"    页头按钮「{btn.get('text') or ''}」 {int(btn.get('w') or 0)}×{int(btn.get('h') or 0)}px "
                f"底色{btn.get('background')} 文字色{btn.get('textColor')} 边框{btn.get('borderColor') or '无'} "
                f"圆角{btn.get('borderRadius')}px 图标{btn.get('icon')} {'(主操作)' if btn.get('primary') else '(次要操作)'}"
            )
    if header_bands:
        detail.append("  标题区实测行带:")
        for b in header_bands:
            size = f"字号≈{b['fontSize']}px" if b.get("fontSize") else "图标+文字整块"
            detail.append(
                f"    y'={b['y'] - top_h}, x'={b['x'] - main_x}, 行高{b['h']}px ({size}), 宽≈{b['w']}px"
            )

    # ---------- 文案 (视觉模型逐字读取, 唯一权威文案源) ----------
    vis = blueprint.get("vision") or {}
    if vis:
        detail.append("")
        detail.append("【页面文案 — 视觉模型逐字读取设计稿原图, 必须照抄, 禁止改写/换序/编造】")
        if vis.get("pageTitle"):
            detail.append(f"  页面主标题: {vis['pageTitle']}")
        if vis.get("pageSubtitle"):
            detail.append(f"  页面副标题: {vis['pageSubtitle']}")
        nav = [n.get("label") for n in (vis.get("nav") or []) if n.get("label")]
        if nav:
            active = next((i for i, n in enumerate(vis["nav"]) if n.get("selected")), 0)
            detail.append(f"  侧边栏菜单(自上而下, 第 {active + 1} 项为选中): " + " / ".join(nav))
        brand = vis.get("brand") or {}
        if brand.get("name"):
            detail.append(
                f"  侧边栏品牌: {brand['name']}"
                + (f" (副标题「{brand['tagline']}」)" if brand.get("tagline") else "")
            )
        up = vis.get("upgrade") or {}
        if up.get("title"):
            detail.append(
                f"  侧边栏底部升级卡: 标题「{up['title']}」 描述「{up.get('desc') or ''}」 按钮「{up.get('cta') or ''}」"
            )
        tb = vis.get("topbar") or {}
        if tb:
            detail.append(
                f"  顶栏: 搜索占位「{tb.get('searchPlaceholder') or ''}」 "
                f"用户名「{tb.get('userName') or ''}」 角色「{tb.get('userRole') or ''}」"
            )

    # ---------- 3. 侧边栏内部 ----------
    sb_bands = blueprint.get("sidebarBands") or []
    sidebar_meta = blueprint.get("sidebarMeta") or {}
    side: list[str] = []
    if sidebar_meta and sidebar:
        nav_meta = sidebar_meta.get("nav") or []
        brand_meta = sidebar_meta.get("brand") or {}
        up_meta = sidebar_meta.get("upgrade") or {}
        side.append("")
        side.append("【侧边栏内部 — DeepSeek Flash 视觉解析 (颜色/尺寸/文案必须严格照抄)】")
        side.append(
            f"  宽 {sidebar.get('width')}px 高 {total_h}px, 背景 {sidebar.get('bg')}, "
            f"主文字色 {sidebar_meta.get('textColor')}, 次要文字色 {sidebar_meta.get('mutedTextColor')}, "
            f"选中项背景 {sidebar_meta.get('activeBackground')}"
        )
        side.append(
            f"  品牌区: 名称「{brand_meta.get('name') or ''}」 副标题「{brand_meta.get('tagline') or ''}」 "
            f"图标 {brand_meta.get('logoIcon')} 底色 {brand_meta.get('logoBg')}"
        )
        side.append(
            f"  导航菜单共 {len(nav_meta)} 项 (菜单数组长度必须严格等于 {len(nav_meta)}), "
            f"项高 {sidebar_meta.get('navItemHeight')}px, 项间距 {sidebar_meta.get('navGap')}px, 自上而下: "
            + " / ".join(
                f"{n.get('label')}{'(选中)' if n.get('selected') else ''}[{n.get('icon')}]" for n in nav_meta
            )
        )
        if up_meta.get("present"):
            side.append(
                f"  底部升级卡片: 标题「{up_meta.get('title') or ''}」 描述「{up_meta.get('desc') or ''}」 "
                f"按钮「{up_meta.get('cta') or ''}」 背景 {up_meta.get('background')} 强调色 {up_meta.get('accentColor') or accent}"
            )
        side.append("  → 纵向三段式: 顶部品牌区 / 中部导航列表 / 底部升级卡片压到底 (mt-auto)。")
    elif sb_bands:
        sb_width = sidebar.get("width") or 1
        side.append("")
        side.append("【侧边栏内部 — 深底浅字逐行测量, 坐标相对侧边栏左上角】")
        for band in sb_bands:
            if band.get("kind") == "text":
                desc = f"文字行 字号≈{band['fontSize']}px x={band['x']} 宽≈{band['w']}px"
            elif band["w"] >= sb_width * 0.85:
                desc = f"通栏色块(宽{band['w']}px≈内宽) = 选中的高亮菜单项 或 底部整块"
            else:
                desc = f"整块 x={band['x']} 宽≈{band['w']}px (图标+文字)"
            side.append(f"  y={band['y']} 行高{band['h']}px → {desc}")

        import itertools

        centers = [(b["y"] + b["h"] / 2, b) for b in sb_bands]
        best: list = []
        for i, step in itertools.product(range(len(centers)), (56, 60, 62, 64, 66, 68, 72)):
            chain = [centers[i]]
            for j in range(i + 1, len(centers)):
                if abs(centers[j][0] - (chain[-1][0] + step)) <= 4:
                    chain.append(centers[j])
            if len(chain) > len(best):
                best = chain
        if len(best) >= 3:
            first_y = int(best[0][1]["y"])
            last_y = int(best[-1][1]["y"] + best[-1][1]["h"])
            mids = [round(best[k + 1][0] - best[k][0]) for k in range(len(best) - 1)]
            side.append(
                f"  → 导航菜单列表: 共 {len(best)} 项, y {first_y}→{last_y}, 项间距 {mids[0]}px。"
                f"菜单数组长度必须严格等于 {len(best)}, 多一项或少一项都算还原失败;"
                " 其中行高最大的那项是当前选中项(通栏强调色实心块 + 白字), 其余为图标+浅灰字。"
            )
        side.append(
            "  → 纵向三段式: 顶部品牌区 / 中部导航列表 / 底部升级卡片;"
            " 用 mt-auto 或 flex-1 把底部卡片压到底, 不要等距分布。"
        )
    return "\n".join(code) + "\n".join(detail) + "\n".join(side)


# ==================== 节点 1: DeepSeek Flash 视觉设计稿解析 ====================
async def design_parse_node(state: McpState) -> dict:
    logger.info("--- [MCP Flow] Design Parse Start (DeepSeek Flash Vision) ---")
    image_paths = state.get("imagePaths") or []
    user_request = state.get("textPrompt") or ""
    # 布局、颜色、文字全部交给 DeepSeek Flash 识图解析, 不再调用 one-shot-ui MCP / 本地像素测量
    ir = await parse_design_with_vision(image_paths, user_request)
    blueprint = ir.get("blueprint") or {}
    vision = ir.get("vision") or {}
    ir["layoutBrief"] = _layout_brief(blueprint)
    design_spec = ir.get("designSpec") or {}
    summary = {
        "source": blueprint.get("source") or f"DeepSeek Flash 视觉设计稿解析 ({ir.get('model')})",
        "model": ir.get("model"),
        "image": ir.get("canvas"),
        "regionCount": len(ir.get("regions") or []),
        "textCount": len(ir.get("ocrTexts") or []),
        "palette": [c["hex"] for c in (blueprint.get("palette") or ir.get("palette") or [])[:8]],
        "layout": (design_spec.get("layout") or {}).get("type"),
        "cards": len(blueprint.get("cards") or []),
        "canvasSize": f"{(blueprint.get('canvas') or {}).get('width')}×{(blueprint.get('canvas') or {}).get('height')}",
        "pageBg": (blueprint.get("page") or {}).get("bg"),
        "sidebar": (blueprint.get("sidebar") or {}).get("width"),
        "topbar": (blueprint.get("topbar") or {}).get("height"),
        "accent": blueprint.get("accent"),
        "vision": vision_summary(vision),
    }
    logger.info(
        "✅ [MCP Flow] DeepSeek Flash 解析完成: %s 画布=%s 页面底=%s 侧边栏=%spx 顶栏=%spx 卡片=%d 强调色=%s 标题=%s",
        summary["image"], summary["canvasSize"], summary["pageBg"], summary["sidebar"],
        summary["topbar"], summary["cards"], summary["accent"],
        (summary["vision"].get("pageTitle") or "-"),
    )
    return {"designIR": ir, "designParse": summary}


# ==================== 节点 2: DeepSeek 文件规划 ====================
async def code_plan_node(state: McpState) -> dict:
    logger.info("--- [MCP Flow] Code Plan Start (DeepSeek) ---")
    design_ir = state.get("designIR") or {}
    ir_json = _compact_ir(design_ir)
    layout_brief = design_ir.get("layoutBrief") or ""
    blueprint = design_ir.get("blueprint") or {}
    sidebar_meta = blueprint.get("sidebarMeta") or {}
    if sidebar_meta and sidebar_meta.get("nav"):
        nav_count = len(sidebar_meta.get("nav") or [])
    else:
        nav_count, _item_h, _gap = detect_nav(blueprint)
    cards = blueprint.get("cards") or []
    top_h = _px((blueprint.get("topbar") or {}).get("height"))
    header_spec = blueprint.get("header") if isinstance(blueprint.get("header"), dict) else None
    if header_spec and (header_spec.get("title") or header_spec.get("subtitle") or header_spec.get("buttons")):
        button_count = len(header_spec.get("buttons") or [])
    else:
        header_bands = blueprint.get("headerBands") or []
        button_count = 0
        for row in _group_rows(cards) if cards else []:
            row_y = row[0]["y"] - top_h
            if any(row_y - 6 <= (b["y"] - top_h) <= row_y + max(c["h"] for c in row) for b in header_bands):
                button_count = len(row)
                break
    card_id_list = " / ".join(c["id"] for c in cards) or "无"
    skill_block = str(state.get("skillPrompt") or "").strip()
    human_prompt = f"""【用户需求】
{state.get("textPrompt") or "精准还原设计稿"}
{skill_block}

【页面结构伪代码 — 唯一布局规范】
{layout_brief}

【硬性要求】
- 侧边栏导航菜单必须正好 {nav_count} 项, navItems 数组长度必须等于 {nav_count}
- 第一行右侧按钮 {button_count} 个, buttons 数组长度必须等于 {button_count}, 按从左到右顺序
- cards 必须覆盖伪代码里出现的每一个 cardId: {card_id_list}
- 上面【页面文案】区块里的文字是视觉模型从设计稿原图逐字读出的, pageTitle / pageSubtitle /
  topbarSearchPlaceholder / topbarUserName / topbarUserRole / brandName / brandTagline /
  upgradeTitle / upgradeDesc / upgradeCta / navItems 必须原样照抄这些值, 不得另拟

【颜色/字号/文本素材】
{ir_json}

请规划文件结构并通过函数调用输出。"""
    model = get_structured_model(McpCodePlan)
    result = await with_retry(
        model,
        [SystemMessage(content=CODE_PLAN_SYSTEM_PROMPT), HumanMessage(content=human_prompt)],
        max_retries=3,
    )
    plan = result.model_dump()

    # 规范化: 只保留合法组件路径 (页面/侧边栏/顶栏由布局生成器产出, 不再交给模型)
    valid = [
        f for f in plan["files"]
        if re.match(r"^/src/components/[A-Za-z][\w]*\.vue$", f.get("path", ""))
        and f["path"].rsplit("/", 1)[-1].replace(".vue", "") not in {"SideNav", "TopBar"}
    ]
    for f in valid:
        f["kind"] = "component"
    if not valid:
        valid = [{"path": "/src/components/MainContent.vue", "kind": "component", "brief": "设计稿主内容区"}]
    plan["files"] = valid[:6]

    logger.info(
        "✅ [MCP Flow] 规划完成: %s, 组件 %d 个, 菜单 %d 项, 按钮 %d 个",
        plan["productName"], len(valid),
        len(plan.get("navItems") or []), len(plan.get("buttons") or []),
    )
    return {
        "codePlan": {
            "product": {"name": plan["productName"]},
            "designNotes": plan["designNotes"],
            "bodyBackground": plan["bodyBackground"],
            "primaryColor": plan["primaryColor"],
            "pageTitle": plan.get("pageTitle") or "",
            "pageSubtitle": plan.get("pageSubtitle") or "",
            "topbarSearchPlaceholder": plan.get("topbarSearchPlaceholder") or "",
            "topbarUserName": plan.get("topbarUserName") or "",
            "topbarUserRole": plan.get("topbarUserRole") or "",
            "buttons": plan.get("buttons") or [],
            "navItems": plan.get("navItems") or [],
            "brandName": plan.get("brandName") or "",
            "brandTagline": plan.get("brandTagline") or "",
            "upgradeTitle": plan.get("upgradeTitle") or "",
            "upgradeDesc": plan.get("upgradeDesc") or "",
            "upgradeCta": plan.get("upgradeCta") or "",
            "cards": plan.get("cards") or [],
            "files": plan["files"],
            "pagePath": "/src/pages/DashboardPage.vue",
        }
    }


# ==================== 节点 3: DeepSeek 并行代码生成 ====================
def _build_router_ts(pages: list[dict]) -> str:
    """确定性生成 router.ts (Hash 模式, 首页 path '/')"""
    imports, routes = [], []
    for i, page in enumerate(pages):
        name = page["path"].rsplit("/", 1)[-1].replace(".vue", "")
        imports.append(f"import {name} from './pages/{name}.vue';")
        path = "/" if i == 0 else "/" + re.sub(r"(?<!^)(?=[A-Z])", "-", name).lower()
        routes.append(f"  {{ path: '{path}', component: {name} }},")
    return (
        "import { createRouter, createWebHashHistory } from 'vue-router';\n"
        + "\n".join(imports)
        + "\n\nconst router = createRouter({\n  history: createWebHashHistory(),\n  routes: [\n"
        + "\n".join(routes)
        + "\n  { path: '/:pathMatch(.*)*', redirect: '/' },\n  ],\n});\n\nexport default router;\n"
    )


def _build_styles_css(plan: dict) -> str:
    bg = plan.get("bodyBackground") or "#F9FAFB"
    primary = plan.get("primaryColor") or "#4F46E5"
    return f""":root {{
  --color-primary: {primary};
  --color-background: {bg};
}}

body {{
  font-family: system-ui, -apple-system, 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', sans-serif;
  background: {bg};
  color: #111827;
  line-height: 1.5;
  margin: 0;
}}
"""


def _compact_ir(ir: dict) -> str:
    """给生成模型看的精简设计规范: DeepSeek Flash 视觉解析链路直接输出大模型解析结果"""
    if ir.get("designSpec"):
        spec = ir.get("designSpec") or {}
        layout_spec = spec.get("layout") or {}
        payload = {
            "source": ir.get("source"),
            "model": ir.get("model"),
            "canvas": ir.get("canvas"),
            "page": spec.get("page"),
            "palette": (spec.get("palette") or [])[:10],
            "typography": spec.get("typography"),
            "layout": {
                "type": layout_spec.get("type"),
                "sidebar": layout_spec.get("sidebar"),
                "topbar": layout_spec.get("topbar"),
                "header": layout_spec.get("header"),
                "content": layout_spec.get("content"),
            },
            "cards": [
                {
                    "id": c.get("id"), "kind": c.get("kind"), "title": c.get("title"),
                    "x": c.get("x"), "y": c.get("y"), "w": c.get("w"), "h": c.get("h"),
                    "background": c.get("background"), "borderRadius": c.get("borderRadius"),
                    "colors": [x.get("hex") for x in (c.get("colors") or []) if isinstance(x, dict)],
                }
                for c in (spec.get("cards") or [])
            ],
            "note": "以上布局/颜色/文字均由 DeepSeek Flash 识图解析, 是唯一权威设计规范: 尺寸与 hex 必须照抄",
        }
        return json.dumps(payload, ensure_ascii=False)
    # 兼容旧像素蓝图 (仅旧缓存/测试使用)
    bp = ir.get("blueprint") or {}
    vis = ir.get("vision") or {}
    ocr = [t for t in (ir.get("ocrTexts") or []) if (t.get("text") or "").strip()]
    payload = {
        "canvas": (bp.get("canvas") or ir.get("canvas")),
        "pageBg": (bp.get("page") or {}).get("bg"),
        "accent": bp.get("accent"),
        "palette": (bp.get("palette") or ir.get("palette") or [])[:8],
        "fontSizes": (ir.get("fontSizes") or [])[:8],
        "ocrTexts": [t.get("text") for t in ocr][:24],
        "radiiHint": "卡片圆角 14~16px, 按钮/输入框 10~12px, 小标签 6~8px (不要用 IR 里 <8px 的 radius 当卡片圆角)",
        "note": "OCR 文本是整行合并的低质量结果, 中文多为乱码: 数字/货币/百分比可信并原样保留, 中文按语义改写",
    }
    if vis:
        regions = vis.get("regions") or {}
        payload["visionCopy"] = {
            "pageTitle": vis.get("pageTitle"),
            "pageSubtitle": vis.get("pageSubtitle"),
            "nav": [n.get("label") for n in (vis.get("nav") or []) if n.get("label")],
            "topbar": vis.get("topbar"),
            "brand": vis.get("brand"),
            "upgrade": vis.get("upgrade"),
            "buttons": [
                f"{cid}={r.get('text')}" for cid, r in regions.items()
                if r.get("role") == "button" and r.get("text")
            ],
            "cards": {
                cid: {k: v for k, v in r.items() if v}
                for cid, r in regions.items() if r.get("role") != "button"
            },
            "note": "以上是视觉模型从设计稿原图逐字读出的文案, 是唯一权威文案源: 对应字段必须照抄, 不要另拟, OCR 仅作数字校验",
        }
        payload["note"] = "优先使用 visionCopy 的文案; OCR 中文多为乱码, 仅用数字/百分比做校验"
    return json.dumps(payload, ensure_ascii=False)


_ROOT_TAG_RE = re.compile(
    r"(<template[^>]*>\s*)(<([a-zA-Z][\w.-]*)((?:[^>\"']|\"[^\"]*\"|'[^']*')*)>)",
    re.S,
)
_SIZE_CLS_RE = re.compile(
    r"\b(?:w|h)-(?:\[[^\]]*\]|full|screen|auto|fit|min|max)(?=[\s\"']|$)"
)


def _enforce_root_size(code: str, w: int, h: int) -> tuple[str, bool]:
    """把组件根元素的宽高压回蓝图真值。

    模型经常把不属于自己的区块(相邻按钮、其他卡片)也画进组件, 根元素宽度随之膨胀,
    在页面 flex 行里会把同一行的其他卡片挤到画布外。这里直接改写根元素 class,
    保证组件占位与设计稿一致 —— 越界内容即使存在也不会破坏整页网格。
    """
    m = _ROOT_TAG_RE.search(code)
    if not m:
        return code, False
    open_tag = m.group(2)
    cm = re.search(r'class="([^"]*)"', open_tag)
    if not cm:
        # 根元素没有 class: 补一个
        new_tag = open_tag[:-1] + f' class="w-[{w}px] h-[{h}px]">'
        return code[: m.start(2)] + new_tag + code[m.end(2):], True
    cls = cm.group(1)
    stripped = _SIZE_CLS_RE.sub(" ", cls)
    stripped = re.sub(r"\s+", " ", stripped).strip()
    cls_new = f"w-[{w}px] h-[{h}px] {stripped}".strip()
    if cls_new == cls:
        return code, True
    new_tag = open_tag[: cm.start(1)] + cls_new + open_tag[cm.end(1):]
    return code[: m.start(2)] + new_tag + code[m.end(2):], True


def _card_pad(card: dict, default: int = 24) -> int:
    """卡片内边距: 优先用 DeepSeek 视觉解析值, 旧蓝图退回像素实测"""
    direct = _px(card.get("padding"))
    if direct:
        return direct
    spec_pad = _px(((card.get("spec") or {}).get("padding")))
    if spec_pad:
        return spec_pad
    xs = [s["x"] for s in (card.get("swatches") or [])]
    xs += [b["x"] for b in (card.get("bands") or [])]
    xs = [x for x in xs if isinstance(x, (int, float)) and x > 0]
    return int(min(xs)) if xs else default


async def _gen_one_file(sem: asyncio.Semaphore, spec: dict, plan: dict, ir_json: str,
                        layout_brief: str, user_prompt: str, all_paths: list[str],
                        owned: list[dict] | None = None) -> dict:
    async with sem:
        owned_txt = ""
        if owned:
            rows = "; ".join(
                f"{c['id']} 宽{c['w']}px 高{c['h']}px 底色{c['bg']}"
                + (f" 骨架[{c.get('layout')}]" if c.get("layout") else "")
                for c in owned
            )
            lead = owned[0]
            gap = int(owned[1]["x"] - (lead["x"] + lead["w"])) if len(owned) > 1 else 0
            inner = "\n".join(
                f"- {c['id']} 内部骨架: {_card_inner_desc(c)}"
                for c in owned
                if _card_inner_desc(c)
            )
            copy = [
                f"- {c['id']} 文案: {_card_text_desc(c)}"
                for c in owned
                if _card_text_desc(c)
            ]
            owned_txt = (
                f"\n【本组件负责的卡片】{rows}\n"
                + (
                    "【卡片文案 — 视觉模型从设计稿原图逐字读出, 必须一字不差照抄, 禁止改写/换序/编造】\n"
                    + "\n".join(copy) + "\n"
                    if copy else ""
                )
                + (f"【卡片内部结构 — 像素实测, 必须照做】\n{inner}\n" if inner else "")
                + (
                    f"→ 组件根元素必须是 flex 横排 (flex-row), 卡片之间间距 gap-[{gap}px]; "
                    f"每张卡片宽度必须严格等于上面各自的值 (不要做成等宽 grid), 高度统一 {lead['h']}px, "
                    f"底色 {lead['bg']}、圆角 16px、padding {_card_pad(lead)}px\n"
                    if len(owned) > 1 else
                    f"→ 组件根元素尺寸 {lead['w']}×{lead['h']}px, 底色 {lead['bg']}, 圆角 16px, "
                    f"padding {_card_pad(lead)}px (实测内边距, 不要用 24px)\n"
                )
            )
        human_prompt = f"""【用户需求】
{user_prompt or "精准还原设计稿"}

【页面结构伪代码 — 这是唯一布局规范 (尺寸/间距/颜色直接抄, 不得改数值)】
{layout_brief}
{owned_txt}
【项目文件清单 (导入路径必须与此一致)】
{chr(10).join(all_paths)}

【当前要生成的文件】
路径: {spec["path"]}
类型: {spec["kind"]}
说明: {spec.get("brief") or ""}

【颜色/字号/文本素材 (布局以外只从这里取)】
{ir_json}

交付前自检:
1. 根元素尺寸与【本组件负责的卡片】完全一致
2. 若负责多张卡片: 横向排列且各自宽度精确, 不写成等宽 grid
3. 数字/百分比原样保留; 中文按卡片语义写产品化文案
4. 表格/列表的行数与列数必须与【卡片文案】里给出的完全一致: 给了 6 行就必须渲染 6 行,
   少一行或多一行都算失败; 表头几列、每行几格也照抄, 不允许为"放得下"而裁掉行
5. 字号必须用【卡片内部结构】里给出的实测 px 值, 不允许统一成 13/15px 这类经验值
6. 按钮: 底色实测为近白时用白底 + 深色文字 + 浅边框; 实测为彩色时用该彩色底 + 白字。
   严禁出现白底白字
7. 组件里出现的每一段文字(含每个数字、每个百分比)都必须能在【卡片文案】里逐字找到。
   找不到的就是编造, 必须删掉 —— 尤其不要给指标卡补"较上月新增 X 人""同比 X%"这类原文没有的
   数字, 也不要给底部小字扩写成一句话
8. 指标卡: 左侧图标块与右侧文字列是【并排】的两个 flex 子元素, 不许用 absolute 定位,
   不许让图标压到文字; 图标块宽度用实测值, 文字列 flex-1

只输出该文件完整代码。"""
        model = get_deepseek_model()
        if os.getenv("DEBUG_PROMPT"):
            try:
                _dbg = Path(os.getenv("DEBUG_PROMPT"))
                _dbg.mkdir(parents=True, exist_ok=True)
                (_dbg / (spec["path"].strip("/").replace("/", "_") + ".txt")).write_text(
                    human_prompt, encoding="utf-8"
                )
            except Exception:  # noqa: BLE001
                pass
        messages = [SystemMessage(content=CODE_GEN_SYSTEM_PROMPT), HumanMessage(content=human_prompt)]
        last_error: Exception | None = None
        for attempt in range(1, 4):
            try:
                ai = await model.ainvoke(messages)
                code = strip_markdown_fences(normalize_code_content(str(ai.content))) or ""
                code = code.strip()
                if not code:
                    raise ValueError("输出为空")
                if spec["path"].endswith(".vue"):
                    if "<template>" not in code or "</template>" not in code or "<script" not in code:
                        raise ValueError("SFC 不完整: 必须包含 <script setup lang=\"ts\"> 与完整闭合的 <template> 块")
                    if owned:
                        if len(owned) > 1:
                            want_w = sum(c["w"] for c in owned) + gap * (len(owned) - 1)
                            want_h = max(c["h"] for c in owned)
                        else:
                            want_w, want_h = owned[0]["w"], owned[0]["h"]
                        code, patched = _enforce_root_size(code, want_w, want_h)
                        if patched:
                            logger.info(
                                "[MCP Flow] %s 根元素尺寸已校正为 %d×%d", spec["path"], want_w, want_h
                            )
                logger.info("✅ [MCP Flow] %s 生成完成 (%d chars, attempt %d)", spec["path"], len(code), attempt)
                return {"path": spec["path"], "content": code}
            except Exception as error:  # noqa: BLE001
                last_error = error
                logger.warning("[MCP Flow] %s 第 %d 次生成失败: %s", spec["path"], attempt, error)
                messages = [
                    SystemMessage(content=CODE_GEN_SYSTEM_PROMPT),
                    HumanMessage(content=human_prompt
                                 + f"\n\n⚠️ 上一次生成失败: {error}\n请修正后重新输出完整代码。"),
                ]
        raise RuntimeError(f"文件 {spec['path']} 生成失败: {last_error}")


async def code_gen_node(state: McpState) -> dict:
    plan = state.get("codePlan") or {}
    files_spec = plan.get("files") or []
    blueprint = (state.get("designIR") or {}).get("blueprint") or {}
    design_ir = state.get("designIR") or {}
    layout_brief = design_ir.get("layoutBrief") or ""
    ir_json = _compact_ir(design_ir)
    # 选中技能时: 把技能的专业流程提示词附在用户需求后面, 传给每个文件的代码生成提示词
    user_prompt = "\n".join(
        part for part in [state.get("textPrompt") or "", str(state.get("skillPrompt") or "").strip()] if part
    )

    # cardId -> 组件名 (模型给的映射, 组件名必须是实际存在的文件)
    available = {f["path"].rsplit("/", 1)[-1].replace(".vue", "") for f in files_spec}
    component_by_card: dict[str, str] = {}
    for slot in plan.get("cards") or []:
        card_id = (slot.get("cardId") or "").strip()
        comp = sanitize_component_name(slot.get("component") or "")
        if card_id and comp in available:
            component_by_card[card_id] = comp

    # 标题行里的卡片 = 页面壳渲染的按钮, 不能归属给内容组件。
    # 新的 DeepSeek 视觉蓝图把页头按钮放在 blueprint.header, 不再占用 cards。
    all_cards = blueprint.get("cards") or []
    header_spec = blueprint.get("header") if isinstance(blueprint.get("header"), dict) else None
    if header_spec and (header_spec.get("title") or header_spec.get("subtitle") or header_spec.get("buttons")):
        button_ids: set[str] = set()
    else:
        top_h = _px((blueprint.get("topbar") or {}).get("height"))
        header_bands = blueprint.get("headerBands") or []
        button_ids = set()
        for row in _group_rows(all_cards) if all_cards else []:
            row_y = row[0]["y"] - top_h
            row_bottom = row_y + max(c["h"] for c in row)
            if any(row_y - 6 <= (b["y"] - top_h) <= row_bottom for b in header_bands):
                button_ids = {c["id"] for c in row}
                break
    for cid in button_ids:
        component_by_card.pop(cid, None)

    # 兜底: 未被映射到的卡片按顺序分给组件, 保证页面不会出现空占位
    card_ids = [c["id"] for c in all_cards if c["id"] not in button_ids]
    unmapped = [cid for cid in card_ids if cid not in component_by_card]
    if unmapped and available:
        comps = [f["path"].rsplit("/", 1)[-1].replace(".vue", "") for f in files_spec]
        for i, cid in enumerate(unmapped):
            component_by_card[cid] = comps[min(i, len(comps) - 1)]

    page_path = plan.get("pagePath") or "/src/pages/DashboardPage.vue"
    page_name = page_path.rsplit("/", 1)[-1].replace(".vue", "")
    all_paths = list(component_by_card.values()) + [page_path, "/src/router.ts", "/src/styles.css"]
    all_paths = list(dict.fromkeys(all_paths))

    logger.info("--- [MCP Flow] Code Gen Start: %d 个组件并行 (DeepSeek) ---", len(files_spec))
    sem = asyncio.Semaphore(3)
    by_card = {c["id"]: c for c in (blueprint.get("cards") or [])}

    def _owned(spec: dict) -> list[dict]:
        name = spec["path"].rsplit("/", 1)[-1].replace(".vue", "")
        got = [
            by_card[cid] for cid, comp in component_by_card.items()
            if comp == name and cid in by_card
        ]
        # 必须按几何顺序, 多卡组件的宽度/间距是按相邻卡片算的
        return sorted(got, key=lambda c: (c["y"], c["x"]))

    results = await asyncio.gather(*[
        _gen_one_file(sem, spec, plan, ir_json, layout_brief, user_prompt, all_paths, _owned(spec))
        for spec in files_spec
    ])

    # 布局壳由确定性生成器产出 (模板层级/尺寸/菜单项数 100% 按像素测量)
    shell: list[dict] = []
    if blueprint:
        try:
            comps_for_page = {
                cid: name for cid, name in component_by_card.items()
                if name in {f["path"].rsplit("/", 1)[-1].replace(".vue", "") for f in files_spec}
            }
            if blueprint.get("sidebar"):
                shell.append({"path": "/src/components/SideNav.vue",
                              "content": build_sidebar(blueprint, plan)})
            if blueprint.get("topbar"):
                shell.append({"path": "/src/components/TopBar.vue",
                              "content": build_topbar(blueprint, plan)})
            shell.append({"path": page_path,
                          "content": build_page(blueprint, plan, page_name, comps_for_page)})
            logger.info("✅ [MCP Flow] 布局壳已按像素蓝图生成: SideNav/TopBar/%s", page_name)
        except Exception as error:  # noqa: BLE001
            logger.warning("[MCP Flow] 布局壳生成失败, 退回模型输出: %s", error)
            shell = []

    components = [r for r in results if r["path"].startswith("/src/components/")]
    if shell:
        # 页面里没被引用的组件直接丢弃 (模型会多规划, 避免文件树噪声与死代码)
        page_src = next((s["content"] for s in shell if s["path"].startswith("/src/pages/")), "")
        kept = []
        for comp in components:
            name = comp["path"].rsplit("/", 1)[-1].replace(".vue", "")
            if f"<{name}" in page_src:
                kept.append(comp)
            else:
                logger.info("[MCP Flow] 丢弃未被引用的组件: %s", comp["path"])
        components = kept
    if not shell:
        page_spec = next((f for f in files_spec if f["kind"] == "page"), None)
        pages = [r for r in results if r["path"].startswith("/src/pages/")]
        if page_spec and not pages:
            pages = await asyncio.gather(*[
                _gen_one_file(sem, page_spec, plan, ir_json, layout_brief, user_prompt, all_paths)
            ])
    else:
        pages = [{"path": s["path"], "content": s["content"]}
                 for s in shell if s["path"].startswith("/src/pages/")]
    shell_components = [s for s in shell if s["path"].startswith("/src/components/")]

    return {
        "pagesCode": pages,
        "componentsCode": components + shell_components,
        "styles": {"path": "/src/styles.css", "content": _build_styles_css(plan)},
        "app": {"path": "/src/router.ts", "content": _build_router_ts(pages)},
        "codeGen": {
            "fileCount": len(components) + len(shell) + 2,
            "files": [r["path"] for r in components] + [s["path"] for s in shell],
            "shell": [s["path"] for s in shell],
        },
    }


# ==================== 主图 ====================
def build_mcp_agent():
    builder = StateGraph(McpState)
    builder.add_node("designParseNode", design_parse_node)
    builder.add_node("codePlanNode", code_plan_node)
    builder.add_node("codeGenNode", code_gen_node)
    builder.add_node("assembleNode", assemble_node)
    builder.add_node("postProcessNode", post_process_node)
    builder.add_node("verifyNode", verify_node)

    builder.add_edge(START, "designParseNode")
    builder.add_edge("designParseNode", "codePlanNode")
    builder.add_edge("codePlanNode", "codeGenNode")
    builder.add_edge("codeGenNode", "assembleNode")
    builder.add_edge("assembleNode", "postProcessNode")
    builder.add_edge("postProcessNode", "verifyNode")
    builder.add_edge("verifyNode", END)
    return builder.compile(checkpointer=MemorySaver())


mcp_agent = build_mcp_agent()