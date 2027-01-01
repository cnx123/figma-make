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
# 可选：Windows 本机启用 GPU 加速知识库向量化（DirectML，自动检测，未安装时回退 CPU）
# .venv\Scripts\pip uninstall -y onnxruntime && .venv\Scripts\pip install -r requirements-gpu-windows.txt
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
- **传统主流程**：需求分析（同时产出产品意图与验收标准）→ 能力/UI/组件/结构/样式/页面/服务等节点按阶段生成 → 组装后处理 → DeepSeek 需求验收（逐条核对原始需求并定向修复缺口）→ 运行检查
- **运行检查**：代码全部组装完成后真跑一次 `vite build`，构建失败时结构化诊断报错并让模型改码后重跑，修复后的文件通过 `files` 事件回推前端预览
- **对话式改代码**：传入已有 `files` 时走增量修改工作流，可回答建议或按指令做样式 / 功能增量修改并重新做运行检查
- **实时预览**：前端使用 Sandpack（`vue-ts` 模板）在浏览器内打包，生成文件通过增量更新触发 HMR，支持版本快照回滚、代码查看与 ZIP 下载
- **历史对话**：每轮对话结束后把消息、思维链、版本与生成代码保存到后端；聊天框上方「历史对话」按钮弹出抽屉列表，点击记录即可载入对话与预览；「新建对话」与浏览器刷新都会开启全新对话
- **知识库**：左上角「≡」侧边栏 → 知识库，右上角「添加知识库」上传 Word 文档（`.docx`）：后端章节感知解析 + 语义切分（约 380 字/段，相邻片段首尾重叠约 60 字），用本地中文向量模型 `bge-small-zh-v1.5`（fastembed / ONNX，512 维）分批流式向量化并写入嵌入式向量数据库 Chroma；上传接口立即返回后台入库任务（202），前端实时展示解析 / 向量化进度、百分比与预计剩余时间，关闭弹窗或刷新页面任务继续在后台执行；文档列表支持查看与删除（同时清理向量片段）。新集合 Chroma 只保存向量 + 元数据、不存 documents 全文，并关闭 `#document` FTS 索引（原文由稀疏索引 `texts.bin` 命中时按需读取），`DELETE /api/knowledge/documents/{id}` 先立即移除文档清单/原始文件/稀疏索引并返回（实测 0.02s），Chroma 向量清理与回收改由后台单线程任务执行：删除大文档（≥4096 片段）且剩余片段 ≤8192 时只复制剩余向量快速重建（约 1s）；剩余片段较多时仅后台 `delete(where)`，不再同步重建 9 万+片段的 HNSW（避免删除 19MB 文档耗时 1~2 分钟），检索侧同时按当前清单过滤，后台清理完成前也不会返回已删除文档；旧 HNSW segment 目录在下次启动时自动清理
- **BM25 稀疏索引持久化**：每篇文档的 BM25 倒排统计在入库/重建时于后台并行构建并落盘到 `knowledge/sparse/<docId>/`（10MB / 9.3 万片段约 172MB，构建约 7s，与向量化写库并行完成）；入库完成、服务重启启动预热时加载到内存（冷加载约 0.03s），首次提问不再全量扫描 Chroma 重新切词；旧版本存量文档可用 `python scripts/build_sparse_index.py --all` 一次性补建（服务启动时也会自动补建缺失项）
- **向量化加速**：检测到 `DmlExecutionProvider`（Windows 安装 `requirements-gpu-windows.txt`：`onnxruntime-directml` + `onnx` + `onnxconverter-common`）时自动使用 DirectML GPU 向量化，否则回退 CPU；可用环境变量 `KNOWLEDGE_EMBED_DEVICE=cpu` 强制 CPU。首次启用会把 `model_optimized.onnx` 转成 FP16 + CLS-only 的 `model_dml_fp16.onnx` 缓存到模型目录；向量化按 64 行/批、32 token 对齐分桶、4096 片段/窗执行，Chroma 写库批次 4096（可用 `KNOWLEDGE_EMBED_WRITE_BATCH_SIZE` 调整）。真实 7002 上传 10MB 文档 / 95,336 片段全链路 **123~125s**（解析 3.5s、GPU 向量化 82~84s、Chroma 写库 35~39s，稀疏索引构建约 9s 并行）；已有 95,336 条其他文档向量的隔离库再上传新 10MB 文档 **135.6s**
- **HNSW 检索参数**：启动时会把 Chroma collection 的 `hnsw.ef_search` 调整到 `KNOWLEDGE_HNSW_EF_SEARCH`（默认 1000）并重新获取句柄使其立即生效；相比默认 100，9 万+ 片段新索引的稠密 Top12 命中从 0/14 提升到 4/14（精确余弦 5/14），混合检索耗时仍在 ~35ms
- **重复文档去重**：上传时按原始 `.docx` 内容 SHA-256 与已有文档比对，内容完全相同的重复上传直接复用已有文档与向量索引（实测同一 10MB 文档重新上传约 0.3s 返回，不重复写入向量库，避免重复向量导致 HNSW 插入耗时恶化到 5 分钟以上）
- **账号与知识库权限**：后端真实账号体系（`server-py/app/auth.py`，PBKDF2 加盐密码 + HMAC 签名令牌，首次启动自动创建管理员 `admin / 123456`，数据存于 `%LOCALAPPDATA%/duyi-figma-make/auth/`，可用 `AUTH_DIR` 覆盖）。角色分「管理员 / 普通用户」：仅管理员可上传、删除知识库文档、重建索引与修改文档权限，侧边栏额外提供「用户管理」用于新建 / 编辑 / 重置密码 / 停用 / 删除用户；每篇知识库文档有独立访问权限（`restricted` 仅管理员 + 指定授权用户，或 `public` 所有登录用户；旧文档缺省为 `restricted`）。普通用户只能看到并选择自己被授权的文档，`POST /api/chat` 携带知识库检索时后端会校验登录态（未登录 401）与逐文档授权（未授权 403），检索节点还会按授权范围二次过滤，未授权文档不会参与召回；删除用户会同步清理其授权记录

## 接口

| 接口 | 说明 |
|---|---|
| `POST /api/chat` | SSE 流式生成：`{ messages, threadId?, mockConfig?, files?, knowledgeDocIds? }`；携带知识库检索时需 `Authorization: Bearer <token>`，未登录 401、检索未授权文档 403 |
| `POST /api/auth/login` | 账号密码登录，返回 `{ token, user }`（令牌默认 7 天有效） |
| `GET /api/auth/me` | 当前登录用户信息（校验令牌 / 恢复登录态） |
| `POST /api/auth/logout` | 退出登录 |
| `GET /api/auth/users` | 用户列表（仅管理员） |
| `POST /api/auth/users` | 新建用户 `{ username, password, displayName?, role? }`（仅管理员） |
| `PUT /api/auth/users/{username}` | 修改显示名 / 重置密码 / 调整角色 / 启用停用（仅管理员） |
| `DELETE /api/auth/users/{username}` | 删除用户并清理其知识库授权（仅管理员） |
| `GET /api/template/vue3-ts` | Sandpack 模板文件 `{ "/path": { code } }` |
| `POST /api/upload/image` | 图片上传（配置 `ALI_OSS_*` 走 OSS，否则存本地 `uploads/`） |
| `GET /api/conversations` | 历史对话列表（按最近更新倒序） |
| `GET /api/conversations/{id}` | 单条历史对话完整内容（消息 / 思维链 / 版本 / 代码文件） |
| `PUT /api/conversations/{id}` | 保存或更新对话快照 |
| `DELETE /api/conversations/{id}` | 删除某条历史对话 |
| `GET /api/knowledge/documents` | 当前用户可访问的知识库文档列表与片段总数（需登录；管理员可见全部并附带权限配置） |
| `POST /api/knowledge/documents` | 上传 Word 文档（multipart `file`，仅 `.docx`，≤20MB，仅管理员），校验后立即返回 `202` 与后台入库任务 `job`（`jobId`） |
| `GET /api/knowledge/jobs?active=true` | 后台入库任务列表（仅管理员；`active=true` 只返回排队 / 解析 / 向量化中的任务，用于刷新后恢复进度） |
| `GET /api/knowledge/jobs/{jobId}` | 查询单个入库任务进度（仅管理员；`status` / `progress` / `processedChunks` / `totalChunks` / `etaSeconds` / `document` / `error`） |
| `PUT /api/knowledge/documents/{id}/permissions` | 设置文档访问权限 `{ mode: "restricted" \| "public", allowedUsers: [...] }`（仅管理员） |
| `DELETE /api/knowledge/documents/{id}` | 删除知识库文档及其全部向量片段（仅管理员，同时清理该文档的持久化稀疏索引） |
| `POST /api/knowledge/reindex` | 按最新切分规则重建指定/全部文档索引（仅管理员；同步，重建完成后自动刷新稀疏索引） |

### 知识库权限测试

```powershell
# 隔离实例上的 46 项权限全链路验证 (需先以临时 AUTH_DIR / KNOWLEDGE_DIR 启动 7099 端口测试实例)
server-py\.venv\Scripts\python.exe test-data\kb_permission_e2e.py <随机后缀>
# 检索节点授权兜底 + 权限判定纯函数单测 (无需启动服务)
server-py\.venv\Scripts\python.exe test-data\kb_permission_retrieval_unit.py
```

## 环境变量

参见 `server-py/.env.example`。`.env` 含密钥，已被 `.gitignore` 忽略，请勿提交。

账号相关可选变量：`AUTH_DIR`（账号数据目录，默认 `%LOCALAPPDATA%/duyi-figma-make/auth`）、`AUTH_TOKEN_TTL_SECONDS`（登录令牌有效期，默认 604800 秒）、`AUTH_ADMIN_USERNAME` / `AUTH_ADMIN_PASSWORD`（首次初始化时内置管理员的账号与密码，默认 `admin / 123456`）。

## License

MIT