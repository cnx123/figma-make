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

    hooks_list = "\n".join(f"- {h.get('path', '').rsplit('/', 1)[-1].replace('.ts', '')} (路径: {h.get('path')})" for h in hooks)
    services_list = "\n".join(f"- {s.get('path')}" for s in services)
    utils_list = "\n".join(f"- {u.get('path')}" for u in utils)
    types_list = "\n".join(f"- {t.get('path')}" for t in types)

    return f"""
请生成以下组件的 Vue 3 SFC 代码:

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
3. 严格实现 Spec 中的 Props (defineProps) 和 Events (defineEmits)。
4. 组件导入带 .vue 扩展名，类型/composable 导入带 .ts 扩展名，全部相对路径。
5. 处理 loading 状态；空值保护 (?. / ?? / v-if)；模板禁止直接插值渲染对象。
6. Hash 路由导航: RouterLink 或 useRouter().push。
7. 禁止任何注释。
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


def _page_prompt(target: dict, context: dict) -> str:
    components = context.get("components") or []
    hooks = context.get("hooks") or []
    available_components = "\n".join(f"- {c.get('path')}" for c in components)
    hooks_detail = "\n\n".join(
        f"File: {h.get('path')}\nCode:\n{h.get('content') or h.get('code', '')}" for h in hooks
    ) or '无'
    return f"""
请生成以下页面的 Vue 3 SFC 代码:

【目标页面】
Path: {target.get('path')}
Description: {target.get('description')}
Source Correlation: {target.get('sourceCorrelation')}

【可用业务组件 (只能从这里导入)】
{available_components or '无 (请使用原生 HTML + Tailwind 构建基础 UI)'}

【可用 Composables 完整代码 (必须使用, 导入名必须与 export 的函数名完全一致)】
{hooks_detail}

【要求】
1. 组装可用组件构建页面；composable 获取数据并传给子组件 (data 重命名解构)。
2. 🚨 composable 导入名必须与其真实导出名逐字一致: 若代码中是 export function useTodo, 则必须 import {{ useTodo }}, 严禁臆造 useTodos 等不存在的导出名。
3. 页面只含 main 内容区 (max-w-6xl mx-auto p-6 space-y-6)，不含 Header/Footer/Sidebar，禁止 min-h-screen。
4. 处理 loading (v-if) 与空值保护；详情页返回按钮 ArrowLeft + RouterLink。
5. 动态路由参数用 useRoute().params.id；导航用 RouterLink / useRouter。
6. 组件导入带 .vue 扩展名，composable/类型导入带 .ts 扩展名，相对路径，禁止 @/。
7. 禁止任何注释；禁止臆造不存在的组件。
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

    user_request = ""
    for message in reversed(state.get("messages") or []):
        content = getattr(message, "content", None) or (message.get("content") if isinstance(message, dict) else None)
        if content:
            if isinstance(content, list):
                content = " ".join(str(x.get("text", "")) if isinstance(x, dict) else str(x) for x in content)
            user_request = str(content)
            break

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