"""标准流程: DeepSeek 全量需求验收 + 最小定向修复

放在 postProcessNode 之后、verifyNode (真实 vite build) 之前:
  1. 把用户原始需求、analysis.acceptanceCriteria、生成后的项目快照交给 DeepSeek，
     逐条核对需求是否真的落地（页面/路由/玩法/交互/数据/文案）。
  2. 若存在 blocker / major 缺口，让 DeepSeek 只针对缺口文件做最小修复，最多 2 轮，
     每轮修复后重新验收；修复后的文件由后续 verifyNode 真跑 vite build 兜底。
  3. 任何异常都降级为「跳过验收」，绝不阻塞生成链路。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import posixpath
import re
import time

from langchain_core.messages import HumanMessage, SystemMessage

from .code_cleaner import sanitize_vue_template
from .llm import get_main_model, get_structured_model
from .normalizer import strip_markdown_fences
from .prompts.requirement_check import (
    REQUIREMENT_CHECK_SYSTEM_PROMPT,
    REQUIREMENT_REPAIR_SYSTEM_PROMPT,
)
from .requirement_audit import format_acceptance_criteria
from .retry import with_retry
from .schemas import RequirementCheckResult, RequirementIssue

logger = logging.getLogger("server.requirement_check")

# 允许需求验收节点直接修复的生成文件 (router / data 也可修, 由后续 verify 真构建兜底)
_FIXABLE_RE = re.compile(
    r"^/src/(?:components|pages|layouts|composables|utils|services|types|data|stores?|hooks|lib)/[\w./-]+\.(?:vue|ts)$"
    r"|^/src/router\.ts$"
)
# 快照里给模型的单文件字符上限
_PAGE_LIMIT = 9000
_COMPONENT_LIMIT = 3600
_OTHER_LIMIT = 1600
_SNAPSHOT_BUDGET = 54000
_MAX_TARGETS = 3
_MAX_ISSUES = 4


def _enabled() -> bool:
    return os.getenv("REQUIREMENT_CHECK_ENABLED", "1").strip().lower() not in {"0", "false", "off", "no"}


def _max_fix_rounds() -> int:
    raw = os.getenv("VERIFY_REQUIREMENT_ROUNDS", "2").strip()
    try:
        return max(0, min(3, int(raw)))
    except ValueError:
        return 2


def _is_project_file(path: str) -> bool:
    return path.startswith("/src/") and path.endswith((".vue", ".ts", ".css"))


def _file_digest(path: str, code: str) -> str:
    """非页面/组件的辅助文件只给导出摘要与开头片段, 控制验收 prompt 体积"""
    exports = re.findall(
        r"export\s+(?:async\s+)?(?:function|const|let|class|interface|type)\s+([A-Za-z_$][\w$]*)",
        code,
    )
    head = code[:_OTHER_LIMIT].strip()
    export_line = "、".join(dict.fromkeys(exports))
    parts = [f"File: {path}"]
    if export_line:
        parts.append(f"Exports: {export_line}")
    parts.append(f"Code:\n{head}" + ("\n...[truncated]" if len(code) > _OTHER_LIMIT else ""))
    return "\n".join(parts)


def build_project_snapshot(files: dict[str, str]) -> str:
    """构造验收用项目快照: router/页面/组件给完整代码, 其他文件给导出摘要, 总量有上限"""
    names = [p for p in sorted(files) if _is_project_file(p)]
    generated = [p for p in names if not p.startswith("/src/main.ts") and p != "/src/App.vue"]
    # 优先级: router > pages > layouts > components > App.vue > 其余
    def priority(path: str) -> tuple[int, str]:
        if path == "/src/router.ts":
            return (0, path)
        if path.startswith("/src/pages/"):
            return (1, path)
        if path.startswith("/src/layouts/"):
            return (2, path)
        if path.startswith("/src/components/"):
            return (3, path)
        if path == "/src/App.vue":
            return (4, path)
        return (5, path)

    ordered = sorted(names, key=priority)
    chunks: list[str] = []
    used = 0
    for path in ordered:
        code = files.get(path) or ""
        if path == "/src/router.ts":
            limit = 4000
        elif path.startswith("/src/pages/"):
            limit = _PAGE_LIMIT
        elif path.startswith("/src/components/"):
            limit = _COMPONENT_LIMIT
        elif path.startswith("/src/layouts/") or path == "/src/App.vue":
            limit = 3000
        else:
            chunks.append(_file_digest(path, code))
            used += len(chunks[-1])
            continue
        if len(code) > limit:
            block = f"File: {path}\nCode:\n{code[:limit]}\n...[truncated, 原长 {len(code)} 字符]"
        else:
            block = f"File: {path}\nCode:\n{code.strip()}"
        if used + len(block) > _SNAPSHOT_BUDGET and chunks:
            # 超预算后剩余文件降级为摘要
            chunks.append(_file_digest(path, code))
            used += len(chunks[-1])
            continue
        chunks.append(block)
        used += len(block)
    return "\n\n".join(chunks)


def _snapshot_file_list(files: dict[str, str]) -> str:
    paths = sorted(p for p in files if _is_project_file(p))
    return "\n".join(f"- {p}" for p in paths) or "无"


def _audit_prompt(files: dict[str, str], user_request: str, criteria: list | None) -> str:
    criteria_text = format_acceptance_criteria(criteria)
    return f"""【用户原始需求】
{user_request or '无'}

【验收标准 acceptanceCriteria (逐条核对, 尤其 priority=high)】
{criteria_text}

【项目文件清单 (fixFiles 只能从这里原样复制)】
{_snapshot_file_list(files)}

【生成后的项目代码快照 (只给到局部截断, 判断以实际可见代码为准)】
{build_project_snapshot(files)}

请逐条核对并输出 RequirementCheckResult JSON。只报告已查证的真实缺口; 全部满足则 ok=true, issues=[]。"""


def _normalize_path(raw: str) -> str:
    path = (raw or "").strip()
    if not path:
        return ""
    if not path.startswith("/"):
        path = "/" + path.lstrip("./")
    return posixpath.normpath(path)


def _blocking_issues(result: RequirementCheckResult) -> list[RequirementIssue]:
    issues = [i for i in (result.issues or []) if i.severity in ("blocker", "major")]
    issues.sort(key=lambda i: 0 if i.severity == "blocker" else 1)
    return issues[:_MAX_ISSUES]


def _select_targets(issues: list[RequirementIssue], files: dict[str, str]) -> list[str]:
    targets: list[str] = []
    for issue in issues:
        for raw in issue.fixFiles or []:
            path = _normalize_path(raw)
            if path in files and _FIXABLE_RE.match(path) and path not in targets:
                targets.append(path)
            if len(targets) >= _MAX_TARGETS:
                return targets
    return targets


async def _run_audit(
    files: dict[str, str],
    user_request: str,
    criteria: list | None,
) -> RequirementCheckResult:
    model = get_structured_model(RequirementCheckResult)
    prompt = _audit_prompt(files, user_request, criteria)
    return await with_retry(
        model,
        [SystemMessage(content=REQUIREMENT_CHECK_SYSTEM_PROMPT), HumanMessage(content=prompt)],
        max_retries=2,
    )


def _repair_prompt(
    path: str,
    content: str,
    issues: list[RequirementIssue],
    files: dict[str, str],
    user_request: str,
    criteria: list | None,
) -> str:
    issue_lines = []
    for issue in issues:
        files_hit = {_normalize_path(p) for p in (issue.fixFiles or [])}
        if path in files_hit or len(issue_lines) < 2:
            issue_lines.append(
                f"- [{issue.criterionId}][{issue.severity}] {issue.requirement}\n"
                f"  问题: {issue.problem}\n  修复要求: {issue.fixInstruction}"
            )
    issues_text = "\n".join(issue_lines) or "按验收项补齐当前文件里的缺口"
    return f"""【用户原始需求】
{user_request or '无'}

【验收标准 acceptanceCriteria】
{format_acceptance_criteria(criteria)}

【项目文件清单 (只能使用其中存在的本地文件; 禁止新增文件)】
{_snapshot_file_list(files)}

【当前要修复的文件】{path}
{content}

【该文件需要修复的需求缺口】
{issues_text}

请只针对以上缺口对当前文件做最小修复，输出修复后的完整文件内容。"""


def _validate_patch(path: str, old: str, raw: str) -> str | None:
    fixed = (strip_markdown_fences(raw or "") or "").strip()
    if not fixed:
        logger.warning("[RequirementCheck] %s 修复结果为空, 丢弃", path)
        return None
    min_len = max(120, int(len(old) * 0.45))
    if len(fixed) < min_len:
        logger.warning(
            "[RequirementCheck] %s 修复结果异常偏短 (原 %d 字符, 新 %d 字符), 丢弃",
            path, len(old), len(fixed),
        )
        return None
    if path.endswith(".vue"):
        if "<template>" not in fixed or "</template>" not in fixed:
            logger.warning("[RequirementCheck] %s 修复结果缺少完整 <template>, 丢弃", path)
            return None
        fixed, _ = sanitize_vue_template(fixed)
    if not fixed.endswith("\n"):
        fixed += "\n"
    return fixed


async def _repair_file(
    path: str,
    issues: list[RequirementIssue],
    files: dict[str, str],
    user_request: str,
    criteria: list | None,
) -> str | None:
    content = files.get(path) or ""
    prompt = _repair_prompt(path, content, issues, files, user_request, criteria)
    try:
        response = await get_main_model().ainvoke([
            SystemMessage(content=REQUIREMENT_REPAIR_SYSTEM_PROMPT),
            HumanMessage(content=prompt),
        ])
    except Exception as error:  # noqa: BLE001
        logger.warning("[RequirementCheck] 修复调用失败 %s: %s", path, error)
        return None
    text = response.content if isinstance(response.content, str) else str(response.content)
    return _validate_patch(path, content, text)


def _issue_brief(issue: RequirementIssue) -> dict:
    return {
        "criterionId": issue.criterionId,
        "requirement": issue.requirement,
        "severity": issue.severity,
        "problem": issue.problem,
        "files": issue.fixFiles or [],
    }


async def check_requirements(
    files: dict[str, str],
    user_request: str,
    criteria: list | None = None,
    max_rounds: int | None = None,
) -> tuple[dict, dict[str, str], list[str]]:
    """执行需求验收 + 定向修复, 返回 (摘要, 修复后的文件, 修复过的文件列表)"""
    rounds_limit = _max_fix_rounds() if max_rounds is None else max(0, max_rounds)
    started = time.monotonic()
    working = dict(files)
    fixed_files: list[str] = []
    remaining: list[RequirementIssue] = []
    audit_rounds = 0
    last_summary = ""
    ok = False
    seen_repairs: set[tuple[str, ...]] = set()

    for fix_round in range(rounds_limit + 1):
        audit_rounds += 1
        result = await _run_audit(working, user_request, criteria)
        last_summary = (result.summary or "").strip()
        remaining = _blocking_issues(result)
        if result.ok and not remaining:
            ok = True
            break
        if not remaining:
            # 模型说未通过但没给出可执行缺口: 不再空转修复
            ok = False
            break
        if fix_round >= rounds_limit:
            ok = False
            break
        targets = _select_targets(remaining, working)
        if not targets:
            logger.warning("[RequirementCheck] 第 %d 轮发现缺口但无可修复文件: %s",
                           fix_round + 1, "；".join(i.problem for i in remaining[:2]))
            ok = False
            break
        signature = tuple(targets) + tuple(f"{i.criterionId}:{i.requirement}" for i in remaining)
        if signature in seen_repairs:
            logger.warning("[RequirementCheck] 第 %d 轮修复目标与上一轮相同, 停止避免空转", fix_round + 1)
            ok = False
            break
        seen_repairs.add(signature)
        logger.info(
            "[RequirementCheck] 第 %d 轮验收发现 %d 个缺口, 定向修复: %s",
            fix_round + 1, len(remaining), ", ".join(targets),
        )
        for issue in remaining:
            logger.info("[RequirementCheck] - [%s][%s] %s", issue.criterionId, issue.severity, issue.problem)
        patches = await asyncio.gather(*[
            _repair_file(path, remaining, working, user_request, criteria) for path in targets
        ])
        changed = False
        for path, new_content in zip(targets, patches):
            if not new_content or new_content == working.get(path):
                continue
            working[path] = new_content
            if path not in fixed_files:
                fixed_files.append(path)
            changed = True
            logger.info("[RequirementCheck] 已按需求缺口修复 %s (第 %d 轮)", path, fix_round + 1)
        if not changed:
            ok = False
            break
    else:
        ok = False

    duration_ms = int((time.monotonic() - started) * 1000)
    issues_brief = [_issue_brief(i) for i in remaining] if not ok else []
    fixed_names = "、".join(p.rsplit("/", 1)[-1] for p in fixed_files)
    if ok:
        message = (
            f"需求验收通过：验收项均已落地" + (f"，自动补齐 {len(fixed_files)} 个文件（{fixed_names}）" if fixed_files else "")
        )
    else:
        pending = "；".join(f"{i.criterionId}: {i.requirement}" for i in remaining[:3])
        message = f"需求验收仍有 {len(remaining)} 个缺口待补齐" + (f"：{pending}" if pending else "")

    summary = {
        "ok": ok,
        "skipped": False,
        "checkedCriteria": len([c for c in (criteria or []) if isinstance(c, dict)]),
        "rounds": audit_rounds,
        "durationMs": duration_ms,
        "fixedFiles": fixed_files,
        "issues": issues_brief,
        "summary": last_summary,
        "message": message,
    }
    logger.info("[RequirementCheck] %s (验收 %d 轮, 修复 %d 个文件, %dms)",
                message, audit_rounds, len(fixed_files), duration_ms)
    return summary, working, fixed_files