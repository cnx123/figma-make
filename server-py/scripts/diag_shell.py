"""离线渲染布局壳, 检查生成的 Vue 代码是否正确 (不需要起服务)"""
import json

from app.design_analyzer import analyze
from app.layout_builder import build_page, build_sidebar, build_topbar
from app.mcp_flow import _layout_brief

bp = analyze(r"C:\Users\w11\Desktop\duyi-figma-make\server-py\uploads\test-design.png")
plan = {
    "primaryColor": bp["accent"],
    "bodyBackground": bp["page"]["bg"],
    "pageTitle": "上午好，Jessica",
    "pageSubtitle": "今天是2024年4月24日，祝你工作顺利！",
    "topbarSearchPlaceholder": "搜索项目、报表或用户...",
    "topbarUserName": "Jessica Lee",
    "topbarUserRole": "产品经理",
    "buttons": [{"text": "选择日期"}, {"text": "导出报表"}],
    "navItems": ["仪表盘", "项目", "报表", "设置"],
    "brandName": "Nova",
    "brandTagline": "数据分析",
    "upgradeTitle": "升级到专业版",
    "upgradeDesc": "解锁更多高级功能",
    "upgradeCta": "立即升级",
}
comp_by_card = {
    "card3": "StatCards", "card4": "StatCards", "card5": "StatCards", "card6": "StatCards",
    "card7": "RevenueChartCard", "card8": "ChannelShareCard", "card9": "OrderListCard",
}
out = {
    "/src/components/SideNav.vue": build_sidebar(bp, plan),
    "/src/components/TopBar.vue": build_topbar(bp, plan),
    "/src/pages/DashboardPage.vue": build_page(bp, plan, "DashboardPage", comp_by_card),
}
print("=" * 30, "DashboardPage.vue")
print(out["/src/pages/DashboardPage.vue"])
print("=" * 30, "SideNav.vue (template 部分)")
print(out["/src/components/SideNav.vue"].split("<template>")[1])
print("=" * 30, "TopBar.vue")
print(out["/src/components/TopBar.vue"])
json.dump(out, open(r"C:\Users\w11\Desktop\duyi-figma-make\server-py\uploads\shell_preview.json", "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)