"""DeepSeek Flash 设计稿识图解析提示词 (布局 / 颜色 / 文字 全部由视觉大模型解析)

两阶段:
  1) 整图: 解析页面级布局(侧边栏/顶栏/页头/内容卡片网格) + 色板 + 字体 + 卡片清单
  2) 裁剪局部图: 卡片内部 / 侧边栏 / 顶栏 / 页头 分别放大后逐字逐色精确解析
所有几何坐标均为相对当前图片的 0~1 归一化比例, 由代码换算为真实 px。
"""

GLOBAL_DESIGN_PROMPT = """你是顶级 UI 设计稿解析专家。请把这张产品界面设计稿截图**精准解析**为 JSON 设计规范，用于 1:1 还原成 Vue3 + Tailwind 页面。
原始图片尺寸是 <<W>>×<<H>> px；你的空间坐标一律用 **0~1 归一化比例（相对整张图片的宽/高）**，保留 3 位小数（示例：x=0.184 表示距左边 18.4% 图宽）。
必须同时解析：**布局几何、全部颜色（hex）、全部文字文案、字体字号**。

【铁律】
1. 所有文字必须**逐字照抄**原图（中文、英文、数字、货币符号、百分号、箭头、日期、标点都要保留）；禁止翻译、润色、概括、编造。
2. 所有颜色必须给出精确 `#RRGGBB`（从图中判断主色/背景/文字/按钮/图标/图表系列色），不要写颜色名。
3. bbox 必须是实际可见矩形的归一化比例：`x,y,w,h` 均为 0~1，`x+w<=1`，`y+h<=1`；卡片之间不要重叠。
4. `cards` 列出主内容区中每一个独立视觉卡片/面板（指标卡、图表卡、表格卡、列表卡、表单卡、纯文字卡等），按从上到下、从左到右顺序；**不要把页头右侧按钮、侧边栏内部块、顶栏内部元素当作 cards**。
5. 不存在的结构写 `present: false`，数组写 `[]`；不得省略 JSON 字段。
6. 只输出一个 JSON 对象，不要解释文字、不要 markdown 围栏。

【输出 JSON 结构】
{
  "page": {"background": "#FFFFFF"},
  "palette": [
    {"hex": "#3F4EEB", "role": "primary", "usage": "主按钮/选中导航/图表主线"},
    {"hex": "#0F1235", "role": "sidebar", "usage": "侧边栏背景"},
    {"hex": "#F3F4F6", "role": "surface", "usage": "页面底色"}
  ],
  "typography": {"fontFamily": "PingFang SC", "titleSize": 38, "subtitleSize": 17, "bodySize": 16, "smallSize": 14},
  "layout": {
    "type": "admin-dashboard | landing | list | detail | form | game | other",
    "sidebar": {
      "present": true, "widthRatio": 0.168, "background": "#0F1235",
      "brand": {"name": "产品名", "tagline": "副标题", "logoBackground": "#3F4EEB"},
      "nav": [{"label": "菜单1", "selected": true}, {"label": "菜单2", "selected": false}],
      "upgrade": {"present": true, "title": "底部卡片标题", "desc": "描述", "cta": "按钮文案"}
    },
    "topbar": {
      "present": true, "heightRatio": 0.085, "background": "#FFFFFF",
      "searchPlaceholder": "搜索占位文字", "userName": "用户名", "userRole": "角色"
    },
    "header": {
      "present": true, "bbox": {"x": 0.184, "y": 0.110, "w": 0.78, "h": 0.05},
      "title": "页面主标题", "subtitle": "页面副标题",
      "titleColor": "#121522", "subtitleColor": "#7A8194",
      "titleSize": 38, "subtitleSize": 17,
      "buttons": [
        {"text": "次要按钮", "primary": false, "background": "#FFFFFF", "textColor": "#121530", "borderColor": "#E5E7EB", "icon": "Calendar"},
        {"text": "主要按钮", "primary": true, "background": "#3F4EEB", "textColor": "#FFFFFF", "borderColor": "", "icon": "Download"}
      ]
    },
    "content": {
      "paddingLeft": 30, "paddingRight": 30, "columnGap": 18, "rowGap": 18
    }
  },
  "cards": [
    {
      "bbox": {"x": 0.184, "y": 0.205, "w": 0.194, "h": 0.091},
      "kind": "metric | chart | table | list | text | form | gallery | button | other",
      "background": "#FFFFFF",
      "borderRadius": 18,
      "title": "卡片标题",
      "summary": "内部结构一句话（左侧图标块+右侧文字列 / 折线图+图例 / 表格等）",
      "texts": ["该卡片内所有可见文字，按阅读顺序"],
      "colors": ["#22C55E", "#16A34A", "#121522"]
    }
  ]
}

补充要求：
- 侧边栏有品牌/菜单/底部升级卡，必须全部读出来；菜单 `selected` 标出当前高亮项（通常带强调色实心圆角背景）。
- 顶栏搜索框占位文字、右侧用户名、下方角色必须读出来。
- 页头 title/subtitle、右侧每个按钮的文案/底色/文字色/图标/主次必须准确。
- 图表/表格/列表内部细节稍后会裁剪放大单独解析，这里只需给卡片 bbox、kind、背景、标题和卡片内所有文字。
只输出 JSON。"""


CARD_DETAIL_PROMPT = """这是一张设计稿中**单独裁剪并放大后的卡片区域**（原设计中的「<<TITLE>>」，类型：<<KIND>>）。
请把这块卡片**精准解析**成 JSON：内部布局、所有文字、所有颜色、字体字号、图表数据/表格行列/列表项/指标数值必须完整还原。

【铁律】
1. 文字逐字照抄原图（含中文、英文、数字、货币符号、百分号、箭头、标点）；禁止翻译、概括、编造；看不清就留空字符串，不要猜造。
2. 坐标一律为**相对当前裁剪卡片图片的 0~1 归一化比例**（x,y,w,h），保留 3 位小数。
3. 颜色统一 `#RRGGBB`；字号为原设计 px（参考：大数值 26~38px，卡片标题 18~24px，正文 14~16px，小字 12~14px）。
4. 只输出一个 JSON 对象，不要解释文字、不要 markdown 围栏。

【输出 JSON 结构】
{
  "kind": "metric | chart | table | list | text | form | gallery | button | other",
  "layout": "一句话描述内部布局（如：左侧圆角图标块 + 右侧标题/主数值/涨幅三行；标题行 + 折线图 + 底部图例）",
  "title": "卡片标题（没有则空字符串）",
  "background": "#FFFFFF",
  "borderRadius": 18,
  "padding": 24,
  "colors": [{"hex": "#22C55E", "usage": "图标底色"}],
  "metrics": [
    {"label": "指标标签", "value": "主数值原文", "delta": "涨幅原文如 ↑ 12.5%", "deltaNote": "涨幅旁小字如 较上月",
     "icon": "TrendingUp", "iconBg": "#22C55E", "iconColor": "#FFFFFF", "valueSize": 30, "deltaColor": "#16A34A"}
  ],
  "chart": {
    "type": "line | area | bar | donut | pie | scatter | none",
    "title": "", "control": "右上角下拉/切换文字", "badge": "底部胶囊标签文字",
    "axisUnit": "Y轴单位小标题", "axisY": ["最高刻度", "..."], "axisX": ["X轴刻度1", "..."],
    "legend": [{"name": "图例名", "color": "#3F4EEB"}],
    "series": [{"name": "系列名", "color": "#3F4EEB", "data": [10.4, 12.0, 13.0]}],
    "highlights": [{"label": "6月", "value": "¥18,560", "index": 5}],
    "donut": {"centerValue": "环心主数值", "centerLabel": "环心下小字",
              "segments": [{"name": "分段名", "value": 35, "color": "#3F4EEB"}]}
  },
  "table": {"title": "", "action": "", "headers": ["表头1", "表头2"], "rows": [["单元格1", "单元格2"]], "footer": "底部汇总/分页文字"},
  "list": {"title": "", "action": "标题右侧链接", "items": [{"title": "主文案", "subtitle": "副文案", "time": "时间", "icon": "Mail", "iconBg": "#22C55E"}]},
  "texts": [{"text": "所有可见文字", "role": "title | subtitle | value | label | delta | legend | axis | button | tag | note", "fontSize": 16, "fontWeight": 600, "color": "#121522"}],
  "elements": [
    {"type": "title | subtitle | text | value | label | delta | badge | button | input | icon | avatar | chart | table | list | divider | progress | tag",
     "text": "元素文字", "x": 0.05, "y": 0.10, "w": 0.90, "h": 0.25,
     "fontSize": 16, "fontWeight": 600, "color": "#121522", "background": "", "borderColor": "",
     "borderRadius": 8, "align": "left | center | right", "icon": "TrendingUp"}
  ],
  "notes": "还原要点：颜色、对齐、间距、图表样式（折线/面积/环形）、图标底色等"
}

填写规则：
- `metric` 指标卡必须填 metrics（含 label/value/delta/deltaNote/icon/iconBg 精确值），并在 elements 给出图标块、标签、数值、涨幅的位置与字号颜色。
- `chart` 图表卡必须填 chart：折线/面积图给出 axisUnit、axisY、axisX、series.data（按 X 轴顺序，数据点数量与 X 轴一致）、highlights（图内浮层提示框，带 index 表示第几个点）；环形图给出 donut.centerValue/centerLabel/segments（name/value/color）与右侧 legend；控制控件 control 与底部 badge 有则必填。
- `table` 必须填 table：headers 从左到右全部列、rows 逐行逐格照抄（状态标签只抄文字），footer 底部汇总。
- `list` 必须填 list：items 从上到下逐项，含 icon/iconBg（彩色圆形图标底色）。
- 所有可见文字都必须在 texts 或 typed 区块里出现，不能漏。
- elements 覆盖卡片内每个独立元素（图标、文字、按钮、图表区、分隔线等），按视觉顺序排列。
只输出 JSON。"""


SIDEBAR_DETAIL_PROMPT = """这是从设计稿左侧**单独裁剪并放大后的侧边栏**。
请精准解析侧边栏的品牌区、全部导航菜单（逐字照抄、标出选中项）、底部升级卡片、颜色与尺寸。
坐标/尺寸比例相对裁剪后的侧边栏图片：宽度/高度比例 0~1。颜色一律 `#RRGGBB`。
只输出 JSON，不要解释、不要 markdown：
{
  "background": "#0F1235",
  "widthRatioOfPage": 0.168,
  "textColor": "#FFFFFF",
  "mutedTextColor": "#8A8FA8",
  "navItemHeight": 48,
  "navGap": 16,
  "activeBackground": "#3F4EEB",
  "brand": {"name": "品牌名", "tagline": "品牌副标题", "logoIcon": "Boxes", "logoBg": "#3F4EEB", "logoColor": "#FFFFFF"},
  "nav": [{"label": "菜单文案", "selected": true, "icon": "LayoutDashboard"}],
  "upgrade": {"present": true, "title": "底部卡片标题", "desc": "描述文案", "cta": "按钮文案",
              "background": "#191D42", "borderColor": "#2A2F5A", "accentColor": "#3F4EEB", "icon": "Rocket"}
}
要求：nav 从上到下每一项都要，数量不许多也不许少；选中项 selected=true；brand/tagline/upgrade 文案逐字照抄。"""


TOPBAR_DETAIL_PROMPT = """这是从设计稿顶部**单独裁剪并放大后的顶栏**。
请精准解析顶栏的背景色、搜索框占位文字、右侧通知/头像/用户名/角色等全部文字与颜色。
只输出 JSON，不要解释、不要 markdown：
{
  "background": "#FFFFFF",
  "searchPlaceholder": "搜索框占位文字",
  "searchIcon": "Search",
  "userName": "用户名",
  "userRole": "角色/职位",
  "userNameColor": "#121522",
  "userRoleColor": "#8A8F9E",
  "avatarColor": "#3F4EEB",
  "hasNotification": true,
  "notificationColor": "#EF4444",
  "extraTexts": ["顶栏中其它可见文字"]
}
要求：所有文字逐字照抄，看不清留空字符串，不要编造。"""


HEADER_DETAIL_PROMPT = """这是从设计稿主内容区顶部**单独裁剪并放大后的页头区域**（大标题 + 副标题 + 右侧按钮）。
请精准解析全部文字、字号、颜色、按钮样式与位置。坐标用**相对当前裁剪图片的 0~1 比例**。
只输出 JSON，不要解释、不要 markdown：
{
  "title": "主标题逐字照抄",
  "subtitle": "副标题逐字照抄",
  "titleColor": "#121522",
  "subtitleColor": "#7A8194",
  "titleSize": 38,
  "subtitleSize": 17,
  "titleWeight": 700,
  "buttons": [
    {"text": "按钮文案", "primary": false, "background": "#FFFFFF", "textColor": "#121530",
     "borderColor": "#E5E7EB", "borderRadius": 12, "icon": "Calendar",
     "box": {"x": 0.62, "y": 0.0, "w": 0.17, "h": 0.95}}
  ]
}
要求：按钮按从左到右顺序；box 是按钮相对页头裁剪图的归一化矩形；所有文字逐字照抄，禁止编造；没有按钮则 buttons=[]。"""