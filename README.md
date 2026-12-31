---
AIGC:
  Label: "1"
  ContentProducer: 001191340100MA8QP9WJ5400000
  ProduceID: 86c75d41-ddaa-4e78-b5e6-aa1225da93bb:e8607935-e435-46d8-acd3-f28b0b618763
  ReservedCode1: ""
  ContentPropagator: 001191340100MA8QP9WJ5400000
  PropagateID: 86c75d41-ddaa-4e78-b5e6-aa1225da93bb:e8607935-e435-46d8-acd3-f28b0b618763
  ReservedCode2: ""
---
# Server Panel v1.2.0

在当前云电脑本地开发、零第三方 Python 依赖的自研服务器管理面板增量版本。目标不是在 6–12 小时内虚假宣称“宝塔 1:1”，而是先交付可启动、可测试、可审计、可继续迭代的核心闭环。

v1.0 在 v0.9 基础上补齐：变更事务与回滚、HTTPS 证书与 Nginx HTTPS 模板、IP 白名单、操作审批流、邮件/IM 通知通道、加密异地备份（目录 / S3 兼容）、SQLite 在线自动替换恢复与 MySQL/PostgreSQL 自动恢复执行器。

> 本轮未连接用户服务器，未在服务器安装依赖、下载包、构建或部署。所有内容均为本地源码、测试结果、文档和打包产物。

## 1. 当前可运行能力

- 管理员登录、PBKDF2 密码哈希、会话 Cookie、CSRF Token、登录失败锁定、审计日志；v0.9 支持管理员创建/列表/改密/改角色/启停/删除用户，停用或改密后旧会话失效。
- 系统概览：CPU、内存、磁盘挂载/inode/IO 速率、网络速率、运行时间、负载、最近 60 个采样点；采样持久化到 SQLite，支持时间范围查询和 CSV 导出。
- 文件管理：目录浏览、文本编辑、上传、下载、新建目录、重命名/移动/复制/chmod、zip/tar/tar.gz 压缩解压、删除到回收站与恢复；默认限制在文件根目录内。
- 降级命令执行：执行单条 shell 命令并返回 stdout/stderr/退出码，保存命令历史和输出下载；默认拒绝高危命令与 sudo，sudo 需白名单；不是交互式 WebSocket 终端。
- Nginx 站点管理：模板生成、配置编辑器、diff 预览、保存前备份、一键回滚、`nginx -t` 校验、失败自动恢复、启用/停用/删除、重载；支持基础反向代理、静态缓存、限流和安全头模板。
- UFW 防火墙基础操作：状态、允许/拒绝/删除规则、启用/禁用/重置；启用前有二次确认。
- 计划任务：当前面板进程用户的 crontab 查询、新增、删除；另有内置间隔/标准 5 段 cron 任务、时区、启动补偿策略、调度健康状态、SQLite 持久化锁、锁心跳/僵尸回收/中断标记、执行历史、输出下载、超时/重试状态、本地告警和可选 HMAC 签名 Webhook（重试/去重）。
- 备份与恢复：文件 tar.gz、SQLite 在线一致性备份、下载、删除、SHA256/完整性校验、定时任务、份数+天数+周/月保留、批量巡检、AES-256-CBC/PBKDF2 加密、密钥环/单备份轮换、只读加密演练、恢复差异预览、恢复报告、文件恢复和恢复前快照；SQLite 恢复生成当前库备份、暂存副本、校验和失败回滚脚本，MySQL/PG/Redis 提供恢复前备份/校验/回滚命令模板，仍需人工执行。
- 系统服务：systemd 服务状态/启停/重启/reload/enable/disable、最近日志、进程列表和受控进程终止；无 systemctl 时明确提示不可用，危险操作需确认。
- 数据库基础：MySQL/PostgreSQL/Redis 客户端状态、连接测试、基础备份入口和人工恢复计划；数据库密码仅通过子进程环境变量传递，不写入面板数据库。
- 安全中心：`admin/operator/viewer` 服务端角色鉴权、TOTP 两步验证、审计 CSV 导出、IP 白名单、通知通道状态。
- 变更事务与回滚：防火墙、Nginx 站点/重载、crontab、systemd 服务、数据库备份/恢复统一记录事务（快照 + 可序列化撤销步骤），失败自动逆序回滚，已提交事务可手动回滚；「变更事务」页可查看与操作。
- HTTPS 证书：自签生成（openssl 优先，缺失时回退本机 cryptography）、PEM 导入校验、列表/删除、到期检查（≤30 天标 expiring，14 天内每天告警一次）；Nginx 模板支持 HTTPS（443 ssl http2、TLSv1.2/1.3、HSTS、80→443 跳转）与站点级 IP 白名单 allow/deny。
- IP 白名单：环境变量引导名单 + 面板内名单（可启停，支持单 IP 与 CIDR）；启用时校验当前访问 IP，避免把自己锁在外面；被拒请求 403 并写审计。
- 审批流：可配置哪些操作需要审批（默认 firewall / service_action / process_kill / restore_files / restore_database），命中后生成审批单，由另一名管理员批准后自动执行一次；支持驳回、撤回、策略修改与历史。
- 通知通道：通用 Webhook（HMAC 签名/重试/去重）+ IM 通道（钉钉、企业微信、飞书、Slack、Telegram）+ SMTP 邮件，统一 `dispatch()` 分发。
- 加密异地备份：异地目标存 DB（挂载目录或 S3 兼容对象存储，纯标准库 SigV4），上传可选加密副本并核对 sha256；定时备份任务可选异地目标自动上传。
- 在线自动恢复：SQLite 面板库在线自动替换恢复（恢复前快照 → backup API 覆盖 → integrity_check，失败自动回滚）；MySQL/PostgreSQL 自动恢复执行器（恢复前备份 → 导入 → 校验表数量 → 失败自动回滚）；Redis RDB 仍保留人工恢复计划。
- 移动端响应式：≤820px 使用汉堡按钮、遮罩和滑入式抽屉导航；≤640px 卡片/表单/工具栏单列堆叠，宽表格在容器内横向滚动；趋势图随容器宽度自适应。
- 前端为原生 HTML/CSS/JS，无 npm 构建、无外部 CDN。

## 2. 本地启动

要求 Python 3.10+（开发环境为 Python 3.12）。

```bash
cd server-panel
python3 run.py
```

默认监听 `127.0.0.1:8787`。首次启动会创建管理员：

- 用户名：`admin`
- 密码：优先读取 `PANEL_ADMIN_PASSWORD`；未设置时生成随机密码并写入 `data/INITIAL_PASSWORD.txt`（权限 600）。

浏览器打开：

```text
http://127.0.0.1:8787/
```

显式指定端口和文件根目录：

```bash
PANEL_PORT=9000 \
PANEL_FILE_ROOT=./data/fs-root \
PANEL_ADMIN_PASSWORD='change-me-strong-password' \
python3 run.py
```

### 方式 B：Docker / Docker Compose

```bash
docker build -t server-panel:1.2.0 .
docker run -d --name server-panel -p 127.0.0.1:8787:8787   -e PANEL_ADMIN_PASSWORD='change-me-strong-password'   -v panel-data:/data server-panel:1.2.0
# 或者：docker compose up -d --build
```

镜像基于 `python:3.12-slim`，以非 root 用户 `panel` 运行，数据在 `/data` 卷，内置 `HEALTHCHECK` 探测 `/api/health`。容器内没有 systemd/ufw/nginx 等宿主机组件，相关能力按设计不可用；文件、备份/恢复、证书、审批、通知、数据库客户端等能力正常。

### 方式 C：一键安装到 Ubuntu / Debian（systemd + 看门狗）

```bash
sudo ./scripts/install.sh              # 安装到 /opt/server-panel + /etc/server-panel/env + systemd 服务 + 看门狗定时器
sudo ./scripts/install.sh --no-watchdog   # 不装看门狗
sudo ./scripts/uninstall.sh            # 卸载（默认保留数据）；加 --purge 一并清除数据与配置
```

安装后：`systemctl status server-panel`、`systemctl list-timers 'server-panel*'`；初始密码在 `/etc/server-panel/env` 的 `PANEL_ADMIN_PASSWORD`。

### 看门狗 / 自愈

面板提供免登录、不受 IP 白名单影响的健康检查接口 `GET /api/health`（返回 `status=alive` 与版本）。

```bash
python3 scripts/watchdog.py --once            # 单次探测（systemd timer 每 10 秒跑一次）
python3 scripts/watchdog.py --interval 5      # 常驻循环模式
```

- 连续失败达到 `--failures`（默认 3）后触发重启：`--restart-cmd` → 否则 `systemctl restart server-panel` → 否则 `--spawn` 直接后台拉起 `run.py`；
- **指数退避**：第 n 次重启后需等 `min_restart_interval * 2^(n-1)`（上限 `--backoff-max`，默认 600 秒）；
- **熔断降级**：`--restart-window`（默认 1800 秒）内重启达到 `--max-restarts`（默认 5）次仍未恢复 → 打开断路器、进入 `degraded` 状态、执行一次 `--degrade-cmd`（或 `PANEL_WATCHDOG_DEGRADE_CMD`）并告警，之后不再反复重启；健康恢复后自动复位；退出码 `3` 表示熔断中；
- 状态存 `watchdog_state.json`，日志写 `watchdog.log`（超 1MB 轮转），`--notify` 时通过已配置通知通道告警；
- `scripts/install_watchdog.sh install|uninstall|status`：有 systemd 时装 `server-panel-watchdog.timer`（每 10 秒），**无 systemd 时回退 cron**（`/etc/cron.d/server-panel-watchdog`，每分钟）；同时把主服务单元补成 `Restart=always`、`RestartSec=2`、`StartLimitIntervalSec=0`、`OOMScoreAdjust=-500`（降低被 OOM killer 先杀的概率）。

## 3. 本地测试

```bash
python3 scripts/test_v06_units.py
python3 scripts/test_v07_units.py
python3 scripts/test_v08_units.py
python3 scripts/test_v09_units.py
python3 scripts/test_v10_units.py
python3 scripts/test_v11_units.py
python3 scripts/selftest.py
python3 scripts/verify_version.py      # 版本一致性（VERSION 为唯一来源）
python3 scripts/checksums.py verify    # 校验和（需先生成 SHA256SUMS）
python3 scripts/verify_real_env.py     # 真实 Ubuntu 22.04 组件验证（需要 root，本机无组件时全部 SKIP）
python3 scripts/capture_v09_screenshots.py
```

### 真实 Ubuntu 22.04 验证与 CI

**已在 GitHub Actions 上跑通（2026-12-31，仓库 `ikkjz/server-panel`）**：4 个作业全绿，其中 `ubuntu-22.04-real-components` 在真实 Ubuntu 22.04 + nginx 1.18 / cron / ufw 0.36 / MariaDB 10.6 / PostgreSQL 14 / Redis 6 上 `8/8 PASS`（`verify_real_env.py --require-all`），`docker-build-and-healthcheck` 构建镜像并探测 `/api/health` 成功；CI 在 Linux 上打出的 zip 与本机 Windows 打出的 zip SHA-256 一致。详见 `docs/TEST_REPORT.md`。

- `.github/workflows/ci.yml`：
  - `unit` 作业：`ubuntu-latest` / `windows-latest` 双矩阵，跑版本一致性、`compileall`、`node --check`、v0.6–v1.2 七个单元测试、确定性打包自检、`selftest.py`（Linux 另做 `bash -n`）；
  - `ubuntu-22.04-real` 作业：在真实 Ubuntu 22.04 runner 上 `apt install nginx cron ufw mariadb-server postgresql redis-server openssl`，再跑 `sudo python3 scripts/verify_real_env.py --require-all`；
  - `docker` 作业：`docker build` + 启动容器 + 探测 `/api/health`。
- `scripts/verify_real_env.py` 的检查项：`nginx`（创建站点/`nginx -t`/reload/非法配置自动回滚/删除）、`cert`（openssl 自签 + HTTPS 模板真实 `nginx -t`）、`cron`（新增 + 事务回滚）、`systemd`（重启 nginx）、`ufw`（规则 + 事务回滚）、`mysql` / `postgresql`（备份 → 改数据 → 自动恢复 → 行数校验）、`redis`（RDB 备份）。可用 `--only nginx,cron` 只跑部分。
- 版本与校验和：`python3 scripts/verify_version.py` 校验 `VERSION` 与代码/前端/文档/测试/Dockerfile/LICENSE 共 13 处标记；`python3 scripts/checksums.py generate` 生成与 `sha256sum -c` 兼容的 `SHA256SUMS`（源码树），`verify` 做完整性校验。
- 确定性打包：`python3 scripts/package_release.py --out dist --reproducible` 生成 `dist/server-panel-v<ver>.zip` + `.zip.sha256` + `BUILD_INFO.txt`，并在临时目录重建一次比对 SHA-256（`REPRODUCIBLE_OK`）；条目排序、固定 mtime 1980-01-01、固定权限 0644/0755、固定 deflate 9，不写入构建时间/主机名。
- 发布：`.github/workflows/release.yml` 在推送 `v*` tag（或手动触发）时校验 tag 与 `VERSION` 一致 → 跑版本校验/单测/selftest → 打包两次比对 → 生成 `SHA256SUMS` → 创建 GitHub Release 并上传 zip、`.sha256`、`BUILD_INFO.txt`、`SHA256SUMS`。
- CI `unit` 作业也包含 `package_release.py --reproducible` 与 `test_v12_units.py`。

测试使用临时 SQLite、临时文件目录、临时备份目录、临时 Nginx 根目录和随机本地端口，覆盖 cron/时区/补偿/锁、保留/巡检/恢复报告、SQLite 恢复脚本、假 systemd 命令链、数据库参数校验，v0.7 的 TOTP/RBAC/Webhook/加密备份/恢复预览/心跳锁/中断状态/进程保护，v0.8 的补偿/周月保留/密钥轮换/加密演练/IO 指标/Webhook 签名，以及 v0.9 的旧 `users` 表迁移、用户 CRUD、会话失效、最后管理员保护、删除审计保留和 viewer 拒绝；同时回归登录/CSRF/锁定、监控持久化与导出、文件高级操作/回收站、命令历史/sudo 拒绝、路径穿越/系统备份拒绝、Nginx 模板/diff/备份/回滚、备份校验/恢复、定时备份、任务超时/重试/告警和登出。v1.0 新增 `test_v10_units.py`：变更事务提交/回滚/自动回滚、ufw/crontab/systemctl/mysql 命令替身下的成功与失败回滚链路、自签与导入证书、HTTPS 模板、IP 白名单、审批流（自审批拒绝/批准执行/驳回/撤回）、IM 与邮件分发、目录与 S3 兼容异地备份（本地 HTTP 接收校验 SigV4 头）、MySQL 自动恢复成功与校验失败回滚、SQLite 在线自动恢复与事务回滚。v1.1 新增 `test_v11_units.py`（看门狗探测/阈值重启/节流/恢复/失败码、版本校验、校验和、单元文件与 shell 语法）；v1.2 新增 `test_v12_units.py`（LICENSE/NOTICE、确定性打包两次一致与篡改检测、release.yml 字段、看门狗指数退避/熔断降级只执行一次/恢复复位、install_watchdog.sh 关键字段、SHA256SUMS 不含自身）。最近一次结果：`V06_UNIT_TESTS_OK`、`V07_UNIT_TESTS_OK`、`V08_UNIT_TESTS_OK`、`V09_UNIT_TESTS_OK`、`V10_UNIT_TESTS_OK`、`V11_UNIT_TESTS_OK`、`V12_UNIT_TESTS_OK`、`SMOKE_TEST_OK`。本机（Windows）没有 nginx/systemd/ufw/MySQL 等组件，单元测试里用本地命令替身；真实组件链路由 CI 的 `ubuntu-22.04-real-components` 作业验证（已通过）。

## 4. 重要环境变量

| 变量 | 默认值 | 说明 |
|---|---:|---|
| `PANEL_HOST` | `127.0.0.1` | 监听地址；远程暴露前必须配置 HTTPS、白名单和强密码。 |
| `PANEL_PORT` | `8787` | 监听端口。 |
| `PANEL_TIMEZONE` | 系统时区 | cron 默认时区，例如 `Asia/Shanghai`；单任务可在表单中覆盖。 |
| `PANEL_DATA_DIR` | `./data` | SQLite、初始密码等数据目录。 |
| `PANEL_DB_PATH` | `<data>/panel.db` | SQLite 数据库路径。 |
| `PANEL_FILE_ROOT` | `<data>/fs-root` | 文件管理根目录；生产可设为 `/`，但风险高。 |
| `PANEL_BACKUP_DIR` | `<data>/backups` | 备份和 Nginx 配置备份目录。 |
| `PANEL_NGINX_ROOT` | `/etc/nginx` | Nginx 配置根目录；测试可指向临时目录。 |
| `PANEL_NGINX_VALIDATE` | `1` | 本机存在 `nginx` 时，保存/回滚后是否执行 `nginx -t`；设为 `0` 仅做本地配置写入。 |
| `PANEL_ENABLE_EXEC` | `1` | 是否允许命令执行；不需要时设为 `0`。 |
| `PANEL_ALLOW_SUDO` | `0` | 是否允许经过白名单校验的 sudo 命令；默认拒绝全部 sudo。 |
| `PANEL_SUDO_WHITELIST` | 空 | 允许通过 sudo 执行的二进制名或路径，逗号分隔，例如 `nginx,systemctl`。 |
| `PANEL_ALLOW_SYSTEM_BACKUP_PATHS` | `0` | 是否允许备份文件根目录之外的系统路径。 |
| `PANEL_ADMIN_USER` | `admin` | 初始管理员；已有用户时不会覆盖。 |
| `PANEL_ADMIN_PASSWORD` | 空 | 初始密码；未设置则随机生成。 |
| `PANEL_COOKIE_SECURE` | `0` | HTTPS 反向代理时设为 `1`。 |
| `PANEL_BACKUP_KEY` | 空 | 单密钥备份加密密钥；未设置时不能创建/调度加密备份，密钥不写入数据库。 |
| `PANEL_BACKUP_KEYS` | 空 | 逗号分隔密钥环，第一个为当前加密密钥，其余用于解密旧备份；配置后优先于 `PANEL_BACKUP_KEY`。 |
| `PANEL_WEBHOOK_URL` | 空 | 任务失败告警的通用 JSON Webhook；未配置时仅写本地告警表。 |
| `PANEL_WEBHOOK_SECRET` | 空 | 配置后为 Webhook 请求添加 `X-Panel-Signature: sha256=...` HMAC-SHA256 签名。 |
| `PANEL_IP_ALLOWLIST` | 空 | 引导 IP 白名单（逗号分隔 IP/CIDR），始终生效；面板内名单存 `settings` 表。 |
| `PANEL_TRUST_PROXY` | `0` | 设为 `1` 时采信 `X-Forwarded-For` 第一个地址作为客户端 IP（仅信任反代时开启）。 |
| `PANEL_APPROVAL_ACTIONS` | `firewall,service_action,process_kill,restore_files,restore_database` | 需要审批的操作（逗号分隔）；留空关闭审批；面板内可覆盖。 |
| `PANEL_APPROVAL_SELF_APPROVE` | `0` | 设为 `1` 时允许申请人批准自己的审批单（默认四眼原则）。 |
| `PANEL_IM_CHANNELS` | 空 | IM 通道 JSON 数组，如 `[{"type":"dingtalk","url":"..."},{"type":"telegram","token":"...","chat_id":"..."}]`；type 支持 dingtalk/wecom/feishu/slack/telegram/generic。 |
| `PANEL_SMTP_HOST` / `PANEL_SMTP_PORT` | 空 / `587` | SMTP 服务器与端口；未配置 HOST 或 TO 时邮件通道为 skipped。 |
| `PANEL_SMTP_SECURITY` | `starttls` | `starttls` / `ssl` / `none`。 |
| `PANEL_SMTP_USER` / `PANEL_SMTP_PASSWORD` | 空 | SMTP 认证（可选）。 |
| `PANEL_SMTP_FROM` / `PANEL_SMTP_TO` | 空 | 发件人与收件人（TO 逗号分隔）。 |
| `PANEL_OFFSITE_S3_ACCESS_KEY` / `PANEL_OFFSITE_S3_SECRET_KEY` | 空 | S3 兼容对象存储凭据（只从环境变量读取，不写数据库）。 |
| `PANEL_OFFSITE_S3_REGION` | 空 | S3 签名区域（目标未填 region 时使用，默认 `us-east-1`）。 |

## 5. 目录结构

```text
server-panel/
├── run.py                     # 启动入口
├── requirements.txt           # 无第三方依赖
├── app/
│   ├── api.py                 # HTTP 路由、鉴权、CSRF、审计、下载
│   ├── config.py              # 环境变量与路径
│   ├── db.py                  # SQLite 用户/会话/审计/备份/监控/命令历史/任务/告警
│   ├── metrics.py             # CPU/内存/磁盘/网络/运行时间
│   ├── files.py               # 安全文件操作、压缩解压和回收站
│   ├── command_policy.py      # 高危命令与 sudo 白名单策略
│   ├── backups.py             # tar.gz 与 SQLite 备份
│   ├── backup_ops.py          # 校验、巡检、保留策略、恢复预览/报告和数据库恢复脚本
│   ├── backup_crypto.py       # openssl AES-256-CBC/PBKDF2 备份加解密
│   ├── cron.py                # 标准 5 段 cron 解析、时区和下次执行时间
│   ├── database_ops.py        # MySQL/PostgreSQL/Redis 状态、连接测试、备份和恢复计划
│   ├── system_ops.py          # systemd/journalctl/ps/进程信号本地封装
│   ├── security.py            # RBAC 权限和无第三方依赖 TOTP
│   ├── notifications.py       # Webhook / IM 通道分发与告警去重
│   ├── mailer.py              # SMTP 邮件通道（smtplib）
│   ├── change_tx.py           # 变更事务：快照、撤销步骤、自动/手动回滚
│   ├── certs.py               # HTTPS 证书：自签生成、导入校验、到期检查
│   ├── ip_acl.py              # IP 白名单（环境引导名单 + 面板名单）
│   ├── approvals.py           # 操作审批流（申请/批准/驳回/撤回/策略）
│   ├── offsite.py             # 加密异地备份（目录 / S3 兼容 SigV4）
│   ├── nginx_config.py        # Nginx 模板、diff、备份、回滚和限流片段
│   ├── scheduler.py           # 启动补偿、心跳/僵尸回收、持久化锁、任务调度与告警
│   ├── services.py            # Nginx/UFW/cron 封装
│   ├── monitor.py             # 后台采样、内存历史与 SQLite 持久化
│   └── static/                # 原生前端
├── LICENSE                    # Apache-2.0 全文
├── NOTICE                     # 第三方组件声明
├── Dockerfile                 # python:3.12-slim 镜像（非 root、/data 卷、HEALTHCHECK /api/health）
├── docker-compose.yml         # 单机 compose 示例
├── deploy/                    # systemd 单元：server-panel.service（含 OOMScoreAdjust=-500）/ watchdog.service / watchdog.timer
├── .github/workflows/ci.yml      # CI：Linux/Windows 矩阵 + ubuntu-22.04 真实组件 + Docker 构建
├── .github/workflows/release.yml # 发布：v* tag → 校验 → 确定性打包两次比对 → GitHub Release
├── scripts/
│   ├── selftest.py            # 本地 HTTP/API 冒烟测试
│   ├── test_v06_units.py      # v0.6 cron/锁/备份恢复/systemd 命令链单元测试
│   ├── test_v07_units.py      # v0.7 TOTP/RBAC/加密/预览/心跳/通知单元测试
│   ├── test_v08_units.py      # v0.8 补偿/周月保留/密钥轮换/演练/IO/签名通知测试
│   ├── test_v09_units.py      # v0.9 用户迁移/CRUD/会话失效/管理员保护测试
│   ├── test_v10_units.py      # v1.0 事务/证书/白名单/审批/通知/异地/自动恢复测试
│   ├── test_v11_units.py      # v1.1 看门狗/版本一致性/校验和/发布脚本测试
│   ├── test_v12_units.py      # v1.2 LICENSE/确定性打包/release.yml/看门狗熔断降级测试
│   ├── watchdog.py            # 看门狗：探测 /api/health，连续失败自动重启（退避 + 熔断降级）
│   ├── install_watchdog.sh    # 看门狗安装器（systemd timer；无 systemd 回退 cron；OOM 保护）
│   ├── verify_version.py      # 版本一致性校验（含 LICENSE/NOTICE）
│   ├── checksums.py           # SHA256SUMS 生成/校验
│   ├── package_release.py     # 确定性打包（可复现 zip + .sha256 + BUILD_INFO.txt）
│   ├── verify_real_env.py     # 真实 Ubuntu 22.04 组件验证（nginx/cert/cron/systemd/ufw/mysql/pg/redis）
│   ├── install.sh             # 一键安装（systemd 服务 + 看门狗 + 健康检查；无 systemd 时 cron 回退）
│   ├── uninstall.sh           # 卸载（默认保留数据，--purge 清除）
│   ├── capture_v09_screenshots.py # 本地 Chromium 桌面/手机截图脚本
│   └── rollback.sh            # 可选版本回滚脚本
└── docs/
    ├── FEATURE_MATRIX.md      # 宝塔功能对照表与优先级
    ├── DEPLOY.md              # 部署、反代、备份和回滚
    ├── CHANGELOG.md           # 版本记录
    ├── TEST_REPORT.md         # 本地测试与截图结果
    ├── NEXT_TODO.md           # 下一版本待办
    └── screenshots/           # v0.9 本地真实界面截图
```

## 6. 安全边界

- 文件接口默认不能跳出 `PANEL_FILE_ROOT`；设为 `/` 时，面板进程具备该范围的文件读写能力。
- 命令执行等价于以面板进程权限执行 shell；应用层高危模式和 sudo 白名单不是完整沙箱，生产建议低权限账号、最小 sudoers、网络隔离和审计告警。
- 防火墙启用、Nginx 重载、cron 写入、systemd 启停和数据库备份会影响真实系统或产生数据库连接；v1.0 已为这些操作记录事务快照与撤销步骤（失败自动回滚、可手动回滚），但撤销依赖外部命令/文件系统可用，不提供跨系统原子性或分布式事务。
- 在线自动恢复会替换/覆盖真实数据：SQLite 面板库恢复在恢复前自动备份并可事务回滚；MySQL/PostgreSQL 自动恢复需本机客户端、账号权限和维护窗口，先备份再导入、校验失败自动回滚；Redis RDB 不自动覆盖。
- 数据库密码仅在请求期通过子进程环境变量传递，不写入面板数据库或审计详情；但仍可能出现在进程环境/系统日志的极端场景，生产应使用低权限账号、最小权限和秘密管理。
- 本版本提供 IP 白名单、操作审批流、HTTPS 证书与模板、邮件/IM 通知、加密异地备份（目录/S3 兼容）与在线自动恢复；仍不包含 ACME 自动申请/续期、资源归属/细粒度资源授权、单点登录、TOTP 恢复码、批量密钥轮换、真实 S3/MinIO 对接验证与跨主机集群管理。
- 看门狗/自愈依赖外部进程（systemd timer、cron 或常驻脚本）重启面板；`--spawn` 模式没有单实例锁，只应在无 systemd 的场景使用；看门狗本身不修复数据，只负责让面板重新可用；熔断降级后不会自动重试，需要人工介入或等健康恢复。
- 容器镜像以非 root 用户运行，只能管理容器内的文件根目录；宿主机级 systemd/ufw/nginx/cron 能力在容器内不可用。
- 未实现模块在界面和文档中明确标记为基础版/未实现，不冒充宝塔完整功能。

## 7. 许可证

- 本项目以 **Apache License 2.0** 发布，全文见 [LICENSE](LICENSE)，第三方组件声明见 [NOTICE](NOTICE)。
- 运行期零第三方 Python 依赖；OpenSSL / Nginx / systemd / ufw / cron / MySQL / PostgreSQL / Redis 仅作为外部命令调用，不随包分发。

## 8. 文档索引

- [宝塔功能对照表](docs/FEATURE_MATRIX.md)
- [部署与回滚](docs/DEPLOY.md)
- [版本变更](docs/CHANGELOG.md)
- [下一版本待办](docs/NEXT_TODO.md)
