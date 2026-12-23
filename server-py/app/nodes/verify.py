"""运行检查节点: 组装后的代码真跑 vite build, 报错自动修复

放在 assembleNode / postProcessNode 之后 —— 所有分析、规划、生成节点跑完,
代码全部落盘后才做一次真实构建校验, 避免边生成边报错的中途状态。
"""
import asyncio
import logging
import os

from ..runtime_verifier import verify_and_fix

logger = logging.getLogger("server.verify")

# 构建共用一个预览工程目录, 并发请求串行执行
_VERIFY_LOCK = asyncio.Lock()


def _disabled() -> bool:
    return os.getenv("VERIFY_ENABLED", "1").strip().lower() in {"0", "false", "off", "no"}


async def verify_node(state: dict) -> dict:
    files_data = state.get("files") or {}
    files: dict[str, str] = dict(files_data.get("files") or {})
    if not files:
        return {}

    if _disabled():
        logger.info("[Verify] 运行检查已关闭 (VERIFY_ENABLED=0)")
        return {"verify": {
            "ok": True, "skipped": True, "rounds": 0, "durationMs": 0,
            "fixedFiles": [], "errors": [], "message": "运行检查已关闭 (VERIFY_ENABLED=0)",
        }}

    async with _VERIFY_LOCK:
        summary, updated = await verify_and_fix(files)

    result: dict = {"verify": summary}
    if summary.get("fixedFiles"):
        result["files"] = {**files_data, "files": updated}
    return result
