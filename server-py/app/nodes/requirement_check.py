"""需求验收节点: 在真实构建前调用 DeepSeek 逐条核对用户需求是否落地, 有缺口就最小修复

不再对整段验收做「超时自动跳过」: 每次模型调用有独立超时与重试, 首轮验收 -> 定向修复 ->
小 prompt 定向复审, 必须拿到明确的验收结论 (通过才结束; 模型调用失败则整段重试, 仍失败标记失败而不是跳过)。
"""
import asyncio
import logging
import time

from ..normalizer import normalize_file_map
from ..requirement_audit import state_user_request
from ..requirement_check import _enabled, check_requirements

logger = logging.getLogger("server.requirement_check")

# 整段验收最多尝试次数 (首次 + 1 次重试), 每次内部各模型调用已有单次超时
_MAX_ATTEMPTS = 2


async def requirement_check_node(state: dict) -> dict:
    files_data = state.get("files") or {}
    files: dict[str, str] = normalize_file_map(files_data.get("files") or {})
    if not files or state.get("skipGeneration"):
        return {}

    if not _enabled():
        logger.info("[RequirementCheck] 需求验收已关闭 (REQUIREMENT_CHECK_ENABLED=0)")
        return {"requirementCheck": {
            "ok": True, "skipped": True, "rounds": 0, "durationMs": 0,
            "fixedFiles": [], "issues": [],
            "message": "需求验收已关闭 (REQUIREMENT_CHECK_ENABLED=0)",
        }}

    criteria = (state.get("analysis") or {}).get("acceptanceCriteria") or []
    user_request = state_user_request(state)
    started = time.monotonic()
    summary = None
    updated = None
    fixed = None
    last_error: Exception | None = None

    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            summary, updated, fixed = await check_requirements(files, user_request, criteria)
            last_error = None
            break
        except Exception as error:  # noqa: BLE001
            last_error = error
            logger.warning(
                "[RequirementCheck] 第 %d/%d 次需求验收调用失败: %s",
                attempt, _MAX_ATTEMPTS, error,
            )
            if attempt < _MAX_ATTEMPTS:
                await asyncio.sleep(1.0)

    if summary is None:
        duration_ms = int((time.monotonic() - started) * 1000)
        logger.error("[RequirementCheck] 需求验收调用失败, 未通过: %s", last_error)
        return {"requirementCheck": {
            "ok": False,
            "skipped": False,
            "rounds": 0,
            "durationMs": duration_ms,
            "fixedFiles": [],
            "issues": [],
            "message": f"需求验收未通过：模型调用失败（{last_error}），请稍后重试。",
        }}

    result: dict = {"requirementCheck": summary}
    if fixed and updated is not None:
        result["files"] = {**files_data, "files": updated}
    return result