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
import json
import logging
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
from .normalizer import strip_markdown_fences
from .prompts.edit import EDIT_FILE_SYSTEM_PROMPT, EDIT_INTENT_SYSTEM_PROMPT
from .retry import with_retry
from .self_test import verify_edit

logger = logging.getLogger("server.edit")

MAX_TARGETS = 3


class EditState(TypedDict, total=False):
    messages: list
    textPrompt: str
    files: dict           # {"files": {path: content}, "stats": {...}} (与主流程一致)
    memoryKey: str
    editIntent: dict
    reply: dict
    edits: dict
    editApply: dict
    verify: dict
    baseFiles: dict
    selfCheck: dict


class EditIntentResult(BaseModel):
    action: Literal["modify", "answer"]
    reply: str = Field(description="给用户看的中文回复")
    targets: list[str] = Field(default_factory=list, description="要修改的文件路径")
    plan: str = Field(default="", description="给代码模型的修改要点")
    memoryNotes: list[str] = Field(default_factory=list, description="值得长期记住的偏好/决策")


def _file_brief(path: str, content: str) -> str:
    """给文件生成一行摘要: 模板里可见的文案 + 用到的子组件"""
    if path.endswith(".vue"):
        template = re.sub(r"<script[\s\S]*?</script>", "", content)
        template = re.sub(r"<style[\s\S]*?</style>", "", template)
        used = sorted(set(re.findall(r"<([A-Z][A-Za-z0-9]+)", template)))
        text = re.sub(r"<[^>]+>", " ", template)
        text = re.sub(r"\s+", " ", text).strip()[:110]
        bits = [text]
        if used:
            bits.append("组件: " + " ".join(used))
        return " | ".join(b for b in bits if b)
    if path.endswith(".ts"):
        head = re.sub(r"\s+", " ", content).strip()[:90]
        return head
    return ""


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
    prompt = f"""【项目文件清单】
{_project_context(files)}

【项目长期记忆】
{_memory_text(key)}

【最近对话】
{_history_text(state.get("messages") or [])}

【用户最新消息】
{state.get("textPrompt") or ""}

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
        page = next((p for p in files if p.startswith("/src/pages/")), None)
        targets = [page] if page else []

    memory = merge_memory(key, data.get("memoryNotes"))

    intent = {
        "action": data["action"] if targets or data["action"] == "answer" else "answer",
        "reply": data.get("reply") or "",
        "targets": targets,
        "plan": data.get("plan") or "",
        "memory": memory,
    }
    logger.info("✅ [Edit] 意图=%s, 目标文件=%s", intent["action"], targets or "无")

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
    if before and len(after.strip()) < len(before.strip()) * 0.55 and not _DESTRUCTIVE_REQUEST_RE.search(req):
        return (
            False,
            "输出删除了过多未要求的内容; 用户没有要求删除，请只做最小改动并保留其余代码原样",
        )
    return True, ""


async def _edit_one_file(sem: asyncio.Semaphore, path: str, content: str, state: EditState) -> tuple[str, str]:
    intent = state.get("editIntent") or {}
    files = (state.get("files") or {}).get("files") or {}
    request_text = state.get("textPrompt") or ""
    prompt = f"""【用户需求】
{request_text}

【修改计划】
{intent.get("plan") or ""}

【项目长期记忆】
{_memory_text(state.get("memoryKey"))}

【项目文件清单】
{chr(10).join('- ' + p for p in sorted(files)[:60])}

【目标文件】
{path}

```vue
{content}
```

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
    logger.warning("[Edit] %s 保持原样", path)
    return path, content


async def edit_apply_node(state: EditState) -> dict:
    intent = state.get("editIntent") or {}
    files = (state.get("files") or {}).get("files") or {}
    targets = [p for p in intent.get("targets") or [] if p in files]
    logger.info("--- [Edit] 开始修改 %d 个文件: %s ---", len(targets), targets)

    sem = asyncio.Semaphore(3)
    results = await asyncio.gather(*[
        _edit_one_file(sem, path, files[path], state) for path in targets
    ])
    edits = {path: content for path, content in results if content != files.get(path)}
    return {
        "edits": edits,
        "editApply": {
            "files": list(edits) or targets,
            "summary": intent.get("reply") or "",
            "changed": len(edits),
        },
    }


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
    base = (state.get("files") or {}).get("files") or {}
    merged = {**base, **(state.get("edits") or {})}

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


async def edit_self_check_node(state: EditState) -> dict:
    """改完之后的自测: 自己确认这轮修改是否真的生效"""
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
    )
    if result["ok"]:
        logger.info("✅ [SelfCheck] %s", result["message"])
    else:
        logger.warning("⚠️ [SelfCheck] %s", result["message"])
    return {"selfCheck": result}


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
    builder.add_edge("selfCheckNode", END)
    return builder.compile(checkpointer=MemorySaver())


edit_agent = build_edit_agent()
