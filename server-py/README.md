# server-py — FastAPI + LangGraph 后端 (Vue 3 输出版)

原 `server/` (Express + LangGraph.js) 的 Python 移植，Traditional 主流程全量迁移，
AI 生成产物从 React TSX 改为 **Vue 3 SFC** (`<script setup lang="ts">` + Tailwind)。

## 快速开始

```bash
cd server-py
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt   # Windows
copy .env.example .env                          # 填入 DEEPSEEK_API_KEY
.venv\Scripts\python -m uvicorn app.main:app --host 0.0.0.0 --port 7002
# 推荐: 改代码自动重启(比 --reload 可靠, 见下文 dev_server)
.venv\Scripts\python scripts\dev_server.py --port 7002
```

## 接口 (与原版契约一致)

| 接口 | 说明 |
|---|---|
| `POST /api/chat` | SSE 流式生成。body: `{ messages, threadId?, mockConfig?, files? }`（`files` 为上次生成的 `{路径: 代码}`，用于对话式修改）。事件类型: analysis/.../files/verify/done/error，对话式修改另有 editIntent/reply/editApply |
| `GET /api/template/vue3-ts` | Sandpack 模板文件 `{ "/path": { code } }` |
| `POST /api/upload/image` | 图片上传（配置 `ALI_OSS_*` 走 OSS，否则存本地 `uploads/`，返回 `/api/uploads/<name>`） |

## 三条工作流 (自动路由)

`POST /api/chat` 按请求内容自动选路：

| 条件 | 走哪条 |
|---|---|
| 最后一条用户消息带 `attachments` 图片 | **MCP 工作流**（设计稿 → 代码） |
| 带 `files`（且含 `/src/` 文件）、无新图片 | **对话式修改工作流**（改已有代码 / 回答建议） |
| 消息说「重新创建一个 / 换一个应用 / 从零做」 | 忽略旧文件，**从零重跑标准流程** |
| 纯文本、无文件 | **Traditional 主流程** |

> 前端 `useChat` 用 `looksLikeNewBuild()` 做同一套判断，命中时不把 `files` 发给后端；
> 后端 `_wants_new_build()` 再兜一层，避免别的客户端带旧文件误走增量修改。

### MCP 工作流 (设计稿图片 → 代码)

```
designParseNode   → codePlanNode → codeGenNode → assembleNode → postProcessNode → verifyNode
DeepSeek Flash 识图   DeepSeek       DeepSeek 并行     复用主流程组装                 真跑构建 + 自动修复
```

- **designParseNode**: 布局、颜色、文字全部交给 **DeepSeek Flash 视觉识图**（`VISION_MODEL=deepseek-flash`，
  不再依赖 one-shot-ui MCP 与本地像素测量）：
  1. 先整图调用一次，解析页面类型、侧边栏/顶栏/页头、色板、字体规范、卡片网格与每张卡片的 bbox；
  2. 再按 bbox 用 PIL 裁剪放大（长边 1400px，最多放大 2.6 倍），并发调用 DeepSeek Flash 精细解析侧边栏、
     顶栏、页头和每张卡片，逐字读取文案、内部元素 0~1 坐标、`#RRGGBB` 颜色、字号、指标数值、图表系列/坐标轴/
     环形图分段、表格行列与列表项；
  3. 归一化为 `blueprint + vision + designSpec`，布局壳（`SideNav/TopBar/Page`）按大模型给出的几何/颜色/
     文案/图标确定性渲染，卡片组件由 DeepSeek 按解析出的卡片规范 JSON 生成；
  4. 视觉调用关闭深度思考（`thinking: disabled`）并强制 JSON 输出，解析更稳定、延迟更低。
- **codePlanNode**: DeepSeek 结构化输出文件规划（1 页面 + 2~5 组件，含每个文件对应的设计稿区域）。
- **codeGenNode**: DeepSeek 并行生成 Vue 3 SFC（Tailwind 任意值语法精确还原 hex/px/字号），
  `router.ts` 与 `styles.css` 由程序确定性生成。
- **verifyNode**: 生成的代码全部组装完之后才跑一次真实 `vite build`（临时目录，不污染项目、
  不触发 `--reload`），构建失败时把报错和出错文件交给模型修复，最多 `VERIFY_FIX_ROUNDS` 轮，
  修完的文件通过 `files` 事件回推给前端预览。
- 事件类型：`designParse` / `codePlan` / `codeGen` / `files` / `verify`（前端思维链按 MCP 流程渲染）。

### 需求验收 (requirementCheck) 说明

标准生成流程在 `postProcessNode` 之后、`verifyNode` 之前新增 **requirementCheckNode**，
用 DeepSeek 做「用户需求 → 最终代码」的语义闭环验收：

- **一次调用合并 analysis/intent**：`analysisNode` 同时产出需求分析、产品意图 `intent` 和
  3~6 条 `acceptanceCriteria`（页面/功能/交互/玩法/关键文案/视觉要求），后续能力规划、
  页面/组件/布局/router 生成都会带上验收项，避免偏离用户原始需求。
- **全量需求验收（提速）**：把用户原始需求 + acceptanceCriteria + 项目代码快照（router/页面/
  数据/composables/组件优先给去掉样式类后的压缩代码，其余给交互摘要，总量 60K 字符严格封顶）
  交给 DeepSeek 逐条核对，只报有代码证据的 blocker/major 缺口（写错业务、缺页面/交互不可用/占位假按钮等）。
- **最小定向修复 + 小 prompt 定向复审**：缺口只修涉及文件（最多 3 个），保留现有组件接口/路由/无关代码；
  修完只把「原缺口 + 修复后文件」发给模型做定向复审（通常 1~3 秒），不再重复全量验收。
  仍有缺口则继续下一轮，最多 `VERIFY_REQUIREMENT_ROUNDS`（默认 2）轮；修复文件通过 `files` 事件
  回推前端，最终由 `verifyNode` 真跑 `vite build` 兜底。
- **不再整体超时跳过**：每次模型调用单独限时（`REQUIREMENT_CHECK_TIMEOUT_SEC`，默认 90 秒）并重试，
  超时只重试该次调用（首轮重试自动改用更紧凑快照），整个节点必须拿到明确验收结论；模型调用持续失败时
  标记验收失败并重试整段，而不是伪装成「通过/跳过」。

| 环境变量 | 默认 | 作用 |
|---|---|---|
| `REQUIREMENT_CHECK_ENABLED` | `1` | 设为 `0` 关闭需求验收节点 |
| `VERIFY_REQUIREMENT_ROUNDS` | `2` | 需求缺口定向修复最多轮数（0~3） |
| `REQUIREMENT_CHECK_TIMEOUT_SEC` | `90` | 单次模型调用超时（秒，20~180），超时自动重试而非跳过 |

### 运行检查 (verify) 说明

| 环境变量 | 默认 | 作用 |
|---|---|---|
| `VERIFY_ENABLED` | `1` | 设为 `0` 关闭整步检查（最快，但不保证可构建） |
| `VERIFY_FIX_ROUNDS` | `2` | 模型改码修复的最多轮数；报告失败但不阻塞已生成代码的前端预览 |
| `VERIFY_STRUCTURAL_ROUNDS` | `3` | 结构性修复（补缺失文件 / 修 router）的独立预算 |
| `VERIFY_BUILD_TIMEOUT` | `180` | 单次 `vite build` 超时（秒） |
| `VERIFY_INSTALL_TIMEOUT` | `240` | 缺依赖时 `pnpm add` 超时（秒） |

**自动修复覆盖的报错类型**

构建失败后先让大模型做一次**结构化诊断**（`app/prompts/verify.py` + `BuildDiagnosis`）：
读真实构建日志 + 项目文件清单，输出 `category`（syntax / import_export / missing_file /
router / dependency / type / style）、要修的 `files`、一句话根因 `reason`、具体改法 `fixPlan`。
诊断结果决定改哪个文件、并把改法注入到改码提示词里；诊断失败时自动退回日志正则解析。
`verify` 事件里会带上 `diagnosis`，前端思维链显示「诊断：…」。

| 报错 | 处理方式 |
|---|---|
| 标签未闭合 / 语法错误 / 类型错误 | 把日志 + 出错文件交给模型改，改完重跑 |
| `"X" is not exported by "Y"` | 优先在被导入文件补导出（多个缺失一次补齐），兜底改用已有导出 |
| `Could not resolve "./pages/X.vue" from "src/router.ts"` | 让模型按项目现有风格补齐缺失页面/组件；补不出来再确定性删掉该路由 |
| router.ts 的错误 import（如从 `vue-router` 引 `defineComponent`） | 确定性修正来源，修不动按现有页面重建 router |
| 缺第三方依赖 | 自动 `pnpm add` 一次再重跑 |

可修范围覆盖 `/src/{components,pages,layouts,composables,utils,services,types,stores,hooks}` 下的 `.vue|.ts`。

构建目录在系统临时目录 `duyi-figma-make-verify`，首次运行会在该目录真实安装依赖
（`pnpm install --ignore-scripts --config.confirmModulesPurge=false`，之后复用）；
构建命令直接跑 `node node_modules/vite/bin/vite.js build`，绕开 `pnpm exec` 的依赖状态检查
（它在无 TTY 环境下会中断）。Windows 下 `--reload` 模式使用 SelectorEventLoop，
所以命令统一放在工作线程里执行（`asyncio.to_thread`）。

### 对话式修改 + 项目记忆

「重新创建 / 重新走流程 / 重做 / 换一个应用 / 从零做 / 清空重来」= 新建，不是修改：
前端会清空预览文件、版本快照与项目名（聊天记录保留），且不把旧 `files` 发给后端；
后端 `NEW_BUILD_REGEX` 二次兜底，命中即忽略旧文件走标准全量流程。上传设计稿（MCP）同样视为新建。

```
editIntentNode ─┬─(action=answer)─→ END（只给建议/答复，不改代码）
                └─(action=modify)─→ editApplyNode → editAssembleNode → postProcessNode → verifyNode → selfCheckNode
```

- **editIntentNode**: 判断这轮是「回答」还是「改代码」，产出 `reply`（给用户看的回复）、
  `targets`（要改的文件，最多 3 个）、`plan`（改法要点）、`memoryNotes`（值得长期记住的偏好）。
- **editApplyNode**: 只重写 `targets` 里的文件，多文件并行；每个文件最多 2 次尝试。
- **editAssembleNode**: 合并改动 → 重新扫描依赖、同步 `package.json`。
- **postProcessNode → verifyNode**: 与主流程同一套运行检查，改完自动构建校验，
  报错自动修复，修复结果通过 `files` + `verify` 事件回推前端预览。
- **项目记忆**: `memory_store.py` 把 `memoryNotes` 去重累积到
  `%LOCALAPPDATA%\duyi-figma-make\memory\<memoryKey>.json`（放在项目外，不会触发 `--reload`），
  下一轮把记忆注入意图判断与改码提示词，所以「按上次说的风格改」这类要求能被理解。
  `memoryKey` 由 `threadId` 去掉 `-v<数字>` 版本后缀得到，同一会话的多个版本共享记忆。

### 修改自测 (selfCheck) 与自检脚本

**selfCheckNode**（改码链路的最后一步）先做确定性核对，再调用 **DeepSeek 对全量项目代码做验收复核**，
避免「模型说改好了 / 构建过了」但其实没改到点上，也避免只盯 diff 导致的臆测和误报：

| 检查 | 判定 |
| --- | --- |
| 真的产生了 diff | 改动文件数 > 0（忽略自动同步的 `/package.json`）与构建通过是硬条件 |
| 需求要素落到代码 | 只把 hex/px、明确替换/新增的字面量当硬性检查；「淘宝式电商」等风格/主题/泛化词不进入字面量校验 |
| 旧内容被替换 | 「把 A 改成 B」/「删掉 A」里的精确旧字面量不能残留在改动内容里 |
| DeepSeek 全量复核 | 把**所有项目文件**完整源码 + 本轮 diff + 计划/验收要点发给 DeepSeek 主模型；核对需求是否真正渲染/生效，以及 props/emit、类型、数据字段、路由、导入导出等跨文件契约是否闭环；只报有代码证据的阻塞问题 |
| 自动重修闭环 | 复核不通过时带反馈重修（默认最多 3 轮，`EDIT_REPAIR_ROUNDS` 可调），重修目标可包含复核建议的 types/data/router 等关联文件（最多 6 个）；轮次用完后仍有争议时再做一次「最终确认」复核，只有确凿阻塞问题才判失败 |

结果作为 `selfCheck` 事件推给前端（步骤名「修改自测」），`ok=false` 时该步骤标红并给出原因，
文件与预览不受影响（已经修好的代码照常可用）。

**`scripts/self_check.py`**：一条命令验证「这轮改动是否真的生效」：

```bash
cd server-py
.\.venv\Scripts\python.exe scripts\self_check.py          # 全量, 约 2-3s
.\.venv\Scripts\python.exe scripts\self_check.py --fast   # 跳过真实 vite build
```

检查项：关键符号在位（防 `_dedupe_routes` 那种函数被吞掉的 NameError）、去重规则、
postProcess 不抛异常、自测规则本身、真实 `vite build`、**服务是否在跑旧代码**。
最后一项读 `/api/health` 的 `processStart`，任何模块文件 mtime 晚于进程启动时间即判定
「服务在跑旧代码」，直接指出来要重启——历史上「改好了还报错」基本都是这个原因。

**`scripts/dev_server.py`**：Windows 上 `uvicorn --reload` 常出现 `Reloading...` 之后
worker 不复活（旧进程继续服务旧代码）。这个脚本轮询 `app/**.py` 的 mtime，一变就杀掉
uvicorn 子进程重新拉起，行为确定：

```bash
.\.venv\Scripts\python.exe scripts\dev_server.py --port 7002
```

验证脚本：`scripts/e2e_mcp_test.py`（上传→DeepSeek Flash 识图→DeepSeek 规划/生成→真跑构建端到端）；
旧 `scripts/verify_mcp.py` / `mcp_client.py` 仅保留作历史参考，主流程已不再调用 one-shot-ui。
`scripts/test_verify.py`（运行检查自测：`--break` 会注入语法错误验证自动修复闭环）。

> 注：`vue-router` 固定 `4.5.0`。4.6+ 的 `vue-router.prod.cjs` 含 Sandpack（vue-cli 内置旧版 Babel）无法解析的语法，会导致预览报 `SyntaxError`。

## 流程节点 (19 个)

analysis(含产品意图+验收标准) → capability → ui → component → structure →
type → utils → mockData → service → hooks(composables) → componentSubgraph(并行) →
pageSubgraph(并行) → layout → styleGen → appGen(router.ts) → assemble → postProcess →
requirementCheck(DeepSeek 需求验收+定向修复) → verify

> 原 `intentNode` 已合并进 `analysisNode`（一次调用产出 intent + acceptanceCriteria）；
> 原 `dependencyNode` 静态占位节点已删除（依赖扫描由 `assembleNode` 按真实 import 完成）。
> 分析/规划/生成节点全部跑完后才组装，再依次做需求验收与运行检查（真跑 `vite build`）。

### 生成代码去重（postProcess）

`app/code_cleaner.py` 在 `postProcessNode` 里做纯规则去重，只压「完全一致」的重复，
避免模型重复输出把页面写两遍：

- 重复 `import` 语句只留一条
- 连续重复行、紧挨着写两遍的代码块（>=3 行）压成一遍
- `router.ts` 里同一 `path` 的路由只留第一条
- `navItems / menuItems / columns / tabs / stats / metrics / list` 这类数组里完全相同的条目去重
- 页面里公共壳层组件（SideNav / SideBar / TopBar / AppHeader…）重复出现只留第一处
  （列表项里的 MetricCard / Badge 等重复是正常渲染，不动）

`postProcessNode` 还会对「页面没挂公共布局组件」打 `布局提醒` 日志，便于定位布局不一致。

## 与原版的关键差异

- 生成产物: `.vue` SFC / `/src/composables/useXxx.ts` / `/src/router.ts`(vue-router 4 Hash 模式)
- 依赖版本表改为 Vue 生态 (lucide-vue-next / vue-chartjs / @vueuse/core 等)
- `appGenNode` 生成 `router.ts` (原版生成 App.tsx)；App.vue/main.ts 由模板固定提供
- 前端预览使用 sandpack `vue-ts` 模板 (浏览器本地打包器)；模板中的
  index.html/vite.config.ts/tsconfig 供 ZIP 下载后本地 `npm i && npm run dev` 运行
- `postProcessNode` 为轻量标准化检查 (代码围栏/导入契约), AST 级规则修复仍未做;
  可构建性由 `verifyNode` 真跑 `vite build` + 模型修复兜底
- Figma 直连流程未移植 (二期)，请求含 Figma 链接时返回明确的 error 事件
- Mock 机制保留 (MOCK_MODE / mockConfig)，默认关闭全真实调用；
  `python scripts/gen_mocks.py` 可生成一套 Vue 3 待办应用夹具用于无 Key 联调