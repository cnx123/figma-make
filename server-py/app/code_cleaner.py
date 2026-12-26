"""生成代码的确定性去重与结构整理

大模型偶尔会把同一段代码写两遍 (重复 import、重复路由、连续重复的模板片段、
整段函数写两次), 这里用纯规则压掉完全重复的部分, 不改动有效内容。

只处理「完全一致」的重复: 不做模糊合并, 避免把相似但不同的布局揉坏。
"""
from __future__ import annotations

import re
from collections import Counter

_IMPORT_LINE_RE = re.compile(r"^\s*import\s.+?from\s+['\"][^'\"]+['\"];?\s*$")
_ROUTE_PATH_RE = re.compile(r"path:\s*['\"]([^'\"]+)['\"]")


def _dedupe_imports(lines: list[str], notes: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for line in lines:
        stripped = line.strip()
        if _IMPORT_LINE_RE.match(line):
            key = re.sub(r"\s+", " ", stripped)
            if key in seen:
                notes.append(f"删除重复导入: {stripped[:60]}")
                continue
            seen.add(key)
        result.append(line)
    return result


def _collapse_identical_runs(lines: list[str], notes: list[str]) -> list[str]:
    """把连续重复的非空行压成一个 (模型重复输出时的典型现象)"""
    result: list[str] = []
    previous = None
    repeat = 0
    for line in lines:
        if line.strip() and line == previous:
            repeat += 1
            if repeat >= 2:
                continue
        else:
            repeat = 0
        result.append(line)
        previous = line
    dropped = len(lines) - len(result)
    if dropped:
        notes.append(f"折叠连续重复行 {dropped} 行")
    return result


def _collapse_repeated_blocks(lines: list[str], notes: list[str], min_size: int = 3) -> list[str]:
    """把同一段 (>=3 行) 紧挨着写两遍的情况压成一遍"""
    changed = True
    while changed:
        changed = False
        total = len(lines)
        for start in range(total):
            for size in range(min_size, (total - start) // 2 + 1):
                first = lines[start:start + size]
                second = lines[start + size:start + size * 2]
                if first == second and any(line.strip() for line in first):
                    del lines[start + size:start + size * 2]
                    notes.append(f"删除重复代码块 {size} 行 (第 {start + 1} 行起)")
                    changed = True
                    break
            if changed:
                break
    return lines


_ARRAY_DECL_RE = re.compile(
    r"^\s*(?:export\s+)?const\s+(\w*(?:nav|menu|column|tab|stat|metric|list)\w*)\s*"
    r"(?::[^=]+)?=\s*\[\s*$",
    re.IGNORECASE,
)


def _dedupe_named_arrays(lines: list[str], notes: list[str]) -> list[str]:
    """导航/列配置等数组里完全相同的元素只留一份 (模型常把菜单项写两遍)"""
    result: list[str] = []
    index = 0
    while index < len(lines):
        result.append(lines[index])
        match = _ARRAY_DECL_RE.match(lines[index])
        if not match:
            index += 1
            continue
        name = match.group(1)
        index += 1
        seen: set[str] = set()
        while index < len(lines) and not re.match(r"^\s*\];?\s*$", lines[index]):
            line = lines[index]
            stripped = line.strip().rstrip(",")
            if stripped and stripped not in ("{", "}", "[", "]"):
                if stripped in seen:
                    notes.append(f"删除 {name} 中重复条目: {stripped[:40]}")
                    index += 1
                    continue
                seen.add(stripped)
            result.append(line)
            index += 1
        if index < len(lines):
            result.append(lines[index])  # 收尾的 ];
            index += 1
    return result


def _dedupe_routes(lines: list[str], notes: list[str]) -> list[str]:
    """router.ts: 同一 path 只保留第一条路由"""
    seen: set[str] = set()
    result: list[str] = []
    for line in lines:
        match = _ROUTE_PATH_RE.search(line)
        if match and "component:" in line:
            path = match.group(1)
            if path in seen:
                notes.append(f"删除重复路由: {path}")
                continue
            seen.add(path)
        result.append(line)
    return result


_SHELL_COMPONENTS = {
    "SideNav", "Sidebar", "SideBar", "TopBar", "AppHeader", "AppSidebar",
    "NavBar", "Header", "Footer", "AppFooter",
}


def _dedupe_component_blocks(lines: list[str], notes: list[str]) -> list[str]:
    """公共壳层组件 (SideNav / TopBar 等) 重复出现时只保留第一处;
    列表项里的 MetricCard / Badge 之类重复是正常的, 不动"""
    tag_re = re.compile(r"^\s*<([A-Z][A-Za-z0-9]*)\b[^>]*/?>\s*$")
    counts: Counter[str] = Counter()
    result: list[str] = []
    for line in lines:
        match = tag_re.match(line)
        if match and match.group(1) in _SHELL_COMPONENTS:
            name = match.group(1)
            counts[name] += 1
            if counts[name] > 1:
                notes.append(f"删除重复布局组件: <{name}>")
                continue
        result.append(line)
    return result


def clean_file(path: str, content: str) -> tuple[str, list[str]]:
    if not content:
        return content, []
    notes: list[str] = []
    lines = content.splitlines()
    lines = _dedupe_imports(lines, notes)
    lines = _collapse_identical_runs(lines, notes)
    if len(lines) <= 1200:  # 太大的文件跳过块级比较, 避免耗时
        lines = _collapse_repeated_blocks(lines, notes)
    lines = _dedupe_named_arrays(lines, notes)
    if path.endswith("router.ts"):
        lines = _dedupe_routes(lines, notes)
    if path.startswith("/src/pages/"):
        lines = _dedupe_component_blocks(lines, notes)
    cleaned = "\n".join(lines)
    if path.endswith(".vue"):
        cleaned, ts_notes = sanitize_vue_template(cleaned)
        notes.extend(ts_notes)
    if content.endswith("\n"):
        cleaned += "\n"
    return cleaned, notes


def clean_files(files: dict[str, str], keep_chrome: bool = False) -> tuple[dict[str, str], dict[str, list[str]]]:
    report: dict[str, list[str]] = {}
    cleaned: dict[str, str] = {}
    for path, content in files.items():
        if path.endswith((".vue", ".ts")):
            new_content, notes = clean_file(path, content)
            if notes:
                report[path] = notes
                logger_note(path, notes)
            cleaned[path] = new_content
        else:
            cleaned[path] = content
    if not keep_chrome:
        cleaned, chrome_notes = strip_default_chrome(cleaned)
        for path, notes in chrome_notes.items():
            report.setdefault(path, []).extend(notes)
            logger_note(path, notes)
    return cleaned, report


_TAG_START_RE_TEMPLATE = r"<{tag}\b[^>]*>"


def _strip_balanced_tag(text: str, tag: str) -> tuple[str, int]:
    """删除所有 <tag ...>...</tag> 块 (支持嵌套同名标签), 返回 (新文本, 删除数)"""
    pattern = re.compile(_TAG_START_RE_TEMPLATE.format(tag=tag), re.IGNORECASE)
    any_tag = re.compile(rf"</?{tag}\b[^>]*>", re.IGNORECASE)
    removed = 0
    while True:
        match = pattern.search(text)
        if not match:
            break
        depth = 0
        end = None
        for tag_match in any_tag.finditer(text, match.start()):
            closing = tag_match.group(0).startswith("</")
            depth += -1 if closing else 1
            if depth == 0:
                end = tag_match.end()
                break
        if end is None:  # 标签不闭合, 不冒险动它
            break
        text = text[:match.start()] + text[end:]
        removed += 1
    return text, removed


def trim_single_page_chrome(files: dict[str, str]) -> tuple[dict[str, str], dict[str, list[str]]]:
    """保留旧接口: 只裁剪带 RouterLink 的单页 Layout 头部/页脚"""
    pages = [p for p in files if p.startswith("/src/pages/") and p.endswith(".vue")]
    if len(pages) != 1:
        return files, {}

    notes: dict[str, list[str]] = {}
    result = dict(files)
    for path, content in files.items():
        if not (path.startswith("/src/layouts/") and path.endswith(".vue")):
            continue
        if "RouterLink" not in content or "<RouterView" not in content:
            continue
        updated = content
        removed_tags: list[str] = []
        for tag in ("header", "footer"):
            updated, removed = _strip_balanced_tag(updated, tag)
            if removed:
                removed_tags.append(tag)
        if removed_tags:
            result[path] = updated
            notes[path] = [f"单页应用移除重复的全局 {', '.join(removed_tags)}"]
    return result, notes


_CHROME_STEM_RE = re.compile(
    r"(?:Navbar|NavBar|Navigation|Topbar|TopBar|Header|Sidebar|SideBar|SideNav|Sidenav|Footer|AppShell)$",
    re.IGNORECASE,
)
# 页面内的标题/卡片头不是全局壳层, 不能误删
_LOCAL_HEADER_STEM_RE = re.compile(
    r"(?:Page|Card|Section|Table|Panel|Modal|Dialog|Column|List|Item|Content|Block|Hero)Header$",
    re.IGNORECASE,
)
_HEADER_STEM_RE = re.compile(
    r"(?:Header|Navbar|NavBar|Topbar|TopBar|Navigation)$",
    re.IGNORECASE,
)


def _is_global_header_name(name: str) -> bool:
    return bool(_HEADER_STEM_RE.search(name)) and not bool(_LOCAL_HEADER_STEM_RE.search(name))


def _is_chrome_component(path: str, content: str) -> bool:
    """判断是否是自动生成的壳层组件 (Navbar/Header/Sidebar/Footer 等)

    模型有时用 <div class="header"> 而不是 <header> 实现顶栏, 因此按组件命名判断,
    但排除 PageHeader/CardHeader/SectionHeader 这类页面内标题头。
    """
    if not (path.startswith("/src/components/") and path.endswith(".vue")):
        return False
    stem = path.rsplit("/", 1)[-1][:-4]
    if _LOCAL_HEADER_STEM_RE.search(stem):
        return False
    if not _CHROME_STEM_RE.search(stem):
        return False
    return "<template" in content.lower()


def _imported_components(content: str) -> set[str]:
    """提取 .vue 文件从相对路径导入的本地组件名"""
    names: set[str] = set()
    for match in re.finditer(
        r"import\s+([A-Z][A-Za-z0-9]*)\s+from\s+['\"](\.\.?/[^'\"]+\.vue)['\"]",
        content,
    ):
        names.add(match.group(1))
    return names


def _has_header_chrome(content: str) -> bool:
    """文件是否渲染了全局头部 (<header> 或 Header/Navbar/TopBar 组件)"""
    if re.search(r"<header\b", content, re.IGNORECASE):
        return True
    for name in _imported_components(content):
        if _is_global_header_name(name):
            return True
    for match in re.finditer(r"<([A-Z][A-Za-z0-9]*)\b", content):
        if _is_global_header_name(match.group(1)):
            return True
    return False


def _template_span(content: str) -> tuple[int, int] | None:
    open_match = re.search(r"<template\b[^>]*>", content, re.IGNORECASE)
    close_index = content.lower().rfind("</template>")
    if not open_match or close_index <= open_match.end():
        return None
    return open_match.end(), close_index


def _find_balanced_ranges(text: str, tag: str) -> list[tuple[int, int]]:
    """返回所有 <tag ...>...</tag> 的区间 (支持同名嵌套)"""
    ranges: list[tuple[int, int]] = []
    open_re = re.compile(rf"<{tag}\b[^>]*>", re.IGNORECASE)
    token_re = re.compile(rf"</?{tag}\b[^>]*>", re.IGNORECASE)
    pos = 0
    while True:
        match = open_re.search(text, pos)
        if not match:
            break
        depth = 0
        end = None
        for token in token_re.finditer(text, match.start()):
            closing = token.group(0).startswith("</")
            depth += -1 if closing else 1
            if depth == 0:
                end = token.end()
                break
        if end is None:
            break
        ranges.append((match.start(), end))
        pos = end
    return ranges


def _remove_ranges(text: str, ranges: list[tuple[int, int]]) -> str:
    for start, end in sorted(ranges, key=lambda r: r[0], reverse=True):
        text = text[:start] + text[end:]
    return text


def _header_component_ranges(template: str) -> list[tuple[int, int]]:
    """模板中顶层 Header/Navbar/TopBar 组件标签的使用区间"""
    ranges: list[tuple[int, int]] = []
    tag_re = re.compile(rf"<([A-Z][A-Za-z0-9]*)\b", re.IGNORECASE)
    pos = 0
    while True:
        match = tag_re.search(template, pos)
        if not match:
            break
        name = match.group(1)
        if not _is_global_header_name(name):
            pos = match.end()
            continue
        safe = re.escape(name)
        self_close = re.compile(rf"<{safe}\b[^>]*/>", re.DOTALL).search(template, match.start())
        pair = re.compile(rf"<{safe}\b[^>]*>[\s\S]*?</{safe}>").search(template, match.start())
        candidates = [m for m in (self_close, pair) if m and m.start() == match.start()]
        if not candidates:
            pos = match.end()
            continue
        chosen = min(candidates, key=lambda m: m.end())
        ranges.append((chosen.start(), chosen.end()))
        pos = chosen.end()
    return ranges


def _strip_unused_header_imports(content: str) -> str:
    """去掉已不再使用的 Header/Navbar/TopBar 组件 import"""
    names = {name for name in _imported_components(content) if _is_global_header_name(name)}
    updated = content
    for name in names:
        if re.search(rf"<{re.escape(name)}\b", updated):
            continue
        updated = re.sub(
            rf"^\s*import\s+{re.escape(name)}\s+from\s+['\"][^'\"]+['\"]\s*;?\s*$",
            "",
            updated,
            flags=re.MULTILINE,
        )
    if names:
        updated = re.sub(r"\n\s*\n(?:\s*\n)+", "\n\n", updated)
    return updated


def dedupe_duplicate_headers(files: dict[str, str]) -> tuple[dict[str, str], dict[str, list[str]]]:
    """确定性去除重复的全局头部: 同一页面/Layout 只保留一个头部, Layout 有头部时页面不再重复渲染"""
    notes: dict[str, list[str]] = {}
    result = dict(files)

    layout_headers: set[str] = set()
    for path, content in files.items():
        if path.startswith("/src/layouts/") and path.endswith(".vue") and _has_header_chrome(content):
            layout_headers.add(path)

    for path, content in files.items():
        if not (path.endswith(".vue") and (path.startswith("/src/pages/") or path.startswith("/src/layouts/"))):
            continue
        updated = content
        removed: list[str] = []

        # 1) Layout 已有全局头部: 页面内的 <header> 和 Header/Navbar/TopBar 组件都是重复的
        if layout_headers and path.startswith("/src/pages/"):
            span = _template_span(updated)
            if span:
                start, end = span
                template = updated[start:end]
                header_ranges = _find_balanced_ranges(template, "header")
                if header_ranges:
                    template = _remove_ranges(template, header_ranges)
                    removed.append(f"<header>×{len(header_ranges)}")
                comp_ranges = _header_component_ranges(template)
                if comp_ranges:
                    template = _remove_ranges(template, comp_ranges)
                    removed.append(f"头部组件×{len(comp_ranges)}")
                updated = updated[:start] + template + updated[end:]
            # 清理页面里已删除的头部组件 import (只清理头部组件名)
            updated = _strip_unused_header_imports(updated)

        # 2) 单个文件内存在多个头部 (如 <header> + <Header/> 并列): 只保留第一个
        span = _template_span(updated)
        if span:
            start, end = span
            template = updated[start:end]
            html_ranges = _find_balanced_ranges(template, "header")
            comp_ranges = [
                r for r in _header_component_ranges(template)
                if not any(hs <= r[0] < he for hs, he in html_ranges)
            ]
            units = sorted(html_ranges + comp_ranges, key=lambda r: r[0])
            if len(units) > 1:
                extra = units[1:]
                template = _remove_ranges(template, extra)
                removed.append(f"重复头部×{len(extra)}")
                updated = updated[:start] + template + updated[end:]
                updated = _strip_unused_header_imports(updated)

        if removed:
            result[path] = updated
            notes.setdefault(path, []).append("去除重复头部: " + ", ".join(removed))
    return result, notes


def _remove_chrome_usage(content: str, names: set[str]) -> str:
    if not names:
        return content
    lines = content.splitlines()
    kept: list[str] = []
    for line in lines:
        if re.match(r"^\s*import\s+.+?from\s+['\"][^'\"]+['\"]\s*;?\s*$", line):
            spec_match = re.search(r"from\s+['\"]([^'\"]+)['\"]", line)
            spec = spec_match.group(1) if spec_match else ""
            stem = spec.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            if stem in names:
                continue
        kept.append(line)
    updated = "\n".join(kept)
    for name in names:
        safe = re.escape(name)
        updated = re.sub(rf"\s*<{safe}\b[^>]*/>\s*", "\n", updated)
        updated = re.sub(
            rf"\s*<{safe}\b[^>]*>[\s\S]*?</{safe}>\s*", "\n", updated
        )
    updated = re.sub(r"\n\s*\n(?:\s*\n)+", "\n\n", updated)
    if content.endswith("\n") and not updated.endswith("\n"):
        updated += "\n"
    return updated


def strip_default_chrome(files: dict[str, str]) -> tuple[dict[str, str], dict[str, list[str]]]:
    """默认去掉自动生成的头部/导航/侧边栏/页脚壳层

    原因: 规划与布局提示词会让模型默认规划 SiteNavbar/ListNavbar/DetailNavbar
    以及 Layout 里的 header/footer, 单页/多页项目都会出现重复头部。
    这里确定性清理: 删除壳层组件文件、移除页面/Layout 对它们的引用,
    并把 Layout 中的 header/footer/aside/nav 壳层块裁掉, 只保留内容容器。
    用户明确要求导航壳层或设计稿还原时 (keep_chrome=True) 不会调用本函数。
    """
    notes: dict[str, list[str]] = {}
    chrome_names: set[str] = set()
    chrome_paths: set[str] = set()
    for path, content in files.items():
        if _is_chrome_component(path, content):
            chrome_names.add(path.rsplit("/", 1)[-1][:-4])
            chrome_paths.add(path)

    result: dict[str, str] = {}
    for path, content in files.items():
        if path in chrome_paths:
            notes[path] = ["移除自动生成的头部/导航壳层组件"]
            continue
        updated = content
        if chrome_names:
            if path.endswith((".vue", ".ts")):
                updated = _remove_chrome_usage(updated, chrome_names)
        if path.startswith("/src/layouts/") and path.endswith(".vue"):
            removed_tags: list[str] = []
            for tag in ("header", "footer", "aside", "nav"):
                updated, removed = _strip_balanced_tag(updated, tag)
                if removed:
                    removed_tags.append(tag)
            if removed_tags:
                if "<main" in updated and "w-full" not in (re.search(r"<main\b[^>]*>", updated) or [""])[0]:
                    updated = re.sub(r"<main(\s+class=\")", r'<main\1w-full ', updated, count=1)
                if "RouterLink" in updated and "<RouterLink" not in updated:
                    updated = re.sub(
                        r"import\s*\{([^}]*)\}\s*from\s*['\"]vue-router['\"];?",
                        lambda m: "import { " + ", ".join(
                            part.strip() for part in m.group(1).split(",")
                            if part.strip() and part.strip() != "RouterLink"
                        ) + " } from 'vue-router';",
                        updated,
                        count=1,
                    )
                updated = re.sub(r"\n\s*\n(?:\s*\n)+", "\n\n", updated)
                notes.setdefault(path, []).extend(
                    [f"移除 Layout 中自动生成的全局 {', '.join(removed_tags)}"]
                )
        result[path] = updated
    return result, notes


def logger_note(path: str, notes: list[str]) -> None:
    import logging

    logging.getLogger("server.clean").info("[Clean] %s: %s", path, "; ".join(notes[:3]))


# ---------------------------------------------------------------------------
# 模板表达式 TS 语法清理
# 沙箱预览 (Sandpack 内置的 Vue 模板编译器) 只按纯 JavaScript 解析
# <template> 里的 {{ }} / :prop / @event 表达式, 出现 `(... as HTMLImageElement)`、
# 非空断言 `!` 这类 TS 语法会直接报 VueCompilerError, 而本地 vite build (Vue 3.5 + ts)
# 能通过, 所以运行检查发现不了。这里在 postProcess 阶段确定性地把它们剥掉。
# ---------------------------------------------------------------------------
_STRING_LITERAL_RE = re.compile(
    r"('(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`(?:\\.|[^`\\])*`)"
)
_TS_CAST_RE = re.compile(
    r"\s+as\s+(?:const\b|(?:readonly\s+)?"
    r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*"
    r"(?:<[^<>()]*>)?(?:\[\])?"
    r"(?:\s*[|&]\s*[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*"
    r"(?:<[^<>()]*>)?(?:\[\])?)*)"
)
_TS_NON_NULL_RE = re.compile(r"(?<=[\w$)\]])\s*!(?=\s*[.\[),;?]|\s*$)")
_TEMPLATE_OPEN_RE = re.compile(r"<template\b[^>]*>", re.IGNORECASE)
_DIRECTIVE_VALUE_RE = re.compile(
    r"(\s(?:[:@#][\w.:\-\[\]]+|v-[\w.:\-\[\]]+))\s*=\s*(?:\"([^\"]*)\"|'([^']*)')"
)
_MUSTACHE_RE = re.compile(r"\{\{([\s\S]*?)\}\}")


def _strip_ts_in_expr(expr: str) -> tuple[str, int]:
    """移除一段模板表达式里的 TS 语法 (跳过字符串字面量), 返回 (新表达式, 改动数)"""
    if not expr or (" as " not in expr and "!" not in expr):
        return expr, 0
    parts = _STRING_LITERAL_RE.split(expr)
    changed = 0
    # 偶数下标是引号外的代码片段, 奇数下标是字符串字面量
    for index in range(0, len(parts), 2):
        segment = parts[index]
        segment, removed_casts = _TS_CAST_RE.subn("", segment)
        segment, removed_bangs = _TS_NON_NULL_RE.subn("", segment)
        parts[index] = segment
        changed += removed_casts + removed_bangs
    if not changed:
        return expr, 0
    return "".join(parts), changed


def sanitize_vue_template(content: str) -> tuple[str, list[str]]:
    """把 .vue 的 <template> 表达式改写为纯 JS (剥掉 `as 类型` 与非空断言 `!`)。

    只处理动态指令值 (: @ # v-) 与 {{ }} 插值, 不触碰 <script>。
    """
    if not content or "<template" not in content:
        return content, []
    open_match = _TEMPLATE_OPEN_RE.search(content)
    close_index = content.rfind("</template>")
    if not open_match or close_index <= open_match.end():
        return content, []

    start, end = open_match.end(), close_index
    template = content[start:end]
    total = 0

    def replace_directive(match: re.Match) -> str:
        nonlocal total
        attr_name = match.group(1)
        double_quoted, single_quoted = match.group(2), match.group(3)
        raw = double_quoted if double_quoted is not None else single_quoted
        new_raw, changed = _strip_ts_in_expr(raw)
        if not changed:
            return match.group(0)
        total += changed
        quote = '"' if double_quoted is not None else "'"
        return f"{attr_name}={quote}{new_raw}{quote}"

    def replace_mustache(match: re.Match) -> str:
        nonlocal total
        new_inner, changed = _strip_ts_in_expr(match.group(1))
        if not changed:
            return match.group(0)
        total += changed
        return "{{" + new_inner + "}}"

    template = _DIRECTIVE_VALUE_RE.sub(replace_directive, template)
    template = _MUSTACHE_RE.sub(replace_mustache, template)
    if not total:
        return content, []
    updated = content[:start] + template + content[end:]
    return updated, [f"移除模板表达式中的 TypeScript 语法 {total} 处"]


def ensure_app_error_recovery(files: dict[str, str]) -> tuple[dict[str, str], dict[str, list[str]]]:
    """把模板旧版「永久锁死」的错误边界升级为可自动恢复版本。

    旧版 App.vue 捕获到页面瞬时错误后只会设置 hasError=true，后续热更新/路由切换都不会清除，
    导致代码已经修好、修改自测也通过，预览仍一直停在“应用遇到了问题”。
    只替换具备旧模板特征且尚未包含自动恢复逻辑的 App.vue，不改用户自定义 App.vue。
    """
    app_path = "/src/App.vue"
    content = files.get(app_path)
    if not content:
        return files, {}
    if "应用遇到了问题" not in content or "onErrorCaptured" not in content:
        return files, {}
    # 新版模板用纯 Vue 定时自动重试，不使用 import.meta（Sandpack 浏览器编译器不支持）
    if "AUTO_RETRY_LIMIT" in content and "import.meta" not in content:
        return files, {}
    try:
        from .config import TEMPLATE_DIR

        template_app = (TEMPLATE_DIR / "src" / "App.vue").read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001
        return files, {}
    if "AUTO_RETRY_LIMIT" not in template_app or "import.meta" in template_app:
        return files, {}
    updated = dict(files)
    updated[app_path] = template_app
    return updated, {app_path: ["升级错误边界：自动重试 + 路由切换恢复，兼容浏览器内编译"]}


def layout_warnings(files: dict[str, str]) -> list[str]:
    """布局一致性提醒: 页面是否漏挂公共壳层 (SideNav / TopBar)"""
    warnings: list[str] = []
    shell = [
        name for name in ("SideNav", "TopBar")
        if f"/src/components/{name}.vue" in files
    ]
    if not shell:
        return warnings
    for path, content in files.items():
        if not path.startswith("/src/pages/") or not path.endswith(".vue"):
            continue
        missing = [name for name in shell if f"<{name}" not in content]
        if missing:
            warnings.append(f"{path} 未使用公共布局组件: {', '.join(missing)}")
    return warnings
