"""LangGraph 状态定义 (对应原 GraphState Annotation.Root)"""
import operator
from typing import Annotated, Any, TypedDict


def merge_by_path(existing: list[dict], new: list[dict]) -> list[dict]:
    """Path-Based Reducer: 同 path 后者覆盖前者 (与原版子图 reducer 一致)"""
    merged = {item["path"]: item for item in (existing or [])}
    for item in new or []:
        merged[item["path"]] = item
    return list(merged.values())


class GraphState(TypedDict, total=False):
    messages: Annotated[list, operator.add]
    mockConfig: dict[str, bool]
    textPrompt: str
    # 已启用技能拼成的专业流程提示词块 (未选技能时为空)
    skillPrompt: str
    analysis: dict | None
    skipGeneration: bool
    intent: dict | None
    capabilities: dict | None
    ui: dict | None
    components: dict | None
    structure: dict | None
    dependency: dict | None
    types: dict | None
    utils: dict | None
    mockData: dict | None
    service: dict | None
    hooks: dict | None
    componentsCode: Annotated[list[dict], merge_by_path]
    pagesCode: Annotated[list[dict], merge_by_path]
    layouts: dict | None
    styles: dict | None
    app: dict | None
    files: dict | None
    requirementCheck: dict | None
    verify: dict | None


class ComponentState(TypedDict, total=False):
    componentsToGenerate: list[dict]
    context: dict[str, Any]
    targetComponent: dict
    componentsCode: Annotated[list[dict], merge_by_path]


class PageState(TypedDict, total=False):
    pagesToGenerate: list[dict]
    context: dict[str, Any]
    targetPage: dict
    pagesCode: Annotated[list[dict], merge_by_path]