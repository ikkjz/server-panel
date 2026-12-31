#!/usr/bin/env bash
# Roll back code to the previous release or a specified release directory.
# Database schema rollback is not automatic; restore a DB backup if needed.
set -euo pipefail

APP_NAME="server-panel"
INSTALL_ROOT="/opt/${APP_NAME}"
RELEASES_DIR="${INSTALL_ROOT}/releases"
DATA_DIR="/var/lib/${APP_NAME}"
BACKUP_DIR="/var/backups/${APP_NAME}/rollback-before-$(date +%Y%m%d-%H%M%S)"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "请使用 root 或 sudo 运行：sudo ./scripts/rollback.sh" >&2
  exit 1
fi

if [[ -n "${1:-}" ]]; then
  TARGET="$1"
else
  TARGET="$(find "${RELEASES_DIR}" -maxdepth 1 -mindepth 1 -type d -printf '%T@ %p\n' \
    | sort -nr | sed -n '2p' | cut -d' ' -f2- || true)"
fi

if [[ -z "${TARGET}" || ! -d "${TARGET}" ]]; then
  echo "找不到可回滚版本。可用版本：" >&2
  find "${RELEASES_DIR}" -maxdepth 1 -mindepth 1 -type d -printf '%p\n' >&2
  exit 1
fi

mkdir -p "${BACKUP_DIR}"
if [[ -f "${DATA_DIR}/panel.db" ]]; then
  cp -a "${DATA_DIR}/panel.db"* "${BACKUP_DIR}/" || true
fi

systemctl stop "${APP_NAME}"
ln -sfn "${TARGET}" "${INSTALL_ROOT}/current"
systemctl start "${APP_NAME}"

echo "已回滚到：${TARGET}"
echo "回滚前数据库副本：${BACKUP_DIR}"
systemctl status "${APP_NAME}" --no-pager
