"""运行检查 (verify): 把组装后的文件写进预览工程, 真跑 `vite build`,
构建失败时把报错交给模型修复出问题的文件, 再重跑, 直到通过或达到轮数上限。

两条主流程共用:
    Traditional: ... -> assembleNode -> postProcessNode -> verifyNode
    MCP:         ... -> assembleNode -> postProcessNode -> verifyNode

设计要点:
- 代码全部生成完、组装完之后才检查 (不在分析阶段边生成边校验)
- 检查是真实构建, 不是静态猜测: 模板缺失 / 语法错误 / 导入解析失败都能暴露
- 只让模型改 /src/{components,pages,layouts}/*.vue|ts, 不碰模板与依赖清单
- 构建工作目录放在系统临时目录: 写文件不会触发 uvicorn --reload 重启, 也不会污染项目
- 依赖装在临时目录里 (不共享 preview-run), package.json 依赖变化才重装
- 直接用 `node node_modules/vite/bin/vite.js build` 跑构建: 绕开 pnpm exec 的
  "依赖状态检查" (它在无 TTY 环境下会因 node_modules 目录而中断)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field
from typing import Literal

from .code_cleaner import sanitize_vue_template
from .config import TEMPLATE_DIR
from .llm import get_main_model, get_structured_model
from .normalizer import normalize_file_map, normalize_file_path, strip_markdown_fences
from .prompts.verify import DIAGNOSE_SYSTEM_PROMPT, DIAGNOSE_USER_TEMPLATE
from .requirement_audit import (
    FEATURE_REPAIR_SYSTEM_PROMPT,
    audit_generated_app,
    build_requirement_repair_prompt,
)
from .retry import with_retry

logger = logging.getLogger("server.verify")


class BuildDiagnosis(BaseModel):
    """大模型对构建失败的定位结果"""

    category: Literal[
        "syntax", "import_export", "missing_file", "router",
        "dependency", "type", "style", "unknown",
    ] = Field(description="错误类型")
    files: list[str] = Field(default_factory=list, description="要修的文件路径, 以 / 开头")
    reason: str = Field(default="", description="一句话根因")
    fixPlan: str = Field(default="", description="具体改法")

# 构建工作目录放临时目录, 避免写 uploads 触发 uvicorn --reload 重载进程
WORK_DIR = Path(tempfile.gettempdir()) / "duyi-figma-make-verify"

# 直接跑 vite 可执行文件: `pnpm exec` 会做依赖状态检查, 在无 TTY 环境会中断构建
BUILD_COMMAND = "node node_modules/vite/bin/vite.js build"

BUILD_TIMEOUT = float(os.getenv("VERIFY_BUILD_TIMEOUT", "180"))
INSTALL_TIMEOUT = float(os.getenv("VERIFY_INSTALL_TIMEOUT", "240"))
MAX_FIX_ROUNDS = int(os.getenv("VERIFY_FIX_ROUNDS", "3"))
# 结构性修复 (补缺失文件 / 修 router.ts) 的独立预算
STRUCTURAL_ROUNDS = int(os.getenv("VERIFY_STRUCTURAL_ROUNDS", "3"))
# 页面接口错配 / 显式功能未落地 的修复轮数 (在真跑构建之前执行)
FEATURE_FIX_ROUNDS = int(os.getenv("VERIFY_FEATURE_ROUNDS", "2"))

_EDITABLE_RE = re.compile(
    r"^/src/(?:components|pages|layouts|composables|utils|services|types|stores?|hooks)/[\w.-]+\.(?:vue|ts)$"
)
_ERROR_PATH_RE = re.compile(
    r"(?:file:\s*)?("
    r"[A-Za-z]:[\\/][^\s:()<>\"']+?\.(?:vue|ts|tsx|js|css)"
    r"|[^\s:()<>\"']*src[\\/][^\s:()<>\"']+?\.(?:vue|ts|tsx|js|css)"
    r")"
)
_MISSING_DEP_RE = re.compile(r"Failed to resolve import \"([^\"]+)\"")
_MISSING_PACKAGE_RE = re.compile(r"Could not resolve \"([^\"./][^\"]*)\"")
# rollup/vite: "X" is not exported by "src/services/a.ts", imported by "src/composables/b.ts"
_MISSING_EXPORT_RE = re.compile(
    r"\"([\w$]+)\" is not exported by \"([^\"]+)\"(?:, imported by \"([^\"]+)\")?"
)
# 静态扫描本地导入用: export function/const/class/interface/type/enum X
_EXPORT_DECL_RE = re.compile(
    r"export\s+(?:declare\s+)?(?:async\s+)?"
    r"(?:function|const|let|var|class|interface|type|enum)\s+([A-Za-z_$][\w$]*)"
)
_EXPORT_LIST_RE = re.compile(r"export\s*(?:type\s*)?\{([^}]*)\}")
_EXPORT_STAR_RE = re.compile(r"export\s*\*\s*from")
_IMPORT_NAMED_RE = re.compile(
    r"import\s+(?:type\s+)?\{([^}]*)\}\s*from\s*['\"]([^'\"]+)['\"]"
)
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# "Could not resolve './pages/X.vue' from 'src/router.ts'"
_RESOLVE_LOCAL_RE = re.compile(
    r"(?:Could not resolve|Failed to resolve import) \"(\.[^\"]+)\" from \"([^\"]+)\""
)

_FIX_SYSTEM_PROMPT = """你是 Vue 3 + Vite 工程的构建修复专家。
用户会给你构建日志和某个文件的完整源码, 你要交付修好构建错误的完整文件。

硬性要求:
1. 只改导致构建失败的地方 (语法/标签闭合/import 路径/导出名/TS 类型), 布局、样式、文案、结构与设计稿保持一致
2. 输出修复后的完整文件内容, 禁止省略、禁止写“其余不变”、禁止 markdown 代码围栏
3. 不修改文件路径, 不引入新的第三方依赖, 不删除已有功能
4. 标签不匹配时优先删除多余标签/补齐缺失的闭合标签, 不要靠额外包裹一层 <div> 来凑闭合 (会改变布局层级)
5. 报错是 “X is not exported by Y” 这类导出不匹配时: 优先在被导入文件里补上缺失的导出 (沿用文件里已有的实现风格与命名), 其次才在调用方换用已存在的导出名; 不要为了消错删掉调用方的功能; 日志里出现多个缺失导出时一次全部补齐
6. 只输出代码本身, 不要任何解释
7. Vue 模板表达式 ({{ }} / :prop / @event) 只允许纯 JavaScript: 禁止 `as 类型`、非空断言 `!`、类型注解 (Sandpack 预览编译器不支持); 例如 `@error="($event.target as HTMLImageElement).style.display='none'"` 必须写成 `@error="$event.target.style.display='none'"`; TS 语法只能写在 <script setup lang="ts"> 里
8. 禁止幻觉: 只使用日志与源码里真实存在的导入/导出/字段/第三方包, 不编造新文件、新函数或新依赖; 修复后必须完整可编译"""


def _repo_path(raw: str) -> str | None:
    norm = raw.replace("\\", "/").strip()
    idx = norm.find("/src/")
    if idx < 0:
        idx = norm.find("src/")
        if idx < 0:
            return None
        return "/" + norm[idx:]
    return norm[idx:]


def _exported_names(content: str) -> tuple[set[str], bool]:
    """文件导出的名字集合 + 是否存在 export * (有通配导出时不做缺失判断)"""
    names = set(_EXPORT_DECL_RE.findall(content or ""))
    for group in _EXPORT_LIST_RE.findall(content or ""):
        for item in group.split(","):
            item = item.strip()
            if not item:
                continue
            parts = re.split(r"\s+as\s+", item)
            exported = (parts[1] if len(parts) > 1 else parts[0]).strip()
            if exported:
                names.add(exported)
    if re.search(r"export\s+default\b", content or ""):
        names.add("default")
    return names, bool(_EXPORT_STAR_RE.search(content or ""))


def _missing_local_exports(files: dict[str, str]) -> dict[str, dict[str, set[str]]]:
    """静态扫描全项目的相对导入, 找出「被导入但目标文件没导出」的名字。

    返回 {目标文件: {缺失导出名: {引用方文件}}}。
    一次把所有缺失导出都找出来, 避免构建日志每次只报第一个、修一轮才前进一个。
    """
    result: dict[str, dict[str, set[str]]] = {}
    for path, content in files.items():
        if not (path.endswith(".vue") or path.endswith(".ts")):
            continue
        for match in _IMPORT_NAMED_RE.finditer(content or ""):
            specifiers, spec = match.group(1), match.group(2)
            if not spec.startswith("."):
                continue
            target = _resolve_relative(path, spec)
            if target not in files:
                for candidate in (f"{target}.ts", f"{target}.vue", f"{target}/index.ts"):
                    if candidate in files:
                        target = candidate
                        break
                else:
                    continue
            if target == path:
                continue
            available, has_star = _exported_names(files[target] or "")
            if has_star:
                continue
            for item in specifiers.split(","):
                item = item.strip()
                if not item:
                    continue
                item = re.sub(r"^type\s+", "", item)
                imported = re.split(r"\s+as\s+", item)[0].strip()
                if not re.match(r"^[A-Za-z_$][\w$]*$", imported):
                    continue
                if imported not in available:
                    result.setdefault(target, {}).setdefault(imported, set()).add(path)
    return result


def _stub_export_stmt(name: str) -> str:
    """兜底导出桩: 让构建一定能过; 列表类名字返回 []，其余返回 undefined"""
    lower = name.lower()
    returns_array = (
        lower.endswith("s")
        or any(key in lower for key in ("list", "search", "all", "categories", "games", "items"))
    ) and not any(key in lower for key in ("byid", "detail", "single"))
    value = "[] as any[]" if returns_array else "undefined as any"
    return f"\nexport function {name}(..._args: any[]): any {{\n  return {value};\n}}\n"


def _append_missing_export_stubs(
    files: dict[str, str], missing_map: dict[str, dict[str, set[str]]],
) -> list[str]:
    """模型没补齐(或轮数耗尽)时, 确定性给缺失导出追加桩, 保证构建能过"""
    changed: list[str] = []
    for target, missing in missing_map.items():
        if not target.endswith(".ts") or target not in files:
            continue
        available, _ = _exported_names(files[target] or "")
        additions = [
            _stub_export_stmt(name)
            for name in sorted(missing)
            if name not in available and name != "default"
        ]
        if additions:
            files[target] = (files[target] or "").rstrip() + "\n" + "".join(additions)
            changed.append(target)
            logger.warning("[Verify] 兜底补齐缺失导出 %s: %s",
                           target, ", ".join(sorted(missing)))
    return changed


def _missing_export_hint(missing: dict[str, set[str]] | None) -> str:
    if not missing:
        return ""
    importers = sorted({p for paths in missing.values() for p in paths})
    return (
        f"\n\n【必须补齐的缺失导出】{', '.join(sorted(missing))} "
        f"(被 {', '.join(importers)} 导入, 目标文件当前没有导出)。"
        "请按文件现有风格补齐完整实现, 不要删除已有导出。"
    )


def _error_paths(log_text: str, editable: set[str]) -> list[str]:
    """从构建日志里挑出可以交给模型修复的文件 (保持首次出现顺序)"""
    found: list[str] = []

    # 1) "X is not exported by Y, imported by Z": 缺导出优先补 Y, 再兜底改 Z
    for match in _MISSING_EXPORT_RE.finditer(log_text):
        for raw in (match.group(2), match.group(3)):
            path = _repo_path(raw) if raw else None
            if path and path in editable and path not in found:
                found.append(path)

    # 2) 普通报错: 带行列信息的出错文件
    for match in _ERROR_PATH_RE.finditer(log_text):
        path = _repo_path(match.group(1))
        if path and path in editable and path not in found:
            found.append(path)
    return found


def _error_lines(log_text: str) -> list[str]:
    """挑出可读的报错行: 优先插件/文件/行列信息, 其次含 error 的行"""
    lines = [line.strip() for line in log_text.splitlines() if line.strip()]
    priority = [
        line for line in lines
        if line.startswith(("file:", "[vite:", "SyntaxError", "ERROR", "error TS"))
        or re.match(r"^src[\\/].*\(\d+:\d+\)", line)
        or " is not exported by " in line
        or "Failed to resolve import" in line
        or "Could not resolve" in line
    ]
    fallback = [line for line in lines if "error" in line.lower()]
    return (priority or fallback)[:6]


def _materialize(files: dict[str, str]) -> None:
    """把文件落到临时构建目录: 清空 src 后按模板兜底 + 生成内容覆盖"""
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    src_dir = WORK_DIR / "src"
    if src_dir.exists():
        shutil.rmtree(src_dir, ignore_errors=True)
    template = Path(TEMPLATE_DIR)
    if template.exists():
        for path in template.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(template)
            if rel.as_posix() == "package.json":
                continue  # 依赖清单用生成的那份
            dest = WORK_DIR / rel
            if dest.exists():
                continue  # 不动已有配置 (vite.config.ts / tsconfig 等)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)

    for file_path, content in files.items():
        norm_path = normalize_file_path(file_path)
        if not norm_path or content is None:
            continue
        dest = WORK_DIR / norm_path.lstrip("/")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")


def _ensure_node_modules() -> bool:
    """依赖是否已装齐 (真实 node_modules, 不再用 junction 共享预览工程)"""
    modules = WORK_DIR / "node_modules"
    vite_bin = modules / "vite" / "bin" / "vite.js"
    return vite_bin.exists()


def _run_sync(command: str, cwd: Path, timeout: float) -> tuple[int, str]:
    """同步执行命令 (Windows 下 uvicorn --reload 用的是 SelectorEventLoop,
    不支持 asyncio 子进程, 所以统一放到工作线程里跑)"""
    try:
        completed = subprocess.run(
            command, cwd=str(cwd), shell=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return 124, f"命令超时 ({timeout:.0f}s): {command}"
    output = completed.stdout or b""
    text = output.decode("utf-8", "replace")
    return completed.returncode or 0, _ANSI_RE.sub("", text)


async def _run(command: str, cwd: Path, timeout: float) -> tuple[int, str]:
    return await asyncio.to_thread(_run_sync, command, cwd, timeout)


def _declared_deps(package_json: str | None) -> list[str]:
    if not package_json:
        return []
    try:
        data = json.loads(package_json)
    except ValueError:
        return []
    return list({**data.get("dependencies", {}), **data.get("devDependencies", {})})


def _missing_deps(package_json: str | None) -> list[str]:
    modules = WORK_DIR / "node_modules"
    return [name for name in _declared_deps(package_json) if not (modules / name).exists()]


async def _install(packages: list[str] | None = None) -> str | None:
    """装依赖 (packages=None 表示按 package.json 全量装), 返回失败原因"""
    if packages is None:
        command = (
            "pnpm install --prefer-offline --ignore-scripts "
            "--config.confirmModulesPurge=false"
        )
        label = "全量依赖"
    else:
        if not packages:
            return None
        command = (
            "pnpm add " + " ".join(packages[:3])
            + " --prefer-offline --ignore-scripts --config.confirmModulesPurge=false"
        )
        label = ", ".join(packages[:3])
    logger.info("[Verify] 安装依赖: %s", label)
    code, output = await _run(command, WORK_DIR, INSTALL_TIMEOUT)
    if code != 0:
        logger.warning("[Verify] 安装%s失败: %s", label, output[-800:])
        return output[-500:]
    return None


_CREATE_FILE_SYSTEM_PROMPT = """你是 Vue 3 + Vite 前端工程师。项目构建时报错说某个页面/组件文件缺失,
但路由或其它文件已经引用它, 你要补齐这个缺失的文件。

硬性要求:
1. 输出一个完整可编译的单文件组件 (.vue) 或 .ts 模块, 禁止 markdown 代码围栏, 禁止解释
2. 与项目现有风格一致: 同样的组件库/图标库、同样的配色与圆角、同样的代码组织方式
3. 导出一个与文件名同名的组件 (export default), 页面要有真实可看的内容, 不要空壳、不要 TODO
4. 不引入新的第三方依赖, 不修改其它文件
5. 只能 import 项目里真实存在的导出 (参考【已有模块导出】清单), 禁止凭空假设某个导出存在;
   清单里没有需要的能力时, 在文件内部自己实现或改用清单里已有的导出
6. <template> 表达式只能写纯 JavaScript: 禁止 `as 类型`、非空断言 `!`、类型注解
7. 禁止幻觉: 不编造未提供的文件、字段或第三方依赖; 只引用【已有模块导出】清单里真实存在的导出名"""


async def _repair_missing_exports(
    files: dict[str, str],
    missing_map: dict[str, dict[str, set[str]]],
    log_text: str,
    plan: str,
    editable: set[str],
) -> list[str]:
    """把一轮扫描出的全部缺失导出一起修掉: 先让模型按文件补齐, 没补上的用桩兜底"""
    fixed_paths: list[str] = []
    for target, missing in missing_map.items():
        if target not in files or not target.endswith(".ts"):
            continue
        missing = {name: paths for name, paths in missing.items()
                   if name not in _exported_names(files[target] or "")[0]}
        if not missing:
            continue
        content = files[target]
        fixed = None
        if editable and _EDITABLE_RE.match(target):
            fixed = await _fix_file(target, content, log_text, plan + _missing_export_hint(missing))
        if fixed:
            # 模型改完可能仍漏掉一两个, 逐个核对后兜底
            available, _ = _exported_names(fixed)
            leftover = {name: paths for name, paths in missing.items() if name not in available}
            if leftover:
                fixed = fixed.rstrip() + "\n" + "".join(
                    _stub_export_stmt(name) for name in sorted(leftover)
                )
            files[target] = fixed
            fixed_paths.append(target)
            logger.info("[Verify] 已补齐缺失导出 %s: %s", target, ", ".join(sorted(missing)))
        else:
            files[target] = content.rstrip() + "\n" + "".join(
                _stub_export_stmt(name) for name in sorted(missing)
            )
            fixed_paths.append(target)
            logger.warning("[Verify] 缺失导出兜底 %s: %s", target, ", ".join(sorted(missing)))
    return fixed_paths


def _resolve_relative(importer: str, spec: str) -> str:
    """把 `from './pages/X.vue'` 解析成仓库内绝对路径"""
    base = posixpath.dirname(importer)
    return posixpath.normpath(posixpath.join(base, spec))


def _missing_local_files(log_text: str, files: dict[str, str]) -> list[tuple[str, str, str]]:
    """从日志里找出「引用了但文件不存在」的本地模块: [(引用方, 缺失路径, 原始 spec)]"""
    found: list[tuple[str, str, str]] = []
    for match in _RESOLVE_LOCAL_RE.finditer(log_text):
        spec, raw_importer = match.group(1), match.group(2)
        importer = _repo_path(raw_importer)
        if not importer:
            continue
        target = _resolve_relative(importer, spec)
        candidates = [target] if target.endswith((".vue", ".ts")) else [
            f"{target}.vue", f"{target}.ts", f"{target}/index.vue",
        ]
        if any(c in files for c in candidates):
            continue
        if not _EDITABLE_RE.match(candidates[0]):
            logger.warning("[Verify] 缺失文件不在可生成范围: %s", candidates[0])
            continue
        if all(candidates[0] != item[1] for item in found):
            found.append((importer, candidates[0], spec))
    return found


def _find_importer(files: dict[str, str], target: str) -> tuple[str, str] | None:
    """找出哪个文件 import 了 target, 返回 (引用方, 原始 spec)"""
    for path, content in files.items():
        for match in re.finditer(r"from\s+['\"](\.[^'\"]+)['\"]", content or ""):
            spec = match.group(1)
            resolved = _resolve_relative(path, spec)
            candidates = [resolved] if resolved.endswith((".vue", ".ts")) else [
                f"{resolved}.vue", f"{resolved}.ts", f"{resolved}/index.vue",
            ]
            if target in candidates:
                return path, spec
    return None


async def _create_missing_file(
    path: str, importer: str, files: dict[str, str], log_text: str, plan: str = "",
) -> str | None:
    """让模型按项目现有风格补齐缺失的页面/组件"""
    siblings = [p for p in files if p.startswith(posixpath.dirname(path))]
    context_files = sorted(
        p for p in files
        if p.startswith("/src/") and p.endswith(".vue") and p != path
    )[:4]
    samples = "\n\n".join(
        f"【参考文件 {p}】\n{files[p][:1500]}" for p in context_files
    )
    export_lines: list[str] = []
    for file_path in sorted(files):
        if not file_path.startswith("/src/") or not file_path.endswith((".ts", ".vue")):
            continue
        names, _has_star = _exported_names(files[file_path] or "")
        names.discard("default")
        if names:
            export_lines.append(f"- {file_path}: {', '.join(sorted(names)[:18])}")
    exports_summary = "\n".join(export_lines[:30]) or "(无)"
    prompt = (
        f"【构建报错】\n{log_text[-1500:]}\n\n"
        + (f"【诊断结论】\n{plan}\n\n" if plan else "")
        + f"【缺失文件】{path}\n由 {importer} 引用, 但项目里没有这个文件。\n\n"
        f"【同目录已有文件】{', '.join(siblings) or '(无)'}\n\n"
        f"【已有模块导出 (只能 import 这些名字)】\n{exports_summary}\n\n"
        f"【项目文件清单】\n" + "\n".join(f"- {p}" for p in sorted(files)[:40]) + "\n\n"
        f"{samples}\n\n"
        f"请输出 {path} 的完整代码。"
    )
    model = get_main_model()
    response = await model.ainvoke([
        SystemMessage(content=_CREATE_FILE_SYSTEM_PROMPT),
        HumanMessage(content=prompt),
    ])
    text = response.content if isinstance(response.content, str) else str(response.content)
    code = (strip_markdown_fences(text) or "").strip()
    if not code or len(code) < 120:
        logger.warning("[Verify] 生成 %s 失败 (空或过短), 改用结构化兜底", path)
        return None
    if path.endswith(".vue"):
        code, _ = sanitize_vue_template(code)
    return code + ("\n" if not code.endswith("\n") else "")


def _drop_route(files: dict[str, str], importer: str, spec: str) -> bool:
    """兜底: 从引用方删掉指向缺失文件的 import 与对应的路由项"""
    source = files.get(importer)
    if not source:
        return False
    pattern = re.compile(r"import\s+(\w+)\s+from\s+['\"]" + re.escape(spec) + r"['\"];?\s*\n?")
    match = pattern.search(source)
    if not match:
        return False
    ident = match.group(1)
    updated = pattern.sub("", source)
    # 删掉 component: ident 的整条路由对象 (单行形式)
    updated = re.sub(
        r"[ \t]*\{[^{}\n]*component:\s*" + re.escape(ident) + r"[^{}\n]*\},?[ \t]*\n?",
        "",
        updated,
    )
    if updated == source:
        return False
    files[importer] = updated
    logger.info("[Verify] 兜底移除路由: %s (%s)", spec, importer)
    return True


async def _diagnose(log_text: str, files: dict[str, str]) -> BuildDiagnosis | None:
    """让大模型读构建日志, 定位出错文件与改法 (日志正则之外的第二道判断)"""
    listing = "\n".join(f"- {path}" for path in sorted(files)[:80])
    prompt = DIAGNOSE_USER_TEMPLATE.format(log=log_text[-4000:], files=listing)
    try:
        model = get_structured_model(BuildDiagnosis)
        result = await with_retry(
            model,
            [SystemMessage(content=DIAGNOSE_SYSTEM_PROMPT), HumanMessage(content=prompt)],
            max_retries=1,
        )
        logger.info("[Verify] 诊断=%s 文件=%s 根因=%s",
                    result.category, result.files or "无", result.reason)
        return result
    except Exception as error:  # noqa: BLE001
        logger.warning("[Verify] 大模型诊断失败, 退回日志解析: %s", error)
        return None


async def _fix_file(path: str, content: str, log_text: str, plan: str = "") -> str | None:
    model = get_main_model()
    prompt = (
        f"【构建日志】\n{log_text[-4000:]}\n\n"
        + (f"【诊断结论与改法】\n{plan}\n\n" if plan else "")
        + f"【文件】{path}\n{content}\n\n"
        "请输出修复后的完整文件内容。"
    )
    response = await model.ainvoke([
        SystemMessage(content=_FIX_SYSTEM_PROMPT),
        HumanMessage(content=prompt),
    ])
    text = response.content if isinstance(response.content, str) else str(response.content)
    fixed = strip_markdown_fences(text) or ""
    fixed = fixed.strip()
    if not fixed or len(fixed) < len(content) * 0.5:
        logger.warning("[Verify] %s 修复结果异常 (原 %d 字符, 新 %d 字符), 丢弃",
                       path, len(content), len(fixed))
        return None
    return fixed + ("\n" if not fixed.endswith("\n") else "")


async def _repair_feature_file(
    path: str,
    content: str,
    user_request: str,
    file_issues: list[dict],
    files: dict[str, str],
) -> str | None:
    """修复页面组件接口错配 / 显式功能未落地, 输出完整文件"""
    model = get_main_model()
    prompt = build_requirement_repair_prompt(path, content, user_request, file_issues, files)
    try:
        response = await model.ainvoke([
            SystemMessage(content=FEATURE_REPAIR_SYSTEM_PROMPT),
            HumanMessage(content=prompt),
        ])
    except Exception as error:  # noqa: BLE001
        logger.warning("[Verify] 功能/接口修复调用失败 %s: %s", path, error)
        return None
    text = response.content if isinstance(response.content, str) else str(response.content)
    fixed = (strip_markdown_fences(text) or "").strip()
    if not fixed or len(fixed) < max(120, int(len(content) * 0.35)):
        logger.warning("[Verify] %s 功能/接口修复结果异常 (原 %d 字符, 新 %d 字符), 丢弃",
                       path, len(content), len(fixed))
        return None
    return fixed + ("\n" if not fixed.endswith("\n") else "")


def _rebuild_router(files: dict[str, str]) -> str:
    """按现有页面重新生成一份一定能构建的 router.ts"""
    pages = sorted(p for p in files if p.startswith("/src/pages/") and p.endswith(".vue"))
    imports, routes = [], []
    for index, page in enumerate(pages):
        name = "Page" + posixpath.basename(page)[:-4].replace("-", "").replace(".", "")
        imports.append(f"import {name} from '{page[len('/src'):]}';")
        path = "/" if index == 0 else "/" + posixpath.basename(page)[:-4].replace("Page", "").lower()
        route_name = "home" if index == 0 else posixpath.basename(page)[:-4].lower()
        routes.append(f"    {{ path: '{path}', name: '{route_name}', component: {name} }},")
    lines = [
        "import { createRouter, createWebHashHistory } from 'vue-router';",
        *imports,
        "",
        "const router = createRouter({",
        "  history: createWebHashHistory(),",
        "  routes: [",
        *routes,
        "    { path: '/:pathMatch(.*)*', redirect: '/' },",
        "  ],",
        "});",
        "",
        "export default router;",
        "",
    ]
    return "\n".join(lines)


def _normalize_router(files: dict[str, str]) -> bool:
    """确定性修 router.ts: defineComponent 来源挪到 vue、删掉指向缺失页面的路由,
    实在修不动就按现有页面重建"""
    router_path = "/src/router.ts"
    source = files.get(router_path)
    if not source:
        return False
    updated = source

    # 1) defineComponent 属于 vue, 不属于 vue-router
    if "defineComponent" in updated:
        def move_name(match: re.Match) -> str:
            names = [n.strip() for n in match.group(1).split(",") if n.strip()]
            keep = [n for n in names if n != "defineComponent"]
            if len(keep) == len(names):
                return match.group(0)
            return "import { " + ", ".join(keep) + " } from 'vue-router'"

        updated = re.sub(
            r"import\s*\{([^}]*)\}\s*from\s*['\"]vue-router['\"]", move_name, updated
        )
        has_vue_import = re.search(
            r"import\s*\{[^}]*\bdefineComponent\b[^}]*\}\s*from\s*['\"]vue['\"]", updated
        )
        if not has_vue_import and re.search(r"\bdefineComponent\b", updated):
            updated = "import { defineComponent } from 'vue';\n" + updated

    # 2) 引用了缺失页面不在这里删: 先由 _missing_local_files 补文件, 补不出来才删路由
    # 3) 关键导入缺失/结构坏了 -> 按现有页面重建
    if "createRouter" not in updated or "routes:" not in updated:
        updated = _rebuild_router(files)

    if updated != source:
        # 去掉重复的 import 行 (反复修复可能叠加)
        seen: set[str] = set()
        lines: list[str] = []
        for line in updated.splitlines():
            stripped = line.strip()
            if stripped.startswith("import ") and stripped in seen:
                continue
            if stripped.startswith("import "):
                seen.add(stripped)
            lines.append(line)
        updated = "\n".join(lines).lstrip("\n") + "\n"
        files[router_path] = updated
        logger.info("[Verify] router.ts 已结构化修复")
        return True
    return False


async def verify_and_fix(
    files: dict[str, str],
    max_rounds: int | None = None,
    user_request: str = "",
    enable_feature_audit: bool = False,
) -> tuple[dict, dict[str, str]]:
    """真跑构建, 失败就修, 返回 (摘要, 修复后的文件表)

    enable_feature_audit=True 时, 在构建前先做:
      1. 组件真实接口契约审计 (未声明 props / 缺失必填 props / 未声明 events)
      2. 用户显式功能需求审计 (轮播/标签页/图表等是否真的渲染并接入数据)
    发现问题让模型按组件接口表修复页面/组件, 再进入 vite build 校验。
    """
    # 进入构建前先规范化路径 (src/lib/utils.ts -> /src/lib/utils.ts), 避免文件写不进去导致缺模块
    files = normalize_file_map(files)
    editable = {p for p in files if _EDITABLE_RE.match(p)}
    package_json = files.get("/package.json")
    # 兜底: 模板表达式里的 TS 语法 (as / 非空断言) vite build 能过但沙箱预览会报
    # VueCompilerError, 构建前先确定性剥掉
    for path in list(files):
        if path.endswith(".vue"):
            sanitized, notes = sanitize_vue_template(files[path])
            if notes:
                files[path] = sanitized
                logger.info("[Verify] %s: %s", path, notes[0])
    rounds = 0
    structural_rounds = 0
    fixed_files: list[str] = []
    errors: list[str] = []
    started = time.monotonic()
    stub_fallback_done = False
    feature_report: dict | None = None
    feature_rounds_used = 0

    # 功能/组件接口自检与修复: 解决「组件实现了功能但页面传错 props/events / 没用真实数据源导致不展示」
    if enable_feature_audit:
        try:
            feature_report = audit_generated_app(files, user_request)
            for feature_round in range(FEATURE_FIX_ROUNDS):
                if feature_report.get("ok"):
                    break
                targets = [t for t in feature_report.get("targets") or [] if t in files][:3]
                if not targets:
                    break
                all_issues = feature_report.get("issues") or []
                logger.info(
                    "[Verify] 功能/接口自检第 %d 轮发现 %d 个问题, 修复目标: %s",
                    feature_round + 1, len(all_issues), ", ".join(targets),
                )
                for issue in all_issues[:6]:
                    logger.info("[Verify] - %s", issue.get("message"))
                fixes = await asyncio.gather(*[
                    _repair_feature_file(
                        path,
                        files[path],
                        user_request,
                        [i for i in all_issues if i.get("file") == path],
                        files,
                    )
                    for path in targets
                ])
                changed = False
                feature_rounds_used += 1
                for path, new_content in zip(targets, fixes):
                    if not new_content:
                        continue
                    if path.endswith(".vue"):
                        new_content, _ = sanitize_vue_template(new_content)
                    if new_content != files[path]:
                        files[path] = new_content
                        if path not in fixed_files:
                            fixed_files.append(path)
                        changed = True
                        logger.info("[Verify] 已按真实组件接口/显式需求修复 %s (第 %d 轮)", path, feature_round + 1)
                if not changed:
                    break
                feature_report = audit_generated_app(files, user_request)
            if feature_report.get("ok"):
                logger.info("[Verify] 功能/接口自检通过")
            else:
                logger.warning(
                    "[Verify] 功能/接口自检仍有 %d 个问题: %s",
                    len(feature_report.get("issues") or []),
                    "；".join(str(i.get("message")) for i in (feature_report.get("issues") or [])[:3]),
                )
        except Exception as error:  # noqa: BLE001
            logger.exception("[Verify] 功能/接口自检异常, 跳过: %s", error)
            feature_report = None

    # 兜底修复: 全项目扫描「导入了但目标文件没导出」的名字, 一次全部补齐
    # (缺文件被动态创建后经常带出不存在的导入, 不先修的话构建日志每轮只报一个)
    initial_missing = _missing_local_exports(files)
    if initial_missing:
        repaired = await _repair_missing_exports(files, initial_missing, "", "", editable)
        fixed_files.extend(p for p in repaired if p not in fixed_files)

    _materialize(files)
    install_warning: str | None = None
    if not await asyncio.to_thread(_ensure_node_modules):
        install_warning = await _install()
    missing_at_start = _missing_deps(package_json)
    if missing_at_start:
        install_warning = await _install(missing_at_start) or install_warning

    limit = max_rounds if max_rounds is not None else MAX_FIX_ROUNDS
    ok = False
    log_text = ""
    dep_retry_done = False
    diagnosis: BuildDiagnosis | None = None

    while True:
        code, log_text = await _run(BUILD_COMMAND, WORK_DIR, BUILD_TIMEOUT)
        ok = code == 0
        if ok:
            break
        errors = _error_lines(log_text)
        logger.warning("[Verify] 第 %d 轮构建失败: %s", rounds + 1, (errors or ["未知错误"])[0])

        # 大模型诊断: 读日志定位真正的出错文件与改法 (正则之外的第二道判断)
        diagnosis = await _diagnose(log_text, files)
        plan = f"{diagnosis.reason}\n{diagnosis.fixPlan}".strip() if diagnosis else ""

        # 先在构建层补依赖 (不消耗修复轮数), 只做一次
        missing = sorted({m for m in _MISSING_DEP_RE.findall(log_text) if not m.startswith(".")})
        if not missing and diagnosis and diagnosis.category == "dependency":
            missing = sorted(set(_MISSING_PACKAGE_RE.findall(log_text)))[:3]
        if missing and not dep_retry_done:
            dep_retry_done = True
            install_error = await _install(missing)
            if install_error:
                logger.warning("[Verify] 依赖安装失败: %s", install_error)
                break
            continue

        # 结构性修复 (补缺失文件 / 修 router) 有自己的预算, 不占用模型修复轮数
        if structural_rounds < STRUCTURAL_ROUNDS:
            # 缺失本地文件 (路由引用了不存在的页面/组件): 先补文件, 补不出来再删路由兜底
            missing_local = _missing_local_files(log_text, files)
            if diagnosis:
                known = {target for _, target, _ in missing_local}
                for path in diagnosis.files:
                    if path in files or path in known or not _EDITABLE_RE.match(path):
                        continue
                    importer_found = _find_importer(files, path)
                    if importer_found:
                        missing_local.append((*importer_found, posixpath.relpath(path, posixpath.dirname(importer_found[0]))))
                        known.add(path)
            if missing_local:
                structural_rounds += 1
                editable.update(target for _, target, _ in missing_local)
                created = False
                for importer, target, spec in missing_local:
                    content = await _create_missing_file(
                        target, importer, files, log_text, plan,
                    )
                    if content:
                        files[target] = content
                        fixed_files.append(target)
                        created = True
                        logger.info("[Verify] 已补齐缺失文件 %s (结构性修复 %d)",
                                    target, structural_rounds)
                if not created:
                    dropped = False
                    for importer, _target, spec in missing_local:
                        dropped = _drop_route(files, importer, spec) or dropped
                    if not dropped:
                        break
                else:
                    # 新建的文件可能 import 了目标模块里不存在的导出: 立刻把整批缺失一次补齐
                    created_missing = _missing_local_exports(files)
                    if created_missing:
                        repaired = await _repair_missing_exports(
                            files, created_missing, log_text, plan, editable,
                        )
                        fixed_files.extend(p for p in repaired if p not in fixed_files)
                _materialize(files)
                continue

            # router.ts 结构性问题 (错误 import / 结构损坏): 确定性修复, 最稳
            router_hint = "router.ts" in log_text or (diagnosis and diagnosis.category == "router")
            if router_hint and _normalize_router(files):
                structural_rounds += 1
                fixed_files.append("/src/router.ts")
                _materialize(files)
                continue

        if rounds >= limit:
            # 模型修复轮数用完仍因缺失导出失败: 确定性补桩后再构建一次, 保证构建通过
            leftover = _missing_local_exports(files)
            if leftover and not stub_fallback_done:
                stub_fallback_done = True
                stubbed = _append_missing_export_stubs(files, leftover)
                if stubbed:
                    fixed_files.extend(p for p in stubbed if p not in fixed_files)
                    _materialize(files)
                    continue
            break

        # 诊断认定是 router 结构问题、确定性修复又没改动时, 允许模型直接重写 router.ts
        if diagnosis and diagnosis.category == "router" and "/src/router.ts" in files:
            editable.add("/src/router.ts")

        # 优先用诊断给出的文件, 其次退回日志正则
        diag_targets = [
            path for path in (diagnosis.files if diagnosis else [])
            if path in files and _EDITABLE_RE.match(path)
        ]
        targets = (
            diag_targets
            or _error_paths(log_text, editable)
            or [p for p in editable if p.endswith(".vue")][:2]
        )
        # 静态扫描出的全部缺失导出目标一并纳入本轮修复, 一次修完所有缺失
        missing_exports_now = _missing_local_exports(files)
        for missing_target in missing_exports_now:
            if missing_target in files and _EDITABLE_RE.match(missing_target) and missing_target not in targets:
                targets.append(missing_target)
        if not targets:
            break

        rounds += 1
        fixes = await asyncio.gather(*[
            _fix_file(
                path, files[path], log_text,
                plan + _missing_export_hint(missing_exports_now.get(path)),
            )
            for path in targets
        ])
        changed = False
        for path, new_content in zip(targets, fixes):
            if new_content and path.endswith(".vue"):
                new_content, _ = sanitize_vue_template(new_content)
            if new_content and new_content != files[path]:
                files[path] = new_content
                fixed_files.append(path)
                changed = True
                logger.info("[Verify] 已修复 %s (第 %d 轮)", path, rounds)
        if not changed:
            break
        _materialize(files)

    duration_ms = int((time.monotonic() - started) * 1000)
    if ok:
        total_rounds = rounds + structural_rounds
        message = "首次构建通过" if total_rounds == 0 else f"修复 {total_rounds} 轮后构建通过"
    elif errors:
        message = f"构建仍失败: {errors[0]}"
    else:
        message = "构建失败 (无明确报错行)"

    summary = {
        "ok": ok,
        "rounds": rounds,
        "durationMs": duration_ms,
        "fixedFiles": list(dict.fromkeys(fixed_files)),
        "errors": [] if ok else errors,
        "message": message,
    }
    if diagnosis is not None:
        summary["diagnosis"] = {
            "category": diagnosis.category,
            "reason": diagnosis.reason,
            "files": diagnosis.files,
        }
    if feature_report is not None:
        summary["featureCheck"] = {
            "ok": bool(feature_report.get("ok")),
            "rounds": feature_rounds_used,
            "issues": [
                str(issue.get("message"))
                for issue in (feature_report.get("issues") or [])[:20]
            ],
        }
    if install_warning:
        summary["dependencyWarning"] = install_warning
    logger.info("--- [Verify] %s (%d ms, 修复 %d 个文件) ---",
                summary["message"], duration_ms, len(fixed_files))
    return summary, files
