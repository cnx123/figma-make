"""基础建设节点: type / utils / mockData"""
import asyncio
import json
import logging

from langchain_core.messages import HumanMessage, SystemMessage

from ..llm import get_structured_model
from ..mock_utils import try_execute_mock
from ..normalizer import normalize_code_file, normalize_code_files, normalize_llm_result
from ..prompts.foundation import (
    MOCK_DATA_SYSTEM_PROMPT,
    TYPE_GENERATION_SYSTEM_PROMPT,
    UTILS_GENERATION_SYSTEM_PROMPT,
)
from ..retry import with_retry
from ..schemas import MockData, TypeFile, UtilsGeneration

logger = logging.getLogger("server.foundation")


async def type_node(state: dict) -> dict:
    target_files = [
        f for f in (state.get("structure") or {}).get("files", [])
        if f.get("generatedBy") == "typeDefinition"
    ]
    if not target_files:
        logger.warning("TypeNode: No type definition files found in structure plan.")
        return {"types": {"files": []}}

    data_models = (state.get("capabilities") or {}).get("dataModels") or []
    existing_names = ", ".join(m.get("modelId", "") for m in data_models)

    mock = await try_execute_mock(
        state, "typeNode", "typeResult.json",
        lambda data, _s: {"types": {"files": data.get("files", [])}},
    )
    if mock:
        return mock

    logger.info("--- Type Generation Start (%d files) ---", len(target_files))
    model = get_structured_model(TypeFile)

    async def generate_one(file_node: dict) -> dict | None:
        model_id = file_node.get("sourceCorrelation")
        model_def = next((m for m in data_models if m.get("modelId") == model_id), None)
        if not model_def:
            logger.warning("TypeNode: Model definition not found for %s, skipping.", model_id)
            return None
        user_prompt = f"""
任务目标：为数据模型 "{model_id}" 生成 TypeScript 类型定义。
文件路径：{file_node.get('path')}

【目标模型详情】
{json.dumps(model_def, ensure_ascii=False, indent=2)}

【可用模型列表 (用于引用)】
{existing_names}

请生成完整的 .ts 文件内容 (imports + interface 定义, 无注释)。
"""
        try:
            result = await with_retry(
                model,
                [SystemMessage(content=TYPE_GENERATION_SYSTEM_PROMPT), HumanMessage(content=user_prompt)],
            )
            data = result.model_dump()
            return normalize_code_file({**data, "path": file_node["path"], "modelId": model_id or "Unknown"})
        except Exception as error:  # noqa: BLE001
            logger.error("TypeNode: Failed to generate %s: %s", file_node.get("path"), error)
            return None

    results = await asyncio.gather(*(generate_one(f) for f in target_files))
    valid = [r for r in results if r is not None]
    logger.info("--- Type Generation End (Generated %d) ---", len(valid))
    return {"types": {"files": valid}}


async def utils_node(state: dict) -> dict:
    mock = await try_execute_mock(state, "utilsNode", "utilsResult.json", "utils")
    if mock:
        return mock
    if state.get("skipGeneration"):
        return {"utils": {"files": []}}

    components = (state.get("components") or {}).get("components") or []
    data_models = (state.get("capabilities") or {}).get("dataModels") or []
    pages = (state.get("ui") or {}).get("pages") or []
    intent = state.get("intent") or {}

    components_list = "\n".join(
        f"- {c.get('componentId')}: {c.get('description')} (Props: {', '.join(p.get('name', '') for p in c.get('props') or [])})"
        for c in components
    )
    models_list = "\n".join(f"- {m.get('modelId')}: {', '.join(m.get('fields') or [])}" for m in data_models)
    pages_list = "\n".join(f"- {p.get('pageId')}: {p.get('description')}" for p in pages)
    product = intent.get("product") or {}
    goals = intent.get("goals") or {}

    human_prompt = f"""
任务：生成 /src/lib/utils.ts 的内容

【上下文概览】这是一个 Vue 3 + TypeScript + Tailwind CSS 应用。

1. 需要格式化助手或字符串工具的组件：
{components_list}

2. 定义了日期、数字和标识符形状的数据模型：
{models_list}

3. 决定整体业务场景的页面：
{pages_list}

4. 产品意图: 产品名称: {product.get('name', 'Unknown App')}
核心功能: {', '.join(goals.get('primary') or []) or 'None'}

【要求】
- 必须包含 'cn' (clsx + tailwind-merge) 助手函数。
- 根据数据类型推断必要的助手函数 (日期格式化/货币格式化/文本截断等)。
- 仅输出整洁的 TypeScript 代码，无注释。
"""
    model = get_structured_model(UtilsGeneration)
    try:
        result = await with_retry(
            model,
            [SystemMessage(content=UTILS_GENERATION_SYSTEM_PROMPT), HumanMessage(content=human_prompt)],
        )
        return {"utils": normalize_llm_result(result.model_dump())}
    except Exception as error:  # noqa: BLE001
        logger.error("UtilsNode: Failed to generate utils: %s", error)
        return {"utils": {"files": []}}


def _mock_prompt_for_model(model: dict, intent: dict, structure_files: list[dict]) -> str:
    model_id = model.get("modelId", "")
    target_file = next(
        (
            f for f in structure_files
            if (f.get("sourceCorrelation") == model_id and f.get("generatedBy") == "mockData")
            or (model_id in f.get("path", "") and "/data/" in f.get("path", ""))
        ),
        None,
    )
    target_path = target_file["path"] if target_file else f"/src/data/{model_id}.ts"
    goals = intent.get("goals") or {}
    fields = "\n".join(f"- {f}" for f in model.get("fields") or [])
    return f"""
请生成数据模型 "{model_id}" 的 Mock 数据文件。

【Model Definition】
Name: {model_id}
Description: {model.get('description')}
Fields:
{fields}

【Target File】
Path: {target_path}

【Context】
App Intent: {', '.join(goals.get('primary') or [])}
Category: {intent.get('category', 'General')}

【Requirement】
- 仅生成这一个文件。
- 从 ../types/{model_id}.ts 导入类型 (带 .ts 扩展名)，严禁重新定义 interface。
- 只包含 import 和 Mock 数据数组，严禁无关代码和注释。
"""


async def mock_data_node(state: dict) -> dict:
    data_models = (state.get("capabilities") or {}).get("dataModels") or []
    structure_files = (state.get("structure") or {}).get("files") or []
    intent = state.get("intent") or {}

    if not data_models:
        logger.warning("MockDataNode: Missing dataModels, skipping.")
        return {"mockData": {"files": []}}

    mock = await try_execute_mock(state, "mockDataNode", "mockDataResult.json", "mockData")
    if mock:
        return mock

    logger.info("--- Mock Data Generation Start (%d models) ---", len(data_models))
    model = get_structured_model(MockData)

    async def generate_one(m: dict) -> list[dict]:
        try:
            result = await with_retry(
                model,
                [
                    SystemMessage(content=MOCK_DATA_SYSTEM_PROMPT),
                    HumanMessage(content=_mock_prompt_for_model(m, intent, structure_files)),
                ],
            )
            return result.model_dump().get("files", [])
        except Exception as error:  # noqa: BLE001
            logger.error("Failed to generate mock for %s: %s", m.get("modelId"), error)
            return []

    results = await asyncio.gather(*(generate_one(m) for m in data_models))
    all_files = [f for sub in results for f in sub]
    normalized = normalize_code_files(all_files)
    logger.info("Generated %d mock data files total.", len(normalized))
    return {"mockData": {"files": normalized}}