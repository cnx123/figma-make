"""程序化依赖构建器 (对应原 agents/utils/dependencyBuilder.ts, 版本表改为 Vue 生态)
扫描生成代码的 import 语句 -> 查版本表 -> 与模板 package.json 合并
"""
import json
import logging
import re

from .config import TEMPLATE_DIR

logger = logging.getLogger("server.deps")

VERSION_MAP: dict[str, str] = {
    # ===== Vue 生态 =====
    "vue": "^3.5.13",
    # 固定 4.5.0: 4.6+ 的 prod.cjs 含 Sandpack (vue-cli 内置旧 Babel) 无法解析的语法
    "vue-router": "4.5.0",
    "pinia": "^2.3.0",
    "@vueuse/core": "^12.0.0",
    "vue-i18n": "^10.0.0",
    "@vueuse/motion": "^2.2.0",
    # ===== 图标 =====
    "lucide-vue-next": "^0.487.0",
    "@heroicons/vue": "^2.1.0",
    "@iconify/vue": "^4.1.0",
    # ===== UI 组件库 (Vue 可用) =====
    "@headlessui/vue": "^1.7.0",
    "radix-vue": "^1.9.0",
    "reka-ui": "^2.0.0",
    "element-plus": "^2.9.0",
    "naive-ui": "^2.40.0",
    "class-variance-authority": "^0.7.1",
    "clsx": "^2.1.1",
    "tailwind-merge": "^2.5.4",
    # ===== 图表 =====
    "chart.js": "^4.4.0",
    "vue-chartjs": "^5.3.0",
    "echarts": "^5.5.0",
    "vue-echarts": "^7.0.0",
    "d3": "^7.9.0",
    # ===== 日期/时间 =====
    "date-fns": "^3.6.0",
    "dayjs": "^1.11.0",
    # ===== 表单/验证 =====
    "zod": "^3.23.0",
    "vee-validate": "^4.14.0",
    "@vee-validate/zod": "^4.14.0",
    "yup": "^1.4.0",
    # ===== 网络请求 =====
    "axios": "^1.7.0",
    "@tanstack/vue-query": "^5.50.0",
    # ===== 动画 =====
    "motion": "^11.0.0",
    "@formkit/auto-animate": "^0.8.0",
    "gsap": "^3.12.0",
    # ===== Markdown =====
    "marked": "^14.0.0",
    "markdown-it": "^14.1.0",
    # ===== 轮播 =====
    "swiper": "^11.1.0",
    "embla-carousel-vue": "^8.6.0",
    # ===== 通知 =====
    "vue-sonner": "^1.3.0",
    "sweetalert2": "^11.12.0",
    # ===== 其他 =====
    "uuid": "^9.0.0",
    "nanoid": "^5.0.0",
    "lodash-es": "^4.17.0",
    "sortablejs": "^1.15.0",
    "vuedraggable": "^4.1.0",
    "fuse.js": "^7.0.0",
}

_IMPORT_RE = re.compile(
    r"""(?:import\s+(?:[\s\S]*?\s+from\s+)?['"]([^'"]+)['"]|import\s*\(\s*['"]([^'"]+)['"]\s*\))"""
)
_REQUIRE_RE = re.compile(r"""require\s*\(\s*['"]([^'"]+)['"]\s*\)""")

_BUILTINS = {
    "fs", "path", "os", "url", "util", "http", "https", "stream", "crypto",
    "events", "buffer", "process", "child_process", "cluster", "net", "dns", "tls",
}


def _extract_package_name(module_path: str) -> str | None:
    if module_path.startswith(("./", "../", "@/", "~/", "/")):
        return None
    if module_path.startswith("@"):
        parts = module_path.split("/")
        return f"{parts[0]}/{parts[1]}" if len(parts) >= 2 else None
    pkg = module_path.split("/")[0]
    return None if pkg in _BUILTINS else pkg


def extract_imports(code: str) -> set[str]:
    packages: set[str] = set()
    for match in _IMPORT_RE.finditer(code):
        module_path = match.group(1) or match.group(2)
        if module_path:
            pkg = _extract_package_name(module_path)
            if pkg:
                packages.add(pkg)
    for match in _REQUIRE_RE.finditer(code):
        pkg = _extract_package_name(match.group(1))
        if pkg:
            packages.add(pkg)
    return packages


def scan_dependencies(files: list[dict]) -> dict[str, str]:
    all_packages: set[str] = set()
    for file in files:
        path = (file.get("path") or "").replace("\\", "/")
        if path and path.endswith("vite-env.d.ts"):
            continue  # 类型声明, 不参与依赖推断
        if path and path.endswith(".d.ts"):
            continue
        code = file.get("code") or file.get("content") or ""
        if code:
            all_packages |= extract_imports(code)
    deps: dict[str, str] = {}
    for pkg in sorted(all_packages):
        deps[pkg] = VERSION_MAP.get(pkg, "latest")
        if pkg not in VERSION_MAP:
            logger.info('Unknown package "%s" -> using "latest"', pkg)
    return deps


def build_package_json(scanned_deps: dict[str, str], template_pkg: dict) -> tuple[dict, dict]:
    template_deps = template_pkg.get("dependencies", {})
    merged = dict(template_deps)
    added: dict[str, str] = {}
    for pkg, version in scanned_deps.items():
        if pkg not in merged:
            merged[pkg] = version
            added[pkg] = version
    final_pkg = {**template_pkg, "dependencies": merged}
    return final_pkg, added


def read_template_package_json() -> dict:
    path = TEMPLATE_DIR / "package.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        logger.warning("Failed to read template package.json, using fallback")
        return {
            "name": "vue-project",
            "private": True,
            "version": "0.0.0",
            "type": "module",
            "scripts": {"dev": "vite", "build": "vite build", "preview": "vite preview"},
            "dependencies": {"vue": "^3.5.13", "vue-router": "^4.5.0"},
            "devDependencies": {"@vitejs/plugin-vue": "^5.2.0", "typescript": "~5.6.0", "vite": "^6.0.0"},
        }