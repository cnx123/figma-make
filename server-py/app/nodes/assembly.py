"""应用组装节点: appGen(router.ts) / assemble / postProcess"""
import json
import logging
import posixpath
import re
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage

from ..code_cleaner import (
    clean_files,
    dedupe_duplicate_headers,
    ensure_app_error_recovery,
    layout_warnings,
)
from ..config import TEMPLATE_DIR
from ..dependency_builder import build_package_json, read_template_package_json, scan_dependencies
from ..llm import get_structured_model
from ..mock_utils import try_execute_mock
from ..normalizer import (
    normalize_code_file,
    normalize_file_map,
    normalize_file_path,
    normalize_llm_result,
    strip_markdown_fences,
)
from ..prompts.assembly import APP_GEN_SYSTEM_PROMPT
from ..requirement_audit import format_acceptance_criteria, state_user_request
from ..retry import with_retry
from ..schemas import AppGen

logger = logging.getLogger("server.assembly")


async def app_gen_node(state: dict) -> dict:
    mock = await try_execute_mock(state, "appGenNode", "appResult.json", "app")
    if mock:
        return mock
    if state.get("skipGeneration"):
        return {"app": None}

    layouts = state.get("layouts") or {}
    pages_code = state.get("pagesCode") or []

    route_structure = layouts.get("routeStructure") or {}
    route_info = "\n".join(
        f"- {layout}: {', '.join(pages)}" for layout, pages in route_structure.items()
    ) or "无 Layout，直接注册页面路由"

    layout_paths = "\n".join(f"- {l.get('path')}" for l in layouts.get("layoutsCode") or []) or "无"
    page_paths = "\n".join(f"- {p.get('path')}" for p in pages_code) or "无"
    criteria_text = format_acceptance_criteria(
        (state.get("analysis") or {}).get("acceptanceCriteria")
    )

    human_prompt = f"""
请生成应用路由入口文件 /src/router.ts。

【用户原始需求 (所有被点名的页面/玩法入口都必须注册到路由，不能遗漏)】
{state_user_request(state) or '无'}

【验收标准 (acceptanceCriteria)】
{criteria_text}

【路由结构 (Layout -> Pages)】
{route_info}

【Layout 文件路径】
{layout_paths}

【Page 文件路径】
{page_paths}

【要求】
1. createWebHashHistory (强制) + createRouter，export default router
2. 嵌套路由: Layout 父路由 + children 子页面，首页 path: ''
3. 动态路由 [id] 转换为 :id；静态路由在动态路由之前
4. catch-all 兜底: {{ path: '/:pathMatch(.*)*', redirect: '/' }}
5. 导入带 .vue 扩展名，相对路径 (./layouts/ ./pages/)，Layout 在 Pages 之前
6. 禁止注释，path 固定为 "/src/router.ts"
"""
    logger.info("--- App (router.ts) Generation Start ---")
    model = get_structured_model(AppGen)
    try:
        result = await with_retry(
            model,
            [SystemMessage(content=APP_GEN_SYSTEM_PROMPT), HumanMessage(content=human_prompt)],
        )
        normalized = normalize_llm_result(result.model_dump())
        logger.info("Generated router.ts (%d chars).", len(normalized.get("content", "")))
        return {"app": normalized}
    except Exception as error:  # noqa: BLE001
        logger.error("AppGenNode: Failed to generate router: %s", error)
        return {"app": None}


def _collect_files(state: dict) -> list[dict]:
    files: list[dict] = []
    files.extend((state.get("types") or {}).get("files") or [])
    files.extend((state.get("utils") or {}).get("files") or [])
    files.extend((state.get("mockData") or {}).get("files") or [])
    files.extend((state.get("service") or {}).get("files") or [])
    files.extend((state.get("hooks") or {}).get("files") or [])
    files.extend(state.get("componentsCode") or [])
    files.extend(state.get("pagesCode") or [])
    files.extend((state.get("layouts") or {}).get("layoutsCode") or [])
    if state.get("styles"):
        files.append(state["styles"])
    if state.get("app"):
        files.append(state["app"])
    return files


def _read_template_files() -> dict[str, str]:
    """读取 templates/vue3-ts 全部文件 (package.json 除外, 由依赖构建器生成)"""
    template_files: dict[str, str] = {}
    base = Path(TEMPLATE_DIR)
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        rel = "/" + path.relative_to(base).as_posix()
        if rel == "/package.json":
            continue
        template_files[rel] = path.read_text(encoding="utf-8")
    return template_files


async def assemble_node(state: dict) -> dict:
    """组装所有代码为 Sandpack files, 并程序化扫描 import 补全依赖"""
    logger.info("--- Assembly Start ---")
    all_files = _collect_files(state)

    # 1. 扫描 import -> 合并模板依赖 (原 dependencyNode 已删除, 这里按真实 import 扫描补全)
    scanned = scan_dependencies(all_files)
    template_pkg = read_template_package_json()
    final_pkg, added = build_package_json(scanned, template_pkg)
    logger.info("[Assembly] Scanned %d imports, added %d new deps: %s",
                len(scanned), len(added), ", ".join(added) or "(none)")

    # 2. 转换为 { path: content }; 路径统一规范为以 / 开头 (防止 src/lib/utils.ts 与 import 解析不一致)
    raw_files: dict[str, str] = {}
    for f in all_files:
        path = normalize_file_path(f.get("path"))
        content = f.get("content") or f.get("code")
        if path and content is not None:
            raw_files[path] = content
    files: dict[str, str] = normalize_file_map(raw_files)

    # 3. package.json
    files["/package.json"] = json.dumps(final_pkg, ensure_ascii=False, indent=2)

    # 4. 模板文件 (生成的覆盖模板)
    template_files = _read_template_files()
    for path, content in template_files.items():
        files.setdefault(path, content)

    # 5. 生成成功后移除默认欢迎页 (避免残留无用文件)
    if state.get("app") and "/src/pages/Welcome.vue" in files:
        del files["/src/pages/Welcome.vue"]

    stats = {
        "totalFiles": len(files),
        "dependencyReport": {
            "scannedImports": len(scanned),
            "addedPackages": added,
            "totalDependencies": len(final_pkg.get("dependencies") or {}),
        },
        "categories": {
            "types": len((state.get("types") or {}).get("files") or []),
            "utils": len((state.get("utils") or {}).get("files") or []),
            "mockData": len((state.get("mockData") or {}).get("files") or []),
            "services": len((state.get("service") or {}).get("files") or []),
            "composables": len((state.get("hooks") or {}).get("files") or []),
            "components": len(state.get("componentsCode") or []),
            "pages": len(state.get("pagesCode") or []),
            "layouts": len((state.get("layouts") or {}).get("layoutsCode") or []),
            "styles": 1 if state.get("styles") else 0,
            "router": 1 if state.get("app") else 0,
            "config": 1,
        },
    }
    logger.info("--- Assembly Complete: %d files ---", stats["totalFiles"])
    return {"files": {"files": files, "stats": stats}}


_EXPORT_RE = re.compile(r"export\s+(?:async\s+)?(?:function|const|let|class)\s+([A-Za-z_$][\w$]*)")
_DEFAULT_EXPORT_RE = re.compile(r"export\s+default\s+(?:async\s+)?(?:function\s+)?([A-Za-z_$][\w$]*)?")
_NAMED_IMPORT_RE = re.compile(r"import\s*\{([^}]+)\}\s*from\s*['\"]([^'\"]+)['\"]")


def _resolve_local_path(importer: str, spec: str, files: dict[str, str]) -> str | None:
    """把相对导入 / @/ 别名解析为 files 中真实存在的本地文件路径"""
    if spec.startswith("@/"):
        candidate = "/src/" + spec[2:]
    elif spec.startswith("."):
        candidate = posixpath.normpath(posixpath.join(posixpath.dirname(importer), spec))
    else:
        return None  # 第三方包, 不处理
    for suffix in ("", ".ts", ".vue", ".js", "/index.ts"):
        if candidate + suffix in files:
            return candidate + suffix
    return None


def _fix_import_contracts(files: dict[str, str]) -> int:
    """确定性修复跨文件导入契约: 导入名与目标文件真实导出名不一致时,
    用 `真实导出名 as 导入名` 别名修正 (保持调用处代码不变)。
    典型场景: composable 导出 useTodo, 页面却 import { useTodos }。
    """
    export_cache: dict[str, list[str]] = {}
    default_cache: dict[str, str | None] = {}

    def exports_of(path: str) -> list[str]:
        if path not in export_cache:
            content = files[path]
            export_cache[path] = _EXPORT_RE.findall(content)
            m = _DEFAULT_EXPORT_RE.search(content)
            default_cache[path] = m.group(1) if m and m.group(1) else None
        return export_cache[path]

    fix_count = 0
    for path, content in list(files.items()):
        if not (path.endswith(".vue") or path.endswith(".ts")):
            continue

        def _repair(match: re.Match) -> str:
            nonlocal fix_count
            specifiers_raw, spec = match.group(1), match.group(2)
            target = _resolve_local_path(path, spec, files)
            if not target or target == path:
                return match.group(0)
            names = exports_of(target)
            default_name = default_cache.get(target)
            specifiers = [s.strip() for s in specifiers_raw.split(",") if s.strip()]
            changed = False
            new_specifiers = []
            for item in specifiers:
                parts = re.split(r"\s+as\s+", item)
                orig = parts[0].strip()
                local = parts[1].strip() if len(parts) > 1 else orig
                if orig in names or orig == "default":
                    new_specifiers.append(item)
                    continue
                # 寻找真实导出: 去/加复数 s 匹配, 或唯一导出, 或默认导出
                candidate = None
                if orig.rstrip("s") in names:
                    candidate = orig.rstrip("s")
                elif orig + "s" in names:
                    candidate = orig + "s"
                elif len(names) == 1:
                    candidate = names[0]
                elif default_name:
                    candidate = default_name
                if candidate and candidate != orig:
                    new_specifiers.append(f"{candidate} as {local}")
                    changed = True
                    logger.info("[PostProcess] %s: 导入 %s 修正为 %s (来自 %s)", path, orig, candidate, target)
                else:
                    new_specifiers.append(item)
            if not changed:
                return match.group(0)
            fix_count += 1
            return f"import {{ {', '.join(new_specifiers)} }} from '{spec}'"

        new_content = _NAMED_IMPORT_RE.sub(_repair, content)
        if new_content != content:
            files[path] = new_content
    return fix_count


_CHROME_NEGATIVE_RE = re.compile(
    r"(?:不要|不需要|不用|无需|去掉|移除|删除|取消|别要|不放|别有|没有)[^。；\n]{0,12}"
    r"(?:头部|导航|菜单|页头|页眉|页脚|顶栏|顶栏|侧边栏|侧栏|header|navbar|nav\b|sidebar|footer|navigation)",
    re.IGNORECASE,
)
_CHROME_KEYWORD_RE = re.compile(
    r"(?:导航栏|导航菜单|顶部导航|侧边导航|菜单栏|顶栏|顶部栏|页头|页眉|页脚|头部组件|侧边栏|侧栏|"
    r"header|navbar|nav\s*bar|sidebar|footer|navigation)",
    re.IGNORECASE,
)


def _last_user_text(state: dict) -> str:
    text_prompt = state.get("textPrompt")
    if text_prompt:
        return str(text_prompt)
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
        return str(content)
    return ""


def _wants_chrome(text: str) -> bool:
    """用户是否明确要求头部/导航/侧边栏/页脚 (含否定表达则视为不需要)"""
    if not text:
        return False
    if _CHROME_NEGATIVE_RE.search(text):
        return False
    return bool(_CHROME_KEYWORD_RE.search(text))


async def post_process_node(state: dict) -> dict:
    """后处理: 代码标准化 + 导入契约修复 + SFC 完整性兜底检查
    (原版基于 Babel AST 的规则修复依赖 JS/TSX 解析器, Vue SFC 的 AST 级自动修复在二期实现)
    """
    files_data = state.get("files") or {}
    files: dict[str, str] = normalize_file_map(files_data.get("files") or {})
    if not files:
        return {"files": files_data}

    fixed_count = 0
    for path, content in list(files.items()):
        cleaned = strip_markdown_fences(content)
        if cleaned != content:
            files[path] = cleaned or content
            fixed_count += 1
        if path.endswith(".vue") and "<template>" not in files[path]:
            logger.warning("[PostProcess] %s 缺少 <template> 块, 可能需要人工检查", path)

    contract_fixes = _fix_import_contracts(files)

    # 结构整理: 压掉模型重复输出的 import / 路由 / 重复代码块 / 重复壳层组件
    # 默认裁掉自动生成的头部/导航/侧边栏/页脚; 设计稿还原或用户明确要求时保留
    dedupe_report: dict[str, list[str]] = {}
    layout_issues: list[str] = []
    try:
        is_design_flow = bool(state.get("designIR") or state.get("designParse"))
        # 对话式修改流程: 只允许改用户点名的部分, 绝不能顺手裁掉原有侧边栏/头部/页脚
        is_edit_flow = "editIntent" in state or "baseFiles" in state
        keep_chrome = is_edit_flow or is_design_flow or _wants_chrome(_last_user_text(state))
        files, dedupe_report = clean_files(files, keep_chrome=keep_chrome)
        # 即使保留壳层 (显式要求导航 / 设计稿还原), 也保证全局头部只渲染一次:
        # Layout 已有头部时裁掉页面内重复的 header/Header 组件, 单文件内多个头部只留第一个。
        # 对话式修改流程跳过, 避免擅自改动用户原有布局。
        if not is_edit_flow:
            files, header_notes = dedupe_duplicate_headers(files)
            for path, notes in header_notes.items():
                dedupe_report.setdefault(path, []).extend(notes)
        files, app_notes = ensure_app_error_recovery(files)
        for path, notes in app_notes.items():
            dedupe_report.setdefault(path, []).extend(notes)
        layout_issues = layout_warnings(files)
    except Exception as error:  # noqa: BLE001
        logger.exception("[PostProcess] 代码去重失败, 已跳过: %s", error)

    logger.info("[PostProcess] 检查 %d 个文件, 清理 %d 处代码围栏, 修复 %d 处导入契约, "
                "去重/裁剪 %d 个文件",
                len(files), fixed_count, contract_fixes, len(dedupe_report))
    for warning in layout_issues[:3]:
        logger.warning("[PostProcess] 布局提醒: %s", warning)
    return {"files": {**files_data, "files": files}}