#!/usr/bin/env bash
# Server Panel 一键安装脚本（Ubuntu / Debian，需 root）。
# 用法：sudo ./scripts/install.sh [--no-watchdog] [--no-start]
# 说明：安装到 /opt/server-panel（按时间戳保留最近 5 个 release），数据在 /var/lib/server-panel，
#       备份在 /var/backups/server-panel，环境变量在 /etc/server-panel/env。
#       同时安装 systemd 服务与看门狗定时器（每 10 秒探测 /api/health，连续 3 次失败自动重启）。
set -euo pipefail

APP_NAME="server-panel"
INSTALL_ROOT="/opt/${APP_NAME}"
RELEASES_DIR="${INSTALL_ROOT}/releases"
DATA_DIR="/var/lib/${APP_NAME}"
BACKUP_DIR="/var/backups/${APP_NAME}"
ENV_DIR="/etc/${APP_NAME}"
ENV_FILE="${ENV_DIR}/env"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TS="$(date +%Y%m%d%H%M%S)"
RELEASE_DIR="${RELEASES_DIR}/${TS}"
WITH_WATCHDOG=1
NO_START=0

for arg in "$@"; do
  case "$arg" in
    --no-watchdog) WITH_WATCHDOG=0 ;;
    --no-start) NO_START=1 ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    *) echo "未知参数：$arg（支持 --no-watchdog / --no-start）" >&2; exit 2 ;;
  esac
done

if [[ "$(id -u)" -ne 0 ]]; then
  echo "请使用 root 或 sudo 运行：sudo ./scripts/install.sh" >&2
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "未找到 python3，请先安装 Python 3.10+（apt-get install -y python3）" >&2
  exit 1
fi
if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
  echo "需要 Python 3.10+，当前：$(python3 --version 2>&1)" >&2
  exit 1
fi

mkdir -p "${RELEASE_DIR}" "${DATA_DIR}/fs-root" "${BACKUP_DIR}" "${ENV_DIR}"
cp -a "${SRC_DIR}/." "${RELEASE_DIR}/"
rm -rf "${RELEASE_DIR}/data"

if [[ -d "${INSTALL_ROOT}/data" && ! -f "${DATA_DIR}/panel.db" ]]; then
  cp -a "${INSTALL_ROOT}/data/." "${DATA_DIR}/"
fi

if [[ ! -f "${ENV_FILE}" ]]; then
  ADMIN_PASSWORD="$(python3 - <<'PY'
import secrets
print(secrets.token_urlsafe(18))
PY
)"
  cat > "${ENV_FILE}" <<EOF
PANEL_HOST=127.0.0.1
PANEL_PORT=8787
PANEL_DATA_DIR=${DATA_DIR}
PANEL_FILE_ROOT=/
PANEL_BACKUP_DIR=${BACKUP_DIR}
PANEL_NGINX_ROOT=/etc/nginx
PANEL_ENABLE_EXEC=1
PANEL_ALLOW_SYSTEM_BACKUP_PATHS=0
PANEL_ADMIN_USER=admin
PANEL_ADMIN_PASSWORD=${ADMIN_PASSWORD}
PANEL_COOKIE_SECURE=1
# 看门狗（systemd timer）探测地址；留空则使用 http://127.0.0.1:\${PANEL_PORT}/api/health
PANEL_WATCHDOG_URL=
EOF
  chmod 600 "${ENV_FILE}"
  echo "已生成初始密码文件：${ENV_FILE}（PANEL_ADMIN_PASSWORD）"
fi

ln -sfn "${RELEASE_DIR}" "${INSTALL_ROOT}/current"

# 安装主服务单元（systemd 存在时）；看门狗统一交给 scripts/install_watchdog.sh（含 cron 回退）
HAS_SYSTEMD=0
if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
  HAS_SYSTEMD=1
fi

if [[ "${HAS_SYSTEMD}" -eq 1 ]]; then
  cp -f "${RELEASE_DIR}/deploy/${APP_NAME}.service" "/etc/systemd/system/${APP_NAME}.service"
  systemctl daemon-reload
  systemctl enable "${APP_NAME}"
  if [[ "${NO_START}" -eq 0 ]]; then
    systemctl restart "${APP_NAME}"
  else
    echo "--no-start：已安装但未启动服务，可稍后执行 systemctl start ${APP_NAME}"
  fi
else
  echo "未检测到运行中的 systemd：代码已安装到 ${RELEASE_DIR}，但未注册服务；可手动运行 python3 ${RELEASE_DIR}/run.py，或改用 Docker 部署。"
fi

if [[ "${WITH_WATCHDOG}" -eq 1 && "${NO_START}" -eq 0 ]]; then
  bash "${RELEASE_DIR}/scripts/install_watchdog.sh" install || echo "看门狗安装失败，可稍后手动执行：sudo ./scripts/install_watchdog.sh install" >&2
else
  echo "未启用看门狗（--no-watchdog 或 --no-start）"
fi

# 健康检查（最多等 15 秒）
if [[ "${NO_START}" -eq 0 && "${HAS_SYSTEMD}" -eq 1 ]]; then
  PORT="$(grep -E '^PANEL_PORT=' "${ENV_FILE}" | tail -1 | cut -d= -f2 | tr -d '[:space:]' || true)"
  PORT="${PORT:-8787}"
  HEALTH="$(python3 - "${PORT}" <<'PY' || true
import json, sys, time, urllib.request
port = sys.argv[1]
url = f"http://127.0.0.1:{port}/api/health"
for _ in range(30):
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            data = json.loads(r.read().decode())
            print("OK " + str(data.get("data", {}).get("version", "")))
            raise SystemExit(0)
    except Exception:
        time.sleep(0.5)
print("TIMEOUT")
PY
)"
  echo "健康检查：${HEALTH}"
  if [[ "${HEALTH}" != OK* ]]; then
    echo "服务未在 15 秒内通过健康检查，请查看：journalctl -u ${APP_NAME} -n 80 --no-pager" >&2
  fi
fi

# 只保留最近五个 release
find "${RELEASES_DIR}" -maxdepth 1 -mindepth 1 -type d -printf '%f\n' \
  | sort -r | tail -n +6 | while read -r old; do
  rm -rf "${RELEASES_DIR}/${old}"
done

echo "安装完成：systemctl status ${APP_NAME}"
echo "默认仅监听 127.0.0.1:8787；远程访问请使用 SSH 隧道或配置 HTTPS 反向代理。"
echo "环境变量：${ENV_FILE}；数据：${DATA_DIR}；备份：${BACKUP_DIR}"
