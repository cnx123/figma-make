"""Mock 工具 (对应原 agents/utils/mock.ts)
优先级: state.mockConfig[node] > 环境变量 MOCK_MODE
"""
import asyncio
import json
import logging
import os
from typing import Any, Callable

from .config import MOCK_DIR

logger = logging.getLogger("server.mock")


def should_mock(state: dict, node_name: str) -> bool:
    mock_config = state.get("mockConfig") or {}
    if isinstance(mock_config.get(node_name), bool):
        return mock_config[node_name]
    return os.getenv("MOCK_MODE", "false").lower() == "true"


async def try_execute_mock(
    state: dict,
    node_name: str,
    mock_file_name: str,
    process_result: str | Callable[[Any, dict], Any],
) -> Any | None:
    if not should_mock(state, node_name):
        return None
    logger.info("--- %s Head Start (MOCK) ---", node_name)
    await asyncio.sleep(0.1)
    try:
        data = json.loads((MOCK_DIR / mock_file_name).read_text(encoding="utf-8"))
    except Exception as error:  # noqa: BLE001
        logger.error("[MOCK] Failed to read mock data for %s: %s", node_name, error)
        return None
    if isinstance(process_result, str):
        return {process_result: data}
    return process_result(data, state)