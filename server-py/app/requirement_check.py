"""标准流程: DeepSeek 全量需求验收 + 最小定向修复 (fast path)

放在 postProcessNode 之后、verifyNode (真实 vite build) 之前:
  1. 首轮验收: 把用户原始需求、analysis.acceptanceCriteria、生成后的项目快照交给 DeepSeek,
     逐条核对需求是否真的落地。快照会裁掉样式类并严格遵守字符预算, 控制首轮耗时。
  2. 若存在 blocker / major 缺口, 并行做最小定向修复; 修复后只针对「已修复文件 + 原缺口」
     做一次小 prompt 定向复审 (通常 1~3 秒), 而不是重新全量验收。
     复审仍不通过则继续下一轮修复, 最多 VERIFY_REQUIREMENT_ROUNDS 轮, 直到验收通过。
  3. 每次模型调用都有独立的单次超时 + 重试 (REQUIREMENT_CHECK_TIMEOUT_SEC), 整个节点不再
     「整体超时自动跳过」: 必须拿到明确的通过/未通过验收结论。
"""
from __future__ import annotations

import asyncio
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
    REQUIREMENT_RECHECK_SYSTEM_PROMPT,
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
_PROBLEM_PATH_RE = re.compile(r"/src/[\w./-]+\.(?:vue|ts)")

# 快照里给模型的单文件字符上限与总预算 (严格生效, 避免大项目把验收 prompt 撑到 10 万字符)
_ROUTER_LIMIT = 3500
_PAGE_LIMIT = 6000
_LAYOUT_LIMIT = 2400
_APP_LIMIT = 2400
_DATA_LIMIT = 1800
_COMPOSABLE_LIMIT = 2000
_COMPONENT_LIMIT = 2600
_OTHER_LIMIT = 700
_SNAPSHOT_BUDGET = 60000
# 收紧后的快照预算 (首轮失败/重试时使用, 进一步提速)
_SNAPSHOT_BUDGET_COMPACT = 28000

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


def _call_timeout() -> float:
    """单次模型调用超时 (秒): 不是整个节点的超时, 超时后由调用方重试而不是跳过验收"""
    raw = os.getenv("REQUIREMENT_CHECK_TIMEOUT_SEC", "90").strip()
    try:
        return max(20.0, min(180.0, float(raw)))
    except ValueError:
        return 90.0


async def _await_model(coro, label: str):
    limit = _call_timeout()
    try:
        return await asyncio.wait_for(coro, timeout=limit)
    except asyncio.TimeoutError as error:
        logger.warning("[RequirementCheck] %s 单次调用超时 (%.0fs)", label, limit)
        raise TimeoutError(f"{label} 超时 ({limit:.0f}s)") from error


def _is_project_file(path: str) -> bool:
    return path.startswith("/src/") and path.endswith((".vue", ".ts", ".css"))


def _compact_code(code: str) -> str:
    """压缩 Vue 代码快照: 去掉纯样式类/内联样式并折叠空白, 保留结构/文案/事件/状态逻辑"""
    text = code or ""
    if not text.lstrip().startswith("<"):
        return text
    text = re.sub(r'\s+(?:class|style|:style)\s*=\s*"[^"]*"', "", text)
    text = re.sub(r"\s+(?:class|style|:style)\s*=\s*'[^']*'", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def _file_digest(path: str, code: str) -> str:
    """未进入完整快照的文件: 给导出/交互摘要 (绑定、事件、函数名、可见文案), 既省 token 又保留需求证据"""
    compact = _compact_code(code)
    exports = list(dict.fromkeys(re.findall(
        r"export\s+(?:async\s+)?(?:function|const|let|class|interface|type)\s+([A-Za-z_$][\w$]*)",
        compact,
    )))
    parts = [f"File: {path} (摘要)"]
    if exports:
        parts.append("Exports: " + "、".join(exports))
    if path.endswith(".vue"):
        template_match = re.search(r"<template>(.*)</template>", compact, re.S)
        template = template_match.group(1) if template_match else ""
        models = list(dict.fromkeys(re.findall(r'v-model(?::\w+)?="([^"]+)"', template)))
        events = list(dict.fromkeys(re.findall(r'@\w+(?:\.\w+)?="([^"]+)"', template)))
        texts = [
            t.strip() for t in re.findall(r">([^<>{}]{2,30})<", template)
            if t.strip() and not t.strip().startswith("{{")
        ]
        handlers = list(dict.fromkeys(
            re.findall(r"(?:function\s+([A-Za-z_$][\w$]*)|const\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\()", compact)
        ))
        handler_names = [a or b for a, b in handlers][:10]
        if models:
            parts.append("绑定: " + ", ".join(models[:8]))
        if events:
            parts.append("事件: " + ", ".join(events[:8]))
        if handler_names:
            parts.append("函数: " + ", ".join(handler_names))
        if texts:
            parts.append("文案: " + " | ".join(texts)[:300])
        return "\n".join(parts)
    head = compact[:_OTHER_LIMIT].strip()
    parts.append(f"Code:\n{head}" + ("\n...[truncated]" if len(compact) > _OTHER_LIMIT else ""))
    return "\n".join(parts)


def build_project_snapshot(files: dict[str, str], budget: int | None = None) -> str:
    """构造验收用项目快照: router/页面/数据/composables/组件给压缩后代码, 其余给摘要, 总量严格封顶"""
    total_budget = budget or _SNAPSHOT_BUDGET
    scale = total_budget / _SNAPSHOT_BUDGET
    names = [p for p in sorted(files) if _is_project_file(p)]

    def priority(path: str) -> tuple[int, str]:
        if path == "/src/router.ts":
            return (0, path)
        if path.startswith("/src/pages/"):
            return (1, path)
        if path.startswith("/src/layouts/") or path == "/src/App.vue":
            return (2, path)
        if path.startswith("/src/data/") or path.startswith("/src/composables/"):
            return (3, path)
        if path.startswith("/src/components/"):
            return (4, path)
        return (5, path)

    def limit_of(path: str) -> int:
        if path == "/src/router.ts":
            return _ROUTER_LIMIT
        if path.startswith("/src/pages/"):
            return _PAGE_LIMIT
        if path.startswith("/src/layouts/"):
            return _LAYOUT_LIMIT
        if path == "/src/App.vue":
            return _APP_LIMIT
        if path.startswith("/src/data/"):
            return _DATA_LIMIT
        if path.startswith("/src/composables/"):
            return _COMPOSABLE_LIMIT
        if path.startswith("/src/components/"):
            return _COMPONENT_LIMIT
        return 0

    ordered = sorted(names, key=priority)
    chunks: list[str] = []
    used = 0
    for path in ordered:
        raw = files.get(path) or ""
        limit = int(limit_of(path) * scale)
        if limit > 0:
            code = _compact_code(raw)
            if len(code) > limit:
                block = f"File: {path}\nCode:\n{code[:limit]}\n...[truncated, 原长 {len(code)} 字符]"
            else:
                block = f"File: {path}\nCode:\n{code}"
            if used + len(block) > total_budget:
                block = _file_digest(path, raw)
        else:
            block = _file_digest(path, raw)
        if used + len(block) > total_budget:
            continue
        chunks.append(block)
        used += len(block)
    return "\n\n".join(chunks)


def _snapshot_file_list(files: dict[str, str]) -> str:
    paths = sorted(p for p in files if _is_project_file(p))
    return "\n".join(f"- {p}" for p in paths) or "无"


def _audit_prompt(
    files: dict[str, str],
    user_request: str,
    criteria: list | None,
    compact: bool = False,
) -> str:
    criteria_text = format_acceptance_criteria(criteria)
    budget = _SNAPSHOT_BUDGET_COMPACT if compact else _SNAPSHOT_BUDGET
    return f"""【用户原始需求】
{user_request or '无'}

【验收标准 acceptanceCriteria (逐条核对, 尤其 priority=high)】
{criteria_text}

【项目文件清单 (fixFiles 只能从这里原样复制)】
{_snapshot_file_list(files)}

【生成后的项目代码快照 (已省略样式类; 只给到局部截断, 判断以实际可见代码为准)】
{build_project_snapshot(files, budget)}

请逐条核对并输出 RequirementCheckResult JSON。只报告已查证的真实缺口; 全部满足则 ok=true, issues=[]。"""


def _recheck_prompt(
    targets: list[str],
    repaired_files: dict[str, str],
    issues: list[RequirementIssue],
    all_files: dict[str, str],
    user_request: str,
    criteria: list | None,
) -> str:
    issue_lines = "\n".join(
        f"- [{i.criterionId}][{i.severity}] {i.requirement}\n"
        f"  问题: {i.problem}\n  修复要求: {i.fixInstruction}"
        for i in issues
    )
    fixed_text = "\n\n".join(
        f"File: {path}\nCode:\n{_compact_code(repaired_files.get(path) or '')}" for path in targets
    )
    return f"""【用户原始需求】
{user_request or '无'}

【验收标准 acceptanceCriteria】
{format_acceptance_criteria(criteria)}

【可引用的项目文件清单 (若仍有缺口, fixFiles 只能从这里原样复制)】
{_snapshot_file_list(all_files)}

【上一轮发现的需求缺口 (本次只核对以下缺口是否已解决)】
{issue_lines}

【已修复文件的最新代码】
{fixed_text}

请只核对上述缺口是否已在修复后的文件中真正解决: 全部解决返回 ok=true、issues=[]; 仍有未解决缺口才返回 ok=false 并只报告仍存在的问题。"""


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

    def add(raw: str) -> None:
        path = _normalize_path(raw)
        if path in files and _FIXABLE_RE.match(path) and path not in targets:
            targets.append(path)

    for issue in issues:
        for raw in issue.fixFiles or []:
            add(raw)
            if len(targets) >= _MAX_TARGETS:
                return targets
    # 兜底: fixFiles 缺失/不合法时, 从问题描述里提取真实存在的文件路径
    for issue in issues:
        for path in _PROBLEM_PATH_RE.findall(f"{issue.problem or ''} {issue.fixInstruction or ''}"):
            add(path)
            if len(targets) >= _MAX_TARGETS:
                return targets
    return targets


async def _run_audit(
    files: dict[str, str],
    user_request: str,
    criteria: list | None,
    compact: bool = False,
) -> RequirementCheckResult:
    model = get_structured_model(RequirementCheckResult)
    prompt = _audit_prompt(files, user_request, criteria, compact=compact)
    last_error: Exception | None = None
    for attempt in range(1, 3):
        use_compact = compact or attempt > 1
        current_prompt = prompt if not (use_compact and not compact) else _audit_prompt(
            files, user_request, criteria, compact=True
        )
        try:
            return await _await_model(
                with_retry(
                    model,
                    [SystemMessage(content=REQUIREMENT_CHECK_SYSTEM_PROMPT), HumanMessage(content=current_prompt)],
                    max_retries=2,
                ),
                f"首轮验收(第{attempt}次)",
            )
        except Exception as error:  # noqa: BLE001
            last_error = error
            logger.warning("[RequirementCheck] 首轮验收第 %d 次调用失败: %s", attempt, error)
    raise last_error  # type: ignore[misc]


async def _run_recheck(
    targets: list[str],
    working: dict[str, str],
    issues: list[RequirementIssue],
    all_files: dict[str, str],
    user_request: str,
    criteria: list | None,
) -> RequirementCheckResult:
    """定向复审: 只核对上一轮缺口是否已在修复后的文件中解决 (小 prompt, 1~3 秒)"""
    model = get_structured_model(RequirementCheckResult)
    prompt = _recheck_prompt(targets, working, issues, all_files, user_request, criteria)
    last_error: Exception | None = None
    for attempt in range(1, 3):
        try:
            return await _await_model(
                with_retry(
                    model,
                    [SystemMessage(content=REQUIREMENT_RECHECK_SYSTEM_PROMPT), HumanMessage(content=prompt)],
                    max_retries=2,
                ),
                f"定向复审(第{attempt}次)",
            )
        except Exception as error:  # noqa: BLE001
            last_error = error
            logger.warning("[RequirementCheck] 定向复审第 %d 次调用失败: %s", attempt, error)
    raise last_error  # type: ignore[misc]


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
    for attempt in range(1, 3):
        try:
            response = await _await_model(
                get_main_model().ainvoke([
                    SystemMessage(content=REQUIREMENT_REPAIR_SYSTEM_PROMPT),
                    HumanMessage(content=prompt),
                ]),
                f"{path} 定向修复(第{attempt}次)",
            )
            text = response.content if isinstance(response.content, str) else str(response.content)
            patch = _validate_patch(path, content, text)
            if patch:
                return patch
            return None
        except Exception as error:  # noqa: BLE001
            logger.warning("[RequirementCheck] 修复调用失败 %s (第 %d 次): %s", path, attempt, error)
    return None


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
    """执行需求验收 + 定向修复 + 定向复审, 返回 (摘要, 修复后的文件, 修复过的文件列表)"""
    rounds_limit = _max_fix_rounds() if max_rounds is None else max(0, max_rounds)
    started = time.monotonic()
    working = dict(files)
    fixed_files: list[str] = []
    remaining: list[RequirementIssue] = []
    audit_rounds = 0
    last_summary = ""
    ok = False
    seen_repairs: set[tuple[str, ...]] = set()

    # 首轮全量验收: 逐条核对 acceptanceCriteria
    audit_rounds += 1
    result = await _run_audit(working, user_request, criteria)
    last_summary = (result.summary or "").strip()
    remaining = _blocking_issues(result)
    ok = not remaining
    if ok:
        logger.info("[RequirementCheck] 首轮验收通过: %s", last_summary[:120])

    for fix_round in range(rounds_limit):
        if ok or not remaining:
            break
        targets = _select_targets(remaining, working)
        if not targets:
            logger.warning(
                "[RequirementCheck] 第 %d 轮发现缺口但无可修复文件: %s",
                fix_round + 1, "；".join(i.problem for i in remaining[:2]),
            )
            break
        signature = tuple(targets) + tuple(f"{i.criterionId}:{i.requirement}" for i in remaining)
        if signature in seen_repairs:
            logger.warning("[RequirementCheck] 第 %d 轮修复目标与上一轮相同, 停止避免空转", fix_round + 1)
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
            break

        # 定向复审: 只核对本轮修复文件是否补齐缺口, 避免再做一次昂贵的全量验收
        audit_rounds += 1
        try:
            recheck = await _run_recheck(targets, working, remaining, files, user_request, criteria)
        except Exception as error:  # noqa: BLE001
            logger.warning("[RequirementCheck] 定向复审失败, 回退全量验收: %s", error)
            recheck = await _run_audit(working, user_request, criteria)
        last_summary = (recheck.summary or last_summary).strip()
        remaining = _blocking_issues(recheck)
        ok = not remaining
        if ok:
            logger.info("[RequirementCheck] 第 %d 轮修复后复审通过", fix_round + 1)
            break

    duration_ms = int((time.monotonic() - started) * 1000)
    issues_brief = [_issue_brief(i) for i in remaining] if not ok else []
    fixed_names = "、".join(p.rsplit("/", 1)[-1] for p in fixed_files)
    if ok:
        message = (
            "需求验收通过：验收项均已落地" + (f"，自动补齐 {len(fixed_files)} 个文件（{fixed_names}）" if fixed_files else "")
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
    logger.info(
        "[RequirementCheck] %s (验收 %d 轮, 修复 %d 个文件, %dms)",
        message, audit_rounds, len(fixed_files), duration_ms,
    )
    return summary, working, fixed_files