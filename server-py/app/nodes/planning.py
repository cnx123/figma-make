"""规划阶段节点: analysis(含意图+验收标准) / capability / ui / component / structure

原 intentNode 已合并进 analysisNode (一次结构化调用同时产出 intent 与 acceptanceCriteria),
原 dependencyNode 静态占位节点已删除 (依赖扫描由 assembleNode 真实完成)。
"""
import json
import logging

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from ..llm import get_structured_model
from ..mock_utils import try_execute_mock
from ..prompts.planning import (
    ANALYSIS_SYSTEM_PROMPT,
    CAPABILITY_SYSTEM_PROMPT,
    COMPONENT_SYSTEM_PROMPT,
    STRUCTURE_SYSTEM_PROMPT,
    UI_SYSTEM_PROMPT,
)
from ..requirement_audit import format_acceptance_criteria, state_user_request
from ..retry import with_retry
from ..schemas import Analysis, Capability, ComponentSpecs, Structure, UI

logger = logging.getLogger("server.planning")


def _dump(result) -> dict:
    if result is None:
        raise ValueError("模型未返回结构化结果")
    return result.model_dump() if hasattr(result, "model_dump") else dict(result)


def _fallback_intent(analysis: dict) -> dict:
    """兼容旧 mock / 极端情况下缺 intent: 用 analysis 摘要拼最小产品意图, 避免下游直接跳过"""
    summary = str(analysis.get("summary") or "用户应用")
    return {
        "product": {
            "name": "App",
            "description": summary,
            "targetUsers": ["通用用户"],
            "primaryScenario": summary,
        },
        "goals": {"primary": [], "secondary": []},
        "nonGoals": [],
        "assumptions": [],
        "category": "Web应用",
    }


async def analysis_node(state: dict) -> dict:
    mock = await try_execute_mock(state, "analysisNode", "analysisResult.json", "analysis")
    if mock:
        analysis = mock.get("analysis") or {}
        skip = analysis.get("type") in ("QA", "CHIT_CHAT")
        intent = None
        if not skip:
            intent = mock.get("intent") or analysis.get("intent")
            if not intent:
                # 旧 mock 只有 intentResult.json: 直接读来兼容
                try:
                    from ..config import MOCK_DIR
                    intent = json.loads((MOCK_DIR / "intentResult.json").read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    intent = _fallback_intent(analysis)
        return {**mock, "analysis": analysis, "intent": intent, "skipGeneration": skip}

    messages: list = []
    raw_messages = state.get("messages") or []
    # 选中的技能: 专业流程提示词随用户需求一起给到需求分析, 让验收标准覆盖技能里的流程要求
    skill_prompt = str(state.get("skillPrompt") or "").strip()
    if raw_messages:
        last = raw_messages[-1]
        content = last.get("content") if isinstance(last, dict) else getattr(last, "content", "")
        text = content if isinstance(content, str) and content.strip() else "用户上传了附件"
        if skill_prompt:
            text = f"{text}\n{skill_prompt}"
        role = last.get("role") if isinstance(last, dict) else getattr(last, "role", "user")
        messages = [HumanMessage(content=text) if role == "user" else AIMessage(content=text)]
    elif skill_prompt:
        messages = [HumanMessage(content=skill_prompt)]

    logger.info("📋 [AnalysisNode] 一次调用完成需求分析 + 产品意图 + 验收标准")
    model = get_structured_model(Analysis)
    result = await with_retry(model, [SystemMessage(content=ANALYSIS_SYSTEM_PROMPT), *messages])
    data = _dump(result)
    skip = data.get("type") in ("QA", "CHIT_CHAT")
    # QA/CHIT_CHAT 保持原 intentNode 行为: intent=None, 让下游节点按原逻辑跳过生成
    intent = None if skip else (data.get("intent") or _fallback_intent(data))
    criteria = data.get("acceptanceCriteria") or []
    logger.info("📊 [AnalysisNode] 用户意图: %s, 验收项: %d 条", data.get("type"), len(criteria))
    return {
        "analysis": data,
        "intent": intent,
        "skipGeneration": skip,
    }


async def capability_node(state: dict) -> dict:
    intent = state.get("intent")
    if not intent:
        logger.warning("CapabilityNode: No intent data found, skipping.")
        return {"capabilities": None}

    mock = await try_execute_mock(state, "capabilityNode", "capabilityResult.json", "capabilities")
    if mock:
        return mock

    criteria = (state.get("analysis") or {}).get("acceptanceCriteria") or []
    user_request = state_user_request(state)
    human_prompt = (
        f"【用户原始需求】\n{user_request or '无'}\n\n"
        f"【必须逐条覆盖的验收项 (acceptanceCriteria)】\n{format_acceptance_criteria(criteria)}\n\n"
        f"【产品意图 Intent】\n{json.dumps(intent, ensure_ascii=False, indent=2)}\n\n"
        "请规划完整的能力蓝图，并在 description 中明确体现每个 high 验收项由哪个 page/behavior/dataModel 承载。"
    )
    model = get_structured_model(Capability)
    result = await with_retry(
        model,
        [SystemMessage(content=CAPABILITY_SYSTEM_PROMPT), HumanMessage(content=human_prompt)],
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

    criteria = (state.get("analysis") or {}).get("acceptanceCriteria") or []
    user_request = state_user_request(state)
    user_prompt = f"""
任务目标：将架构规划转化为具体的文件系统路径列表。

0. 【用户原始需求与验收项 (文件结构必须能承载全部 high 验收项)】
{user_request or '无'}
{format_acceptance_criteria(criteria)}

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