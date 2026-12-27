"""对话式修改工作流 (基于已有代码做增量修改)

用户在生成完项目之后继续聊天时走这里:
    editIntentNode -> (answer: 直接回复 / modify: editApplyNode) -> editAssembleNode
    -> postProcessNode -> verifyNode

职责:
- editIntentNode: 结合项目文件摘要、长期记忆、最近对话判断「只是回答/给建议」还是「要改代码」,
  并挑出要改的文件、给出修改要点, 顺便沉淀长期记忆
- editApplyNode: 对每个目标文件做增量修改 (只改要求的部分, 保持 Tailwind 精确值)
- editAssembleNode: 把改动合并回完整文件表, 重新扫描 import 同步 package.json
- 之后复用 postProcess + verify (真跑构建, 报错自动修复)
"""
from __future__ import annotations

import asyncio
import difflib
import json
import logging
import os
import re
from typing import Literal, TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

try:
    from langgraph.checkpoint.memory import InMemorySaver as MemorySaver
except ImportError:  # 兼容旧版本
    from langgraph.checkpoint.memory import MemorySaver  # type: ignore

from .dependency_builder import build_package_json, read_template_package_json, scan_dependencies
from .llm import get_main_model, get_structured_model
from .memory_store import load_memory, merge_memory
from .nodes.assembly import post_process_node
from .nodes.verify import verify_node
from .normalizer import normalize_file_map, strip_markdown_fences
from .prompts.edit import (
    EDIT_FILE_SYSTEM_PROMPT,
    EDIT_INTENT_SYSTEM_PROMPT,
    EDIT_REVIEW_SYSTEM_PROMPT,
    EDIT_REVIEW_USER_TEMPLATE,
)
from .retry import with_retry
from .self_test import verify_edit

logger = logging.getLogger("server.edit")

MAX_TARGETS = 4
# 改完自测未通过/验收复核发现问题时, 自动带着反馈重修的最大轮数
MAX_REPAIR_ROUNDS = int(os.getenv("EDIT_REPAIR_ROUNDS", "3"))
# 重修时允许同时修改的关联文件数 (含 types/data/router, 用于补齐跨文件契约)
MAX_REPAIR_TARGETS = 6
# DeepSeek 全量验收复核发送给模型的项目内容总字符预算 (覆盖所有文件, 超长时按文件优先级截断)
REVIEW_PROJECT_CHAR_BUDGET = int(os.getenv("EDIT_REVIEW_CHAR_BUDGET", "160000"))


class EditState(TypedDict, total=False):
    messages: list
    textPrompt: str
    skillPrompt: str
    files: dict           # {"files": {path: content}, "stats": {...}} (与主流程一致)
    memoryKey: str
    editIntent: dict
    reply: dict
    edits: dict
    editApply: dict
    verify: dict
    baseFiles: dict
    selfCheck: dict
    repairRound: int
    repairTargets: list
    repairFeedback: str


class EditCheck(BaseModel):
    description: str = Field(default="", description="这条验收点检查什么")
    mustContain: list[str] = Field(
        default_factory=list,
        description="修改后目标文件里必须出现的精确字面量 (只限用户明确给出的文案/hex/px/类名, 或 plan 明确约定的新值)",
    )
    mustNotContain: list[str] = Field(
        default_factory=list,
        description="修改后必须消失的旧字面量 (被替换的旧文案/旧色值/被删除内容)",
    )


class EditIntentResult(BaseModel):
    action: Literal["modify", "answer"]
    reply: str = Field(description="给用户看的中文回复")
    targets: list[str] = Field(default_factory=list, description="要修改的文件路径")
    plan: str = Field(default="", description="给代码模型的修改要点")
    checks: list[EditCheck] = Field(default_factory=list, description="0~3 条确定性验收点, 没有可靠字面量就留空")
    memoryNotes: list[str] = Field(default_factory=list, description="值得长期记住的偏好/决策")


class EditReviewResult(BaseModel):
    satisfied: bool = Field(description="本轮修改是否准确、完整地落实了用户需求")
    score: int = Field(default=100, ge=0, le=100, description="需求落实度 0~100")
    issues: list[str] = Field(default_factory=list, description="没生效/改错/遗漏的具体问题")
    suggestFiles: list[str] = Field(default_factory=list, description="建议重新修改的文件路径")
    summary: str = Field(default="", description="一句话验收结论")


def _file_brief(path: str, content: str) -> str:
    """给文件生成一行摘要: 模板里可见的文案 + 用到的子组件"""
    if path.endswith(".vue"):
        template = re.sub(r"<script[\s\S]*?</script>", "", content)
        template = re.sub(r"<style[\s\S]*?</style>", "", template)
        used = sorted(set(re.findall(r"<([A-Z][A-Za-z0-9]+)", template)))
        text = re.sub(r"<[^>]+>", " ", template)
        text = re.sub(r"\s+", " ", text).strip()[:180]
        bits = [text]
        if used:
            bits.append("组件: " + " ".join(used))
        return " | ".join(b for b in bits if b)
    if path.endswith(".ts"):
        head = re.sub(r"\s+", " ", content).strip()[:120]
        return head
    return ""


_STOP_CHARS = set(
    "把我你他她它的了是在有和就也都很改做成用要这那为让给吧吗呢啊个一不请帮下点些能将更再把被到与及或而但还"
)
_STOP_WORDS = {
    "改成", "改为", "换成", "换为", "可以", "一个", "这个", "那个", "一下", "一点", "一些",
    "帮我", "现在", "需要", "不要", "还有", "然后", "如果", "但是", "时候", "怎么样",
    "为什么", "里面", "上面", "下面", "最上面", "上面那", "大一点", "小一点", "页面",
}


def _extract_keywords(request: str) -> list[str]:
    """从用户需求里抽关键词 (中英文/色值/尺寸/引号内文案), 用于在源码中定位相关文件"""
    text = request or ""
    terms: list[str] = []
    terms += re.findall(r"#[0-9A-Fa-f]{3,8}\b", text)
    terms += re.findall(r"\b\d+(?:\.\d+)?(?:px|rem|em)?\b", text)
    terms += re.findall(r"[A-Za-z][A-Za-z0-9_-]{1,}", text)
    terms += re.findall(r"[「“\"'`]([^」”\"'`\n]{1,30})[」”\"'`]", text)
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        max_len = min(4, len(run))
        for n in range(2, max_len + 1):
            for i in range(len(run) - n + 1):
                gram = run[i:i + n]
                if gram in _STOP_WORDS:
                    continue
                if all(ch in _STOP_CHARS for ch in gram):
                    continue
                terms.append(gram)
    seen: set[str] = set()
    ordered: list[str] = []
    for term in sorted(terms, key=lambda t: (-len(t), t)):
        key = term.lower()
        if key in seen:
            continue
        seen.add(key)
        ordered.append(term)
    return ordered[:50]


def _keyword_hits(files: dict[str, str], request: str) -> str:
    """关键词在源码里的命中情况 (文件 + 次数 + 示例行), 帮助意图模型选对目标文件/元素"""
    terms = _extract_keywords(request)
    sources = {
        p: c for p, c in files.items()
        if p.startswith("/src/") and p.endswith((".vue", ".ts", ".css"))
    }
    rows: list[str] = []
    chosen: list[str] = []
    seen_filesets: set[tuple[str, ...]] = set()
    for term in terms:
        low_term = term.lower()
        if any(low_term in c.lower() or c.lower() in low_term for c in chosen):
            continue  # 互相包含的 n-gram 只保留更长/更早的那个, 避免刷屏
        hits: list[tuple[int, str, str]] = []
        for path, content in sources.items():
            count = content.lower().count(low_term)
            if count:
                hits.append((count, path, content))
        if not hits:
            continue
        hits.sort(key=lambda item: -item[0])
        fileset = tuple(sorted(path for _, path, _ in hits))
        if fileset in seen_filesets:
            continue  # 命中文件集合相同的词只留第一个
        seen_filesets.add(fileset)
        chosen.append(term)
        summary = ", ".join(f"{path}({count}处)" for count, path, _ in hits[:4])
        example = ""
        for raw in hits[0][2].splitlines():
            if low_term in raw.lower():
                example = raw.strip()[:120]
                break
        rows.append(f'- "{term}": {summary}' + (f" | 例: {example}" if example else ""))
        if len(rows) >= 8:
            break
    return "\n".join(rows) or "- (无命中)"


def _usage_context(path: str, files: dict[str, str]) -> str:
    """目标文件被其他文件引用的位置 / 本文件导出, 帮助修改时不破坏跨文件契约"""
    name = path.rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0]
    snippets: list[str] = []
    for other, content in files.items():
        if other == path or not other.startswith("/src/"):
            continue
        if not other.endswith((".vue", ".ts")):
            continue
        for idx, raw in enumerate(content.splitlines(), 1):
            line = raw.strip()
            if not line:
                continue
            if name in line or (path.endswith(".ts") and stem in line and "import" in line):
                snippets.append(f"{other}:{idx}: {line[:150]}")
                if len(snippets) >= 8:
                    break
        if len(snippets) >= 8:
            break
    if path.endswith(".ts"):
        exports = re.findall(
            r"export\s+(?:async\s+)?(?:function|const|let|class|interface|type)\s+([A-Za-z_$][\w$]*)",
            files.get(path, ""),
        )
        if exports:
            snippets.insert(0, "本文件导出: " + ", ".join(exports[:12]))
    if path.endswith(".vue") and snippets:
        snippets.append("(注意: 模板里 kebab-case 属性如 :product-price 对应子组件 defineProps 的 camelCase 字段 productPrice)")
    return "\n".join(snippets) or "- (无其他文件引用)"


def _vue_api_signatures(script: str) -> list[str]:
    """从 <script setup> 里粗提 defineProps / defineEmits / withDefaults / defineModel 声明"""
    sigs: list[str] = []
    for match in re.finditer(r"\b(defineProps|defineEmits|withDefaults|defineModel)\b", script):
        line_start = script.rfind("\n", 0, match.start()) + 1
        prefix = script[line_start:match.start()].strip()
        if prefix.startswith(("//", "*", "/*")):
            continue
        idx = match.end()
        total = len(script)
        while idx < total and script[idx].isspace():
            idx += 1
        # 跳过泛型 <...> (忽略箭头函数 => 里的 >)
        if idx < total and script[idx] == "<":
            depth = 0
            while idx < total:
                ch = script[idx]
                if ch == "<":
                    depth += 1
                elif ch == ">" and (idx == 0 or script[idx - 1] != "="):
                    depth -= 1
                    if depth == 0:
                        idx += 1
                        break
                idx += 1
            while idx < total and script[idx].isspace():
                idx += 1
        # 跳过调用括号 (...)
        if idx < total and script[idx] == "(":
            depth = 0
            while idx < total:
                ch = script[idx]
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        idx += 1
                        break
                idx += 1
        end = script.find("\n", idx)
        if end == -1:
            end = total
        sig = script[line_start:end].strip()
        if sig and match.group(1) in sig and sig not in sigs:
            sigs.append(sig[:400])
    return sigs


def _component_api_context(files: dict[str, str], budget: int = 1800) -> str:
    """组件 props/emits 接口节选: 让改码/重修模型看到子组件真实字段名 (含 kebab/camel 对应关系)"""
    chunks: list[str] = []
    total = 0
    for path in sorted(files):
        if not path.startswith("/src/") or not path.endswith(".vue"):
            continue
        content = files.get(path) or ""
        script_match = re.search(r"<script[^>]*>([\s\S]*?)</script>", content)
        if not script_match:
            continue
        sigs = _vue_api_signatures(script_match.group(1))
        if not sigs:
            continue
        item = f"### {path} 组件接口\n```ts\n" + "\n".join(sigs) + "\n```"
        if total + len(item) > budget:
            continue
        chunks.append(item)
        total += len(item)
    return "\n\n".join(chunks) or "- (暂无组件接口声明)"


def _contract_context(files: dict[str, str]) -> str:
    """项目类型/数据/服务/组件接口契约节选: 让改码模型看到真实字段与 props, 避免编造字段/名字不一致"""
    priority = ("/src/types/", "/src/data/", "/src/services/", "/src/router.ts")
    chunks: list[str] = []
    total = 0
    budget = 5000
    for prefix in priority:
        if prefix == "/src/router.ts":
            candidates = ["/src/router.ts"] if "/src/router.ts" in files else []
        else:
            candidates = [p for p in sorted(files) if p.startswith(prefix) and p != "/src/router.ts"]
        for path in candidates:
            if not path.endswith((".ts", ".tsx")):
                continue
            content = files.get(path) or ""
            if not content.strip():
                continue
            piece = content[:1200] + (f"\n... (节选, 全文 {len(content)} 字符)" if len(content) > 1200 else "")
            item = f"### {path}\n```ts\n{piece}\n```"
            if total + len(item) > budget:
                continue
            chunks.append(item)
            total += len(item)
        if total >= budget:
            break
    api_text = _component_api_context(files)
    if not api_text.startswith("- (暂无"):
        chunks.append("【组件 props/emits 接口】\n" + api_text)
    return "\n\n".join(chunks) or "- (暂无类型/数据/服务文件)"


def _project_context(files: dict[str, str]) -> str:
    lines = []
    for path in sorted(files):
        if not path.startswith("/src/"):
            continue
        if not path.endswith((".vue", ".ts", ".css")):
            continue
        lines.append(f"- {path}: {_file_brief(path, files[path])}")
    return "\n".join(lines) or "- (空)"


def _history_text(messages: list, limit: int = 8) -> str:
    rows = []
    for message in (messages or [])[-limit:]:
        role = message.get("role")
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        label = "用户" if role == "user" else "助手"
        rows.append(f"{label}: {content.strip()[:300]}")
    return "\n".join(rows) or "(无历史对话)"


def _memory_text(key: str | None) -> str:
    notes = load_memory(key)
    return "\n".join(f"- {note}" for note in notes) if notes else "(暂无)"


async def edit_intent_node(state: EditState) -> dict:
    files = (state.get("files") or {}).get("files") or {}
    key = state.get("memoryKey")
    request_text = state.get("textPrompt") or ""
    skill_block = str(state.get("skillPrompt") or "").strip()
    prompt = f"""【项目文件清单】
{_project_context(files)}

【关键词命中 (用户需求里的词在源码中出现的位置, 用于定位目标文件和元素)】
{_keyword_hits(files, request_text)}

【项目长期记忆】
{_memory_text(key)}

【最近对话】
{_history_text(state.get("messages") or [])}

【用户最新消息】
{request_text}
{skill_block}

请判断这轮是回答还是改代码, 并规划改动。"""

    logger.info("--- [Edit] Intent 分析开始 (文件 %d 个) ---", len(files))
    model = get_structured_model(EditIntentResult)
    result = await with_retry(
        model,
        [SystemMessage(content=EDIT_INTENT_SYSTEM_PROMPT), HumanMessage(content=prompt)],
        max_retries=2,
    )
    data = result.model_dump()

    targets = [p for p in data.get("targets") or [] if p in files][:MAX_TARGETS]
    if data["action"] == "modify" and not targets:
        page = next((p for p in sorted(files) if p.startswith("/src/pages/")), None)
        if page is None:
            page = next((p for p in sorted(files) if p.startswith("/src/") and p.endswith(".vue")), None)
        targets = [page] if page else []

    # 确定性验收点: 只保留真正有字面量的条目, 最多 4 条
    checks: list[dict] = []
    for raw in data.get("checks") or []:
        if not isinstance(raw, dict):
            continue
        must = [str(t).strip() for t in (raw.get("mustContain") or []) if str(t).strip()][:6]
        absent = [str(t).strip() for t in (raw.get("mustNotContain") or []) if str(t).strip()][:6]
        if not must and not absent:
            continue
        checks.append({
            "description": str(raw.get("description") or "").strip()[:80],
            "mustContain": must,
            "mustNotContain": absent,
        })
        if len(checks) >= 4:
            break

    memory = merge_memory(key, data.get("memoryNotes"))

    intent = {
        "action": data["action"] if targets or data["action"] == "answer" else "answer",
        "reply": data.get("reply") or "",
        "targets": targets,
        "plan": data.get("plan") or "",
        "checks": checks,
        "memory": memory,
    }
    logger.info("✅ [Edit] 意图=%s, 目标文件=%s, 验收点=%d 条", intent["action"], targets or "无", len(checks))

    out: dict = {"editIntent": intent}
    # 留一份改动前的快照, 收尾时用来自测「这轮到底改了什么」
    out["baseFiles"] = dict(files)
    fallback = (
        "我先给个建议, 需要我直接改代码再说一声。"
        if intent["action"] == "answer"
        else "好的, 我按这个改。"
    )
    out["reply"] = {"text": intent["reply"] or fallback}
    return out


def _route_after_intent(state: EditState) -> str:
    intent = state.get("editIntent") or {}
    if intent.get("action") == "modify" and intent.get("targets"):
        return "editApplyNode"
    return END


def _is_valid_edit_output(path: str, code: str) -> tuple[bool, str]:
    """校验模型改完的文件是否是可接受的完整代码。

    不能用「长度 >= 原文件 50%」判断: 用户要求删除整块功能 (如删掉 SideNav) 时,
    合法结果本来就会比原文件短很多, 那样会把正确修改误判成「输出过短」而丢弃。
    这里改为按文件类型检查结构完整性, 空内容/纯解释/残缺片段才拒绝。
    """
    if not code or not code.strip():
        return False, "输出为空"
    if len(code.strip()) < 20:
        return False, "输出过短"
    lower = path.lower()
    if lower.endswith(".vue"):
        if "<template" not in code or "</template>" not in code:
            return False, "缺少完整的 <template>...</template> 结构"
        if "<script" in code and "</script>" not in code:
            return False, "缺少 </script> 闭合标签 (输出可能被截断)"
        if "<style" in code and "</style>" not in code:
            return False, "缺少 </style> 闭合标签 (输出可能被截断)"
        return True, ""
    if lower.endswith((".ts", ".tsx", ".js", ".jsx")):
        if not re.search(r"\b(import|export|const|let|function|interface|type|class)\b", code):
            return False, "不是合法的 TS/JS 代码"
        return True, ""
    if lower.endswith(".css"):
        if "{" not in code or "}" not in code:
            return False, "不是合法的 CSS 代码"
        return True, ""
    return True, ""


_CHROME_CHANGE_RE = re.compile(
    r"(?:侧边栏|侧栏|导航|头部|页头|顶栏|菜单|页脚|布局|sidebar|header|footer|navbar|navigation|aside|mainlayout)",
    re.IGNORECASE,
)
_DESTRUCTIVE_REQUEST_RE = re.compile(
    r"(?:删除|删掉|移除|去掉|不要|隐藏|消失|精简|简化|减少|重写|重构|合并|清空|去掉|remove|delete|hide)",
    re.IGNORECASE,
)
# 宽泛的视觉/整页调整请求: 允许输出比原文更短 (例如压缩冗余结构), 但仍有底线
_BROAD_RESTYLE_RE = re.compile(
    r"(?:好看|美化|优化|改版|升级|整体|全局|风格|配色|主题|视觉|精致|高级|现代|大气|漂亮|质感|重新设计|重设计)",
    re.IGNORECASE,
)
_CHROME_TAG_RE = re.compile(r"<(aside|header|footer|nav)\b", re.IGNORECASE)


def _validate_minimal_edit(path: str, before: str, after: str, request: str) -> tuple[bool, str]:
    """确定性护栏: 防止模型擅自删掉/新增侧边栏、头部、导航等未要求改动的结构"""
    req = request or ""
    if path.endswith(".vue"):
        before_tags = re.findall(_CHROME_TAG_RE, before)
        after_tags = re.findall(_CHROME_TAG_RE, after)
        before_count = {tag: before_tags.count(tag) for tag in ("aside", "header", "footer", "nav")}
        after_count = {tag: after_tags.count(tag) for tag in ("aside", "header", "footer", "nav")}
        for tag in ("aside", "header", "footer", "nav"):
            changed = after_count[tag] < before_count[tag] or after_count[tag] > before_count[tag]
            if changed and not _CHROME_CHANGE_RE.search(req):
                return (
                    False,
                    f"改动了用户没有要求修改的 {tag} 区块 (可能删掉/新增了侧边栏、头部或导航); "
                    "必须原样保留原有页面结构，只改用户点名的部分",
                )
    if before:
        min_ratio = 0.4 if _BROAD_RESTYLE_RE.search(req) else 0.55
        if len(after.strip()) < len(before.strip()) * min_ratio and not _DESTRUCTIVE_REQUEST_RE.search(req):
            return (
                False,
                "输出删除了过多未要求的内容; 用户没有要求删除，请只做最小改动并保留其余代码原样",
            )
    return True, ""


def _checks_text(intent: dict) -> str:
    lines: list[str] = []
    for check in intent.get("checks") or []:
        if not isinstance(check, dict):
            continue
        if check.get("description"):
            lines.append(f"- {check['description']}")
        if check.get("mustContain"):
            lines.append("  必须出现: " + " / ".join(check["mustContain"]))
        if check.get("mustNotContain"):
            lines.append("  必须消失: " + " / ".join(check["mustNotContain"]))
    return "\n".join(lines) or "(无显式字面量验收点, 按用户需求和修改计划落实)"


async def _edit_one_file(
    sem: asyncio.Semaphore,
    path: str,
    content: str,
    state: EditState,
    feedback: str = "",
    files_override: dict[str, str] | None = None,
    allow_unchanged: bool = False,
) -> tuple[str, str]:
    intent = state.get("editIntent") or {}
    files = files_override if files_override is not None else ((state.get("files") or {}).get("files") or {})
    request_text = state.get("textPrompt") or ""
    # 最近对话去掉最后一条 (就是本轮用户需求, 下面会单独给出)
    history_messages = (state.get("messages") or [])[:-1]
    feedback_block = ""
    if feedback:
        feedback_block = (
            f"\n\n【上一轮自测反馈 (必须逐条修正)】\n{feedback}\n"
            "这一轮必须针对上述问题真正修改对应元素/文案/class/逻辑, 确保改动在渲染结果上生效, 不能原样返回。"
            "如果反馈给出了唯一修法或指定了要改的文件/字段/名字，严格照做；"
            "跨文件 props/emit/字段名必须与上方【项目类型/数据/服务现值】和【目标文件相关上下文】里的最新代码逐字一致"
            "（Vue 模板 :product-price 对应 props 的 productPrice），不要自行改成另一套名字。"
            "如果反馈里的阻塞问题和唯一修法完全不涉及当前目标文件，允许原样输出当前文件，禁止为了产生 diff 顺手改颜色/字号/样式/命名；"
            "只有当前文件确实被要求修改时，才必须真正落实对应改动。"
        )
    prompt = f"""【用户需求】
{request_text}
{str(state.get("skillPrompt") or "").strip()}

【修改计划】
{intent.get("plan") or ""}

【验收要点】
{_checks_text(intent)}

【最近对话】
{_history_text(history_messages, limit=6)}

【项目长期记忆】
{_memory_text(state.get("memoryKey"))}

【项目文件清单】
{chr(10).join('- ' + p for p in sorted(files)[:60])}

【项目类型/数据/服务/组件接口现值 (用于对齐真实字段与路由; 若本轮需求或自测反馈要求修改契约, 则以需求/反馈为准同步更新; 改完所有引用处保持一致)】
{_contract_context(files)}

【目标文件相关上下文 (其他文件引用该文件的位置)】
{_usage_context(path, files)}

【目标文件】
{path}

```vue
{content}
```
{feedback_block}

请输出修改后的完整文件内容。"""

    model = get_main_model()
    async with sem:
        for attempt in range(1, 4):
            try:
                response = await model.ainvoke([
                    SystemMessage(content=EDIT_FILE_SYSTEM_PROMPT),
                    HumanMessage(content=prompt),
                ])
                text = response.content if isinstance(response.content, str) else str(response.content)
                fixed = (strip_markdown_fences(text) or "").strip()
                ok, reason = _is_valid_edit_output(path, fixed)
                if not ok:
                    raise ValueError(reason)
                ok, reason = _validate_minimal_edit(path, content, fixed, request_text)
                if not ok:
                    raise ValueError(reason)
                if fixed.strip() == (content or "").strip():
                    if allow_unchanged:
                        logger.info("✅ [Edit] %s 的修法不涉及本文件, 保持原样", path)
                        return path, content
                    raise ValueError("输出与原文件相同, 没有应用任何修改")
                logger.info("✅ [Edit] %s 修改完成 (%d chars, attempt %d)", path, len(fixed), attempt)
                return path, fixed + ("\n" if not fixed.endswith("\n") else "")
            except Exception as error:  # noqa: BLE001
                logger.warning("[Edit] %s 第 %d 次修改失败: %s", path, attempt, error)
                if "输出与原文件相同" in str(error):
                    prompt += (
                        "\n\n⚠️ 你上一轮逐字返回了原文件，没有落实任何修改。"
                        "这次必须真正修改该文件中与【用户需求】【修改计划】直接相关的部分"
                        "（至少改动一处文案/class/属性/逻辑），禁止原样返回；"
                        "仍然只改用户点名的部分，其余代码必须保持原样，输出完整可编译文件。"
                    )
                else:
                    prompt += (
                        f"\n\n⚠️ 上一次输出不可用: {error}\n"
                        "请重新输出修改后的完整文件。必须严格遵守最小改动原则: "
                        "只改用户需求明确点名的元素/文案/class, 侧边栏、导航、头部、页脚、其他卡片/按钮/列表与所有未提及代码必须逐字保持原样, "
                        "禁止擅自增删或重写用户没要求的区块; 如果需求确实是删除整块内容, 只删对应部分并保留完整可编译结构, 禁止只输出片段或解释。"
                    )
    logger.warning("[Edit] %s 保持原样 (3 次尝试均未通过校验)", path)
    return path, content


async def edit_apply_node(state: EditState) -> dict:
    intent = state.get("editIntent") or {}
    files = (state.get("files") or {}).get("files") or {}
    repair_targets = state.get("repairTargets") or []
    feedback = (state.get("repairFeedback") or "").strip()
    is_repair = bool(repair_targets)
    raw_targets = repair_targets if is_repair else (intent.get("targets") or [])
    targets = [p for p in raw_targets if p in files]
    logger.info(
        "--- [Edit] 开始修改 %d 个文件%s: %s ---",
        len(targets),
        f" (自测反馈重修第 {state.get('repairRound')} 轮)" if is_repair else "",
        targets,
    )

    sem = asyncio.Semaphore(3)
    if is_repair:
        # 重修按顺序执行, 并把前一个文件的修复结果同步进后续文件的上下文,
        # 避免父子组件/类型文件并行重修时各选一种修法导致新的契约不一致。
        working = dict(files)
        edits: dict[str, str] = {}
        for path in targets:
            _, new_content = await _edit_one_file(
                sem, path, working.get(path, files[path]), state, feedback,
                files_override=working, allow_unchanged=True,
            )
            if new_content != files.get(path):
                edits[path] = new_content
                working[path] = new_content
    else:
        results = await asyncio.gather(*[
            _edit_one_file(sem, path, files[path], state, "")
            for path in targets
        ])
        edits = {path: content for path, content in results if content != files.get(path)}
    out: dict = {
        "edits": edits,
        "editApply": {
            "files": list(edits) or targets,
            "summary": intent.get("reply") or "",
            "changed": len(edits),
        },
    }
    if is_repair:
        # 反馈已消费, 清空以免下一轮误用; 若下一轮自测仍失败会重新写入
        out["repairTargets"] = []
        out["repairFeedback"] = ""
    return out


def _stats(files: dict[str, str]) -> dict:
    return {
        "totalFiles": len(files),
        "categories": {
            "components": len([p for p in files if p.startswith("/src/components/")]),
            "pages": len([p for p in files if p.startswith("/src/pages/")]),
            "styles": 1 if "/src/styles.css" in files else 0,
            "router": 1 if "/src/router.ts" in files else 0,
        },
    }


async def edit_assemble_node(state: EditState) -> dict:
    base = normalize_file_map((state.get("files") or {}).get("files") or {})
    merged = normalize_file_map({**base, **normalize_file_map(state.get("edits") or {})})

    scanned = scan_dependencies([
        {"path": path, "content": content}
        for path, content in merged.items()
        if path.startswith("/src/") and path.endswith((".vue", ".ts"))
        and not path.endswith(".d.ts")
    ])
    try:
        template_pkg = json.loads(merged.get("/package.json") or "null") or read_template_package_json()
    except ValueError:
        template_pkg = read_template_package_json()
    final_pkg, added = build_package_json(scanned, template_pkg)
    merged["/package.json"] = json.dumps(final_pkg, ensure_ascii=False, indent=2)
    if added:
        logger.info("[Edit] 依赖新增: %s", ", ".join(added))

    logger.info("--- [Edit] 合并完成: %d 个文件 (改动 %d) ---",
                len(merged), len(state.get("edits") or {}))
    return {"files": {"files": merged, "stats": _stats(merged)}}


def _clip_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... (已截断, 全文 {len(text)} 字符)"


def _diff_text(before: dict[str, str], after: dict[str, str], changed: list[str],
               per_file_lines: int = 140, total_limit: int = 9000) -> str:
    """生成本轮改动的 unified diff, 给验收复核模型看"""
    chunks: list[str] = []
    total = 0
    for path in changed:
        old = (before.get(path) or "").splitlines()
        new = (after.get(path) or "").splitlines()
        lines = list(difflib.unified_diff(old, new, fromfile=f"a{path}", tofile=f"b{path}", n=2, lineterm=""))
        if not lines:
            continue
        body = "\n".join(lines[:per_file_lines])
        if len(lines) > per_file_lines:
            body += f"\n... (该文件 diff 过长, 已截断, 共 {len(lines)} 行)"
        if total + len(body) > total_limit:
            body = body[: max(0, total_limit - total)] + "\n... (整体 diff 已截断)"
        chunks.append(body)
        total += len(body)
        if total >= total_limit:
            break
    return "\n\n".join(chunks) or "(无 diff)"


def _project_files_for_review(files: dict[str, str], changed: list[str],
                              budget: int = REVIEW_PROJECT_CHAR_BUDGET) -> tuple[str, list[str]]:
    """构造全量项目快照给 DeepSeek 验收: 覆盖所有文件, 超预算时按「改动文件优先」均匀截断"""
    paths = list(dict.fromkeys(list(changed) + sorted(files)))
    paths = [p for p in paths if p in files]
    if not paths:
        return "(无文件)", []
    raw_total = sum(len(files.get(p) or "") + len(p) + 40 for p in paths)
    chunks: list[str] = []
    if raw_total <= budget:
        for path in paths:
            content = files.get(path) or ""
            if len(content) > 30000:
                content = content[:30000] + f"\n... (单文件超长已截断, 全文 {len(files[path])} 字符)"
            chunks.append(f"### FILE {path}\n```\n{content}\n```")
        return "\n\n".join(chunks), paths

    remaining_budget = budget
    remaining_files = len(paths)
    for path in paths:
        content = files.get(path) or ""
        fair = max(300, remaining_budget // max(1, remaining_files))
        cap = min(14000 if path in changed else 6000, fair)
        if len(content) > cap:
            piece = content[:cap] + f"\n... (已截断, 全文 {len(content)} 字符)"
        else:
            piece = content
        item = f"### FILE {path}\n```\n{piece}\n```"
        chunks.append(item)
        remaining_budget -= len(item)
        remaining_files -= 1
    return "\n\n".join(chunks), paths


async def _review_edit(state: EditState, before: dict[str, str], after: dict[str, str],
                       changed: list[str], auto_hints: list[str] | None = None,
                       final_accept: bool = False) -> dict | None:
    """让 DeepSeek 对「用户需求 vs 当前全量项目代码」做验收复核。

    与旧版只看 diff/改动文件不同: 这里把项目里所有文件的当前内容一起发给模型,
    让它自己核对跨文件 props/emit/类型/数据/路由/模板使用, 避免臆测“需确认”类问题;
    返回 None 表示结构化调用失败, 此时上层回退确定性自测。
    """
    intent = state.get("editIntent") or {}
    files = after or {}
    changed = [p for p in changed if p in files]
    targets = [p for p in (intent.get("targets") or []) if p in files] or changed
    project_text, included = _project_files_for_review(files, changed)
    review_request = "\n".join(
        part for part in [state.get("textPrompt") or "", str(state.get("skillPrompt") or "").strip()] if part
    )
    prompt = EDIT_REVIEW_USER_TEMPLATE.format(
        request=review_request,
        plan=intent.get("plan") or "(无)",
        checks=_checks_text(intent),
        changed="\n".join(f"- {p}" for p in changed) or "(无)",
        targets="\n".join(f"- {p}" for p in targets) or "(无)",
        auto_hints="\n".join(f"- {h}" for h in (auto_hints or [])) or "- (自动核对未发现问题)",
        file_count=len(included),
        file_list="\n".join(f"- {p}" for p in sorted(files)) or "(无)",
        project_files=project_text,
        diff=_diff_text(before, after, changed, per_file_lines=200, total_limit=16000),
    )
    if final_accept:
        prompt += (
            "\n\n【最终确认】自动重修轮次已用完：请重新以当前全量代码为准做最终裁决。"
            "只有当前代码仍存在会直接导致用户需求明显不生效或运行报错的阻塞问题，且你能明确指出文件与代码证据时，才 satisfied=false；"
            "否则必须 satisfied=true（次要瑕疵、优化建议、与本轮需求无关的历史问题一律忽略，并清空 issues）。"
        )
    try:
        model = get_structured_model(EditReviewResult)
        result = await with_retry(
            model,
            [SystemMessage(content=EDIT_REVIEW_SYSTEM_PROMPT), HumanMessage(content=prompt)],
            max_retries=2,
        )
        data = result.model_dump()
        data["suggestFiles"] = [p for p in (data.get("suggestFiles") or []) if p in files and p != "/package.json"]
        data["issues"] = [str(i).strip() for i in (data.get("issues") or []) if str(i).strip()][:4]
        logger.info(
            "🧪 [Edit] DeepSeek 全量验收复核%s: 检查 %d 个文件, 改动 %d 个, satisfied=%s score=%s issues=%d",
            "（最终确认）" if final_accept else "", len(included), len(changed),
            data.get("satisfied"), data.get("score"), len(data["issues"]),
        )
        return data
    except Exception as error:  # noqa: BLE001
        logger.warning("[Edit] DeepSeek 全量验收复核调用失败, 回退确定性自测: %s", error)
        return None


async def edit_self_check_node(state: EditState) -> dict:
    """改完之后的自测: 自动核对 + DeepSeek 全量项目复核, 失败时带反馈自动重修"""
    intent = state.get("editIntent") or {}
    before = state.get("baseFiles") or {}
    after = (state.get("files") or {}).get("files") or {}
    result = verify_edit(
        before,
        after,
        targets=intent.get("targets") or [],
        plan=intent.get("plan") or "",
        request=state.get("textPrompt") or "",
        build=state.get("verify") or {},
        checks=intent.get("checks") or [],
    )
    changed = result.get("changed") or []
    has_diff = bool(changed)
    build_ok = bool(result.get("buildOk"))

    auto_issues: list[str] = []
    if not result["ok"]:
        auto_issues.append(result["message"].replace("自测未通过：", ""))

    # 有实际改动时调用 DeepSeek 对全量项目代码做验收复核 (所有文件都发, 不再只看 diff)
    review = await _review_edit(state, before, after, changed, auto_issues) if has_diff else None
    review_issues: list[str] = []
    review_ok = True
    if review is not None:
        review_ok = bool(review.get("satisfied"))
        if not review_ok:
            review_issues = [
                str(i).strip() for i in (review.get("issues") or []) if str(i).strip()
            ] or [str(review.get("summary") or "代码改动未能准确落实用户需求")]

    hard_issues: list[str] = []
    if not has_diff:
        missing_targets = [p for p in (result.get("missingTargets") or [])]
        detail = "（计划目标: " + "、".join(missing_targets) + "）" if missing_targets else ""
        hard_issues.append("没有任何文件发生变化" + detail)
    if not build_ok:
        hard_issues.append("构建未通过")

    # 以 DeepSeek 全量复核结论为准: 自动字面量提示若被全量代码证实为误报(如“淘宝式电商”风格描述),
    # 不再让它把已经正确的修改卡成“自测未通过”。
    if review is not None:
        final_ok = has_diff and build_ok and review_ok
    else:
        final_ok = bool(result["ok"])

    repair_round = int(state.get("repairRound") or 0)

    # 自动重修轮次用完后仍被复核拒绝: 再做一次「最终确认」复核, 只有确凿阻塞问题才继续判失败,
    # 避免验收模型对次要瑕疵/风格建议吹毛求疵导致永远显示“修改自测未通过”。
    if (
        not final_ok and review is not None and not review_ok
        and has_diff and build_ok and repair_round >= MAX_REPAIR_ROUNDS
    ):
        logger.info("🧾 [SelfCheck] 自动重修轮次已用完, 触发 DeepSeek 最终确认复核")
        final_review = await _review_edit(
            state, before, after, changed, auto_issues, final_accept=True,
        )
        if final_review is not None:
            review = final_review
            review_ok = bool(review.get("satisfied"))
            if review_ok:
                review_issues = []
            else:
                review_issues = [
                    str(i).strip() for i in (review.get("issues") or []) if str(i).strip()
                ] or [str(review.get("summary") or "代码改动未能准确落实用户需求")]
            final_ok = has_diff and build_ok and review_ok

    issues: list[str] = []
    if final_ok:
        if review is not None:
            summary = str(review.get("summary") or "").strip()
            message = f"改动 {len(changed)} 个文件，构建通过（DeepSeek 全量复核 {len(after)} 个文件通过）"
            message += f"：{summary[:120]}" if summary else "。"
        else:
            message = result["message"]
        if auto_issues and review_ok:
            logger.info("[SelfCheck] 自动字面量提示被全量复核判定为非阻塞/误报: %s", "；".join(auto_issues))
    else:
        if review is not None and not review_ok:
            issues = list(dict.fromkeys(review_issues + [h for h in hard_issues if h not in review_issues]))
        else:
            issues = list(dict.fromkeys(hard_issues or auto_issues))
        if not issues:
            issues = [result["message"].replace("自测未通过：", "") or "代码改动未生效"]
        message = "自测未通过：" + "；".join(issues)

    final = dict(result)
    final["autoCheck"] = {
        "ok": bool(result["ok"]),
        "message": result["message"],
        "issues": auto_issues,
    }
    if review is not None:
        final["review"] = {
            key: review.get(key) for key in ("satisfied", "score", "summary", "issues", "suggestFiles")
        }
        final["reviewedFileCount"] = len(after)
    final["issues"] = issues
    final["ok"] = final_ok
    final["message"] = message

    if final_ok:
        logger.info("✅ [SelfCheck] %s", final["message"])
        return {"selfCheck": final}

    logger.warning("⚠️ [SelfCheck] %s (repairRound=%d)", final["message"], repair_round)
    out: dict = {"selfCheck": final}
    if repair_round >= MAX_REPAIR_ROUNDS:
        return out

    # 计算自动重修目标: 优先按复核明确给出的最小文件集合重修; 复核没给建议时才回退到
    # 没改动的计划目标 / 原计划目标 / 本轮改动文件, 避免把无需改动的一侧也拉进来瞎改。
    suggested = [p for p in (review or {}).get("suggestFiles") or [] if p in after and p != "/package.json"]
    missing_targets = [p for p in (result.get("missingTargets") or []) if p in after]
    candidates = suggested if suggested else (missing_targets + list(intent.get("targets") or []) + changed)
    repair_targets: list[str] = []
    for path in candidates:
        if path in after and path != "/package.json" and path not in repair_targets:
            repair_targets.append(path)
    repair_targets = repair_targets[:MAX_REPAIR_TARGETS]
    if not repair_targets:
        return out
    out.update({
        "repairRound": repair_round + 1,
        "repairTargets": repair_targets,
        "repairFeedback": "；".join(issues)[:3000] or final["message"],
    })
    logger.info("🔁 [Edit] 自动重修第 %d 轮, 目标: %s", repair_round + 1, repair_targets)
    return out


def _route_after_self_check(state: EditState) -> str:
    check = state.get("selfCheck") or {}
    if check.get("ok"):
        return END
    if state.get("repairTargets"):
        return "editApplyNode"
    return END


def build_edit_agent():
    builder = StateGraph(EditState)
    builder.add_node("editIntentNode", edit_intent_node)
    builder.add_node("editApplyNode", edit_apply_node)
    builder.add_node("editAssembleNode", edit_assemble_node)
    builder.add_node("postProcessNode", post_process_node)
    builder.add_node("verifyNode", verify_node)
    builder.add_node("selfCheckNode", edit_self_check_node)

    builder.add_edge(START, "editIntentNode")
    builder.add_conditional_edges("editIntentNode", _route_after_intent, ["editApplyNode", END])
    builder.add_edge("editApplyNode", "editAssembleNode")
    builder.add_edge("editAssembleNode", "postProcessNode")
    builder.add_edge("postProcessNode", "verifyNode")
    builder.add_edge("verifyNode", "selfCheckNode")
    builder.add_conditional_edges("selfCheckNode", _route_after_self_check, ["editApplyNode", END])
    return builder.compile(checkpointer=MemorySaver())


edit_agent = build_edit_agent()
