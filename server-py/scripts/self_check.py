r"""自测: 验证「改完之后改动是否真的生效」

用法(在 server-py 下):
    .\.venv\Scripts\python.exe scripts\self_check.py            # 全量(约 5-10s)
    .\.venv\Scripts\python.exe scripts\self_check.py --fast     # 跳过真实构建
    .\.venv\Scripts\python.exe scripts\self_check.py --base-url http://127.0.0.1:7002

检查项:
  1. 关键模块能否导入、关键符号是否在位(防上次那种函数被吞掉导致的 NameError)
  2. 去重规则单测(router 重复路由 / 重复 import / 重复壳层组件 / 数组重复条目)
  3. postProcess 节点对含 router.ts 的文件集不抛异常(回归 `_dedupe_routes` 类事故)
  4. 真实 vite build 通过(证明组装+构建链路没坏)
  5. 服务是否在跑最新代码: /api/health 报告的模块 mtime 与磁盘 mtime 一致
     → 不一致说明 --reload 没生效/没重启, 前端看到的就是旧行为
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[1]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, fn) -> None:
    started = time.time()
    try:
        detail = fn() or ""
        ok = True
    except Exception as error:  # noqa: BLE001
        detail = f"{type(error).__name__}: {error}"
        ok = False
    cost = (time.time() - started) * 1000
    RESULTS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} ({cost:.0f}ms)" + (f" — {detail}" if detail else ""))


# ---------------------------------------------------------------- 1. 符号在位
IMPORT_CHECKS = {
    "app.code_cleaner": ["clean_file", "clean_files", "layout_warnings", "_dedupe_routes", "_dedupe_named_arrays"],
    "app.runtime_verifier": ["verify_and_fix", "BuildDiagnosis", "_diagnose", "_normalize_router", "_drop_route"],
    "app.edit_flow": ["edit_agent", "post_process_node"],
    "app.routers.conversations": ["get_conversation_api"],
    "app.memory_store": ["load_memory", "merge_memory"],
    "app.nodes.assembly": ["post_process_node"],
}


def check_symbols() -> str:
    import importlib

    missing: list[str] = []
    for module_name, names in IMPORT_CHECKS.items():
        module = importlib.import_module(module_name)
        for name in names:
            if not hasattr(module, name):
                missing.append(f"{module_name}.{name}")
    if missing:
        raise AssertionError("缺少符号: " + ", ".join(missing))
    return f"{sum(len(v) for v in IMPORT_CHECKS.values())} 个符号齐全"


# ---------------------------------------------------------------- 2. 去重单测
DUP_ROUTER = """import { createRouter, createWebHistory } from "vue-router";
import HomePage from "./pages/HomePage.vue";
import HomePage2 from "./pages/HomePage.vue";
import DetailPage from "./pages/DetailPage.vue";

const routes = [
  { path: "/", name: "home", component: HomePage },
  { path: "/", name: "home-dup", component: HomePage2 },
  { path: "/detail", name: "detail", component: DetailPage },
];
export default createRouter({ history: createWebHistory(), routes });
"""

DUP_PAGE = """<template>
  <div class="page">
    <SideNav />
    <SideNav />
    <main class="content">{{ title }}</main>
  </div>
</template>

<script setup lang="ts">
import { ref } from "vue";
import { ref } from "vue";
import SideNav from "../components/SideNav.vue";
import { navItems } from "../data/nav";

const title = ref("看板");
const navItemsDup = [
  { label: "首页", path: "/" },
  { label: "首页", path: "/" },
  { label: "任务", path: "/tasks" },
];
</script>
"""


def check_cleaner() -> str:
    from app.code_cleaner import clean_files

    files = {"/src/router.ts": DUP_ROUTER, "/src/pages/HomePage.vue": DUP_PAGE}
    cleaned, report = clean_files(files)
    router_ts = cleaned["/src/router.ts"]
    page = cleaned["/src/pages/HomePage.vue"]

    problems: list[str] = []
    if router_ts.count('{ path: "/", name') != 1:
        problems.append("router 同 path 路由未去重")
    if page.count("import { ref } from \"vue\";") != 1:
        problems.append("重复 import 未去重")
    if page.count("<SideNav />") != 1:
        problems.append("重复壳层组件未去重")
    if page.count('{ label: "首页", path: "/" }') != 1:
        problems.append("数组重复条目未去重")
    if not report:
        problems.append("去重报告为空")
    if problems:
        raise AssertionError("; ".join(problems))
    return f"处理 {len(files)} 个文件, 报告 {len(report)} 条"


# ------------------------------------------------------- 4. 单页壳层裁剪
LAYOUT_WITH_CHROME = (
    '<script setup lang="ts">\nimport { RouterView, RouterLink } from "vue-router";\n</script>\n\n'
    '<template>\n  <div class="min-h-screen flex flex-col">\n'
    '    <header class="sticky top-0"><RouterLink to="/">App</RouterLink></header>\n'
    '    <main class="flex-1"><RouterView /></main>\n'
    '    <footer>© App</footer>\n'
    "  </div>\n</template>\n"
)
PAGE_PLAIN = '<template>\n  <main><h1>待办工作台</h1></main>\n</template>\n'


def check_single_page_chrome() -> str:
    from app.code_cleaner import clean_files

    single = {
        "/src/pages/TodoWorkspace.vue": PAGE_PLAIN,
        "/src/layouts/MainLayout.vue": LAYOUT_WITH_CHROME,
    }
    cleaned, _report = clean_files(single)
    layout = cleaned["/src/layouts/MainLayout.vue"]
    if "<header" in layout or "<footer" in layout:
        raise AssertionError("单页应用没裁掉重复的全局 header/footer")
    if "<RouterView" not in layout:
        raise AssertionError("裁壳层时把 RouterView 弄丢了")

    multi = {
        "/src/pages/B.vue": PAGE_PLAIN,
        "/src/layouts/MainLayout.vue": LAYOUT_WITH_CHROME,
        "/src/components/SiteNavbar.vue": '<template><header><nav>导航</nav></header></template>',
        "/src/pages/A.vue": '<script setup lang="ts">\nimport SiteNavbar from "../components/SiteNavbar.vue";\n</script>\n<template><SiteNavbar /><main><h1>A</h1></main></template>',
    }
    cleaned_multi, _ = clean_files(multi)
    if "/src/components/SiteNavbar.vue" in cleaned_multi:
        raise AssertionError("默认未删除自动生成的头部壳层组件")
    if "<header" in cleaned_multi["/src/layouts/MainLayout.vue"]:
        raise AssertionError("默认未裁掉 Layout 头部")
    if "SiteNavbar" in cleaned_multi["/src/pages/A.vue"]:
        raise AssertionError("页面里仍残留 Navbar 引用")
    kept_multi, _ = clean_files(multi, keep_chrome=True)
    if "<header" not in kept_multi["/src/layouts/MainLayout.vue"]:
        raise AssertionError("显式保留壳层时误删了 header")

    # 重复头部: Layout 有 <header> 时页面内 <header>/Header 组件必须被裁掉; 显式保留时也去重
    from app.code_cleaner import dedupe_duplicate_headers

    header_files = {
        "/src/layouts/MainLayout.vue": (
            '<script setup lang="ts">\nimport AppHeader from "../components/AppHeader.vue";\n</script>\n'
            '<template>\n<div>\n<header class="sticky">Brand</header>\n<AppHeader />\n'
            '<main><RouterView /></main>\n</div>\n</template>\n'
        ),
        "/src/components/AppHeader.vue": '<template><div class="header">Brand Menu</div></template>\n',
        "/src/pages/HomePage.vue": (
            '<script setup lang="ts">\nimport AppHeader from "../components/AppHeader.vue";\n</script>\n'
            '<template>\n<AppHeader />\n<header class="nav">Brand</header>\n<section>Home</section>\n</template>\n'
        ),
    }
    kept, _ = clean_files(header_files, keep_chrome=True)
    kept, _notes = dedupe_duplicate_headers(kept)
    layout_text = kept["/src/layouts/MainLayout.vue"]
    if layout_text.count("<header") + layout_text.count("<AppHeader") != 1:
        raise AssertionError("Layout 内重复头部未去重")
    if "AppHeader" in layout_text:
        raise AssertionError("去重后残留未使用的 Header import")
    if "<header" in kept["/src/pages/HomePage.vue"] or "AppHeader" in kept["/src/pages/HomePage.vue"]:
        raise AssertionError("Layout 已有头部时页面内重复头部未裁掉")
    return "默认裁掉头部壳层组件, 显式要求时保留且全局只渲染一次"


# ------------------------------------------------- 4.1 App.vue 错误边界自动恢复
def check_app_error_recovery() -> str:
    from app.code_cleaner import ensure_app_error_recovery

    legacy = (
        '<script setup lang="ts">\nimport { ref, onErrorCaptured } from "vue";\n'
        'import { RouterView } from "vue-router";\nconst hasError = ref(false);\n'
        'const errorMessage = ref("");\nonErrorCaptured((err) => { hasError.value = true; '
        'errorMessage.value = err instanceof Error ? err.message : String(err); return false; });\n'
        'const reload = () => window.location.reload();\n</script>\n'
        '<template><div v-if="hasError"><h2>应用遇到了问题</h2>{{ errorMessage }}</div>'
        '<RouterView v-else /></template>\n'
    )
    custom = '<template><main>自定义入口</main></template>\n'
    files = {"/src/App.vue": legacy, "/src/pages/Home.vue": PAGE_PLAIN}
    updated, notes = ensure_app_error_recovery(files)
    app = updated["/src/App.vue"]
    if "AUTO_RETRY_LIMIT" not in app or "retryKey" not in app or "重试" not in app:
        raise AssertionError("旧版错误边界未升级为可自动恢复版本")
    if "import.meta" in app:
        raise AssertionError("App.vue 含 import.meta，会破坏 Sandpack 浏览器内编译")
    if notes.get("/src/App.vue") is None:
        raise AssertionError("升级 App.vue 未产生变更记录")
    if updated["/src/pages/Home.vue"] != PAGE_PLAIN:
        raise AssertionError("升级 App.vue 时改到了其它文件")

    custom_updated, custom_notes = ensure_app_error_recovery({"/src/App.vue": custom})
    if custom_updated["/src/App.vue"] != custom or custom_notes:
        raise AssertionError("误改了用户自定义 App.vue")
    again, again_notes = ensure_app_error_recovery({"/src/App.vue": app})
    if again["/src/App.vue"] != app or again_notes:
        raise AssertionError("已升级的 App.vue 被重复改写")

    broken = legacy.replace("</script>", "if (import.meta.hot) { import.meta.hot.on('vite:afterUpdate', () => {}); }\n</script>")
    fixed_broken, broken_notes = ensure_app_error_recovery({"/src/App.vue": broken})
    if "import.meta" in fixed_broken["/src/App.vue"] or "AUTO_RETRY_LIMIT" not in fixed_broken["/src/App.vue"]:
        raise AssertionError("含 import.meta 的旧版 App.vue 未被修复")
    if not broken_notes:
        raise AssertionError("修复含 import.meta 的 App.vue 未产生变更记录")
    return "旧模板升级, 含 import.meta 版本被修复, 自定义 App.vue 保持原样且幂等"


# ------------------------------------------------------- 5. postProcess 不抛错
def check_post_process() -> str:
    from app.nodes.assembly import post_process_node

    state = {
        "files": {
            "files": {
                "/src/router.ts": DUP_ROUTER,
                "/src/pages/HomePage.vue": DUP_PAGE,
                "/src/pages/DetailPage.vue": DUP_PAGE,
            }
        }
    }
    out = asyncio.run(post_process_node(state))
    files = (out.get("files") or {}).get("files") or {}
    if "/src/router.ts" not in files:
        raise AssertionError("postProcess 丢了 router.ts")
    if files["/src/router.ts"].count('{ path: "/", name') != 1:
        raise AssertionError("postProcess 未触发路由去重")
    return f"输出 {len(files)} 个文件"


# ------------------------------------------------------------- 4. 修改自测规则
def check_self_test() -> str:
    from app.self_test import verify_edit

    before = {
        "/src/pages/DashboardPage.vue": "<template><h1>用户管理</h1></template>",
        "/src/components/MetricCard.vue": "<template><div class=\"c\">卡片</div></template>",
    }
    after = {
        "/src/pages/DashboardPage.vue": (
            "<template><h1>数据总览</h1><button class=\"bg-[#2563EB]\">导出报表</button></template>"
        ),
        "/src/components/MetricCard.vue": before["/src/components/MetricCard.vue"],
    }
    request = "把页面顶部标题改成「数据总览」，并在标题右侧加一个「导出报表」按钮。"
    plan = "把「用户管理」改成「数据总览」，新增「导出报表」按钮，主色 #2563EB。"

    good = verify_edit(
        before, after, targets=["/src/pages/DashboardPage.vue"],
        plan=plan, request=request, build={"ok": True},
    )
    if not good["ok"]:
        raise AssertionError("正常改动被误判失败: " + good["message"])
    if "用户管理" in good["expectations"]:
        raise AssertionError("旧文案被错当成了必须出现的要素")

    stale = verify_edit(
        before, before, targets=["/src/pages/DashboardPage.vue"],
        plan=plan, request=request, build={"ok": True},
    )
    if stale["ok"]:
        raise AssertionError("没有任何 diff 却判成通过")

    partial = verify_edit(
        before, after,
        targets=["/src/pages/DashboardPage.vue", "/src/components/MetricCard.vue"],
        plan=plan, request=request, build={"ok": True},
    )
    if not partial["ok"]:
        raise AssertionError("计划中多余的无需改动文件被误判失败: " + partial["message"])
    if partial.get("unchangedTargets") != ["/src/components/MetricCard.vue"]:
        raise AssertionError("未记录无需改动的计划文件")

    # 风格/主题描述(“淘宝式电商”)和泛化词(“游戏”)不能当硬性字面量，否则会误报“自测未通过”
    style_before = {
        "/src/pages/ShopHome.vue": (
            "<template><div class=\"bg-[#3B82F6]\"><h1>热门游戏</h1>"
            "<button>查看详情</button></div></template>"
        ),
    }
    style_after = {
        "/src/pages/ShopHome.vue": (
            "<template><div class=\"bg-[#FF5000]\"><h1>限时秒杀</h1>"
            "<button>立即购买</button></div></template>"
        ),
    }
    style_req = "去掉游戏内容，把网站改成“淘宝式电商”风格，主色改成 #FF5000，把“查看详情”改成“立即购买”"
    style = verify_edit(
        style_before, style_after, targets=["/src/pages/ShopHome.vue"],
        plan="首页改成淘宝式电商风格，主色 #FF5000，按钮改成立即购买",
        request=style_req, build={"ok": True},
        checks=[{"description": "风格", "mustContain": ["淘宝式电商"], "mustNotContain": ["游戏"]}],
    )
    if not style["ok"]:
        raise AssertionError("风格描述/泛化词被误判成必须出现的字面量: " + style["message"])
    if style.get("missing"):
        raise AssertionError("风格描述被塞进了缺失字面量: " + str(style.get("missing")))
    return "正常改动通过, 空改动被拦下, 多余未改目标不误报, 风格描述/泛化词不误报"


# --------------------------------------------------------------- 5. 真实构建
def check_build() -> str:
    from app.dependency_builder import build_package_json, read_template_package_json
    from app.nodes.assembly import _read_template_files
    from app.runtime_verifier import verify_and_fix

    files = _read_template_files()
    files["/src/pages/SelfCheckHome.vue"] = (
        "<template>\n  <div class=\"p-4\">self check</div>\n</template>\n\n"
        "<script setup lang=\"ts\">\nconst label = \"self check\";\n</script>\n"
    )
    files["/src/router.ts"] = (
        'import { createRouter, createWebHistory } from "vue-router";\n'
        'import SelfCheckHome from "./pages/SelfCheckHome.vue";\n\n'
        "const routes = [{ path: \"/\", name: \"home\", component: SelfCheckHome }];\n"
        "export default createRouter({ history: createWebHistory(), routes });\n"
    )
    pkg, _added = build_package_json({}, read_template_package_json())
    files["/package.json"] = json.dumps(pkg, ensure_ascii=False, indent=2)

    result, fixed = asyncio.run(verify_and_fix(files))
    if not result.get("ok"):
        raise AssertionError("构建失败: " + "; ".join(result.get("errors") or []) or "unknown")
    return f"{result.get('durationMs', 0)}ms, 回写 {len(fixed)} 个文件"


# ----------------------------------------------------------- 5. 服务版本新鲜度
def _module_disk_mtime(path: str) -> float | None:
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return None


def check_server_fresh(base_url: str) -> str:
    url = base_url.rstrip("/") + "/api/health"
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError) as error:
        raise AssertionError(f"服务不可达({url}): {error}") from error

    stale: list[str] = []
    # 判定口径: 模块文件被修改的时间晚于「服务进程启动时间」→ 进程里跑的还是旧代码
    started_at = float(payload.get("processStart") or 0)
    if not started_at:
        raise AssertionError("服务没有返回 processStart, 无法判断是否旧代码")
    for info in payload.get("modules") or []:
        if not info.get("loaded"):
            stale.append(f"{info['name']} 未加载")
            continue
        disk = _module_disk_mtime(info.get("path") or "")
        if disk is None:
            stale.append(f"{info['name']} 磁盘文件缺失")
            continue
        if disk - started_at > 1.0:
            newer_by = disk - started_at
            stale.append(f"{info['name']} 在服务启动后才改过({newer_by/60:.0f}分钟前)")
    if stale:
        raise AssertionError("服务在跑旧代码(重启或修好 --reload): " + "; ".join(stale))
    return f"pid={payload.get('pid')}, 启动于 {payload.get('startedAt')}, {len(payload.get('modules') or [])} 个模块都早于启动时间"


def main() -> int:
    parser = argparse.ArgumentParser(description="duyi-figma-make 自测")
    parser.add_argument("--fast", action="store_true", help="跳过真实 vite build")
    parser.add_argument("--base-url", default="http://127.0.0.1:7002", help="后端地址, 传空跳过服务检查")
    parser.add_argument("--skip-server", action="store_true", help="不检查服务版本新鲜度")
    args = parser.parse_args()

    started = time.time()
    print(f"== duyi-figma-make 自测 @ {time.strftime('%Y-%m-%d %H:%M:%S')} ==")
    check("关键符号在位", check_symbols)
    check("去重规则", check_cleaner)
    check("postProcess 稳定性", check_post_process)
    check("单页壳层裁剪", check_single_page_chrome)
    check("App.vue 错误边界自动恢复", check_app_error_recovery)
    check("修改自测规则", check_self_test)
    if args.fast:
        RESULTS.append(("真实构建", True, "已跳过(--fast)"))
        print("[SKIP] 真实构建 (--fast)")
    else:
        check("真实构建", check_build)
    if args.skip_server or not args.base_url:
        RESULTS.append(("服务版本新鲜度", True, "已跳过"))
        print("[SKIP] 服务版本新鲜度")
    else:
        check("服务版本新鲜度", lambda: check_server_fresh(args.base_url))

    failed = [name for name, ok, _ in RESULTS if not ok]
    print(f"\n== {len(RESULTS) - len(failed)}/{len(RESULTS)} 通过, 耗时 {(time.time() - started):.1f}s ==")
    if failed:
        print("失败项: " + ", ".join(failed))
        return 1
    print("✅ SELF CHECK PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
