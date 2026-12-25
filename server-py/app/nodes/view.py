"""视图构建节点: 组件/页面子图 Worker + layout / style"""
import json
import logging

from langchain_core.messages import HumanMessage, SystemMessage

from ..llm import get_structured_model
from ..mock_utils import try_execute_mock
from ..normalizer import normalize_code_file, normalize_llm_result
from ..prompts.view import (
    COMP_GEN_SYSTEM_PROMPT,
    LAYOUT_GEN_SYSTEM_PROMPT,
    PAGE_GEN_SYSTEM_PROMPT,
    STYLE_GEN_SYSTEM_PROMPT,
)
from ..requirement_audit import (
    build_component_contract_table,
    build_data_inventory,
    format_acceptance_criteria,
    state_user_request,
)
from ..retry import with_retry
from ..schemas import CompGen, LayoutNodeOutput, PageGen, StyleGen

logger = logging.getLogger("server.view")


def _summarize_files(files: list[dict]) -> str:
    if not files:
        return "无"
    return "\n\n".join(
        f"File: {f.get('path')}\nCode:\n{f.get('content') or f.get('code', '')}" for f in files
    )


def _component_prompt(target: dict, context: dict) -> str:
    hooks = context.get("hooks") or []
    services = context.get("services") or []
    utils = context.get("utils") or []
    types = context.get("types") or []
    user_request = str(context.get("userRequest") or "")
    criteria_text = format_acceptance_criteria(context.get("acceptanceCriteria"))

    hooks_list = "\n".join(f"- {h.get('path', '').rsplit('/', 1)[-1].replace('.ts', '')} (路径: {h.get('path')})" for h in hooks)
    services_list = "\n".join(f"- {s.get('path')}" for s in services)
    utils_list = "\n".join(f"- {u.get('path')}" for u in utils)
    types_list = "\n".join(f"- {t.get('path')}" for t in types)

    return f"""
请生成以下组件的 Vue 3 SFC 代码:

【用户原始需求 (组件必须支撑其中点名的交互/功能)】
{user_request or '按组件规格实现'}

【验收标准 (acceptanceCriteria，组件实现必须支撑其中与本组件相关的条目，不得偏离或改成其他业务)】
{criteria_text}

【目标组件】
Path: {target.get('path')}
Spec: {json.dumps(target.get('spec'), ensure_ascii=False, indent=2)}

【🚨 可用 Composables - 必须优先使用！】
{hooks_list or '无可用 Composables'}

**重要**: 如果组件需要数据，必须优先使用上述 Composables，而不是直接调用 Service！
- Composables 返回 {{ data, loading, error }}，data/loading 是 ref (模板自动解包, script 中用 .value)。
- 使用示例: const {{ data: novels, loading, error }} = useNovels();
- 必须处理 loading 状态和空值保护。

【可用 Composables 完整代码】
{_summarize_files(hooks)}

【可用 Services (仅在无 Composable 时才使用)】
{services_list or '无'}

【可用 Utils】
{utils_list or '无'}

【可用 Types (导入时使用相对路径且带 .ts 扩展名)】
{types_list or '无'}

【要求】
1. **数据获取优先级**: Composables > Services > Props。有可用 composable 时必须使用！
2. 使用 Tailwind CSS，图标用 lucide-vue-next，禁止 React 生态库和 @/ 别名。
3. 严格实现 Spec 中的 Props (defineProps) 和 Events (defineEmits)，名称逐字一致。
4. 组件导入带 .vue 扩展名，类型/composable 导入带 .ts 扩展名，全部相对路径。
5. 处理 loading 状态；空值保护 (?. / ?? / v-if)；模板禁止直接插值渲染对象。
6. Hash 路由导航: RouterLink 或 useRouter().push。
7. **显式交互功能必须真实可运行 (CRITICAL)**:
   - 若组件是轮播 (Carousel) 或用户需求点名轮播/自动播放: 必须用 v-for 渲染多个 slide，维护当前索引状态，
     实现 setInterval 自动轮播 (onBeforeUnmount 清理)、上一张/下一张按钮、指示点点击切换；只要传入非空有效数据就渲染第一张 slide，
     不能只做静态容器或总是显示空态。
   - 标签页/弹窗/图表/搜索筛选等组件也必须实现真实可点击/可切换/可过滤的交互，不能只做外壳。
8. 禁止任何注释。
"""


async def generate_component(state: dict) -> dict:
    """组件子图 Worker"""
    target = state.get("targetComponent") or {}
    context = state.get("context") or {}
    if not target:
        return {"componentsCode": []}

    logger.info("🔨 [GenerateComponent] %s", target.get("path"))
    model = get_structured_model(CompGen)
    try:
        result = await with_retry(
            model,
            [
                SystemMessage(content=COMP_GEN_SYSTEM_PROMPT),
                HumanMessage(content=_component_prompt(target, context)),
            ],
        )
        data = normalize_code_file(result.model_dump())
        return {"componentsCode": [data]}
    except Exception as error:  # noqa: BLE001
        logger.error("[GenerateComponent] Failed %s: %s", target.get("path"), error)
        return {"componentsCode": []}


def _page_plan_summary(target: dict, ui_pages: list[dict]) -> str:
    if not ui_pages:
        return ""
    name = str(target.get("path", "")).rsplit("/", 1)[-1].replace(".vue", "")
    related = None
    for page in ui_pages:
        if not isinstance(page, dict):
            continue
        if page.get("pageId") in {name, target.get("sourceCorrelation")}:
            related = page
            break
    if not related:
        return ""
    sections = related.get("sections") or []
    lines = [f"- 路由: {related.get('route', '')}；页面说明: {related.get('description', '')}"]
    for section in sections:
        if not isinstance(section, dict):
            continue
        comps = []
        for comp in section.get("components") or []:
            if isinstance(comp, dict):
                comps.append(
                    f"{comp.get('id', '')}({comp.get('type', '')}/{comp.get('label', '')}"
                    + (f"/数据:{comp.get('bindDataModel')}" if comp.get("bindDataModel") else "")
                    + ")"
                )
        lines.append(
            f"  - 区块 {section.get('sectionId', '')} [{section.get('role', '')}/{section.get('layout', '')}] "
            f"{section.get('title', '')}: " + ("、".join(comps) or "无")
        )
    return "\n".join(lines)


def _page_prompt(target: dict, context: dict) -> str:
    components = context.get("components") or []
    components_spec = context.get("componentsSpec") or []
    hooks = context.get("hooks") or []
    mock_data = context.get("mockData") or []
    types = context.get("types") or []
    services = context.get("services") or []
    user_request = str(context.get("userRequest") or "")
    ui_pages = context.get("uiPages") or []
    criteria_text = format_acceptance_criteria(context.get("acceptanceCriteria"))

    contracts_table = build_component_contract_table(components, components_spec)
    data_inventory = build_data_inventory(mock_data, types, hooks, services)
    hooks_detail = "\n\n".join(
        f"File: {h.get('path')}\nCode:\n{h.get('content') or h.get('code', '')}" for h in hooks
    ) or '无'
    plan_summary = _page_plan_summary(target, ui_pages)
    return f"""
请生成以下页面的 Vue 3 SFC 代码:

【用户原始需求 (必须完整落地，用户明确点名的功能/交互不得遗漏或降级为静态展示)】
{user_request or '无'}

【验收标准 (acceptanceCriteria，本页面必须覆盖 pages 指向本页面的条目；没有 pages 约束但属于全站核心功能的也必须落地)】
{criteria_text}

【目标页面】
Path: {target.get('path')}
Description: {target.get('description')}
Source Correlation: {target.get('sourceCorrelation')}
{("【页面 UI 规划】\n" + plan_summary) if plan_summary else ""}

【可用业务组件真实接口表 (CRITICAL: 只能从这里 import；Props/Emits 名称必须逐字匹配，只能传表中 Props，只能监听表中 Emits)】
{contracts_table}

【可用数据源 (Mock 数据 / 类型字段 / Composables / Services 的真实导出)】
{data_inventory}

【可用 Composables 完整代码 (优先使用；导入名必须与 export 的函数名完全一致)】
{hooks_detail}

【页面组装硬性要求】
1. 严格按接口表组装组件: 传给组件的 prop 名、监听的事件名必须与接口表完全一致；
   禁止出现接口表未声明的 prop 或 event（例如组件要 `banners` / `activeIndex` / `@slide-change`，不能写 `:slides` / `:active` / `@change`）。
2. 接口表标为「必填」的 Props 必须全部传入，且类型/字段结构匹配；轮播、列表、分类等展示组件必须传入真实非空数据。
   没有对应 Composable 时，从上面的 `/src/data/*.ts` 导入真实 mock 导出（导出名逐字一致），禁止自造简化对象数组覆盖组件数据结构。
3. 组件 import 后必须在模板里实际渲染；用户原始需求明确点名的功能（轮播/自动播放/搜索/筛选/购物车/弹窗/标签页/图表等）必须实际出现在页面中。
4. composable 导入名必须与真实导出名逐字一致；composable 返回的 data 用 computed 兜底 (?? []) 后传给组件。
5. 页面只含 main 内容区 (max-w-6xl mx-auto p-6 space-y-6)，不含 Header/Footer/Sidebar，禁止 min-h-screen。
6. 处理 loading (v-if) 与空值保护；详情页返回按钮 ArrowLeft + RouterLink。
7. 动态路由参数用 useRoute().params.id；导航用 RouterLink / useRouter。
8. 组件/数据/类型/composable 导入都带明确扩展名 (.vue/.ts)，相对路径，禁止 @/；禁止注释；禁止臆造不存在的组件、导出或字段。
"""


async def generate_page(state: dict) -> dict:
    """页面子图 Worker"""
    target = state.get("targetPage") or {}
    context = state.get("context") or {}
    if not target:
        return {"pagesCode": []}

    logger.info("🔨 [GeneratePage] %s", target.get("path"))
    model = get_structured_model(PageGen)
    try:
        result = await with_retry(
            model,
            [
                SystemMessage(content=PAGE_GEN_SYSTEM_PROMPT),
                HumanMessage(content=_page_prompt(target, context)),
            ],
        )
        data = normalize_code_file(result.model_dump())
        return {"pagesCode": [data]}
    except Exception as error:  # noqa: BLE001
        logger.error("[GeneratePage] Failed %s: %s", target.get("path"), error)
        return {"pagesCode": []}


async def layout_node(state: dict) -> dict:
    pages = (state.get("ui") or {}).get("pages") or []
    if not pages:
        logger.warning("LayoutNode: No pages found in ui state.")
        return {"layouts": {"layoutsCode": [], "routeStructure": {}}}

    mock = await try_execute_mock(state, "layoutNode", "layoutResult.json", "layouts")
    if mock:
        return mock

    components = state.get("componentsCode") or []
    intent = state.get("intent") or {}
    pages_info = "\n".join(
        f"- {p.get('pageId')}: route={p.get('route')}, layout={p.get('layout')}, description={p.get('description')}"
        for p in pages
    )
    available_components = "\n".join(f"- {c.get('path')}" for c in components) or "无"
    product = intent.get("product") or {}
    product_info = f"产品: {product.get('name', 'App')}\n类型: {intent.get('category', 'Web应用')}"

    user_request = state_user_request(state)

    human_prompt = f"""
请分析以下页面，生成合适的 Layout 组件 (Vue 3 SFC)。

【页面列表】
{pages_info}

【可用共享组件】
{available_components}

【产品信息】
{product_info}

【用户原始需求】
{user_request[:500] or '无'}

【验收标准 (路由与页面入口必须能到达承载需求的页面)】
{format_acceptance_criteria((state.get("analysis") or {}).get("acceptanceCriteria"))}

【要求】
1. 默认只生成全宽内容容器 (div + main + RouterView)，**不要生成** Header/Footer/Sidebar/Navbar/品牌 logo/全局导航；只有用户明确要求导航栏/页头/页脚/侧边栏时才加最小导航
2. 生成最少必要数量的 Layout (通常 1 个 MainLayout 纯容器)
3. Layout 必须包含 <RouterView /> 渲染子页面；内容区占满整宽 (w-full)，不要 max-w-* / mx-auto 收窄整站
4. 默认不需要 RouterLink/useRoute/图标导入，保持代码极简
5. 输出 routeStructure 映射，确保所有页面都被分配
6. Layout 路径 /src/layouts/XxxLayout.vue；组件导入带 .vue 扩展名，禁止 @/ 别名
7. 禁止任何注释
"""
    logger.info("--- Layout Generation Start ---")
    model = get_structured_model(LayoutNodeOutput)
    try:
        result = await with_retry(
            model,
            [SystemMessage(content=LAYOUT_GEN_SYSTEM_PROMPT), HumanMessage(content=human_prompt)],
        )
        normalized = normalize_llm_result(result.model_dump())
        logger.info("Generated %d layouts.", len(normalized.get("layoutsCode", [])))
        return {"layouts": normalized}
    except Exception as error:  # noqa: BLE001
        logger.error("LayoutNode: Failed to generate layouts: %s", error)
        return {"layouts": {"layoutsCode": [], "routeStructure": {}}}


async def style_gen_node(state: dict) -> dict:
    mock = await try_execute_mock(state, "styleGenNode", "styleResult.json", "styles")
    if mock:
        return mock
    if state.get("skipGeneration"):
        return {"styles": {"path": "/src/styles.css", "content": "", "description": ""}}

    intent = state.get("intent") or {}
    ui = state.get("ui") or {}
    layouts = state.get("layouts") or {}

    product = intent.get("product") or {}
    product_info = f"产品名称: {product.get('name', 'App')}\n产品类型: {intent.get('category', 'Web应用')}\n目标用户: {', '.join(product.get('targetUsers') or []) or '通用用户'}"
    theme_strategy = ui.get("themeStrategy") or "现代简洁风格"
    route_structure = layouts.get("routeStructure") or {}
    layout_info = "\n".join(f"- {name}: {', '.join(pages)}" for name, pages in route_structure.items()) or "默认布局"

    human_prompt = f"""
请为这个 Vue 3 + Tailwind CSS 项目生成全局样式文件。

【产品信息】
{product_info}

【主题策略】
{theme_strategy}

【布局结构】
{layout_info}

【要求】
1. 生成与 Tailwind 互补的全局样式
2. 包含 CSS 变量 (设计令牌: 颜色、间距、圆角、阴影)
3. 包含布局容器类 (.page-container 等)
4. 包含至少一个动画定义 (@keyframes fade-in)
5. 根据产品类型选择合适的配色方案
6. 控制在 80-150 行，禁止注释
7. path 固定为 "/src/styles.css"
"""
    logger.info("--- Style Generation Start ---")
    model = get_structured_model(StyleGen)
    try:
        result = await with_retry(
            model,
            [SystemMessage(content=STYLE_GEN_SYSTEM_PROMPT), HumanMessage(content=human_prompt)],
        )
        normalized = normalize_llm_result(result.model_dump())
        logger.info("Generated styles.css (%d chars).", len(normalized.get("content", "")))
        return {"styles": normalized}
    except Exception as error:  # noqa: BLE001
        logger.error("StyleGenNode: Failed to generate styles: %s", error)
        return {"styles": {"path": "/src/styles.css", "content": "", "description": "样式生成失败，使用默认样式"}}