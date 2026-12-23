"""规划阶段节点: analysis / intent / capability / ui / component / structure / dependency"""
import json
import logging

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from ..dependency_builder import read_template_package_json
from ..llm import get_structured_model
from ..mock_utils import try_execute_mock
from ..prompts.planning import (
    ANALYSIS_SYSTEM_PROMPT,
    CAPABILITY_SYSTEM_PROMPT,
    COMPONENT_SYSTEM_PROMPT,
    INTENT_PROMPT,
    STRUCTURE_SYSTEM_PROMPT,
    UI_SYSTEM_PROMPT,
)
from ..retry import with_retry
from ..schemas import Analysis, Capability, ComponentSpecs, Intent, Structure, UI

logger = logging.getLogger("server.planning")


def _dump(result) -> dict:
    if result is None:
        raise ValueError("模型未返回结构化结果")
    return result.model_dump() if hasattr(result, "model_dump") else dict(result)


async def analysis_node(state: dict) -> dict:
    mock = await try_execute_mock(state, "analysisNode", "analysisResult.json", "analysis")
    if mock:
        analysis = mock.get("analysis") or {}
        return {**mock, "skipGeneration": analysis.get("type") in ("QA", "CHIT_CHAT")}

    messages: list = []
    raw_messages = state.get("messages") or []
    if raw_messages:
        last = raw_messages[-1]
        content = last.get("content") if isinstance(last, dict) else getattr(last, "content", "")
        text = content if isinstance(content, str) and content.strip() else "用户上传了附件"
        role = last.get("role") if isinstance(last, dict) else getattr(last, "role", "user")
        messages = [HumanMessage(content=text) if role == "user" else AIMessage(content=text)]

    logger.info("📋 [AnalysisNode] 开始意图分析")
    model = get_structured_model(Analysis)
    result = await with_retry(model, [SystemMessage(content=ANALYSIS_SYSTEM_PROMPT), *messages])
    data = _dump(result)
    logger.info("📊 [AnalysisNode] 用户意图: %s", data.get("type"))
    return {"analysis": data, "skipGeneration": data.get("type") in ("QA", "CHIT_CHAT")}


async def intent_node(state: dict) -> dict:
    if state.get("skipGeneration"):
        logger.info("[IntentNode] skipGeneration=true, skipping.")
        return {"intent": None}

    mock = await try_execute_mock(state, "intentNode", "intentResult.json", "intent")
    if mock:
        return mock

    analysis = state.get("analysis") or {}
    summary = analysis.get("summary") or "用户未提供有效信息"
    tags = ", ".join(analysis.get("tags") or [])
    design = analysis.get("designAnalysis")
    design_context = f"\n\n[关联的设计稿分析]: {design}" if design else ""
    context_message = f"用户需求总结: {summary}\n关键标签: {tags}{design_context}"

    model = get_structured_model(Intent)
    result = await with_retry(
        model, [SystemMessage(content=INTENT_PROMPT), HumanMessage(content=context_message)]
    )
    return {"intent": _dump(result)}


async def capability_node(state: dict) -> dict:
    intent = state.get("intent")
    if not intent:
        logger.warning("CapabilityNode: No intent data found, skipping.")
        return {"capabilities": None}

    mock = await try_execute_mock(state, "capabilityNode", "capabilityResult.json", "capabilities")
    if mock:
        return mock

    model = get_structured_model(Capability)
    result = await with_retry(
        model,
        [
            SystemMessage(content=CAPABILITY_SYSTEM_PROMPT),
            HumanMessage(content=f"请基于以下产品意图进行能力分析：\n{json.dumps(intent, ensure_ascii=False, indent=2)}"),
        ],
    )
    return {"capabilities": _dump(result)}


def _ui_error_feedback(error: Exception) -> str:
    return (
        f"⚠️ 上一次生成失败，错误信息：\n{error}\n\n"
        "请仔细检查并修正以下问题：\n"
        "1. 确保所有 section 的 role 字段只使用合法枚举值：navigation, filter, list, detail, editor, dashboard, form\n"
        "2. 确保所有组件的 type 字段只使用 Schema 定义的组件类型\n"
        "3. 确保 JSON 格式正确，没有遗漏必填字段\n\n请重新生成正确的 JSON："
    )


async def ui_node(state: dict) -> dict:
    capabilities = state.get("capabilities")
    if not capabilities:
        logger.warning("UINode: No capability data found, skipping.")
        return {"ui": None}

    mock = await try_execute_mock(state, "uiNode", "uiResult.json", "ui")
    if mock:
        return mock

    intent_context = json.dumps(state.get("intent"), ensure_ascii=False, indent=2) if state.get("intent") else "未提供"
    analysis_context = json.dumps(state.get("analysis"), ensure_ascii=False, indent=2) if state.get("analysis") else "未提供"
    capability_context = json.dumps(capabilities, ensure_ascii=False, indent=2)

    human_prompt = f"""
请基于以下信息生成 UI 架构设计：

【Intent (产品意图)】
{intent_context}

【Capabilities (技术能力规划)】
{capability_context}

【Analysis (视觉/设计分析)】
{analysis_context}
"""
    model = get_structured_model(UI)
    result = await with_retry(
        model,
        [SystemMessage(content=UI_SYSTEM_PROMPT), HumanMessage(content=human_prompt)],
        format_error_feedback=_ui_error_feedback,
    )
    return {"ui": _dump(result)}


async def component_node(state: dict) -> dict:
    ui = state.get("ui")
    if not ui:
        logger.warning("ComponentNode: No UI data found, skipping.")
        return {"components": None}

    mock = await try_execute_mock(state, "componentNode", "componentResult.json", "components")
    if mock:
        return mock

    capability_context = json.dumps(state.get("capabilities"), ensure_ascii=False, indent=2) if state.get("capabilities") else "未提供"
    intent_context = json.dumps(state.get("intent"), ensure_ascii=False, indent=2) if state.get("intent") else "未提供"

    human_prompt = f"""
任务目标：将粗粒度的 UI 规划转化为详细的可编码组件规格 (Component Specs)。

1. 【用户意图 (User Intent)】
{intent_context}

2. 【数据能力 (Capabilities)】(Props 类型必须与数据模型一致)
{capability_context}

3. 【UI 结构 (UI Schema)】(为组件节点填充详细的 Props 和 Emits 定义)
{json.dumps(ui, ensure_ascii=False, indent=2)}

请输出结构化的组件设计: 准确推断 props 类型 (基本类型 vs 引用 Model)，识别组件内部状态需求。
"""
    model = get_structured_model(ComponentSpecs)
    result = await with_retry(
        model, [SystemMessage(content=COMPONENT_SYSTEM_PROMPT), HumanMessage(content=human_prompt)]
    )
    return {"components": _dump(result)}


async def structure_node(state: dict) -> dict:
    if state.get("skipGeneration"):
        return {"structure": {"files": []}}

    mock = await try_execute_mock(state, "structureNode", "structureResult.json", "structure")
    if mock:
        return mock

    component_specs = (state.get("components") or {}).get("components") or []
    data_models = (state.get("capabilities") or {}).get("dataModels") or []
    pages = (state.get("ui") or {}).get("pages") or []

    components_list = "\n".join(
        f"- ComponentId: {c.get('originalId') or c.get('componentId')} (Props: {len(c.get('props') or [])}, Events: {len(c.get('events') or [])})"
        for c in component_specs
    )
    models_list = "\n".join(f"- ModelId: {m.get('modelId')} (Desc: {m.get('description')})" for m in data_models)
    pages_list = "\n".join(f"- PageId: {p.get('pageId')} (Route: {p.get('route')})" for p in pages)

    user_prompt = f"""
任务目标：将架构规划转化为具体的文件系统路径列表。

1. 【UI 页面规划】必须为每个 Page 生成 /src/pages/{{PageName}}.vue 文件。
{pages_list}

2. 【业务组件规格】必须为每个 Component 生成 /src/components/{{ComponentName}}.vue 文件。
{components_list}

3. 【数据模型定义】必须为每个 Model 生成 /src/types/{{ModelName}}.ts 和 /src/data/{{ModelName}}.ts 文件。
{models_list}

4. 【现有模板上下文】包含 /src/main.ts, /src/App.vue, /src/router.ts 等基础文件。
   /src/router.ts 标记 overwrite (appEntry)；不要重复生成 package.json / tsconfig.json / vite.config.ts。
"""
    model = get_structured_model(Structure)
    result = await with_retry(
        model, [SystemMessage(content=STRUCTURE_SYSTEM_PROMPT), HumanMessage(content=user_prompt)]
    )
    return {"structure": _dump(result)}


async def dependency_node(state: dict) -> dict:
    """程序化节点: 只读取模板 package.json 作为基座, import 扫描在 assemble 阶段完成"""
    template_pkg = read_template_package_json()
    logger.info("[DependencyNode] Template dependencies: %d packages", len(template_pkg.get("dependencies", {})))
    return {
        "dependency": {
            "packageJson": template_pkg,
            "dependencies": {},
            "reason": "模板基座依赖已加载，import 扫描将在组装阶段完成",
        }
    }