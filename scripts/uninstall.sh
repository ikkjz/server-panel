#!/usr/bin/env bash
# Server Panel 卸载脚本（Ubuntu / Debian，需 root）。
# 用法：sudo ./scripts/uninstall.sh [--purge]
# 默认保留数据（/var/lib/server-panel、/var/backups/server-panel）与 /etc/server-panel/env；
# 加 --purge 时一并删除数据、备份与环境变量文件。
set -euo pipefail

APP_NAME="server-panel"
INSTALL_ROOT="/opt/${APP_NAME}"
DATA_DIR="/var/lib/${APP_NAME}"
BACKUP_DIR="/var/backups/${APP_NAME}"
ENV_DIR="/etc/${APP_NAME}"
PURGE=0

for arg in "$@"; do
  case "$arg" in
    --purge) PURGE=1 ;;
    -h|--help) sed -n '2,7p' "$0"; exit 0 ;;
    *) echo "未知参数：$arg（支持 --purge）" >&2; exit 2 ;;
  esac
done

if [[ "$(id -u)" -ne 0 ]]; then
  echo "请使用 root 或 sudo 运行：sudo ./scripts/uninstall.sh" >&2
  exit 1
fi

systemctl disable --now "${APP_NAME}-watchdog.timer" 2>/dev/null || true
systemctl disable --now "${APP_NAME}" 2>/dev/null || true
systemctl stop "${APP_NAME}" 2>/dev/null || true
rm -f "/etc/systemd/system/${APP_NAME}.service" \
      "/etc/systemd/system/${APP_NAME}-watchdog.service" \
      "/etc/systemd/system/${APP_NAME}-watchdog.timer"
systemctl daemon-reload

rm -f "${INSTALL_ROOT}/current"
rm -rf "${INSTALL_ROOT}"

if [[ "${PURGE}" -eq 1 ]]; then
  rm -rf "${DATA_DIR}" "${BACKUP_DIR}" "${ENV_DIR}"
  echo "已卸载并清除数据、备份与环境变量文件。"
else
  echo "已卸载程序与 systemd 单元；数据保留在 ${DATA_DIR}、${BACKUP_DIR}，环境变量保留在 ${ENV_DIR}/env。"
  echo "如需彻底清除：sudo ./scripts/uninstall.sh --purge"
fi
