#!/usr/bin/env bash
# Server Panel 看门狗安装器：systemd timer 每 10 秒探测 /api/health；无 systemd 时回退 cron 每分钟。
# 用法：sudo ./scripts/install_watchdog.sh install | uninstall | status
# 说明：
#   install  - 安装 timer/service（或 cron），并把主服务单元强化为 Restart=always / RestartSec=2 /
#              StartLimitIntervalSec=0 / OOMScoreAdjust=-500；可重复执行（幂等）。
#   uninstall- 停用并删除 timer/service 或 cron 文件，保留主服务。
#   status   - 打印当前巡检方式、最近状态文件与日志尾部。
set -u

APP_NAME="server-panel"
INSTALL_ROOT="/opt/${APP_NAME}"
CURRENT_DIR="${INSTALL_ROOT}/current"
ENV_FILE="/etc/${APP_NAME}/env"
DATA_DIR="/var/lib/${APP_NAME}"
SERVICE_FILE="/etc/systemd/system/${APP_NAME}-watchdog.service"
TIMER_FILE="/etc/systemd/system/${APP_NAME}-watchdog.timer"
MAIN_SERVICE="/etc/systemd/system/${APP_NAME}.service"
CRON_FILE="/etc/cron.d/${APP_NAME}-watchdog"
CRON_LOG="/var/log/${APP_NAME}-watchdog.log"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_DIR="${CURRENT_DIR}"
[[ -f "${APP_DIR}/scripts/watchdog.py" ]] || APP_DIR="${SRC_DIR}"

ACTION="${1:-install}"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "请使用 root 权限运行：sudo ./scripts/install_watchdog.sh ${ACTION}" >&2
  exit 1
fi

has_systemd() {
  command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]
}

harden_main_unit() {
  # 幂等补齐：Restart=always / RestartSec=2 / StartLimitIntervalSec=0 / OOMScoreAdjust=-500
  [[ -f "${MAIN_SERVICE}" ]] || return 0
  grep -q '^Restart=' "${MAIN_SERVICE}" && sed -i 's/^Restart=.*/Restart=always/' "${MAIN_SERVICE}" || sed -i '/^\[Service\]/a Restart=always' "${MAIN_SERVICE}"
  grep -q '^RestartSec=' "${MAIN_SERVICE}" && sed -i 's/^RestartSec=.*/RestartSec=2/' "${MAIN_SERVICE}" || sed -i '/^Restart=always/a RestartSec=2' "${MAIN_SERVICE}"
  grep -q '^StartLimitIntervalSec=' "${MAIN_SERVICE}" || sed -i '/^\[Unit\]/a StartLimitIntervalSec=0' "${MAIN_SERVICE}"
  grep -q '^OOMScoreAdjust=' "${MAIN_SERVICE}" || sed -i '/^RestartSec=/a OOMScoreAdjust=-500' "${MAIN_SERVICE}"
}

write_units() {
  cat > "${SERVICE_FILE}" <<EOF
[Unit]
Description=Server Panel watchdog (single health probe, restart when unhealthy)
After=network.target

[Service]
Type=oneshot
WorkingDirectory=${APP_DIR}
EnvironmentFile=-${ENV_FILE}
ExecStart=/usr/bin/python3 ${APP_DIR}/scripts/watchdog.py --once --failures 3 --notify
TimeoutStartSec=120
EOF
  cat > "${TIMER_FILE}" <<EOF
[Unit]
Description=Run Server Panel watchdog every 10 seconds

[Timer]
OnBootSec=30s
OnUnitActiveSec=10s
AccuracySec=2s
Unit=${APP_NAME}-watchdog.service

[Install]
WantedBy=timers.target
EOF
}

write_cron() {
  cat > "${CRON_FILE}" <<EOF
# Server Panel watchdog (no systemd fallback): probe /api/health every minute
SHELL=/bin/sh
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
* * * * * root cd ${APP_DIR} && /usr/bin/python3 ${APP_DIR}/scripts/watchdog.py --once --failures 3 --notify >> ${CRON_LOG} 2>&1
EOF
  chmod 644 "${CRON_FILE}"
}

case "${ACTION}" in
  install)
    harden_main_unit
    if has_systemd; then
      write_units
      rm -f "${CRON_FILE}"
      systemctl daemon-reload
      systemctl enable "${APP_NAME}" >/dev/null 2>&1 || true
      systemctl enable --now "${APP_NAME}-watchdog.timer" >/dev/null 2>&1 || systemctl restart "${APP_NAME}-watchdog.timer"
      echo "看门狗已安装：systemd timer 每 10 秒巡检（systemctl list-timers '${APP_NAME}*'）"
    else
      write_cron
      echo "当前环境没有运行 systemd，已改用 cron 每分钟巡检：${CRON_FILE}"
    fi
    echo "状态文件：${DATA_DIR}/watchdog_state.json；日志：${DATA_DIR}/watchdog.log"
    ;;
  uninstall)
    if has_systemd; then
      systemctl disable --now "${APP_NAME}-watchdog.timer" >/dev/null 2>&1 || true
      systemctl stop "${APP_NAME}-watchdog.service" >/dev/null 2>&1 || true
      rm -f "${TIMER_FILE}" "${SERVICE_FILE}"
      systemctl daemon-reload || true
    fi
    rm -f "${CRON_FILE}"
    echo "看门狗已卸载（主服务保留）"
    ;;
  status)
    if has_systemd; then
      systemctl list-timers "${APP_NAME}*" --no-pager 2>/dev/null || true
      systemctl status "${APP_NAME}-watchdog.timer" --no-pager -n 5 2>/dev/null || true
    fi
    [[ -f "${CRON_FILE}" ]] && { echo "cron 回退已启用："; cat "${CRON_FILE}"; } || true
    if [[ -f "${DATA_DIR}/watchdog_state.json" ]]; then
      echo "最近状态：$(cat "${DATA_DIR}/watchdog_state.json")"
    else
      echo "尚无状态文件（看门狗可能还没跑过）"
    fi
    if [[ -f "${DATA_DIR}/watchdog.log" ]]; then
      echo "最近日志："
      tail -n 10 "${DATA_DIR}/watchdog.log"
    fi
    ;;
  -h|--help|help)
    sed -n '2,10p' "$0"
    ;;
  *)
    echo "未知参数：${ACTION}（支持 install / uninstall / status）" >&2
    exit 2
    ;;
esac
