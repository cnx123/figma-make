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


def normalize_file_path(raw: Any) -> str:
    """规范化项目内文件路径: 统一为正斜杠且以 / 开头 (如 src/lib/utils.ts -> /src/lib/utils.ts)。

    模型偶发输出不带前导 / 的路径, 会与 import ('../lib/utils.ts' -> /src/lib/utils.ts) 对不上,
    导致构建/沙箱找不到文件, 这里统一兜底。
    """
    if not isinstance(raw, str):
        return ""
    path = raw.strip().replace("\\", "/")
    if not path:
        return ""
    path = re.sub(r"^\./+", "/", path)
    path = re.sub(r"/{2,}", "/", path)
    if not path.startswith("/"):
        path = "/" + path
    if len(path) > 1:
        path = path.rstrip("/")
    return path


def normalize_file_map(files: dict | None) -> dict[str, str]:
    """规范化 { 路径: 内容 } 映射: 路径统一带前导 / 并去重 (内容非空的优先)"""
    result: dict[str, str] = {}
    if not isinstance(files, dict):
        return result
    for raw_path, content in files.items():
        path = normalize_file_path(raw_path)
        if not path or content is None:
            continue
        if isinstance(content, str) and content == "" and result.get(path):
            continue
        result[path] = content if isinstance(content, str) else str(content)
    return result


def normalize_code_file(file: dict) -> dict:
    if not file:
        return file
    result = dict(file)
    if isinstance(result.get("path"), str):
        normalized_path = normalize_file_path(result["path"])
        if normalized_path:
            result["path"] = normalized_path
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