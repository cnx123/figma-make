"""逻辑构建节点: service / hooks(composables)"""
import asyncio
import json
import logging

from langchain_core.messages import HumanMessage, SystemMessage

from ..llm import get_structured_model
from ..mock_utils import try_execute_mock
from ..normalizer import normalize_code_files
from ..prompts.logic import COMPOSABLES_SYSTEM_PROMPT, SERVICE_SYSTEM_PROMPT
from ..retry import with_retry
from ..schemas import Composables, Service

logger = logging.getLogger("server.logic")


def _service_prompt(model: dict, mock_files: list[dict], utils_files: list[dict], structure_files: list[dict]) -> str:
    model_id = model.get("modelId", "")
    target_file = next(
        (
            f for f in structure_files
            if f.get("sourceCorrelation") == model_id
            or model_id.lower() in f.get("path", "").lower()
        ),
        None,
    )
    target_path = target_file["path"] if target_file else f"/src/services/{model_id.lower()}Service.ts"
    data_file = next(
        (f for f in mock_files if f.get("path") and model_id in f["path"]), None
    )
    data_context = (
        f"已生成Mock数据文件: {data_file['path']}\n代码内容:\n{data_file.get('content') or data_file.get('code', '')}"
        if data_file else "无Mock数据 (需自行定义基础结构)"
    )
    utils_context = (
        "\n".join(f"- {u['path']}\n{u.get('code') or u.get('content', '')}" for u in utils_files if u.get("code") or u.get("content"))
        or "无通用工具函数"
    )
    return f"""
请生成数据模型 "{model_id}" 的业务逻辑文件 (Service)。

【Model Definition】
Name: {model_id}
Description: {model.get('description')}
Fields: {', '.join(model.get('fields') or [])}

【Target File】
Path: {target_path}
注意: 服务文件在 /src/services/，导入数据用 ../data/，导入类型用 ../types/，导入工具用 ../lib/ (均带 .ts 扩展名)。

【Context: Available Mock Data】
{data_context}

【Context: Available Utils (已生成的通用工具函数)】
{utils_context}
重要: 如果上述工具函数已存在 (如 formatDate)，请直接 import 使用，不要重复实现！

【Requirement】
- 导入 ../data/{model_id}.ts 中的数据。
- 从 ../types/{model_id}.ts 导入类型 (带扩展名)。
- 只生成 2-3 个最基础的数据访问函数 (getById + getAll 必须，可选 1-2 个关联查询)。
- 严禁注释、严禁复杂业务逻辑、严禁模拟增删改。
"""


async def service_node(state: dict) -> dict:
    data_models = (state.get("capabilities") or {}).get("dataModels") or []
    mock_files = (state.get("mockData") or {}).get("files") or []
    utils_files = (state.get("utils") or {}).get("files") or []
    structure_files = (state.get("structure") or {}).get("files") or []

    if not data_models or not mock_files:
        logger.warning("ServiceNode: Missing models or mock data, skipping.")
        return {"service": {"files": []}}

    mock = await try_execute_mock(state, "serviceNode", "serviceResult.json", "service")
    if mock:
        return mock

    logger.info("--- Service Generation Start (%d models) ---", len(data_models))
    model = get_structured_model(Service)

    async def generate_one(m: dict) -> list[dict]:
        try:
            result = await with_retry(
                model,
                [
                    SystemMessage(content=SERVICE_SYSTEM_PROMPT),
                    HumanMessage(content=_service_prompt(m, mock_files, utils_files, structure_files)),
                ],
            )
            return result.model_dump().get("files", [])
        except Exception as error:  # noqa: BLE001
            logger.error("Failed to generate service for %s: %s", m.get("modelId"), error)
            return []

    results = await asyncio.gather(*(generate_one(m) for m in data_models))
    all_files = [f for sub in results for f in sub]
    normalized = normalize_code_files(all_files)
    logger.info("Generated %d service files total.", len(normalized))
    return {"service": {"files": normalized}}


def _composable_prompt(hook_file: dict, service_files: list[dict]) -> str:
    hook_path = hook_file.get("path", "")
    hook_name = hook_path.rsplit("/", 1)[-1].replace(".ts", "")
    related_model = hook_name.replace("use", "").replace("s", "")

    related_services = [
        f for f in service_files
        if f.get("path") and (
            related_model.lower() in f["path"].lower()
            or related_model.lower() in (f.get("description") or "").lower()
        )
    ]
    service_context = (
        "\n\n".join(f"File: {f['path']}\nCode:\n{f.get('content') or f.get('code', '')}" for f in related_services)
        if related_services
        else "警告: 未找到强相关的 Service 文件，请基于通用 CRUD 逻辑生成。"
    )
    return f"""
请生成 Composable 文件: {hook_path}

【Target File】
Path: {hook_path}
Function Name: {hook_name}
Description: {hook_file.get('description', '无描述')}
注意: composable 在 /src/composables/，导入 service 用 ../services/，导入类型用 ../types/ (均带 .ts 扩展名)。

【Context: Available Services】
以下是你可以调用的 Service 函数。请分析代码，按需封装为 composable。
{service_context}

【Requirement】
- 使用 vue 的 ref / onMounted 管理响应式状态 (data/loading/error)。
- 在 onMounted 中调用 Service 获取初始数据 (列表默认 []，详情默认 null)。
- Service 返回值必须空值兜底 (result ?? [] / result ?? null)。
- 统一返回 {{ data, loading, error, refresh }}。
- 禁止任何注释。
"""


async def hooks_node(state: dict) -> dict:
    structure_files = (state.get("structure") or {}).get("files") or []
    service_files = (state.get("service") or {}).get("files") or []

    target_hooks = [
        f for f in structure_files
        if "/composables/" in f.get("path", "") or (f.get("generatedBy") == "hook")
    ]
    if not target_hooks:
        logger.info("HooksNode: No composables defined in structure, skipping.")
        return {"hooks": {"files": []}}

    mock = await try_execute_mock(state, "hooksNode", "hooksResult.json", "hooks")
    if mock:
        return mock

    logger.info("--- Composables Generation Start (%d files) ---", len(target_hooks))
    model = get_structured_model(Composables)

    async def generate_one(f: dict) -> list[dict]:
        try:
            result = await with_retry(
                model,
                [
                    SystemMessage(content=COMPOSABLES_SYSTEM_PROMPT),
                    HumanMessage(content=_composable_prompt(f, service_files)),
                ],
            )
            return result.model_dump().get("files", [])
        except Exception as error:  # noqa: BLE001
            logger.error("Failed to generate composable %s: %s", f.get("path"), error)
            return []

    results = await asyncio.gather(*(generate_one(f) for f in target_hooks))
    all_files = [f for sub in results for f in sub]
    normalized = normalize_code_files(all_files)
    logger.info("Generated %d composable files total.", len(normalized))
    return {"hooks": {"files": normalized}}