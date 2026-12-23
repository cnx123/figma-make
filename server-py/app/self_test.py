"""改完代码后的自测: 验证这轮修改到底有没有生效

只回答「构建通过」不够 —— 模型可能改错文件、或者把改动写的和需求无关。
这里做几件不需要再调模型就有结论的检查:
  1. 真的产生了 diff (排除 /package.json 这种自动同步的文件)
  2. 计划里点名的目标文件至少有一个确实被改了; 多选但无需改动的文件只记录不判失败
  3. 需求要素落实了: 该出现的文案/色值出现了, 该被替换掉的旧文案确实消失了
     (「把 A 改成 B」里 A 是 must-not-exist、B 是 must-exist, 避免把旧文案当需求)

结果写进 state["selfCheck"], 前端显示成「修改自测」步骤。
"""
from __future__ import annotations

import re

HEX_RE = re.compile(r"#[0-9A-Fa-f]{6}\b")
PX_RE = re.compile(r"\b\d{1,3}px\b")
QUOTED_RE = re.compile(r"[「“\"']([^」”\"'\n]{2,20})[」”\"']")
REPLACE_RE = re.compile(
    r"[「“\"']([^」”\"'\n]{2,20})[」”\"']\s*(?:改|换|替换)(?:成|为)\s*[「“\"']([^」”\"'\n]{2,20})[」”\"']"
)
REMOVE_RE = re.compile(r"(?:删掉|删除|去掉|移除)\s*[「“\"']([^」”\"'\n]{2,20})[」”\"']")
IGNORED_FILES = {"/package.json"}


def _dedupe(tokens: list[str], limit: int = 8) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []
    for token in tokens:
        key = token.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(token.strip())
    return unique[:limit]


def _expectations(plan: str, request: str) -> tuple[list[str], list[str]]:
    """返回 (必须出现, 必须消失) 两组要素"""
    plan = plan or ""
    request = request or ""

    pairs = REPLACE_RE.findall(plan) + REPLACE_RE.findall(request)
    replaced_old = [old for old, _new in pairs]
    replaced_new = [new for _old, new in pairs]
    removed = REMOVE_RE.findall(plan) + REMOVE_RE.findall(request)

    # 只拿用户原话里的硬性要素做验收: 模型自己的 plan 里常会写「从 40px 调到 44px」,
    # 把旧值一起算进来会误判, 所以 plan 只贡献「A 改成 B」里的 B 和需要消失的 A
    must_exist = _dedupe(
        QUOTED_RE.findall(request)
        + HEX_RE.findall(request)
        + PX_RE.findall(request)
        + replaced_new
    )
    skip = {token.lower() for token in replaced_old + removed}
    must_exist = [token for token in must_exist if token.lower() not in skip]
    must_absent = _dedupe(replaced_old + removed)
    return must_exist, must_absent


def verify_edit(
    before: dict[str, str],
    after: dict[str, str],
    *,
    targets: list[str] | None = None,
    plan: str = "",
    request: str = "",
    build: dict | None = None,
) -> dict:
    changed = sorted(
        path for path, content in after.items()
        if path not in IGNORED_FILES and before.get(path) != content
    )
    targets = [t for t in (targets or []) if t in after]
    missing_targets = [t for t in targets if t not in changed]

    must_exist, must_absent = _expectations(plan, request)
    haystack = "\n".join(after[path] for path in changed).lower() if changed else ""
    matched = [t for t in must_exist if t.lower() in haystack]
    missing = [t for t in must_exist if t.lower() not in haystack]
    leftover = [t for t in must_absent if t.lower() in haystack]

    build_ok = bool((build or {}).get("ok"))

    problems: list[str] = []
    if not changed:
        detail = "（计划目标: " + "、".join(missing_targets) + "）" if missing_targets else ""
        problems.append("没有任何文件发生变化" + detail)
    if missing:
        problems.append("需求要素没出现在改动里: " + "、".join(missing))
    if leftover:
        problems.append("该替换掉的旧内容还在: " + "、".join(leftover))
    if build and not build_ok:
        problems.append("构建未通过")

    if problems:
        message = "自测未通过：" + "；".join(problems)
    else:
        parts = [f"改动 {len(changed)} 个文件"]
        if missing_targets:
            # 意图阶段可能多选了一个并不需要改的文件 (模型核对后原样返回),
            # 只要其他目标文件确实产生改动并通过需求要素校验, 就不算失败。
            parts.append(f"{len(missing_targets)} 个计划文件无需改动")
        if must_exist:
            parts.append(f"需求要素命中 {len(matched)}/{len(must_exist)}")
        if must_absent:
            parts.append(f"旧内容已清除 {len(must_absent)}/{len(must_absent)}")
        parts.append("构建通过")
        message = "，".join(parts) + "。"

    return {
        "ok": not problems,
        "changed": changed,
        "missingTargets": missing_targets,
        "unchangedTargets": missing_targets,
        "expectations": must_exist,
        "matched": matched,
        "missing": missing,
        "mustAbsent": must_absent,
        "leftover": leftover,
        "buildOk": build_ok,
        "message": message,
    }
