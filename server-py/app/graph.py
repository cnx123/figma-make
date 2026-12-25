"""Traditional 主图构建 (对应原 agents/graphs/traditional.graph.ts)
节点顺序 / 子图 Map-Reduce / 边关系与原版一致, 输出目标为 Vue 3
"""
import logging

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

try:
    from langgraph.checkpoint.memory import InMemorySaver as MemorySaver
except ImportError:  # 兼容旧版本
    from langgraph.checkpoint.memory import MemorySaver  # type: ignore

from .mock_utils import try_execute_mock
from .requirement_audit import state_user_request
from .nodes.assembly import app_gen_node, assemble_node, post_process_node
from .nodes.foundation import mock_data_node, type_node, utils_node
from .nodes.logic import hooks_node, service_node
from .nodes.planning import (
    analysis_node,
    capability_node,
    component_node,
    structure_node,
    ui_node,
)
from .nodes.requirement_check import requirement_check_node
from .nodes.view import generate_component, generate_page, layout_node, style_gen_node
from .nodes.verify import verify_node
from .state import ComponentState, GraphState, PageState

logger = logging.getLogger("server.graph")


# ==================== 组件生成子图 ====================
def _distribute_components(state: ComponentState):
    components = state.get("componentsToGenerate") or []
    context = state.get("context") or {}
    if not components:
        return END
    return [
        Send("generateComponent", {"targetComponent": comp, "context": context})
        for comp in components
    ]


_component_workflow = StateGraph(ComponentState)
_component_workflow.add_node("generateComponent", generate_component)
_component_workflow.add_conditional_edges(START, _distribute_components, ["generateComponent"])
_component_workflow.add_edge("generateComponent", END)
_component_subgraph = _component_workflow.compile()


async def component_subgraph_node(state: GraphState) -> dict:
    """桥接节点: 为每个业务组件并行启动子图 Worker"""
    mock = await try_execute_mock(
        state, "componentSubgraph", "componentsCodeResult.json",
        lambda data, _s: {"componentsCode": data},
    )
    if mock:
        return mock

    components_spec = (state.get("components") or {}).get("components") or []
    structure_files = (state.get("structure") or {}).get("files") or []
    component_files = [f for f in structure_files if f.get("generatedBy") == "component"]

    tasks = []
    for file_node in component_files:
        file_name = file_node.get("path", "").rsplit("/", 1)[-1].replace(".vue", "").replace(".tsx", "")
        spec = next(
            (
                c for c in components_spec
                if c.get("originalId") == file_node.get("sourceCorrelation")
                or c.get("componentId") == file_name
                or c.get("componentId") == file_node.get("sourceCorrelation")
            ),
            None,
        )
        tasks.append({"path": file_node["path"], "spec": spec})

    logger.info("[ComponentSubgraph] Starting %d parallel workers.", len(tasks))
    context = {
        "hooks": (state.get("hooks") or {}).get("files") or [],
        "services": (state.get("service") or {}).get("files") or [],
        "utils": (state.get("utils") or {}).get("files") or [],
        "types": (state.get("types") or {}).get("files") or [],
        "userRequest": state_user_request(state),
        "acceptanceCriteria": (state.get("analysis") or {}).get("acceptanceCriteria") or [],
    }
    result = await _component_subgraph.ainvoke({"componentsToGenerate": tasks, "context": context})
    return {"componentsCode": result.get("componentsCode") or []}


# ==================== 页面生成子图 ====================
def _distribute_pages(state: PageState):
    pages = state.get("pagesToGenerate") or []
    context = state.get("context") or {}
    if not pages:
        return END
    return [Send("generatePage", {"targetPage": page, "context": context}) for page in pages]


_page_workflow = StateGraph(PageState)
_page_workflow.add_node("generatePage", generate_page)
_page_workflow.add_conditional_edges(START, _distribute_pages, ["generatePage"])
_page_workflow.add_edge("generatePage", END)
_page_subgraph = _page_workflow.compile()


async def page_subgraph_node(state: GraphState) -> dict:
    """桥接节点: 为每个页面并行启动子图 Worker"""
    mock = await try_execute_mock(
        state, "pageSubgraph", "pagesCodeResult.json",
        lambda data, _s: {"pagesCode": data},
    )
    if mock:
        return mock

    structure_files = (state.get("structure") or {}).get("files") or []
    page_files = [
        f for f in structure_files
        if "/pages/" in f.get("path", "") and f.get("generatedBy") != "template"
    ]
    logger.info("[PageSubgraph] Starting %d parallel workers.", len(page_files))
    context = {
        "components": state.get("componentsCode") or [],
        "componentsSpec": (state.get("components") or {}).get("components") or [],
        "hooks": (state.get("hooks") or {}).get("files") or [],
        "mockData": (state.get("mockData") or {}).get("files") or [],
        "types": (state.get("types") or {}).get("files") or [],
        "services": (state.get("service") or {}).get("files") or [],
        "uiPages": (state.get("ui") or {}).get("pages") or [],
        "userRequest": state_user_request(state),
        "acceptanceCriteria": (state.get("analysis") or {}).get("acceptanceCriteria") or [],
    }
    result = await _page_subgraph.ainvoke({"pagesToGenerate": page_files, "context": context})
    return {"pagesCode": result.get("pagesCode") or []}


# ==================== 主图 ====================
def build_traditional_agent():
    builder = StateGraph(GraphState)

    builder.add_node("analysisNode", analysis_node)
    builder.add_node("capabilityNode", capability_node)
    builder.add_node("uiNode", ui_node)
    builder.add_node("componentNode", component_node)
    builder.add_node("structureNode", structure_node)
    builder.add_node("typeNode", type_node)
    builder.add_node("utilsNode", utils_node)
    builder.add_node("mockDataNode", mock_data_node)
    builder.add_node("serviceNode", service_node)
    builder.add_node("hooksNode", hooks_node)
    builder.add_node("componentSubgraph", component_subgraph_node)
    builder.add_node("pageSubgraph", page_subgraph_node)
    builder.add_node("layoutNode", layout_node)
    builder.add_node("styleGenNode", style_gen_node)
    builder.add_node("appGenNode", app_gen_node)
    builder.add_node("assembleNode", assemble_node)
    builder.add_node("postProcessNode", post_process_node)
    # DeepSeek 需求验收: 逐条核对用户需求是否落地, 有缺口做最小定向修复 (verify 会真跑构建兜底)
    builder.add_node("requirementCheckNode", requirement_check_node)
    builder.add_node("verifyNode", verify_node)

    builder.add_edge(START, "analysisNode")
    builder.add_edge("analysisNode", "capabilityNode")
    builder.add_edge("capabilityNode", "uiNode")
    builder.add_edge("uiNode", "componentNode")
    builder.add_edge("componentNode", "structureNode")
    builder.add_edge("structureNode", "typeNode")
    builder.add_edge("typeNode", "utilsNode")
    builder.add_edge("utilsNode", "mockDataNode")
    builder.add_edge("mockDataNode", "serviceNode")
    builder.add_edge("serviceNode", "hooksNode")
    builder.add_edge("hooksNode", "componentSubgraph")
    builder.add_edge("componentSubgraph", "pageSubgraph")
    builder.add_edge("pageSubgraph", "layoutNode")
    builder.add_edge("layoutNode", "styleGenNode")
    builder.add_edge("styleGenNode", "appGenNode")
    builder.add_edge("appGenNode", "assembleNode")
    builder.add_edge("assembleNode", "postProcessNode")
    builder.add_edge("postProcessNode", "requirementCheckNode")
    builder.add_edge("requirementCheckNode", "verifyNode")
    builder.add_edge("verifyNode", END)

    return builder.compile(checkpointer=MemorySaver())


traditional_agent = build_traditional_agent()