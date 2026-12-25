# frontend-vue — Vue 3 前端

原 `frontend/` (Next.js 16 + React 19) 的 Vue 3 移植，UI 与交互逻辑保持一致。

## 技术栈

- Vue 3.5 + TypeScript + Vite 6
- Pinia (替代 zustand)
- Tailwind CSS 4 (@tailwindcss/vite)
- sandpack-vue3 (替代 @codesandbox/sandpack-react)，预览模板 `vue-ts`
  —— 浏览器本地打包器，不依赖 CodeSandbox 云端 Nodebox
- lucide-vue-next / vue-sonner / jszip

## 快速开始

```bash
cd frontend-vue
pnpm install
pnpm dev   # http://localhost:5173, /api 代理到 FastAPI (localhost:7002)
```

## 结构

```
src/
  components/    AppShell / ChatPanel / ThoughtChain / VersionCard /
                 PreviewPanel / PreviewToolbar / BuildingLoadingOverlay /
                 SandpackView / SandpackContent(.ts)
  composables/   useChat (SSE 事件 -> 思维链/版本/预览)
  stores/        chat (消息/思维链/版本) / sandpack (预览状态)
  services/      api (streamChat SSE / 模板 / 图片上传)
  constants/     chat (阶段/步骤元数据) / config
  lib/           downloadCode (JSZip 打包, 含 Vite 本地运行配置)
```

## 关键机制

- SSE 事件链: analysis(含产品意图+验收标准) → capabilities → … → files → requirementCheck(DeepSeek 需求验收) → verify(运行检查) → done
- 思维链按 5 阶段聚合 (规划/基础建设/逻辑构建/视图构建/应用组装)，阶段完成自动折叠
- 生成文件通过 `sandpack.updateFile` 增量更新触发 HMR；版本回滚导致文件集缩小时强制重挂载
- 版本快照支持回滚；代码视图支持文件树 + 多标签编辑 + ZIP 下载