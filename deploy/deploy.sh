#!/usr/bin/env bash
# 一键在阿里云 ECS（Ubuntu / Debian / Alibaba Cloud Linux / CentOS）上部署 figma-make
#
# 用法（在 ECS 上拉到仓库后执行）：
#   sudo bash deploy/deploy.sh
#   HTTP_PORT=8080 sudo -E bash deploy/deploy.sh     # 改对外端口
#   APP_DIR=~/figma-make sudo -E bash deploy/deploy.sh
#
# 前提：安全组入方向放行对应端口（默认 80）；server-py/.env 已填好 DEEPSEEK_API_KEY
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/cnx123/figma-make.git}"
APP_DIR="${APP_DIR:-/opt/figma-make}"
HTTP_PORT="${HTTP_PORT:-80}"
BRANCH="${BRANCH:-main}"
TESSDATA_URL="${TESSDATA_URL:-https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/eng.traineddata}"

log() { printf '\033[1;32m[deploy]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[warn]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2; exit 1; }

SUDO=""
[ "$(id -u)" -ne 0 ] && SUDO="sudo"

# ---------- 1. Docker & Compose ----------
if ! command -v docker >/dev/null 2>&1; then
  log "未检测到 Docker，使用阿里云镜像源安装 ..."
  curl -fsSL https://get.docker.com -o /tmp/get-docker.sh
  ${SUDO} sh /tmp/get-docker.sh --mirror Aliyun
  ${SUDO} systemctl enable --now docker
fi

if docker compose version >/dev/null 2>&1; then
  COMPOSE="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE="docker-compose"
else
  log "安装 docker compose 插件 ..."
  if command -v dnf >/dev/null 2>&1; then
    ${SUDO} dnf install -y docker-compose-plugin || true
  elif command -v yum >/dev/null 2>&1; then
    ${SUDO} yum install -y docker-compose-plugin || true
  elif command -v apt-get >/dev/null 2>&1; then
    ${SUDO} apt-get update -y && ${SUDO} apt-get install -y docker-compose-plugin || true
  fi
  if docker compose version >/dev/null 2>&1; then
    COMPOSE="docker compose"
  else
    die "docker compose 不可用，请手动安装后重试"
  fi
fi

# ---------- 2. 拉取 / 更新代码 ----------
if [ -d "$APP_DIR/.git" ]; then
  log "更新代码: $APP_DIR ($BRANCH)"
  ${SUDO} git -C "$APP_DIR" fetch --depth 1 origin "$BRANCH"
  ${SUDO} git -C "$APP_DIR" reset --hard "origin/$BRANCH"
else
  log "克隆代码: $REPO_URL -> $APP_DIR"
  ${SUDO} mkdir -p "$(dirname "$APP_DIR")"
  ${SUDO} git clone --depth 1 -b "$BRANCH" "$REPO_URL" "$APP_DIR"
fi

# ---------- 3. 检查密钥配置 ----------
ENV_FILE="$APP_DIR/server-py/.env"
if [ ! -f "$ENV_FILE" ]; then
  ${SUDO} cp "$APP_DIR/server-py/.env.example" "$ENV_FILE"
  die "已生成 $ENV_FILE，请填入 DEEPSEEK_API_KEY（以及按需填写其他配置）后重新执行本脚本"
fi
if grep -qE '^DEEPSEEK_API_KEY=(sk-xxxxxxxx)?\s*$' "$ENV_FILE"; then
  die "$ENV_FILE 里的 DEEPSEEK_API_KEY 尚未填写，填好后重新执行"
fi

# ---------- 4. OCR 语言包（tessdata，未入库，缺失时自动下载） ----------
for f in "$APP_DIR/server-py/eng.traineddata" "$APP_DIR/server-py/mcp-server/eng.traineddata"; do
  if [ ! -s "$f" ]; then
    log "下载 OCR 语言包 -> $f"
    if ! ${SUDO} curl -fL --retry 3 --connect-timeout 15 -o "$f" "$TESSDATA_URL"; then
      warn "eng.traineddata 下载失败，设计稿 OCR 解析可能受影响；可手动上传到 $f 后重跑"
    fi
  fi
done

# ---------- 5. 构建并启动 ----------
log "构建镜像并启动容器（首次需要几分钟）..."
cd "$APP_DIR/deploy"
${SUDO} env HTTP_PORT="$HTTP_PORT" $COMPOSE up -d --build

# ---------- 6. 健康检查 ----------
log "等待服务就绪 ..."
OK=0
for _ in $(seq 1 60); do
  if curl -fsS --max-time 4 "http://127.0.0.1:${HTTP_PORT}/api/health" >/dev/null 2>&1; then
    OK=1
    break
  fi
  sleep 2
done

if [ "$OK" -ne 1 ]; then
  warn "健康检查未通过，最近日志："
  ${SUDO} env HTTP_PORT="$HTTP_PORT" $COMPOSE logs --tail 60 || true
  die "部署失败，请根据以上日志排查"
fi

PUBLIC_IP="$(curl -fsS --max-time 2 http://100.100.100.200/latest/meta-data/eipv4 2>/dev/null || true)"
[ -z "$PUBLIC_IP" ] && PUBLIC_IP="$(curl -fsS --max-time 2 http://100.100.100.200/latest/meta-data/public-ipv4 2>/dev/null || true)"
[ -z "$PUBLIC_IP" ] && PUBLIC_IP="<ECS公网IP>"

log "部署完成 ✅"
log "访问地址: http://${PUBLIC_IP}$([ "$HTTP_PORT" = "80" ] && echo "" || echo ":${HTTP_PORT}")"
log "接口文档: http://${PUBLIC_IP}$([ "$HTTP_PORT" = "80" ] && echo "" || echo ":${HTTP_PORT}")/api/health"
log "常用命令: cd ${APP_DIR}/deploy && ${SUDO} docker compose logs -f backend | restart | ps | down"
log "提醒: 请在阿里云控制台安全组放行 TCP ${HTTP_PORT} 入方向"