"""模型工厂 (对应原 agents/utils/model.ts)
多模型架构: DeepSeek 主模型 / GLM 备选 / Qwen-VL 视觉
"""
import logging
import os

from json_repair import repair_json
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from . import config as _config  # noqa: F401  确保 .env 已加载

logger = logging.getLogger("server.llm")

_deepseek: ChatOpenAI | None = None
_glm: ChatOpenAI | None = None
_qwen: ChatOpenAI | None = None


def _llm_temperature(env_name: str = "LLM_TEMPERATURE", default: float = 0.3) -> float:
    """代码生成温度: 默认 0.3 (代码修改实测更稳更准), 可用 env 覆盖但限制在 0~0.5"""
    raw = os.getenv(env_name, str(default)).strip()
    try:
        value = float(raw)
    except ValueError:
        value = default
    return max(0.0, min(0.5, value))


def get_deepseek_model() -> ChatOpenAI:
    global _deepseek
    if _deepseek is None:
        model = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
        temperature = _llm_temperature()
        logger.info("DeepSeek 模型初始化: model=%s temperature=%s", model, temperature)
        _deepseek = ChatOpenAI(
            model=model,
            api_key=os.getenv("DEEPSEEK_API_KEY", ""),
            temperature=temperature,
            max_tokens=8192,
            base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        )
    return _deepseek


def get_glm_model() -> ChatOpenAI:
    global _glm
    if _glm is None:
        model = os.getenv("GLM_MODEL", "glm-4-flash")
        temperature = _llm_temperature()
        logger.info("GLM 模型初始化: model=%s temperature=%s", model, temperature)
        _glm = ChatOpenAI(
            model=model,
            api_key=os.getenv("GLM_API_KEY", ""),
            temperature=temperature,
            max_tokens=8192,
            base_url=os.getenv("GLM_BASE_URL", "https://open.bigmodel.cn/api/paas/v4/"),
        )
    return _glm


def get_qwen_vision_model() -> ChatOpenAI:
    global _qwen
    if _qwen is None:
        model = os.getenv("QWEN_MODEL", "qwen-vl-max")
        temperature = _llm_temperature("VISION_TEMPERATURE", 0.0)
        logger.info("Qwen-VL 视觉模型初始化: model=%s temperature=%s", model, temperature)
        _qwen = ChatOpenAI(
            model=model,
            api_key=os.getenv("QWEN_API_KEY", ""),
            temperature=temperature,
            max_tokens=32768,
            base_url=os.getenv("QWEN_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
        )
    return _qwen


def get_main_model() -> ChatOpenAI:
    provider = os.getenv("MAIN_MODEL_PROVIDER", "deepseek").lower()
    if provider == "glm":
        return get_glm_model()
    return get_deepseek_model()


def get_structured_model(schema: type[BaseModel]):
    """结构化输出 (Function Calling), 对应原 getStructuredModel

    DeepSeek 偶发返回截断的工具调用参数 (finish_reason=tool_calls 但 JSON 不完整),
    langchain 会将其归为 invalid_tool_call 并静默返回 None。
    这里自行解析: 正常 tool_call 直接校验; 截断参数先用 json-repair 修复再校验;
    修复失败则抛错交给 with_retry 带反馈重试。
    """
    base = get_main_model()
    tool_name = schema.__name__
    bound = base.bind_tools(
        [schema],
        tool_choice={"type": "function", "function": {"name": tool_name}},
        parallel_tool_calls=False,
    )

    async def _parse(messages) -> BaseModel:
        ai: AIMessage = await bound.ainvoke(messages)
        if ai.tool_calls:
            return schema.model_validate(ai.tool_calls[0]["args"])
        if ai.invalid_tool_calls:
            raw_args = ai.invalid_tool_calls[0].get("args") or ""
            try:
                repaired = repair_json(raw_args, return_objects=True)
                result = schema.model_validate(repaired)
                logger.warning("[%s] 工具调用参数被截断, json-repair 修复成功", tool_name)
                return result
            except Exception as repair_error:  # noqa: BLE001
                raise ValueError(
                    f"工具调用参数 JSON 不完整且无法修复: {repair_error}。"
                    "请精简描述文字, 确保输出完整闭合的 JSON, 不要中途截断。"
                ) from repair_error
        raise ValueError(
            "模型未触发工具调用。请严格通过函数调用输出结构化结果, 不要输出普通文本。"
        )

    return RunnableLambda(_parse)