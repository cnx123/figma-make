"""确定性布局壳生成器
像素蓝图 -> Vue 单文件组件代码 (页面 / 侧边栏 / 顶栏)

布局是纯几何, 交给模型生成会丢标题、丢区块、写错菜单项数;
这里直接从像素测量结果生成, 保证 1px 不差。模型只负责卡片组件的内容。
"""
import re

ICON_TABLE = [
    ("导出", "Download"), ("下载", "Download"), ("上传", "Upload"),
    ("日期", "Calendar"), ("时间", "Calendar"), ("日历", "Calendar"),
    ("筛选", "SlidersHorizontal"), ("搜索", "Search"),
    ("新增", "Plus"), ("添加", "Plus"), ("创建", "Plus"),
    ("设置", "Settings"), ("配置", "Settings"),
    ("刷新", "RefreshCw"), ("导出", "Download"), ("更多", "MoreHorizontal"),
    ("通知", "Bell"), ("消息", "MessageSquare"),
]


def _icon_for(text: str) -> str:
    for key, icon in ICON_TABLE:
        if key in (text or ""):
            return icon
    return "ChevronRight"


def _px(value) -> int:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return 0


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


def detect_nav(blueprint: dict) -> tuple[int, int, int]:
    """从侧边栏行带测出 (菜单项数, 项高, 项间距); 测不出时给保守默认"""
    bands = blueprint.get("sidebarBands") or []
    if not bands:
        return 4, 52, 8
    import itertools

    centers = [(b["y"] + b["h"] / 2, b) for b in bands]
    best: list = []
    for i, step in itertools.product(range(len(centers)), (56, 60, 62, 64, 66, 68, 72)):
        chain = [centers[i]]
        for j in range(i + 1, len(centers)):
            if abs(centers[j][0] - (chain[-1][0] + step)) <= 4:
                chain.append(centers[j])
        if len(chain) > len(best):
            best = chain
    if len(best) < 3:
        return 4, 52, 8
    item_h = _px(max(b[1]["h"] for b in best))
    gaps = [best[k + 1][0] - best[k][0] for k in range(len(best) - 1)]
    step = sorted(gaps)[len(gaps) // 2]
    return len(best), item_h, max(0, int(round(step - item_h)))


def _vision(blueprint: dict) -> dict:
    """视觉语义层结果 (没有就返回空 dict, 所有取值都走 or 兜底)"""
    return blueprint.get("vision") or {}


def build_sidebar(blueprint: dict, plan: dict) -> str:
    """侧边栏: 深色底 + 品牌区 + 导航列表(项数由行带测量强制) + 底部升级卡片"""
    sidebar = blueprint.get("sidebar") or {}
    canvas = blueprint.get("canvas") or {}
    vis = _vision(blueprint)
    brand = vis.get("brand") or {}
    upgrade = vis.get("upgrade") or {}
    width = _px(sidebar.get("width")) or 240
    height = _px(canvas.get("height")) or 900
    bg = sidebar.get("bg") or "#121530"
    accent = plan.get("primaryColor") or blueprint.get("accent") or "#3F4EEB"

    def luminance(hex_color: str) -> float:
        h = (hex_color or "#000000").lstrip("#")
        try:
            r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
        except ValueError:
            return 0.0
        return (0.299 * r + 0.587 * g + 0.114 * b) / 255

    # 侧边栏文字色: 深底用浅色, 浅底用深色
    on_dark = luminance(bg) < 0.5
    title_color = "#FFFFFF" if on_dark else "#121530"
    muted_color = "#8A8FA8" if on_dark else "#6B7280"
    card_bg = "#1C2040" if on_dark else "#F4F5F7"

    # 菜单项数与样式来自行带测量
    nav_count, item_h, item_gap = detect_nav(blueprint)
    nav_count = plan.get("_navCount") or nav_count

    # 菜单文案优先取视觉读取结果 (逐字照抄设计稿), 其次模型规划, 最后占位
    nav_vis = [n.get("label") for n in (vis.get("nav") or []) if n.get("label")]
    active_index = next(
        (i for i, n in enumerate(vis.get("nav") or []) if n.get("selected")), 0
    )
    raw_items = [t for t in (plan.get("navItems") or []) if t]
    # 视觉层读到的菜单项比像素行带多时, 以视觉层为准 —— 行带在浅色侧边栏上会少数
    if len(nav_vis) > nav_count:
        nav_count = len(nav_vis)
    items = (nav_vis + raw_items + ["菜单项"] * nav_count)[:nav_count]
    active_index = min(active_index, nav_count - 1) if nav_count else 0

    menu_rows = "\n".join(
        f"""        <div
          class="h-[{item_h}px] rounded-[12px] flex items-center gap-[14px] px-[18px]"
          :class="activeIndex === {i} ? 'bg-[{accent}]' : ''"
        >
          <component
            :is="navIcons[{i}]"
            class="w-[20px] h-[20px]"
            :class="activeIndex === {i} ? 'text-[#FFFFFF]' : 'text-[{muted_color}]'"
          />
          <span
            class="text-[15px] leading-[20px]"
            :class="activeIndex === {i} ? 'text-[#FFFFFF] font-[600]' : 'text-[{muted_color}] font-[400]'"
          >{{{{ navLabels[{i}] }}}}</span>
        </div>"""
        for i in range(nav_count)
    )

    icon_names = ["LayoutDashboard", "BarChart3", "FileText", "Users", "Settings", "PieChart", "Bell", "Wallet"]
    icons_literal = ", ".join(icon_names[i % len(icon_names)] for i in range(nav_count))
    labels_literal = ", ".join(f"'{t}'" for t in items)
    icon_imports = ", ".join(
        sorted({icon_names[i % len(icon_names)] for i in range(nav_count)} | {"Sparkles"})
    )

    return f"""<script setup lang="ts">
import {{ {icon_imports} }} from 'lucide-vue-next'

const activeIndex = {active_index}
const navIcons = [{icons_literal}]
const navLabels = [{labels_literal}]
</script>

<template>
  <aside class="w-[{width}px] h-[{height}px] bg-[{bg}] flex flex-col shrink-0">
    <div class="flex items-center gap-[14px] px-[28px] pt-[34px]">
      <div class="w-[44px] h-[44px] rounded-[12px] bg-[{accent}] flex items-center justify-center shrink-0">
        <Sparkles class="w-[22px] h-[22px] text-[#FFFFFF]" />
      </div>
      <div class="flex flex-col">
        <span class="text-[20px] font-[700] text-[{title_color}] leading-[26px]">{brand.get("name") or plan.get("brandName") or "Nova"}</span>
        <span class="text-[12px] font-[400] text-[{muted_color}] leading-[16px]">{brand.get("tagline") or plan.get("brandTagline") or "数据分析平台"}</span>
      </div>
    </div>

    <nav class="flex flex-col gap-[{item_gap}px] px-[20px] mt-[44px]">
{menu_rows}
    </nav>

    <div class="mt-auto mx-[20px] mb-[28px] rounded-[16px] bg-[{card_bg}] px-[20px] py-[22px]">
      <div class="flex items-center gap-[10px]">
        <div class="w-[32px] h-[32px] rounded-[10px] bg-[{accent}] flex items-center justify-center shrink-0">
          <Sparkles class="w-[18px] h-[18px] text-[#FFFFFF]" />
        </div>
        <span class="text-[16px] font-[700] text-[{title_color}] leading-[22px]">{upgrade.get("title") or plan.get("upgradeTitle") or "升级专业版"}</span>
      </div>
      <p class="mt-[12px] text-[12px] font-[400] text-[{muted_color}] leading-[18px]">{upgrade.get("desc") or plan.get("upgradeDesc") or "解锁全部高级功能与无限导出额度"}</p>
      <button class="mt-[16px] w-full h-[40px] rounded-[10px] bg-[{accent}] text-[14px] font-[600] text-[#FFFFFF]">{upgrade.get("cta") or plan.get("upgradeCta") or "立即升级"}</button>
    </div>
  </aside>
</template>
"""


def build_topbar(blueprint: dict, plan: dict) -> str:
    """顶栏: 高度由像素测量; 左搜索框 + 右通知/用户"""
    topbar = blueprint.get("topbar") or {}
    content = blueprint.get("content") or {}
    tb_vis = _vision(blueprint).get("topbar") or {}
    height = _px(topbar.get("height")) or 88
    bg = topbar.get("bg") or "#FFFFFF"
    width = _px(content.get("width")) or 1200
    accent = plan.get("primaryColor") or "#3F4EEB"
    placeholder = tb_vis.get("searchPlaceholder") or plan.get("topbarSearchPlaceholder") or "搜索项目、报表或用户..."
    role_text = tb_vis.get("userRole") or plan.get("topbarUserRole") or "产品经理"
    uname = (tb_vis.get("userName") or plan.get("topbarUserName") or "Jessica Lee").strip()
    if uname.isascii():
        initial = "".join(w[0] for w in uname.split()[:2]).upper() or "U"
    else:
        initial = uname[-2:] if len(uname) >= 2 else uname
    return f"""<template>
  <header class="w-full h-[{height}px] bg-[{bg}] flex items-center justify-between px-[34px] shrink-0">
    <div class="w-[420px] h-[44px] rounded-[12px] bg-[#F4F5F7] flex items-center gap-[10px] px-[16px]">
      <Search class="w-[18px] h-[18px] text-[#8A8F9E]" />
      <span class="text-[14px] font-[400] text-[#8A8F9E]">{placeholder}</span>
    </div>

    <div class="flex items-center gap-[24px]">
      <div class="relative">
        <Bell class="w-[22px] h-[22px] text-[#4B5563]" />
        <span class="absolute -top-[2px] -right-[2px] w-[8px] h-[8px] rounded-full bg-[#EF4444]"></span>
      </div>
      <div class="flex items-center gap-[12px]">
        <div class="w-[40px] h-[40px] rounded-full bg-[{accent}] flex items-center justify-center">
          <span class="text-[14px] font-[700] text-[#FFFFFF]">{initial}</span>
        </div>
        <div class="flex flex-col">
          <span class="text-[15px] font-[600] text-[#121530] leading-[20px]">{uname}</span>
          <span class="text-[12px] font-[400] text-[#8A8F9E] leading-[16px]">{role_text}</span>
        </div>
        <ChevronDown class="w-[16px] h-[16px] text-[#8A8F9E]" />
      </div>
    </div>
  </header>
</template>

<script setup lang="ts">
import {{ Search, Bell, ChevronDown }} from 'lucide-vue-next'
</script>
"""


_PRIMARY_WORDS = (
    "导出", "下载", "保存", "提交", "创建", "新建", "发布", "确认", "立即", "生成", "开始", "升级", "购买", "支付",
)
_SECONDARY_WORDS = (
    "选择", "筛选", "取消", "查看", "搜索", "更多", "重置", "切换", "全部", "返回", "关闭", "排序",
)


def _button_text_of(btn) -> str:
    if isinstance(btn, dict):
        return str(btn.get("text") or "")
    return str(btn or "")


def _role_of(text: str) -> str:
    if any(w in text for w in _PRIMARY_WORDS):
        return "primary"
    if any(w in text for w in _SECONDARY_WORDS):
        return "secondary"
    return "neutral"


def _button_pools(buttons: list) -> dict[str, list[str]]:
    pools: dict[str, list[str]] = {"primary": [], "secondary": [], "neutral": []}
    for btn in buttons:
        text = _button_text_of(btn).strip()
        if text:
            pools[_role_of(text)].append(text)
    return pools


def _take_button_text(pools: dict[str, list[str]], is_primary: bool) -> str:
    """强调色实心按钮优先取"主操作"文案, 白色描边按钮优先取"次要操作"文案"""
    order = ("primary", "neutral", "secondary") if is_primary else ("secondary", "neutral", "primary")
    for key in order:
        if pools.get(key):
            return pools[key].pop(0)
    return ""


def build_page(blueprint: dict, plan: dict, page_name: str, component_by_card: dict[str, str]) -> str:
    """主页面: 严格按像素蓝图装配 root / SideNav / main / TopBar / content / rows / columns"""
    canvas = blueprint.get("canvas") or {}
    content = blueprint.get("content") or {}
    sidebar = blueprint.get("sidebar") or {}
    topbar = blueprint.get("topbar") or {}
    cards = blueprint.get("cards") or []
    total_w = _px(canvas.get("width")) or 1440
    total_h = _px(canvas.get("height")) or 900
    main_x = _px(content.get("x"))
    main_w = _px(content.get("width")) or total_w
    top_h = _px(topbar.get("height"))
    page_bg = (blueprint.get("page") or {}).get("bg") or "#F4F4F6"
    accent = plan.get("primaryColor") or blueprint.get("accent") or "#3F4EEB"
    vis = _vision(blueprint)
    page_title = vis.get("pageTitle") or plan.get("pageTitle") or "页面标题"
    page_subtitle = vis.get("pageSubtitle") or plan.get("pageSubtitle") or "今天也要加油"

    left = min((c["x"] for c in cards), default=main_x) - main_x
    right = main_x + main_w - max((c["x"] + c["w"] for c in cards), default=main_x + main_w)
    pad_top = max(0, min((c["y"] for c in cards), default=top_h) - top_h)
    pad_bottom = max(0, total_h - max((c["y"] + c["h"] for c in cards), default=total_h))

    header_bands = blueprint.get("headerBands") or []
    rows = _group_rows(cards) if cards else []
    has_sidebar = bool(sidebar)
    has_topbar = bool(topbar)

    used_components: list[str] = []
    buttons = plan.get("buttons") or []
    pools = _button_pools(buttons)
    icons_needed: set[str] = set()
    body_lines: list[str] = []

    prev_bottom = None
    skip: set[str] = set()
    button_index = 0

    for bi, row in enumerate(rows, start=1):
        live = [c for c in row if c["id"] not in skip]
        if not live:
            continue
        row_y = _px(live[0]["y"]) - top_h
        row_h = max(_px(c["h"]) for c in live)
        row_gaps = [live[k + 1]["x"] - (live[k]["x"] + live[k]["w"]) for k in range(len(live) - 1)]
        row_gap = int(round(sorted(row_gaps)[len(row_gaps) // 2])) if row_gaps else 24
        mt = max(0, row_y - prev_bottom) if prev_bottom is not None else None
        row_bands = [b for b in header_bands if row_y - 6 <= (b["y"] - top_h) <= row_y + row_h]
        # 兜底: 首行的卡片全部挤在右侧(左侧空出一大块) -> 左侧必然是标题区, 即使行带没测出来
        if not row_bands and prev_bottom is None and live[0]["x"] - main_x > main_w * 0.3:
            row_bands = [{"y": live[0]["y"], "h": int(row_h / 1.6) or 32,
                          "x": live[0]["x"], "w": 1, "fontSize": 28}]

        # 嵌套列: 下一行只有 1 张卡, 与本行某卡同宽同右边缘
        nested: dict[str, list[dict]] = {}
        if bi < len(rows) and len(rows[bi]) == 1 and rows[bi][0]["id"] not in skip:
            tail = rows[bi][0]
            anchor = next(
                (c for c in live
                 if abs(c["w"] - tail["w"]) <= 0.08 * max(c["w"], tail["w"])
                 and abs((c["x"] + c["w"]) - (tail["x"] + tail["w"])) <= 0.08 * tail["w"]),
                None,
            )
            if anchor is not None:
                nested[anchor["id"]] = [anchor, tail]
                skip.add(tail["id"])

        if row_bands:
            # 标题行: 左标题组 + 右按钮组
            sizes = [b.get("fontSize") for b in row_bands if b.get("fontSize")]
            title_px = sizes[0] if sizes else 28
            sub_px = sizes[1] if len(sizes) > 1 else max(13, title_px // 2)
            title_lh = row_bands[0].get("h") or int(title_px * 1.25)
            sub_lh = row_bands[1].get("h") if len(row_bands) > 1 else int(sub_px * 1.25)
            # 副标题上边距 = 副标题行顶(相对行首) - 标题行高
            sub_mt = 8
            if len(row_bands) > 1:
                sub_rel = (row_bands[1]["y"] - top_h) - row_y
                sub_mt = max(0, int(round(sub_rel - title_lh)))
            body_lines.append(
                f'        <div class="flex items-start justify-between h-[{row_h}px]">\n'
                f'          <div class="flex flex-col">\n'
                f'            <h1 class="text-[{title_px}px] font-[700] text-[#121522] leading-[{title_lh}px]">{page_title}</h1>\n'
                f'            <p class="mt-[{sub_mt}px] text-[{sub_px}px] font-[400] text-[#7A8194] leading-[{sub_lh}px]">{page_subtitle}</p>\n'
                f'          </div>\n'
                f'          <div class="flex items-center gap-[{row_gap}px]">'
            )
            for card in live:
                btn = buttons[button_index] if button_index < len(buttons) else {}
                button_index += 1
                # 按底色亮度判主次: 白名单判不出 #FDFCFD / #FAFAFA 这类近白底, 会把白底按钮当主按钮,
                # 生成出"白底白字"看不见的按钮
                _b = (card.get("bg") or "#FFFFFF").lstrip("#")
                try:
                    _r, _g, _b2 = (int(_b[i:i + 2], 16) for i in (0, 2, 4))
                    _lum = (0.299 * _r + 0.587 * _g + 0.114 * _b2) / 255
                except ValueError:
                    _lum = 1.0
                is_primary = _lum < 0.84
                # 文案优先级: 视觉模型在本卡片位置逐字读到的文字 > 按主/次角色从模型文案池分配
                card_vis = card.get("vision") or {}
                text = (card_vis.get("text") or "").strip() if card_vis.get("role") == "button" else ""
                if not text:
                    text = _take_button_text(pools, is_primary)
                if not text:
                    text = (btn.get("text") or "按钮") if isinstance(btn, dict) else str(btn)
                # 高度用各自实测值: 设计稿两个按钮本身就不等高(61 / 55), 统一反而更偏
                btn_h = _px(card["h"])
                bg_style = f"bg-[{card['bg']}]" if is_primary else "bg-[#FFFFFF]"
                text_color = "#FFFFFF" if is_primary else "#121530"
                border = "" if is_primary else " border border-[#E8EAF0]"
                icon = _icon_for(text)
                icons_needed.add(icon)
                body_lines.append(
                    f'\n            <button class="w-[{_px(card["w"])}px] h-[{btn_h}px] {bg_style}{border} '
                    f'rounded-[12px] flex items-center justify-center gap-[8px] shadow-[0_1px_2px_rgba(16,24,40,0.04)]">'
                    f'\n              <{icon} class="w-[18px] h-[18px] text-[{text_color}]" />'
                    f'\n              <span class="text-[15px] font-[600] text-[{text_color}]">{text}</span>'
                    f"\n            </button>"
                )
            body_lines.append("\n          </div>\n        </div>")
        else:
            attr = f' mt-[{mt}px]' if mt else ""
            body_lines.append(f'        <div class="{attr.strip()} flex gap-[{row_gap}px]">'.replace(
                'class=" flex', 'class="flex'
            ))
            rendered_comps: set[str] = set()
            for card in live:
                comp = component_by_card.get(card["id"])
                if card["id"] in nested:
                    stack = nested[card["id"]]
                    gap_px = _px(stack[1]["y"]) - (_px(stack[0]["y"]) + _px(stack[0]["h"]))
                    body_lines.append(
                        f'          <div class="flex flex-col gap-[{gap_px}px] w-[{_px(card["w"])}px]">'
                    )
                    for sub in stack:
                        sub_comp = component_by_card.get(sub["id"])
                        if sub_comp:
                            if sub_comp not in rendered_comps:
                                used_components.append(sub_comp)
                                rendered_comps.add(sub_comp)
                                body_lines.append(f"            <{sub_comp} />")
                        else:
                            body_lines.append(
                                f'            <div class="w-[{_px(sub["w"])}px] h-[{_px(sub["h"])}px] '
                                f'bg-[{sub.get("bg") or "#FFFFFF"}] rounded-[16px]"></div>'
                            )
                    body_lines.append("          </div>")
                elif comp:
                    # 同一组件负责多个卡片时只渲染一次 (组件内部自己排成一行)
                    if comp in rendered_comps:
                        continue
                    rendered_comps.add(comp)
                    used_components.append(comp)
                    body_lines.append(f"          <{comp} />")
                else:
                    body_lines.append(
                        f'          <div class="w-[{_px(card["w"])}px] h-[{_px(card["h"])}px] '
                        f'bg-[{card.get("bg") or "#FFFFFF"}] rounded-[16px]"></div>'
                    )
            body_lines.append("        </div>")
        prev_bottom = row_y + row_h

    comp_imports = []
    if has_sidebar:
        comp_imports.append("import SideNav from '../components/SideNav.vue'")
    if has_topbar:
        comp_imports.append("import TopBar from '../components/TopBar.vue'")
    for comp in used_components:
        comp_imports.append(f"import {comp} from '../components/{comp}.vue'")
    icon_import = f"import {{ {', '.join(sorted(icons_needed))} }} from 'lucide-vue-next'" if icons_needed else ""

    script = "\n".join(x for x in [icon_import] + comp_imports if x)
    inner = "\n".join(body_lines)
    sidebar_tag = "    <SideNav />\n" if has_sidebar else ""
    topbar_tag = f"      <TopBar />\n" if has_topbar else ""
    main_class = f"flex flex-col w-[{main_w}px] h-[{total_h}px]" if has_sidebar or has_topbar else "flex flex-col w-full"
    outer_class = "flex" if has_sidebar else "block"

    return f"""<script setup lang="ts">
{script}
</script>

<template>
  <div class="{outer_class} w-[{total_w}px] h-[{total_h}px] bg-[{page_bg}]">
{sidebar_tag}    <main class="{main_class}">
{topbar_tag}      <div class="flex flex-col pl-[{left}px] pr-[{right}px] pt-[{pad_top}px] pb-[{pad_bottom}px]">
{inner}
      </div>
    </main>
  </div>
</template>
"""


def sanitize_component_name(name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9]", "", (name or "").replace(".vue", ""))
    if not base:
        return ""
    return base[0].upper() + base[1:]