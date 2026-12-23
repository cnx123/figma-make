"""代码标准化工具 (对应原 agents/utils/codeNormalizer.ts)
修复 LLM 输出中字面 \\n / \\t 等转义序列
"""
import re
from typing import Any


def normalize_code_content(content: str | None) -> str | None:
    if not content:
        return content
    if "\\n" not in content and "\\t" not in content and '\\"' not in content:
        return content
    normalized = (
        content.replace("\\n", "\n")
        .replace("\\t", "\t")
        .replace('\\"', '"')
        .replace("\\'", "'")
    )
    return normalized


def strip_markdown_fences(content: str | None) -> str | None:
    """去掉 LLM 偶发包裹的 ```vue / ```ts 代码围栏 (支持围栏前后夹带解释文字)"""
    if not content:
        return content
    text = content.strip()
    match = re.match(r"^```[a-zA-Z]*\s*\n([\s\S]*?)\n?```$", text)
    if match:
        return match.group(1)
    fenced = re.search(r"```[a-zA-Z0-9_-]*\s*\n([\s\S]*?)\n?```", text)
    if fenced:
        return fenced.group(1)
    return content


def normalize_code_file(file: dict) -> dict:
    if not file:
        return file
    result = dict(file)
    for key in ("content", "code"):
        if isinstance(result.get(key), str):
            result[key] = strip_markdown_fences(normalize_code_content(result[key]))
    return result


def normalize_code_files(files: list[dict]) -> list[dict]:
    return [normalize_code_file(f) for f in files or []]


def normalize_llm_result(result: Any) -> Any:
    if not isinstance(result, dict):
        return result
    normalized = dict(result)
    for key in ("content", "code"):
        if isinstance(normalized.get(key), str):
            normalized[key] = strip_markdown_fences(normalize_code_content(normalized[key]))
    for key in ("files", "layoutsCode", "componentsCode", "pagesCode"):
        if isinstance(normalized.get(key), list):
            normalized[key] = normalize_code_files(normalized[key])
    return normalized