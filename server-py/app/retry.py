"""通用重试执行器 (对应原 agents/utils/retry.ts)
重试时把错误信息反馈给 LLM, 让其修正输出
"""
import logging
from typing import Any, Awaitable, Callable

from langchain_core.messages import HumanMessage

logger = logging.getLogger("server.retry")

DEFAULT_MAX_RETRIES = 4


def _default_error_feedback(error: Exception) -> str:
    return (
        f"⚠️ 上一次生成失败，错误信息：\n{error}\n\n"
        "请仔细检查并修正以下问题：\n"
        "1. 确保所有枚举字段只使用 Schema 定义的合法值\n"
        "2. 确保 JSON 格式正确，没有遗漏必填字段\n"
        "3. 确保代码语法正确\n\n"
        "请重新生成正确的输出："
    )


async def with_retry(
    model: Any,
    messages: list,
    max_retries: int = DEFAULT_MAX_RETRIES,
    format_error_feedback: Callable[[Exception], str] | None = None,
) -> Any:
    feedback_fn = format_error_feedback or _default_error_feedback
    last_error: Exception | None = None
    current_messages = list(messages)

    for attempt in range(1, max_retries + 1):
        try:
            result = await model.ainvoke(current_messages)
            if result is None:
                # 模型偶发未触发工具调用 / 结构化解析失败 -> 视为可重试错误
                raise ValueError("模型未返回结构化结果，请严格按 JSON Schema 通过工具调用输出")
            return result
        except Exception as error:  # noqa: BLE001
            last_error = error
            if attempt < max_retries:
                logger.warning("Retry attempt %d due to: %s", attempt, error)
                current_messages = [*messages, HumanMessage(content=feedback_fn(error))]

    raise last_error  # type: ignore[misc]