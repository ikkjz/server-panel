# 部署、备份与回滚说明

## 1. 本轮交付边界

当前版本只在云电脑本地完成开发、测试和打包。**没有连接用户服务器，没有在服务器安装依赖、下载包、构建或部署。**

以下部署脚本是可审阅的交付物；只有在用户明确同意远程部署后，才应在目标 Ubuntu 22.04 服务器上执行。

## 2. 本地运行

```bash
cd server-panel
python3 run.py
```

默认地址：

```text
http://127.0.0.1:8787/
```

首次启动密码：

- 若设置 `PANEL_ADMIN_PASSWORD`，使用该密码；
- 否则随机生成并写入 `data/INITIAL_PASSWORD.txt`。

本地测试：

```bash
python3 scripts/test_v06_units.py
python3 scripts/test_v07_units.py
python3 scripts/test_v08_units.py
python3 scripts/test_v09_units.py
python3 scripts/selftest.py
python3 scripts/capture_v09_screenshots.py
```

## 3. 生产环境建议路径（待确认后执行）

目标系统：Ubuntu 22.04，Python 3.10+。面板无第三方 Python 依赖，因此不需要 `pip install`，也不需要 npm 构建。

建议目录：

```text
/opt/server-panel/releases/<时间戳>/   # 代码版本
/opt/server-panel/current              # 当前版本软链
/var/lib/server-panel/                 # SQLite、文件根目录、备份
/etc/server-panel/env                  # 环境变量（600）
```

环境变量示例：

```dotenv
PANEL_HOST=127.0.0.1
PANEL_PORT=8787
PANEL_TIMEZONE=Asia/Shanghai
PANEL_DATA_DIR=/var/lib/server-panel
PANEL_FILE_ROOT=/
PANEL_BACKUP_DIR=/var/backups/server-panel
PANEL_NGINX_ROOT=/etc/nginx
PANEL_NGINX_VALIDATE=1
PANEL_ENABLE_EXEC=1
PANEL_ALLOW_SUDO=0
PANEL_SUDO_WHITELIST=nginx,systemctl,ufw,crontab
PANEL_ALLOW_SYSTEM_BACKUP_PATHS=0
PANEL_ADMIN_USER=admin
PANEL_ADMIN_PASSWORD=替换为强密码
PANEL_COOKIE_SECURE=1
PANEL_BACKUP_KEY=替换为至少32字节的随机密钥
# 密钥轮换时：新密钥放第一位，旧密钥保留在列表中用于解密历史备份
PANEL_BACKUP_KEYS=新密钥,旧密钥
PANEL_WEBHOOK_URL=
PANEL_WEBHOOK_SECRET=替换为随机签名密钥
```

> `PANEL_BACKUP_KEY` 用于单密钥备份加密；配置 `PANEL_BACKUP_KEYS` 后优先使用密钥环，第一个密钥用于新加密，其余密钥用于解密旧备份。密钥不写入 SQLite、日志或压缩包。丢失密钥后已加密备份无法解密，生产应使用秘密管理器或离线备份密钥。未设置时不能创建加密备份。`PANEL_WEBHOOK_URL` 用于失败告警 JSON POST；配置 `PANEL_WEBHOOK_SECRET` 后请求带 HMAC-SHA256 签名，未配置 URL 时告警保留在本地 SQLite。

> 安全建议：`PANEL_FILE_ROOT=/` 和命令执行能力都意味着面板进程权限很大。更稳妥的方案是先以低权限用户运行，再设置 `PANEL_ALLOW_SUDO=1` 与 `PANEL_SUDO_WHITELIST`，只允许 `nginx`、`systemctl`、`ufw`、`crontab` 等必要二进制；应用层白名单不是完整沙箱，仍需配置最小 sudoers 权限。

## 4. systemd 服务示例

`scripts/install.sh` 会生成类似单元：

```ini
[Unit]
Description=Server Panel
After=network.target

[Service]
Type=simple
WorkingDirectory=/opt/server-panel/current
EnvironmentFile=/etc/server-panel/env
ExecStart=/usr/bin/python3 /opt/server-panel/current/run.py
Restart=on-failure
RestartSec=3
User=root

[Install]
WantedBy=multi-user.target
```

启用：

```bash
systemctl daemon-reload
systemctl enable --now server-panel
 systemctl status server-panel
```

## 5. Nginx HTTPS 反向代理示例

面板默认只绑定本机，远程访问优先使用 SSH 隧道：

```bash
ssh -L 8787:127.0.0.1:8787 user@服务器IP
```

若使用域名和 HTTPS，可在 Nginx 中配置：

```nginx
server {
    listen 443 ssl http2;
    server_name panel.example.com;

    ssl_certificate /path/to/fullchain.pem;
    ssl_certificate_key /path/to/privkey.pem;

    client_max_body_size 100m;

    location / {
        proxy_pass http://127.0.0.1:8787;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

当前前端没有 WebSocket，因此不需要额外的 Upgrade 头；后续加入真实终端时需要补充 WebSocket 代理配置。

## 6. 备份策略

### 6.1 面板自身数据

- SQLite 数据库：在“备份”页面点击“备份 SQLite”，或使用 `sqlite3 .backup`。
- 备份目录默认 `data/backups`；生产建议放到 `/var/backups/server-panel` 并同步到异地。
- Nginx 配置在创建/删除站点前会复制到 `PANEL_BACKUP_DIR/nginx`；v0.5 支持在配置编辑器中查看历史备份并回滚。
- 定时备份任务由面板进程内调度器执行，支持间隔和标准 cron 表达式、时区、启动补偿策略、调度健康状态与单进程持久化锁；`catch_up` 当前只记录错过窗口并补跑一次，不逐次重放。它不是系统 cron/systemd timer，面板停机期间不会执行。生产部署应确认面板服务持续运行、备份目录有足够空间，并定期人工核验备份可恢复。
- 周/月保留按面板本地时区和备份创建时间分桶；它不是异地归档或对象生命周期策略。密钥轮换应先在 `PANEL_BACKUP_KEYS` 中保留旧密钥并重启，逐个备份验证/重加密；批量重加密前必须另行备份原始加密文件和 SQLite 记录。
- 文件备份恢复会先校验 tar.gz 并限制恢复目标在 `PANEL_FILE_ROOT` 内；恢复前可先查看新增/变更/未变差异预览，目标目录非空时会生成恢复前快照，恢复报告写入 SQLite。加密备份需配置相同 `PANEL_BACKUP_KEY`，校验和恢复时会在临时目录解密，用完即删。
- SQLite 备份恢复不会在线覆盖正在运行的数据库。面板会先创建当前库备份，再生成带时间戳的暂存副本和 `restore-database.sh`；恢复时需停止面板，执行脚本（脚本会再次备份当前库、复制暂存文件并执行 `PRAGMA integrity_check`，失败时回滚），确认后再启动服务。
- MySQL/PostgreSQL/Redis 备份依赖目标机客户端和账号权限；密码仅通过 `MYSQL_PWD`、`PGPASSWORD` 或 `REDISCLI_AUTH` 子进程环境变量传递，不写入面板数据库。面板可做连接测试并生成人工恢复计划，其中包含恢复前备份、恢复后校验和失败回滚命令模板，但不会在线执行数据库覆盖；当前没有密码加密存储、异地备份或数据库自动恢复。
- systemd 服务管理依赖真实 `systemctl`/`journalctl` 和面板进程权限；若使用非 root 运行，需要最小 sudoers 或 Polkit 授权。未授权时接口返回失败，不会模拟成功。

### 6.2 升级前备份

升级代码前至少执行：

```bash
mkdir -p /root/server-panel-pre-upgrade-$(date +%Y%m%d-%H%M%S)
cp -a /var/lib/server-panel /root/server-panel-pre-upgrade-$(date +%Y%m%d-%H%M%S)/
cp -a /etc/server-panel /root/server-panel-pre-upgrade-$(date +%Y%m%d-%H%M%S)/etc-server-panel
```

如果修改 Nginx 站点，还应备份：

```bash
tar -czf /root/nginx-backup-$(date +%Y%m%d-%H%M%S).tar.gz /etc/nginx
```

### 6.3 v0.9 数据库升级注意

v0.9 启动时会为 `users` 表补齐 `enabled` 字段，并检测 v0.8 及更早的 `CHECK (id = 1)` 单管理员约束。检测到旧约束后，初始化流程会关闭外键检查，通过 `users_new` 复制数据、删除旧表并重命名为 `users`，使主键变为可自增的多用户结构。

升级前除复制整个数据目录外，建议额外使用 SQLite 在线备份：

```bash
sqlite3 /var/lib/server-panel/panel.db ".backup '/root/panel-before-v0.9-$(date +%Y%m%d-%H%M%S).db'"
```

升级后预期变化：

- 原 `admin` 账号的 id、用户名、密码哈希、盐、角色和 TOTP 字段保留；
- 已存在的会话可能因 `enabled` 关联校验或密码/停用操作而需要重新登录；
- 管理员重置用户密码、停用用户后，该用户既有会话会失效；
- 删除用户时，审计日志和命令历史中的用户关联会被置空，但记录本身保留。

该迁移只在本地临时库和单元测试中验证。生产升级前必须在备份副本上演练，并确认没有其他系统直接依赖旧 `users.id = 1` 约束。


### 6.4 v1.0 升级注意与新特性配置

v1.0 启动时自动创建新表（`settings`、`change_tx`、`approvals`、`offsite_targets`、`offsite_uploads`）并为 `backup_jobs` 补 `offsite_target_id` 列，旧数据不受影响。升级前仍建议先做一次 SQLite 在线备份。

新特性相关环境变量（都可留空，留空即不启用对应能力）：

```bash
# IP 白名单引导名单（始终生效，逗号分隔 IP/CIDR）；面板内名单在「安全中心」维护
PANEL_IP_ALLOWLIST=127.0.0.1,10.0.0.0/8
# 仅当面板部署在可信反向代理后面时才开启，采信 X-Forwarded-For
PANEL_TRUST_PROXY=0
# 需要审批的操作（逗号分隔）；留空关闭审批
PANEL_APPROVAL_ACTIONS=firewall,service_action,process_kill,restore_files,restore_database
PANEL_APPROVAL_SELF_APPROVE=0
# IM 通道（JSON 数组）
PANEL_IM_CHANNELS='[{"type":"dingtalk","url":"https://oapi.dingtalk.com/robot/send?access_token=..."}]'
# 邮件通道
PANEL_SMTP_HOST=smtp.example.com
PANEL_SMTP_PORT=587
PANEL_SMTP_SECURITY=starttls
PANEL_SMTP_USER=panel@example.com
PANEL_SMTP_PASSWORD=***
PANEL_SMTP_TO=ops@example.com
# 异地备份 S3 凭据（只从环境变量读取）
PANEL_OFFSITE_S3_ACCESS_KEY=***
PANEL_OFFSITE_S3_SECRET_KEY=***
PANEL_OFFSITE_S3_REGION=us-east-1
```

HTTPS 证书文件位于 `<PANEL_DATA_DIR>/certs/`（私钥 0600）。如果面板本身要暴露在公网，仍建议在前面再加一层 Nginx/Caddy 终止 TLS，并设置 `PANEL_COOKIE_SECURE=1` 与 IP 白名单。

## 7. 回滚

代码版本回滚：

```bash
sudo ./scripts/rollback.sh
```

指定版本：

```bash
sudo ./scripts/rollback.sh /opt/server-panel/releases/20261231010000
```

脚本会：

1. 停止 `server-panel`；
2. 把当前 SQLite 数据库复制到备份目录；
3. 将 `current` 软链切换到上一个 release；
4. 重新启动服务。

注意：代码回滚不会自动回滚数据库 schema。v0.4 新增 `monitor_samples`、`command_history`，v0.5 新增 `backup_jobs`、`backup_runs`、`panel_jobs`、`job_runs`、`alerts`，v0.6 新增 `job_locks`、`restore_reports`，并为 `backups`、`backup_jobs`、`panel_jobs`、`backup_runs` 增加巡检、时区、保留天数和结构化报告字段；v0.7 为 `users` 增加角色/TOTP 字段、`sessions` 增加 TOTP 验证状态、`job_locks` 增加心跳时间，并为备份记录/任务增加加密字段；v0.8 为备份/面板任务增加周月保留、错过补偿策略和最大补偿窗口字段；v0.9 为 `users` 增加 `enabled` 字段，并把带 `CHECK (id = 1)` 的旧表重建为支持多用户的自增主键表。

若从 v0.9 回滚到 v0.8：v0.8 代码通常可以读取新增列和无 `CHECK` 约束的 `users` 表，但 v0.8 没有用户管理 UI/API，也不保证多用户数据、停用状态和会话失效语义与 v0.9 一致。需要恢复到升级前状态时，应停止面板，使用第 6.3 节的升级前 SQLite 备份覆盖 `panel.db`（同时处理可能存在的 `panel.db-wal`、`panel.db-shm`），再切换代码版本并启动。当前尚未引入正式迁移框架或自动 downgrade。

## 7.5 Docker、看门狗与真实环境验证（v1.1）

### Docker

```bash
docker build -t server-panel:1.2.0 .
docker run -d --name server-panel -p 127.0.0.1:8787:8787   -e PANEL_ADMIN_PASSWORD='change-me-strong-password'   -v panel-data:/data server-panel:1.2.0
# 或 docker compose up -d --build
```

- 镜像 `python:3.12-slim`，非 root 用户 `panel`（uid 10001），数据在 `/data` 卷；
- 内置 `HEALTHCHECK` 探测 `http://127.0.0.1:8787/api/health`；
- 容器内没有 systemd/ufw/nginx/cron，相关功能按设计不可用；需要宿主机级能力时请用裸机安装（`scripts/install.sh`）。

### 看门狗 / 自愈

`scripts/install.sh` 会调用 `scripts/install_watchdog.sh install`，安装 `server-panel.service`（`Restart=always`、`RestartSec=2`、`StartLimitIntervalSec=0`、`OOMScoreAdjust=-500`）与 `server-panel-watchdog.timer`（每 10 秒触发一次 `scripts/watchdog.py --once --failures 3 --notify`）：

- 探测 `GET /api/health`（免登录、不受 IP 白名单影响），连续 3 次失败 → `systemctl restart server-panel`；
- **指数退避**：第 n 次重启后需等 `min_restart_interval * 2^(n-1)`（上限 `--backoff-max`，默认 600 秒）；
- **熔断降级**：`--restart-window`（默认 1800 秒）内重启达到 `--max-restarts`（默认 5）次仍未恢复 → 进入 `degraded` 状态、执行一次 `--degrade-cmd`（或 `PANEL_WATCHDOG_DEGRADE_CMD`）并告警，之后不再反复重启；健康恢复后自动复位；退出码 3 = 熔断中；
- 状态文件 `watchdog_state.json`，日志 `watchdog.log`（超 1MB 轮转）；
- 手动：`systemctl list-timers 'server-panel*'`、`journalctl -u server-panel-watchdog -n 50`、`sudo ./scripts/install_watchdog.sh status`；
- **无 systemd 的环境**（容器、精简系统）：`install_watchdog.sh install` 自动改写 `/etc/cron.d/server-panel-watchdog`，每分钟跑一次 `watchdog.py --once --failures 3 --notify`，日志 `/var/log/server-panel-watchdog.log`；
- 不想装看门狗：`sudo ./scripts/install.sh --no-watchdog`；临时停用：`systemctl disable --now server-panel-watchdog.timer`；彻底卸载看门狗：`sudo ./scripts/install_watchdog.sh uninstall`。

### 卸载

```bash
sudo ./scripts/uninstall.sh            # 停服务、删 systemd 单元与 /opt/server-panel，保留数据
sudo ./scripts/uninstall.sh --purge    # 同时删除 /var/lib/server-panel、/var/backups/server-panel、/etc/server-panel
```

### 真实 Ubuntu 22.04 验证

```bash
sudo python3 scripts/verify_real_env.py --require-all
```

会真实执行：nginx 站点创建 / `nginx -t` / reload / 非法配置自动回滚 / 删除；openssl 自签 + HTTPS 模板 `nginx -t`；crontab 新增 + 事务回滚；systemd 重启 nginx；ufw 规则 + 事务回滚；MySQL 与 PostgreSQL 备份 → 改数据 → 自动恢复 → 行数校验；Redis RDB 备份。`--only nginx,cron` 可只跑部分。CI 的 `ubuntu-22.04-real` 作业会在 GitHub 的 Ubuntu 22.04 runner 上装好组件后自动执行它。

### 版本一致性、校验和与确定性打包（v1.2）

```bash
python3 scripts/verify_version.py                      # VERSION 与 13 处版本标记一致 → VERSION_OK 1.2.0
python3 scripts/checksums.py generate                  # 生成 SHA256SUMS（与 sha256sum -c 兼容，不包含自身）
python3 scripts/checksums.py verify                    # 校验源码树
python3 scripts/package_release.py --out dist --reproducible
# → dist/server-panel-v1.2.0.zip / .zip.sha256 / BUILD_INFO.txt，并在临时目录重建一次比对 SHA-256
```

发布：推送 `v*` tag 后由 `.github/workflows/release.yml` 自动校验 tag 与 `VERSION`、跑测试、打包两次比对、生成 `SHA256SUMS` 并创建 GitHub Release（zip、`.sha256`、`BUILD_INFO.txt`、`SHA256SUMS`）。也可以在 Releases 页面手动下载后 `sha256sum -c server-panel-v1.2.0.zip.sha256` 校验。

许可证：Apache-2.0（`LICENSE`），第三方组件声明见 `NOTICE`。

## 8. 远程部署前必须确认

- 目标服务器公网 IP、SSH 登录方式和允许的管理来源 IP；
- 面板端口是否开放，是否仅允许办公网络/VPN 访问；
- 是否已有 Nginx、站点、防火墙规则和正在运行的业务；
- 备份窗口、备份验证方式和回滚负责人；
- 是否允许面板执行 Nginx reload、UFW、cron 等系统写操作。

未经明确同意，不会执行远程部署、依赖安装、软件下载、防火墙变更、Nginx reload 或服务器写操作。
