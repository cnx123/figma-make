"""需求验收节点: 在真实构建前调用 DeepSeek 逐条核对用户需求是否落地, 有缺口就最小修复"""
import asyncio
import logging
import os

from ..requirement_audit import state_user_request
from ..requirement_check import _enabled, check_requirements

logger = logging.getLogger("server.requirement_check")


def _timeout_sec() -> float:
    raw = os.getenv("REQUIREMENT_CHECK_TIMEOUT_SEC", "45").strip()
    try:
        return max(5.0, min(180.0, float(raw)))
    except ValueError:
        return 45.0


async def requirement_check_node(state: dict) -> dict:
    files_data = state.get("files") or {}
    files: dict[str, str] = dict(files_data.get("files") or {})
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
    timeout = _timeout_sec()
    try:
        summary, updated, fixed = await asyncio.wait_for(
            check_requirements(files, user_request, criteria),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        logger.warning("[RequirementCheck] 需求验收超时 (%.0fs), 自动跳过", timeout)
        return {"requirementCheck": {
            "ok": True, "skipped": True, "rounds": 0, "durationMs": int(timeout * 1000),
            "fixedFiles": [], "issues": [],
            "message": f"需求验收超时（{timeout:.0f}s），已自动跳过，不影响预览与构建。",
        }}
    except Exception as error:  # noqa: BLE001
        logger.exception("[RequirementCheck] DeepSeek 需求验收异常, 已跳过: %s", error)
        return {"requirementCheck": {
            "ok": True, "skipped": True, "rounds": 0, "durationMs": 0,
            "fixedFiles": [], "issues": [],
            "message": f"需求验收调用异常，已跳过：{error}",
        }}

    result: dict = {"requirementCheck": summary}
    if fixed:
        result["files"] = {**files_data, "files": updated}
    return result