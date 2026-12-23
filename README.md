# figma-make（设计稿 → 可运行 Vue 3 应用）

上传一张设计稿图片，自动解析需求、规划页面、生成 Vue 3 + TypeScript + Tailwind 代码，真实跑 `vite build` 做运行检查并自动修复，前端通过 Sandpack 实时预览；支持继续用对话的方式对已有代码做增量修改。

## 目录结构

```
figma-make/
├── design.png         # 示例设计稿
├── frontend-vue/      # 前端：Vue 3 + TypeScript + Vite 6 + Pinia + Tailwind CSS 4 + sandpack-vue3
└── server-py/         # 后端：FastAPI + LangGraph（Python）
    ├── app/           # 路由、图节点、提示词
    ├── mcp-server/    # 本地 MCP 服务封装（one-shot-ui）
    ├── templates/     # Sandpack 预览模板 (vue3-ts)
    ├── mock/          # 各节点的 mock 数据
    └── scripts/       # 开发 / 诊断脚本
```

## 快速开始

### 1. 后端（server-py）

```bash
cd server-py
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt   # Windows
copy .env.example .env                          # 填入 DEEPSEEK_API_KEY（以及可选的 GLM / Qwen / OSS 配置）
.venv\Scripts\python scripts\dev_server.py --port 7002
```

### 2. 前端（frontend-vue）

```bash
cd frontend-vue
pnpm install
pnpm dev   # http://localhost:5173，/api 代理到 FastAPI (localhost:7002)
```

## 核心能力

- **设计稿 → 代码（MCP 工作流）**：`designParseNode`（真实调用社区 MCP 服务 `one-shot-ui` 的 `extract` / `tokens` / `plan`）→ `codePlanNode` → `codeGenNode`（并行生成 Vue 3 SFC）→ `assembleNode` → `postProcessNode` → `verifyNode`
- **传统主流程**：设计稿解析 → 需求分析 → 意图/结构/样式/组件/页面/服务等节点按阶段生成 → 组装
- **运行检查**：代码全部组装完成后真跑一次 `vite build`，构建失败时结构化诊断报错并让模型改码后重跑，修复后的文件通过 `files` 事件回推前端预览
- **对话式改代码**：传入已有 `files` 时走增量修改工作流，可回答建议或按指令做样式 / 功能增量修改并重新做运行检查
- **实时预览**：前端使用 Sandpack（`vue-ts` 模板）在浏览器内打包，生成文件通过增量更新触发 HMR，支持版本快照回滚、代码查看与 ZIP 下载

## 接口

| 接口 | 说明 |
|---|---|
| `POST /api/chat` | SSE 流式生成：`{ messages, threadId?, mockConfig?, files? }` |
| `GET /api/template/vue3-ts` | Sandpack 模板文件 `{ "/path": { code } }` |
| `POST /api/upload/image` | 图片上传（配置 `ALI_OSS_*` 走 OSS，否则存本地 `uploads/`） |

## 环境变量

参见 `server-py/.env.example`。`.env` 含密钥，已被 `.gitignore` 忽略，请勿提交。

## License

MIT