"""组件接口契约解析 + 显式功能需求自检 + 页面修复提示词

解决标准流程里「组件本身实现了功能，但页面组装时传错 props/events 或没用真实数据源，
导致轮播等功能最终不展示」的问题。

这里全是确定性静态分析，不调用模型:
  1. 从真实生成的 SFC 解析 defineProps / defineEmits (支持 withDefaults、类型字面量、具名类型、运行时对象/数组)
  2. 为页面生成提示词输出完整的组件 Props/Emits 接口表与数据源清单
  3. 审计页面里对本地组件的使用: 未声明的 prop、缺失的必填 prop、未声明的事件
  4. 审计用户显式点名的功能 (轮播/标签页/图表/搜索/购物车/弹窗/分页) 是否真的落到页面里
"""
from __future__ import annotations

import posixpath
import re
from typing import Any


def format_acceptance_criteria(criteria: list | None) -> str:
    """把 analysis.acceptanceCriteria 渲染为紧凑的文本清单, 供规划/生成/验收提示词共用"""
    items = [c for c in (criteria or []) if isinstance(c, dict)]
    if not items:
        return "无（请严格按用户原始需求实现并自行逐条核对）"
    lines: list[str] = []
    for index, item in enumerate(items, start=1):
        cid = str(item.get("id") or f"AC{index}")
        req = str(item.get("requirement") or "").strip()
        verify = str(item.get("verification") or "").strip()
        pages = item.get("pages") or []
        page_text = "；页面: " + "、".join(str(p) for p in pages) if pages else ""
        priority = str(item.get("priority") or "high")
        line = f"- [{cid}][{priority}] {req}"
        if verify:
            line += f"（验收方式: {verify}）"
        lines.append(line + page_text)
    return "\n".join(lines)


def state_user_request(state: dict) -> str:
    """读取当前请求的用户原始需求: 优先 textPrompt，其次最后一条用户消息；
    若本轮选中了技能, 把技能的专业流程提示词块一并附在需求后面 (各节点共用)。"""
    text_prompt = state.get("textPrompt")
    text = ""
    if text_prompt:
        text = str(text_prompt)
    else:
        for message in reversed(state.get("messages") or []):
            content = getattr(message, "content", None)
            if content is None and isinstance(message, dict):
                content = message.get("content")
            if not content:
                continue
            if isinstance(content, list):
                parts: list[str] = []
                for item in content:
                    if isinstance(item, dict):
                        parts.append(str(item.get("text") or ""))
                    else:
                        parts.append(str(item))
                content = " ".join(parts)
            text = str(content)
            break
    skill_prompt = str(state.get("skillPrompt") or "").strip()
    if skill_prompt:
        text = f"{text}\n{skill_prompt}" if text else skill_prompt
    return text


# ==================== 基础扫描工具 ====================


def _scan_balanced(text: str, start: int, open_ch: str, close_ch: str) -> int:
    """返回与 start 处 open_ch 匹配的 close_ch 下标; 找不到返回 -1"""
    depth = 0
    quote: str | None = None
    escape = False
    i = start
    while i < len(text):
        ch = text[i]
        if quote:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in "\"'`":
            quote = ch
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _scan_angle(text: str, start: int) -> tuple[str, int]:
    """start 指向 '<', 返回 (尖括号内文本, 右尖括号之后的下标)"""
    depth = 0
    quote: str | None = None
    escape = False
    i = start
    while i < len(text):
        ch = text[i]
        if quote:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in "\"'`":
            quote = ch
        elif ch == "<":
            depth += 1
        elif ch == ">":
            # 箭头函数 => 的 '>' 不算泛型闭合
            if i > 0 and text[i - 1] == "=":
                i += 1
                continue
            depth -= 1
            if depth == 0:
                return text[start + 1:i], i + 1
        i += 1
    return "", -1


def _split_top_level(body: str, separators: str = ";,\n") -> list[str]:
    """按顶层分隔符切分成员/参数 (忽略嵌套 <> {} () [] 与引号中的分隔符)"""
    parts: list[str] = []
    buf: list[str] = []
    depth_angle = depth_brace = depth_paren = depth_bracket = 0
    quote: str | None = None
    escape = False
    prev = ""
    for ch in body:
        if quote:
            buf.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == quote:
                quote = None
            prev = ch
            continue
        if ch in "\"'`":
            quote = ch
            buf.append(ch)
        elif ch == "<":
            depth_angle += 1
            buf.append(ch)
        elif ch == ">":
            if prev == "=":
                buf.append(ch)
            else:
                depth_angle = max(0, depth_angle - 1)
                buf.append(ch)
        elif ch == "{":
            depth_brace += 1
            buf.append(ch)
        elif ch == "}":
            depth_brace = max(0, depth_brace - 1)
            buf.append(ch)
        elif ch == "(":
            depth_paren += 1
            buf.append(ch)
        elif ch == ")":
            depth_paren = max(0, depth_paren - 1)
            buf.append(ch)
        elif ch == "[":
            depth_bracket += 1
            buf.append(ch)
        elif ch == "]":
            depth_bracket = max(0, depth_bracket - 1)
            buf.append(ch)
        elif (
            ch in separators
            and depth_angle == 0
            and depth_brace == 0
            and depth_paren == 0
            and depth_bracket == 0
        ):
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        prev = ch
    tail = "".join(buf)
    if tail.strip():
        parts.append(tail)
    return [p.strip() for p in parts if p.strip()]


def _named_type_body(code: str, type_name: str) -> str:
    name = re.escape(type_name.strip())
    match = re.search(
        rf"(?:interface|type)\s+{name}\b[^{{=]*[={{]\s*\{{",
        code,
    )
    if not match:
        return ""
    brace = code.find("{", match.start())
    end = _scan_balanced(code, brace, "{", "}")
    return code[brace + 1:end] if end != -1 else ""


def _property_segments(code: str, type_text: str) -> list[str]:
    """把 defineProps<...> 的类型参数或运行时对象转成顶层成员列表"""
    text = type_text.strip()
    if text.startswith("{"):
        end = _scan_balanced(text, 0, "{", "}")
        body = text[1:end] if end != -1 else text[1:]
        return _split_top_level(body)
    if re.fullmatch(r"[A-Za-z_$][\w$]*", text):
        body = _named_type_body(code, text)
        return _split_top_level(body) if body else []
    # 交叉类型或带 extends: 尽量提取其中出现的对象字面量
    segments: list[str] = []
    for match in re.finditer(r"\{", text):
        end = _scan_balanced(text, match.start(), "{", "}")
        if end != -1:
            segments.extend(_split_top_level(text[match.start() + 1:end]))
    return segments


def _parse_prop_members(segments: list[str], runtime: bool = False) -> list[dict]:
    props: list[dict] = []
    seen: set[str] = set()
    for seg in segments:
        match = re.match(
            r"^(?:readonly\s+)?['\"]?([A-Za-z_$][\w$-]*)['\"]?\s*(\?)?\s*:\s*([\s\S]+)$",
            seg.strip(),
        )
        if not match:
            continue
        name = match.group(1)
        if name in seen:
            continue
        optional = bool(match.group(2))
        raw_type = match.group(3).strip()
        defaulted = False
        required = not optional
        if runtime:
            required = bool(re.search(r"required\s*:\s*true", seg))
            defaulted = bool(re.search(r"\bdefault\s*:", seg))
            type_match = re.search(r"type\s*:\s*([A-Za-z_$][\w$]*(?:\s*<[^>]*>)?)", seg)
            raw_type = type_match.group(1) if type_match else "any"
        seen.add(name)
        props.append({
            "name": name,
            "type": raw_type.rstrip(";,").strip(),
            "required": required and not defaulted,
            "optional": optional or defaulted,
            "defaulted": defaulted,
            "description": "",
        })
    return props


def _defaults_keys(code: str) -> set[str]:
    """解析 withDefaults(defineProps<...>(), { activeIndex: 0, ... }) 的默认值字段"""
    match = re.search(r"withDefaults\s*\(", code)
    if not match:
        return set()
    open_idx = code.find("(", match.start())
    end = _scan_balanced(code, open_idx, "(", ")")
    if end == -1:
        return set()
    inner = code[open_idx + 1:end]
    # 顶层逗号切分第一个参数 (defineProps(...)) 与第二个参数 (defaults 对象)
    args = _split_top_level(inner, separators=",")
    if len(args) < 2:
        return set()
    defaults_arg = args[1].strip()
    brace = defaults_arg.find("{")
    if brace == -1:
        return set()
    brace_end = _scan_balanced(defaults_arg, brace, "{", "}")
    body = defaults_arg[brace + 1:brace_end] if brace_end != -1 else ""
    keys: set[str] = set()
    for seg in _split_top_level(body):
        key_match = re.match(r"^['\"]?([A-Za-z_$][\w$-]*)['\"]?\s*:", seg)
        if key_match:
            keys.add(key_match.group(1))
    return keys


def parse_define_props(code: str) -> list[dict]:
    matches: list[tuple[int, list[dict]]] = []
    for match in re.finditer(r"defineProps\s*<", code):
        angle_start = code.find("<", match.start())
        type_text, _ = _scan_angle(code, angle_start)
        if not type_text:
            continue
        segments = _property_segments(code, type_text)
        matches.append((match.start(), _parse_prop_members(segments, runtime=False)))
    for match in re.finditer(r"defineProps\s*\(\s*\{", code):
        brace = code.find("{", match.start())
        end = _scan_balanced(code, brace, "{", "}")
        if end == -1:
            continue
        segments = _split_top_level(code[brace + 1:end])
        matches.append((match.start(), _parse_prop_members(segments, runtime=True)))
    if not matches:
        return []
    matches.sort(key=lambda item: item[0])
    props = matches[0][1]
    defaults = _defaults_keys(code)
    for prop in props:
        if prop["name"] in defaults:
            prop["defaulted"] = True
            prop["optional"] = True
            prop["required"] = False
    return props


def _parse_event_members(type_body: str) -> list[dict]:
    events: list[dict] = []
    seen: set[str] = set()

    def add(name: str, params: str = "") -> None:
        name = name.strip()
        if not name or name in seen:
            return
        seen.add(name)
        events.append({"name": name, "params": params.strip().strip(",").strip(), "description": ""})

    # 1) 调用签名: (e: 'slideChange', index: number, banner: Banner): void
    for match in re.finditer(
        r"\(\s*[A-Za-z_$][\w$]*\s*:\s*['\"]([A-Za-z0-9_:-]+)['\"]([^)]*)\)",
        type_body,
    ):
        add(match.group(1), match.group(2))
    # 2) 属性签名: select: (index: number, banner: Banner) => void
    for match in re.finditer(
        r"(?:^|[;,\n])\s*['\"]?([A-Za-z_$][\w$-]*)['\"]?\s*:\s*\(([^)]*)\)",
        type_body,
    ):
        add(match.group(1), match.group(2))
    # 3) 纯事件名联合类型或兜底: 'slide-change' | 'bannerClick'
    if not events:
        for match in re.finditer(r"['\"]([A-Za-z0-9_:-]+)['\"]", type_body):
            add(match.group(1))
    return events


def parse_define_emits(code: str) -> list[dict]:
    for match in re.finditer(r"defineEmits\s*<", code):
        angle_start = code.find("<", match.start())
        type_text, _ = _scan_angle(code, angle_start)
        if not type_text:
            continue
        text = type_text.strip()
        if text.startswith("{"):
            end = _scan_balanced(text, 0, "{", "}")
            body = text[1:end] if end != -1 else text[1:]
        elif re.fullmatch(r"[A-Za-z_$][\w$]*", text):
            body = _named_type_body(code, text)
        else:
            body = text
        events = _parse_event_members(body)
        if events:
            return events
    array_match = re.search(r"defineEmits\s*\(\s*\[([^\]]*)\]", code)
    if array_match:
        names = re.findall(r"['\"]([A-Za-z0-9_:-]+)['\"]", array_match.group(1))
        return [{"name": name, "params": "", "description": ""} for name in dict.fromkeys(names)]
    return []


def kebab_to_camel(name: str) -> str:
    if ":" in name:
        head, tail = name.split(":", 1)
        return f"{head}:{kebab_to_camel(tail)}"
    return re.sub(r"-([a-zA-Z0-9])", lambda m: m.group(1).upper(), name)


def _base_name(path: str) -> str:
    return path.rsplit("/", 1)[-1].rsplit(".", 1)[0]


def extract_component_api(code: str, spec: dict | None = None) -> dict:
    """返回组件真实接口: {props, events, propsReliable, emitsReliable}"""
    spec = spec or {}
    props = parse_define_props(code)
    events = parse_define_emits(code)

    spec_props = spec.get("props") if isinstance(spec.get("props"), list) else []
    spec_events = spec.get("events") if isinstance(spec.get("events"), list) else []
    if not props and spec_props:
        props = [
            {
                "name": str(p.get("name") or ""),
                "type": str(p.get("type") or "any"),
                "required": bool(p.get("required")),
                "optional": not bool(p.get("required")),
                "defaulted": False,
                "description": str(p.get("description") or ""),
            }
            for p in spec_props
            if isinstance(p, dict) and p.get("name")
        ]
    if not events and spec_events:
        events = [
            {
                "name": str(e.get("name") or ""),
                "params": ", ".join(
                    f"{p.get('name', '')}: {p.get('type', '')}".strip(": ")
                    for p in (e.get("parameters") or [])
                    if isinstance(p, dict)
                ),
                "description": str(e.get("description") or ""),
            }
            for e in spec_events
            if isinstance(e, dict) and e.get("name")
        ]

    spec_prop_map = {str(p.get("name")): p for p in spec_props if isinstance(p, dict)}
    for prop in props:
        meta = spec_prop_map.get(prop["name"])
        if meta and not prop.get("description"):
            prop["description"] = str(meta.get("description") or "")
    spec_event_map = {str(e.get("name")): e for e in spec_events if isinstance(e, dict)}
    for event in events:
        meta = spec_event_map.get(event["name"])
        if meta and not event.get("description"):
            event["description"] = str(meta.get("description") or "")

    props_reliable = bool(props or "defineProps" in code or spec_props)
    emits_reliable = bool(events or "defineEmits" in code or spec_events)
    return {
        "props": props,
        "events": events,
        "propsReliable": props_reliable,
        "emitsReliable": emits_reliable,
    }


# ==================== 页面生成提示词: 接口表 & 数据源 ====================


def _match_spec(component_path: str, specs: list[dict]) -> dict | None:
    name = _base_name(component_path)
    for spec in specs:
        if not isinstance(spec, dict):
            continue
        if name in {spec.get("componentId"), spec.get("originalId")}:
            return spec
    return None


def build_component_contract_table(components: list[dict], specs: list[dict] | None = None) -> str:
    components = [c for c in (components or []) if isinstance(c, dict) and c.get("path")]
    specs = [s for s in (specs or []) if isinstance(s, dict)]
    if not components:
        return "无 (请使用原生 HTML + Tailwind 构建基础 UI)"
    blocks: list[str] = []
    for comp in components:
        path = str(comp.get("path"))
        name = _base_name(path)
        content = str(comp.get("content") or comp.get("code") or "")
        spec = _match_spec(path, specs)
        api = extract_component_api(content, spec)
        description = ""
        if spec:
            description = str(spec.get("description") or "")
        lines = [f"### {name} (导入名: {name}; 路径: {path})"]
        if description:
            lines.append(f"说明: {description}")
        if api["props"]:
            lines.append("Props:")
            for prop in api["props"]:
                req = "必填" if prop["required"] else ("可选/有默认值" if prop["optional"] else "可选")
                desc = f" — {prop['description']}" if prop["description"] else ""
                lines.append(f"  - {prop['name']}: {prop['type']} ({req}){desc}")
        else:
            lines.append("Props: 无")
        if api["events"]:
            lines.append("Emits:")
            for event in api["events"]:
                params = f"({event['params']})" if event["params"] else "()"
                desc = f" — {event['description']}" if event["description"] else ""
                lines.append(f"  - {event['name']}{params}{desc}")
        else:
            lines.append("Emits: 无")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _export_entries(files: list[dict]) -> list[tuple[str, list[tuple[str, str]]]]:
    result: list[tuple[str, list[tuple[str, str]]]] = []
    for file in files or []:
        if not isinstance(file, dict) or not file.get("path"):
            continue
        path = str(file["path"])
        code = str(file.get("content") or file.get("code") or "")
        if not code.strip():
            continue
        entries: list[tuple[str, str]] = []
        seen: set[str] = set()
        for match in re.finditer(
            r"export\s+(?:const|let|function|class|interface|type|enum)\s+([A-Za-z_$][\w$]*)\s*(?::\s*([^=\n]+?))?\s*(?:=|\()",
            code,
        ):
            name = match.group(1)
            type_hint = (match.group(2) or "").strip()
            if name not in seen:
                seen.add(name)
                entries.append((name, type_hint))
        for match in re.finditer(r"export\s*\{([^}]*)\}", code):
            for item in match.group(1).split(","):
                piece = re.split(r"\s+as\s+", item.strip())[-1].strip()
                if piece and piece not in seen:
                    seen.add(piece)
                    entries.append((piece, ""))
        result.append((path, entries))
    return result


def build_data_inventory(
    mock_files: list[dict],
    type_files: list[dict],
    hooks: list[dict] | None = None,
    services: list[dict] | None = None,
) -> str:
    blocks: list[str] = []
    mock_entries = _export_entries(mock_files or [])
    if mock_entries:
        lines = ["[Mock 数据文件 /src/data/*.ts — 组件需要初始数据且无对应 composable 时，优先从这里 import 真实导出，禁止自造字段不全的简化数组]"]
        for path, entries in mock_entries:
            if entries:
                lines.append(f"- {path}: " + "、".join(f"{name}{f'（{hint}）' if hint else ''}" for name, hint in entries))
            else:
                lines.append(f"- {path}")
        blocks.append("\n".join(lines))

    if type_files:
        type_lines = ["[类型定义 — 访问字段时必须以此为准]"]
        budget = 4500
        for file in type_files or []:
            if not isinstance(file, dict) or not file.get("path"):
                continue
            code = str(file.get("content") or file.get("code") or "").strip()
            if not code:
                continue
            snippet = code[:1500]
            if len(type_lines) and budget <= 0:
                type_lines.append(f"- {file['path']}")
                continue
            type_lines.append(f"### {file['path']}\n{snippet}")
            budget -= len(snippet)
        blocks.append("\n".join(type_lines))

    hook_entries = _export_entries(hooks or [])
    if hook_entries:
        lines = ["[Composables 导出清单 — 导入名必须逐字一致；完整代码见下方]"]
        for path, entries in hook_entries:
            if entries:
                lines.append(f"- {path}: " + "、".join(name for name, _ in entries))
        blocks.append("\n".join(lines))

    service_entries = _export_entries(services or [])
    if service_entries:
        lines = ["[Services (仅在没有 Composables 时使用)]"]
        for path, entries in service_entries:
            if entries:
                lines.append(f"- {path}: " + "、".join(name for name, _ in entries))
        blocks.append("\n".join(lines))

    return "\n\n".join(blocks) or "无可用数据源 (请根据组件 Props 类型与组件自身空态兜底合理处理)"


# ==================== 页面/组件使用审计 ====================

_IMPORT_VUE_RE = re.compile(
    r"import\s+([A-Za-z_$][\w$]*)\s+from\s*['\"]([^'\"]+\.vue)['\"]"
)
_ATTR_TOKEN_RE = re.compile(
    r"""([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?"""
)
_COMMON_FALLTHROUGH_ATTRS = {
    "class", "style", "id", "role", "title", "tabindex", "key", "ref", "slot", "is",
    "name", "value", "type", "placeholder", "disabled", "readonly", "required", "checked",
    "autocomplete", "min", "max", "step", "accept", "multiple", "href", "target", "rel",
    "src", "alt", "width", "height", "loading", "for", "htmlfor", "autofocus", "maxlength",
    "minlength", "rows", "cols", "wrap", "inputmode", "enterkeyhint",
}
_NATIVE_DOM_EVENTS = {
    "click", "dblclick", "mousedown", "mouseup", "mouseenter", "mouseleave", "mouseover",
    "mouseout", "mousemove", "focus", "blur", "focusin", "focusout", "keydown", "keyup",
    "keypress", "input", "change", "submit", "reset", "scroll", "wheel", "touchstart",
    "touchmove", "touchend", "pointerdown", "pointerup", "contextmenu",
}


def _extract_template(code: str) -> str:
    start = code.find("<template")
    if start == -1:
        return ""
    open_end = code.find(">", start)
    if open_end == -1:
        return ""
    end = code.rfind("</template>")
    return code[open_end + 1:end] if end != -1 else code[open_end + 1:]


def _resolve_import_path(importer: str, spec: str) -> str:
    if spec.startswith("@/"):
        return "/src/" + spec[2:]
    if spec.startswith("."):
        return posixpath.normpath(posixpath.join(posixpath.dirname(importer), spec))
    return spec


def _parse_tag_attrs(attrs_text: str, declared_props: set[str]) -> dict:
    bound_props: dict[str, str] = {}
    plain_attrs: set[str] = set()
    events: list[str] = []
    has_spread = False
    invalid_events: list[str] = []
    for match in _ATTR_TOKEN_RE.finditer(attrs_text or ""):
        token = match.group(1)
        value = match.group(2) if match.group(2) is not None else (
            match.group(3) if match.group(3) is not None else (match.group(4) if match.group(4) is not None else "")
        )
        if token in {"v-bind", "v-on"}:
            if token == "v-bind":
                has_spread = True
            continue
        if token.startswith("v-bind:"):
            raw_name = token.split(":", 1)[1].split(".", 1)[0]
            if raw_name:
                bound_props[kebab_to_camel(raw_name)] = value
            continue
        if token.startswith(":"):
            raw_name = token[1:].split(".", 1)[0]
            if raw_name:
                bound_props[kebab_to_camel(raw_name)] = value
            continue
        if token.startswith("v-on:"):
            raw_event = token.split(":", 1)[1].split(".", 1)[0]
            if raw_event:
                events.append(raw_event)
            continue
        if token.startswith("@"):
            raw_event = token[1:].split(".", 1)[0]
            if raw_event:
                events.append(raw_event)
            continue
        if token.startswith("v-model"):
            arg = token.split(":", 1)[1].split(".", 1)[0] if ":" in token else "modelValue"
            bound_props[kebab_to_camel(arg)] = value
            events.append(f"update:{arg}")
            continue
        if token.startswith("#") or token.startswith("v-"):
            continue
        low = token.lower()
        if low.startswith("data-") or low.startswith("aria-"):
            continue
        if low in declared_props:
            plain_attrs.add(low)
            continue
        if low in _COMMON_FALLTHROUGH_ATTRS:
            continue
        plain_attrs.add(token)
    return {
        "boundProps": bound_props,
        "plainAttrs": sorted(plain_attrs),
        "events": events,
        "hasSpread": has_spread,
    }


def audit_component_usages(files: dict[str, str]) -> tuple[list[dict], dict[str, list[dict]]]:
    """检查页面/布局里对本地组件的 props/events 使用是否与真实组件接口匹配"""
    component_apis: dict[str, dict] = {}
    for path, code in files.items():
        if path.startswith("/src/components/") and path.endswith(".vue"):
            component_apis[path] = extract_component_api(code)

    issues: list[dict] = []
    usages_by_file: dict[str, list[dict]] = {}
    for path, code in files.items():
        if not (
            (path.startswith("/src/pages/") or path.startswith("/src/layouts/"))
            and path.endswith(".vue")
        ):
            continue
        imports: dict[str, str] = {}
        for match in _IMPORT_VUE_RE.finditer(code):
            local_name, spec = match.group(1), match.group(2)
            resolved = _resolve_import_path(path, spec)
            if resolved in component_apis:
                imports[local_name] = resolved
        if not imports:
            continue
        template = _extract_template(code)
        if not template:
            continue
        usages: list[dict] = []
        for local_name, comp_path in imports.items():
            api = component_apis[comp_path]
            declared_props = {p["name"] for p in api["props"]}
            declared_props_lower = {p.lower(): p for p in declared_props}
            declared_events = {kebab_to_camel(e["name"]) for e in api["events"]}
            required_props = {p["name"] for p in api["props"] if p.get("required")}
            tag_re = re.compile(
                rf"<\s*{re.escape(local_name)}\b((?:[^>\"']|\"[^\"]*\"|'[^']*')*)>",
                re.DOTALL,
            )
            for tag_match in tag_re.finditer(template):
                attrs_text = tag_match.group(1) or ""
                parsed = _parse_tag_attrs(attrs_text, declared_props_lower)
                passed_props = set(parsed["boundProps"].keys()) | set(parsed["plainAttrs"])
                normalized_passed = {kebab_to_camel(p) for p in passed_props}
                usages.append({
                    "page": path,
                    "componentName": local_name,
                    "componentPath": comp_path,
                    "propsPassed": {**parsed["boundProps"], **{p: "" for p in parsed["plainAttrs"]}},
                    "passedProps": sorted(normalized_passed),
                    "events": [kebab_to_camel(e) for e in parsed["events"]],
                    "hasSpread": parsed["hasSpread"],
                })

                if not api["propsReliable"] and not api["emitsReliable"]:
                    continue

                if api["propsReliable"]:
                    unknown_props = sorted(
                        name for name in normalized_passed
                        if name not in declared_props and name.lower() not in declared_props_lower
                    )
                    if unknown_props and not parsed["hasSpread"]:
                        issues.append({
                            "severity": "error",
                            "kind": "unknown-prop",
                            "file": path,
                            "component": comp_path,
                            "message": (
                                f"{path} 向 {local_name} 传递了组件未声明的 prop: {', '.join(unknown_props)}；"
                                f"组件真实 props: {', '.join(sorted(declared_props)) or '无'}"
                            ),
                        })
                    missing = sorted(
                        prop for prop in required_props
                        if prop not in normalized_passed
                    )
                    if missing and not parsed["hasSpread"]:
                        issues.append({
                            "severity": "error",
                            "kind": "missing-required-prop",
                            "file": path,
                            "component": comp_path,
                            "message": (
                                f"{path} 渲染 {local_name} 时缺少必填 prop: {', '.join(missing)}；"
                                f"组件真实 props: {', '.join(sorted(declared_props)) or '无'}"
                            ),
                        })

                if api["emitsReliable"] and declared_events:
                    unknown_events = sorted(
                        event for event in {kebab_to_camel(e) for e in parsed["events"]}
                        if event not in declared_events
                    )
                    if unknown_events:
                        issues.append({
                            "severity": "error",
                            "kind": "unknown-event",
                            "file": path,
                            "component": comp_path,
                            "message": (
                                f"{path} 在 {local_name} 上监听了组件未声明的事件: {', '.join(unknown_events)}；"
                                f"组件真实 emits: {', '.join(sorted(declared_events))}"
                            ),
                        })
        if usages:
            usages_by_file[path] = usages
    return issues, usages_by_file


# ==================== 显式功能需求审计 ====================

_FEATURE_PATTERNS = {
    "carousel": r"轮播|走马灯|banner\s*轮播|carousel|slideshow|swiper",
    "tabs": r"标签页|选项卡|\btabs?\b",
    "chart": r"图表|趋势图|柱状图|折线图|饼图|数据可视化|\bcharts?\b",
    "search": r"搜索|查找|\bsearch\b",
    "cart": r"购物车|加入购物车|加购|\bcart\b",
    "modal": r"弹窗|弹框|模态框|对话框|\bmodal\b|\bdialog\b",
    "pagination": r"分页|翻页|\bpagination\b",
}
_NEGATIVE_PREFIX_RE = re.compile(r"(不要|不需要|不用|无需|去掉|移除|删除|取消|别要|不能有|禁止)")


def _request_wants(user_request: str, pattern: str) -> bool:
    if not user_request:
        return False
    for match in re.finditer(pattern, user_request, re.IGNORECASE):
        prefix = user_request[max(0, match.start() - 12):match.start()]
        if not _NEGATIVE_PREFIX_RE.search(prefix):
            return True
    return False


def _primary_page(files: dict[str, str], usages_by_file: dict[str, list[dict]]) -> str | None:
    pages = sorted(p for p in files if p.startswith("/src/pages/") and p.endswith(".vue"))
    if not pages:
        return None
    if "/src/pages/HomePage.vue" in pages:
        return "/src/pages/HomePage.vue"
    for page in pages:
        if any("carousel" in str(u.get("componentPath", "")).lower() for u in usages_by_file.get(page, [])):
            return page
    return pages[0]


def _looks_like_carousel_component(path: str, code: str) -> bool:
    base = _base_name(path).lower()
    # 指示点/分页器是轮播的辅助组件, 不要求自己实现自动轮播
    if re.search(r"indicator|dots?|pagination|thumb", base):
        return False
    if re.search(r"carousel|slider|swiper|banner", base):
        return True
    template = _extract_template(code)
    script = code
    return bool(
        re.search(r"轮播|走马灯|carousel", code, re.IGNORECASE)
        and re.search(r"slide|v-for", template, re.IGNORECASE)
        and re.search(r"current|active|index", script, re.IGNORECASE)
    )


def _carousel_impl_ok(code: str) -> bool:
    """轮播组件必须有真实的切换实现: 自动计时器或上一张/下一张切换 + v-for 渲染多个 slide"""
    if not code:
        return False
    template = _extract_template(code)
    has_slides = bool(re.search(r"v-for", template))
    has_timer = bool(re.search(r"\bsetInterval\s*\(|\bsetTimeout\s*\(|requestAnimationFrame\s*\(", code))
    has_nav = bool(
        re.search(r"\b(prev|next|goTo|goNext|goPrev|changeSlide|selectSlide|switchSlide)\b", code, re.IGNORECASE)
    )
    has_click = bool(re.search(r"@click|v-on:click", template))
    has_state = bool(re.search(
        r"\b(current|active|slide|banner|index|position|selected)\w*\s*=\s*(?:ref|computed|shallowRef)\b"
        r"|\b(?:ref|computed|shallowRef)\s*(?:<[^>]*>)?\s*\(\s*[^)\n]*(?:index|slide|current|position)",
        code,
        re.IGNORECASE,
    ))
    return has_slides and has_state and has_click and (has_timer or has_nav)


def _empty_binding_issue(page_code: str, prop_name: str, script_value: str) -> str | None:
    value = (script_value or "").strip()
    if value in {"[]", "null", "undefined", "{}"}:
        return f"传给轮播数据的 {prop_name} 是空值 ({value})"
    if re.fullmatch(r"[A-Za-z_$][\w$]*", value):
        escaped = re.escape(value)
        if re.search(
            rf"(?:const|let|var)\s+{escaped}\s*=\s*(?:ref\s*(?:<[^>]*>)?\s*\(|shallowRef\s*\()\s*\[\s*\]",
            page_code,
        ):
            return f"传给轮播数据的 {prop_name} 绑定了空数组变量 {value}（没有任何数据填充）"
        if re.search(
            rf"(?:const|let|var)\s+{escaped}\s*=\s*computed\s*(?:<[^>]*>)?\s*\(\s*\(\s*\)\s*=>\s*\[\s*\]\s*\)",
            page_code,
        ):
            return f"传给轮播数据的 {prop_name} 是返回空数组的 computed ({value})"
    return None


def audit_explicit_features(
    files: dict[str, str],
    user_request: str,
    usages_by_file: dict[str, list[dict]],
) -> list[dict]:
    """用户明确点名的交互功能必须真的实现并渲染在页面里"""
    if not user_request:
        return []
    issues: list[dict] = []
    primary = _primary_page(files, usages_by_file)
    all_text = "\n".join(files.values())

    def add(file: str | None, kind: str, message: str) -> None:
        if file and file in files:
            issues.append({
                "severity": "error",
                "kind": kind,
                "file": file,
                "message": message,
            })

    # ---- 轮播 (重点) ----
    if _request_wants(user_request, _FEATURE_PATTERNS["carousel"]):
        carousel_paths = [
            p for p, code in files.items()
            if p.startswith("/src/components/") and p.endswith(".vue") and _looks_like_carousel_component(p, code)
        ]
        rendered_usages = []
        for page, usages in usages_by_file.items():
            for usage in usages:
                comp_path = usage.get("componentPath")
                comp_name = str(usage.get("componentName") or "")
                is_auxiliary = bool(re.search(r"indicator|dots?|pagination|thumb", comp_name, re.IGNORECASE))
                if comp_path in carousel_paths or (
                    not is_auxiliary and re.search(r"carousel|slider|swiper", comp_name, re.IGNORECASE)
                ):
                    rendered_usages.append(usage)
        # 页面内联实现的轮播也算: 页面代码里有轮播语义 + v-for + 切换逻辑
        inline_carousel_pages = [
            p for p, code in files.items()
            if p.startswith("/src/pages/") and p.endswith(".vue")
            and _looks_like_carousel_component(p, code)
            and _carousel_impl_ok(code)
        ]

        if not rendered_usages and not inline_carousel_pages:
            existing = "、".join(carousel_paths) if carousel_paths else "无"
            add(
                primary,
                "feature-carousel-not-rendered",
                f"用户明确要求轮播效果，但页面没有渲染轮播组件或可用的轮播结构（已有轮播组件: {existing}）；"
                "请在首页实际渲染轮播并传入真实非空 Banner/轮播数据，确保自动轮播与手动切换可用",
            )

        seen_components: set[str] = set()
        for usage in rendered_usages:
            comp_path = usage.get("componentPath")
            if not comp_path or comp_path in seen_components:
                continue
            seen_components.add(comp_path)
            comp_code = files.get(comp_path, "")
            if not _carousel_impl_ok(comp_code):
                add(
                    comp_path,
                    "feature-carousel-not-implemented",
                    f"轮播组件 {_base_name(comp_path)} 没有实现真实可运行的轮播逻辑；"
                    "必须使用 v-for 渲染多个 slide，包含当前索引状态与自动轮播 (setInterval 并在卸载时清理) 或上一张/下一张切换按钮",
                )
            api = extract_component_api(comp_code)
            page_code = files.get(usage["page"], "")
            required_props = [p["name"] for p in api["props"] if p.get("required")]
            props_passed = usage.get("propsPassed") or {}
            for prop_name in required_props:
                if prop_name not in props_passed:
                    continue  # 缺失必填 prop 已由契约审计报告
                problem = _empty_binding_issue(page_code, prop_name, str(props_passed.get(prop_name) or ""))
                if problem:
                    add(
                        usage["page"],
                        "feature-carousel-empty-data",
                        f"轮播无法展示：{problem}；请从真实数据源（composable 或 /src/data/*.ts 的 mock 导出）传入非空数据",
                    )

    # ---- 其他显式功能: 只要整个项目里存在对应实现结构即可 ----
    if _request_wants(user_request, _FEATURE_PATTERNS["tabs"]):
        if not re.search(r"activeTab|selectedTab|currentTab|activeIndex|role=\"tab\"|role='tab'|tabList|tabId", all_text, re.IGNORECASE):
            add(primary, "feature-tabs-missing", "用户明确要求标签页/选项卡，但生成代码中没有可切换的标签页实现")

    if _request_wants(user_request, _FEATURE_PATTERNS["chart"]):
        if not re.search(r"echarts|vue-chartjs|chart\.js|<canvas|<svg|BarChart|LineChart|PieChart|chartData|chartOptions", all_text, re.IGNORECASE):
            add(primary, "feature-chart-missing", "用户明确要求图表，但生成代码中没有实际渲染图表 (canvas/svg/echarts 等)")

    if _request_wants(user_request, _FEATURE_PATTERNS["search"]):
        if not re.search(r"<input|SearchInput|searchInput|handleSearch|onSearch", all_text, re.IGNORECASE):
            add(primary, "feature-search-missing", "用户明确要求搜索功能，但页面中没有搜索输入框与搜索处理逻辑")

    if _request_wants(user_request, _FEATURE_PATTERNS["cart"]):
        if not re.search(r"购物车|CartSheet|CartEntry|addToCart|useCart", all_text, re.IGNORECASE):
            add(primary, "feature-cart-missing", "用户明确要求购物车/加购功能，但生成代码中没有购物车入口与状态")

    if _request_wants(user_request, _FEATURE_PATTERNS["modal"]):
        if not re.search(r"Modal|Dialog|弹窗|弹框|showDialog|isModalOpen|fixed\s+inset-0", all_text, re.IGNORECASE):
            add(primary, "feature-modal-missing", "用户明确要求弹窗/对话框，但生成代码中没有可打开关闭的弹窗实现")

    if _request_wants(user_request, _FEATURE_PATTERNS["pagination"]):
        if not re.search(r"pageSize|currentPage|pagination|totalPages|分页", all_text, re.IGNORECASE):
            add(primary, "feature-pagination-missing", "用户明确要求分页/翻页，但生成代码中没有分页状态与切换控件")

    return issues


def audit_generated_app(files: dict[str, str], user_request: str = "") -> dict[str, Any]:
    """汇总审计: 组件接口契约 + 显式功能需求

    返回 {ok, issues, targets}; targets 是按修复优先级排序的受影响文件。
    """
    contract_issues, usages_by_file = audit_component_usages(files)
    feature_issues = audit_explicit_features(files, user_request, usages_by_file)
    issues: list[dict] = []
    seen: set[tuple[str, str]] = set()
    # 功能问题优先排在前面，其次才是页面接口错配
    for issue in [*feature_issues, *contract_issues]:
        key = (str(issue.get("file")), str(issue.get("message")))
        if key in seen:
            continue
        seen.add(key)
        issues.append(issue)

    file_scores: dict[str, int] = {}
    for issue in issues:
        file = issue.get("file")
        if not file:
            continue
        # 轮播等功能问题所在文件优先修复
        weight = 2 if str(issue.get("kind", "")).startswith("feature-") else 1
        file_scores[file] = file_scores.get(file, 0) + weight
    targets = [
        file for file in sorted(file_scores, key=lambda f: (-file_scores[f], f))
        if file in files
    ]
    return {
        "ok": not issues,
        "issues": issues,
        "targets": targets,
        "usageCount": sum(len(v) for v in usages_by_file.values()),
    }


# ==================== 修复提示词 ====================

FEATURE_REPAIR_SYSTEM_PROMPT = """你是 Vue 3 + TypeScript + Tailwind CSS 工程的页面组装与功能修复专家。
用户原始需求已经生成了整套组件/页面代码，但页面组装把组件接口接错了，或用户明确要求的功能没有真正展示。
你的任务是根据真实组件接口表与问题清单，交付修复后的完整文件内容。

硬性要求:
1. 先读【组件真实接口表】。页面传给组件的 prop 名必须与表中 Props 完全一致（模板可用 kebab-case，如 activeIndex 可写 :active-index），
   监听事件必须使用表中真实 Emits 名称（如 slideChange 写 @slide-change 或 @slideChange）。禁止使用表中不存在的 prop / event 名。
2. 必填 Props 必须传入，且类型/字段结构与声明一致。组件需要数据模型数组（如 Banner[]、Category[]、Product[]）时:
   - 优先使用输入中真实存在的 Composable；
   - 没有对应 Composable 时，从【可用数据源】的 /src/data/*.ts 导入真实 mock 导出（导入名逐字一致，带 .ts 扩展名）；
   - 禁止自己用 computed 造字段不全的简化数组（如组件要 Banner[] / Category[]，不能造只有 id/title/name 的对象数组），
     禁止传空数组、null 或未填充的 ref([]) 让轮播/列表显示空态。
3. 用户原始需求里明确点名的功能必须真正落地并渲染: 轮播必须把完整非空数据传给轮播组件，使组件内部能渲染出多张 slides，
   并正确监听 slideChange / select 等真实事件；不能只 import 组件不用，也不能用静态占位替代。
4. 只修复问题清单和相关页面/组件，保留原有布局、文案、样式风格、其他正常组件与路由；不要擅自添加全站 Header/Footer/Sidebar；
   不要修改没有问题的组件 API（如果组件自身缺功能，可补全实现但保持已声明 Props/Emits 名称兼容）。
5. Vue 模板表达式只能是纯 JavaScript: 禁止 `as 类型`、非空断言 `!`、类型注解。
6. 导入全部使用相对路径且带明确扩展名 (.vue / .ts)，禁止 `@/` 别名；必须显式 import 所有用到的依赖；禁止任何注释。
7. 禁止臆造上下文不存在的文件、导出名、字段名；拿不准就沿用现有组件与数据源的真实接口。
8. 只输出修复后的完整文件本身，禁止 markdown 代码围栏、禁止解释文字、禁止省略“其余不变”。"""


def _contract_table_for_files(files: dict[str, str]) -> str:
    comps = [
        {"path": path, "content": code}
        for path, code in sorted(files.items())
        if path.startswith("/src/components/") and path.endswith(".vue")
    ]
    return build_component_contract_table(comps, None)


def _data_context_for_repair(files: dict[str, str]) -> str:
    blocks: list[str] = []
    mock_paths = sorted(p for p in files if p.startswith("/src/data/") and p.endswith(".ts"))
    if mock_paths:
        lines = ["[Mock 数据导出 (导入时使用真实导出名)]"]
        budget = 5000
        for path in mock_paths:
            code = files[path].strip()
            lines.append(f"- {path}: " + "、".join(name for name, _ in _export_entries([{"path": path, "content": code}])[0][1]))
            if budget > 0:
                snippet = code[:1400]
                lines.append(snippet)
                budget -= len(snippet)
        blocks.append("\n".join(lines))

    type_paths = sorted(p for p in files if p.startswith("/src/types/") and p.endswith(".ts"))
    if type_paths:
        lines = ["[类型定义]"]
        budget = 5000
        for path in type_paths:
            code = files[path].strip()
            snippet = code[:1200]
            lines.append(f"### {path}\n{snippet}")
            budget -= len(snippet)
            if budget <= 0:
                break
        blocks.append("\n".join(lines))

    hook_paths = sorted(p for p in files if p.startswith("/src/composables/") and p.endswith(".ts"))
    if hook_paths:
        lines = ["[可用 Composables]"]
        budget = 7000
        for path in hook_paths:
            code = files[path].strip()
            exports = _export_entries([{"path": path, "content": code}])[0][1]
            lines.append(f"### {path} (exports: {', '.join(n for n, _ in exports)})")
            if budget > 0:
                snippet = code[:3000]
                lines.append(snippet)
                budget -= len(snippet)
        blocks.append("\n".join(lines))

    return "\n\n".join(blocks) or "无可用数据源"


def build_requirement_repair_prompt(
    path: str,
    content: str,
    user_request: str,
    file_issues: list[dict],
    files: dict[str, str],
) -> str:
    issue_lines = "\n".join(f"- [{i.get('kind')}] {i.get('message')}" for i in file_issues)
    contracts = _contract_table_for_files(files)
    data_context = _data_context_for_repair(files)
    return f"""【用户原始需求】
{user_request or '按现有页面描述完整实现功能'}

【需要修复的文件】{path}

【问题清单 (必须逐项解决)】
{issue_lines}

【组件真实接口表 (来自真实生成的组件代码，Props/Emits 名称与类型必须严格按此组装)】
{contracts}

【可用数据源 (真实导出)】
{data_context}

【当前文件完整代码】
{content}

请输出修复后的完整文件内容（只输出代码本身，不要 markdown 围栏和解释）。"""