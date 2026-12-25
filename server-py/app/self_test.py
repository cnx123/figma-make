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
QUOTED_RE = re.compile(r"[「“\"'`]([^」”\"'`\n]{2,20})[」”\"'`]")
REPLACE_VERB_RE = re.compile(r"(?:改|换|替换|调整|变|调|设置|设)(?:成|为)")
VALUE_TOKEN_RE = re.compile(r"#[0-9A-Fa-f]{3,8}\b|\b\d{1,4}px\b")
REMOVE_RE = re.compile(r"(?:删掉|删除|去掉|移除)\s*[「“\"'`]([^」”\"'`\n]{2,20})[」”\"'`]")
IGNORED_FILES = {"/package.json"}

# 风格/主题/布局类描述不是「必须逐字出现」的字面量，必须交给全量验收复核判断语义，
# 否则“把网站改成淘宝式电商风格”会被误判成“需求要素没出现在改动里”。
_STYLE_DESC_RE = re.compile(
    r"(?:风格|样式|设计|布局|配色|色系|主题|视觉|感觉|氛围|效果|质感|风格化|"
    r"现代|简约|简洁|大气|高级|精致|美观|好看|扁平|拟物|卡通|可爱|科技|赛博|极简|"
    r"清新|复古|喜庆|节日|淘宝|京东|拼多多|电商|商城|商业|游戏|风$|式$|感$|化$)"
)
# 过于宽泛的词不能当作「必须消失」的硬性旧内容（例如“去掉游戏内容”里的“游戏”
# 可能仍出现在路由/类型名里，是否算残留由全量 LLM 复核按渲染结果判断）。
_GENERIC_ABSENT = {
    "游戏", "商品", "电商", "网站", "首页", "页面", "按钮", "卡片", "区域", "内容",
    "列表", "详情", "功能", "风格", "样式", "颜色", "布局", "导航", "头部", "侧边栏",
    "元素", "文字", "图片", "标题", "描述", "价格", "标签", "数据",
}


def _is_reliable_token(token: str, *, absent: bool = False) -> bool:
    """只把真正适合逐字核对的字面量（文案/hex/px）留给确定性检查。"""
    text = (token or "").strip()
    if len(text) < 2 or len(text) > 24:
        return False
    if _STYLE_DESC_RE.search(text):
        return False
    if absent and text in _GENERIC_ABSENT:
        return False
    return True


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


def _replace_pairs(text: str) -> tuple[list[str], list[str]]:
    """提取「把 A 改成 B」里的旧值 A / 新值 B。

    支持中间夹描述文字: 「把「查看详情」按钮文字改成「立即体验」」,
    以及裸值: 「#3B82F6 改为 #2563EB」「40px 改成 48px」。
    """
    old: list[str] = []
    new: list[str] = []
    for clause in re.split(r"[，,。；;\n]", text or ""):
        match = REPLACE_VERB_RE.search(clause)
        if not match:
            continue
        head = clause[: match.start()]
        tail = clause[match.end():]
        if re.search(r"(?:不要|别|不用|无需|不需要)", head):
            continue  # 否定表达不算替换
        before_quotes = QUOTED_RE.findall(head)
        after_quotes = QUOTED_RE.findall(tail)
        if before_quotes and after_quotes:
            old.extend(before_quotes)
            new.extend(after_quotes)
        elif after_quotes and not before_quotes:
            # “把页面顶部标题改成「数据总览」”：只给出了新文案，也要作为新值校验
            new.extend(after_quotes)
        before_values = VALUE_TOKEN_RE.findall(head)
        after_values = VALUE_TOKEN_RE.findall(tail)
        if before_values and after_values:
            old.extend(before_values)
            new.extend(after_values)
        elif after_values and not before_values:
            new.extend(after_values)
    return old, new


def _expectations(plan: str, request: str) -> tuple[list[str], list[str]]:
    """返回 (必须出现, 必须消失) 两组要素"""
    plan = plan or ""
    request = request or ""

    # 只拿用户原话里的硬性字面量做确定性验收: 模型自己的 plan 里常会写「从 40px 调到 44px」,
    # 把旧值一起算进来会误判, 所以 plan 只贡献「A 改成 B」里的 B 和需要消失的 A；
    # 风格/主题类描述过滤掉，由 edit_flow 的全量 DeepSeek 复核按语义判断。
    plan_old, plan_new = _replace_pairs(plan)
    req_old, req_new = _replace_pairs(request)
    replaced_old = [t for t in plan_old + req_old if _is_reliable_token(t, absent=True)]
    replaced_new = [t for t in plan_new + req_new if _is_reliable_token(t)]
    removed = [t for t in REMOVE_RE.findall(plan) + REMOVE_RE.findall(request) if _is_reliable_token(t, absent=True)]

    must_exist_candidates = (
        QUOTED_RE.findall(request)
        + HEX_RE.findall(request)
        + PX_RE.findall(request)
        + replaced_new
    )
    skip = {token.lower() for token in plan_old + req_old + removed}
    must_exist = _dedupe([
        token for token in must_exist_candidates
        if token.lower() not in skip and _is_reliable_token(token)
    ])
    must_absent = _dedupe(replaced_old + removed)
    return must_exist, must_absent


def _check_expectations(
    checks: list[dict] | None,
    changed: list[str],
    after: dict[str, str],
) -> tuple[list[str], list[str], list[str]]:
    """意图阶段给出的确定性验收点: 在本次实际改动的文件里核对字面量

    返回 (必须出现, 必须消失, 未命中的新增验收点说明)
    """
    must_exist: list[str] = []
    must_absent: list[str] = []
    for check in checks or []:
        if not isinstance(check, dict):
            continue
        for token in check.get("mustContain") or []:
            if isinstance(token, str) and token.strip() and _is_reliable_token(token):
                must_exist.append(token.strip())
        for token in check.get("mustNotContain") or []:
            if isinstance(token, str) and token.strip() and _is_reliable_token(token, absent=True):
                must_absent.append(token.strip())
    return _dedupe(must_exist, 10), _dedupe(must_absent, 10), []


def verify_edit(
    before: dict[str, str],
    after: dict[str, str],
    *,
    targets: list[str] | None = None,
    plan: str = "",
    request: str = "",
    build: dict | None = None,
    checks: list[dict] | None = None,
) -> dict:
    changed = sorted(
        path for path, content in after.items()
        if path not in IGNORED_FILES and before.get(path) != content
    )
    targets = [t for t in (targets or []) if t in after]
    missing_targets = [t for t in targets if t not in changed]

    must_exist, must_absent = _expectations(plan, request)
    check_exist, check_absent, _ = _check_expectations(checks, changed, after)
    must_exist = _dedupe(must_exist + check_exist, 12)
    must_absent = _dedupe(must_absent + check_absent, 12)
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
