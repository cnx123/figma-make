# 阿里云 ECS 部署说明（Docker Compose）

## 架构

```
用户浏览器 ──▶ nginx 容器 (frontend, :80)
                 ├── /            → 前端静态产物 (Vue 3 构建结果)
                 └── /api/*       → 反向代理（SSE 不缓冲、超时 30min）──▶ backend 容器 (:7002, FastAPI + LangGraph)
                                                                          ├── Node 22 + pnpm（verifyNode 真跑 vite build 并自动修复）
                                                                          └── 内置 MCP 服务 one-shot-ui（设计稿解析）
```

| 文件 | 作用 |
|---|---|
| `Dockerfile.backend` | 后端镜像：Python 3.12 + Node 22 + pnpm，pip 用阿里云镜像、npm 用 npmmirror |
| `Dockerfile.frontend` | 前端镜像：Node 构建 → nginx 托管 + 反代 |
| `nginx.conf` | nginx 站点配置（SPA fallback、`/api` SSE 透传、上传大小 30MB） |
| `docker-compose.yml` | 编排：backend / frontend，持久化 uploads、项目记忆、verify 缓存 |
| `deploy.sh` | 在 ECS 上一键安装 Docker、拉代码、检查 `.env`、构建启动、健康检查 |
| `../.dockerignore` | 排除 node_modules / .venv / 日志 / 上传目录等 |

## 部署步骤

**1. 服务器准备**

- 阿里云 ECS，建议 Ubuntu 22.04/24.04 或 Alibaba Cloud Linux 3，2 核 4GB 起（运行检查会跑 `pnpm install` + `vite build`，建议 2C4G 以上）
- 安全组入方向放行 TCP 80（或自定义 `HTTP_PORT`）；需要 HTTPS 时再放行 443

**2. 拉代码并执行部署脚本**（在 ECS 上）

```bash
sudo mkdir -p /opt && cd /opt
sudo git clone https://github.com/cnx123/figma-make.git
cd figma-make

# 填写密钥（.env 被 .gitignore 忽略，不会进仓库）
sudo cp server-py/.env.example server-py/.env
sudo vim server-py/.env        # 至少填 DEEPSEEK_API_KEY；可选 QWEN_API_KEY / GLM_API_KEY / ALI_OSS_*

sudo bash deploy/deploy.sh
```

或者已把仓库放在本地目录时直接运行：`sudo APP_DIR=$(pwd) bash deploy/deploy.sh`。

脚本会依次：
1. 未装 Docker 时用 `get.docker.com --mirror Aliyun` 安装；
2. `git fetch/reset` 更新代码（已有目录）或 `git clone`；
3. 校验 `server-py/.env` 中的 `DEEPSEEK_API_KEY`；
4. 缺失 OCR 语言包 `eng.traineddata` 时自动下载（也可从本地 `server-py/eng.traineddata`、`server-py/mcp-server/eng.traineddata` 上传）；
5. `docker compose up -d --build`；
6. 轮询 `http://127.0.0.1/api/health` 直到就绪，并输出公网访问地址。

**3. 可选环境变量（docker-compose 读取）**

| 变量 | 默认值 | 说明 |
|---|---|---|
| `HTTP_PORT` | `80` | 对外端口，`HTTP_PORT=8080 sudo -E bash deploy/deploy.sh` |
| `PIP_INDEX_URL` | `https://mirrors.aliyun.com/pypi/simple/` | pip 源，海外 ECS 可改回官方源 |
| `NPM_REGISTRY` | `https://registry.npmmirror.com` | npm 源 |

## 运维

```bash
cd /opt/figma-make/deploy
sudo docker compose ps
sudo docker compose logs -f backend
sudo docker compose restart backend
sudo docker compose up -d --build        # 更新代码后重新构建
sudo docker compose down                 # 停止（数据卷保留）
```

- 数据卷：`uploads`（上传的设计稿）、`memory`（项目级长期记忆）、`verify_tmp`（运行检查 node_modules 缓存）
- 后端不直接暴露端口，仅 nginx 通过内网 `backend:7002` 访问；后端容器另有 `/api/health` 健康检查

## 注意事项

- **运行检查需要外网 npm**：`verifyNode` 会在临时目录执行 `pnpm install` / `pnpm add`，ECS 需能访问 npm 源（npmmirror 即可）。
- **SSE 长连接**：一次生成含多节点 + 自动修复可能数分钟，nginx 已设置 `proxy_buffering off` 与 1800s 超时。
- **HTTPS（麦克风必需）**：nginx 同时监听 80（跳转 HTTPS + ACME 校验）与 443，证书挂载自 `../certs/fullchain.pem`、`../certs/privkey.pem`（`certs/` 已加入 `.gitignore`，不入库）。ECS 可直接用 Let's Encrypt 的 IP 证书（`certbot 5.4+ --preferred-profile shortlived --ip-address <公网IP>`，有效期约 6 天，由 `certbot.timer` 自动续期并在 deploy hook 中复制证书、reload nginx）；如需绑定已备案域名，将证书替换为域名证书即可。安全组需放行 TCP 443。
- **密钥安全**：`.env` 与 `certs/` 不入库；部署机文件权限建议 `chmod 600 server-py/.env certs/privkey.pem`。