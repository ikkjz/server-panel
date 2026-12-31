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
# Server Panel v1.4.0

**零第三方 Python 依赖的自研服务器管理面板** —— Python 标准库 + SQLite + 原生 JS，单进程启动，自带审批流、变更事务回滚、HTTPS 证书、加密异地备份与看门狗自愈。

<p>
  <img alt="CI" src="https://github.com/ikkjz/server-panel/actions/workflows/ci.yml/badge.svg">
  <img alt="License" src="https://img.shields.io/badge/license-Apache--2.0-blue.svg">
  <img alt="Version" src="https://img.shields.io/badge/version-1.4.0-brightgreen.svg">
  <img alt="Python" src="https://img.shields.io/badge/python-3.10%2B-3776AB.svg">
  <img alt="Dependencies" src="https://img.shields.io/badge/dependencies-0-success.svg">
  <img alt="Docker" src="https://img.shields.io/badge/docker-ready-2496ED.svg">
</p>

> **定位**：不宣称「宝塔 1:1」，而是交付一个可启动、可测试、可审计、可继续迭代的服务器管理核心闭环。
>
> 代码在本地开发，CI 在 GitHub Actions 的 **真实 Ubuntu 22.04** 上跑通 8/8 项组件验证；未在用户的生产服务器上安装或部署。

## 目录

- [特性一览](#特性一览)
- [架构](#架构)
- [快速开始](#快速开始)
- [看门狗与自愈](#看门狗与自愈)
- [测试与 CI](#测试与-ci)
- [环境变量](#环境变量)
- [目录结构](#目录结构)
- [安全边界](#安全边界)
- [文档与许可证](#文档与许可证)

## 特性一览

| 模块 | 能做什么 |
| --- | --- |
| **账号与权限** | PBKDF2 密码哈希、会话 Cookie + CSRF、登录失败锁定、`admin/operator/viewer` 角色鉴权、TOTP 两步验证、审计日志与 CSV 导出 |
| **用户管理** | 管理员创建 / 改密 / 改角色 / 启停 / 删除用户；停用或改密后旧会话失效；保护最后一名管理员与当前账号 |
| **审批流** | 高风险操作（防火墙、systemd、进程终止、文件恢复、数据库恢复）先申请，由另一名管理员批准后自动执行一次；支持驳回、撤回、策略配置 |
| **变更事务** | 防火墙、Nginx、crontab、systemd、数据库备份/恢复统一记事务（快照 + 可序列化撤销步骤）：失败自动逆序回滚，已提交事务可手动回滚 |
| **系统概览** | CPU / 内存 / 磁盘挂载、inode、IO 速率 / 网络速率 / 运行时间 / 负载；采样落 SQLite，可查历史并导出 CSV |
| **文件管理** | 浏览、文本编辑、上传下载、新建目录、重命名/移动/复制、chmod、zip/tar/tar.gz 压缩解压、回收站恢复；默认限制在文件根目录内 |
| **命令执行** | 单条 shell 命令并返回 stdout/stderr/退出码，保存命令历史；默认拒绝高危命令与 sudo，sudo 走白名单（不是交互式终端） |
| **Nginx 站点** | 模板生成（静态 / 反代 / 缓存 / 限流 / 安全头 / HTTPS）、配置编辑、diff 预览、保存前备份、`nginx -t` 校验、失败自动恢复、启停 / 删除 / 重载 |
| **HTTPS 证书** | openssl 自签（缺失时回退本机 cryptography）、PEM 导入与匹配校验、到期检查（≤30 天标 `expiring`，14 天内每天告警一次） |
| **防火墙** | UFW 状态、允许 / 拒绝 / 删除规则、启用 / 禁用 / 重置；启用前二次确认 |
| **计划任务** | crontab 查询 / 新增 / 删除；内置间隔与标准 5 段 cron 调度：时区、启动补偿、持久化锁、心跳回收、执行历史、超时重试、告警 |
| **备份与恢复** | tar.gz 与 SQLite 在线一致性备份、SHA256 校验、定时任务、份数 + 天数 + 周 / 月保留、AES-256-CBC/PBKDF2 加密、密钥环轮换、恢复预览与报告 |
| **异地备份** | 挂载目录 / S3 兼容对象存储（纯标准库 SigV4），上传可选加密副本并核对 sha256；定时备份任务可自动上传 |
| **在线恢复** | SQLite 面板库在线替换恢复（恢复前快照 → backup API 覆盖 → `integrity_check`，失败自动回滚）；MySQL / PostgreSQL 自动恢复（备份 → 导入 → 校验 → 失败回滚）；Redis RDB 保留人工恢复计划 |
| **系统服务** | systemd 服务状态 / 启停 / 重启 / reload / enable / disable、最近日志、进程列表与受控终止 |
| **数据库** | MySQL / PostgreSQL / Redis 客户端状态、连接测试、备份入口与人工恢复计划；密码只通过子进程环境变量传递，不写入面板库 |
| **通知通道** | 通用 Webhook（HMAC 签名 / 重试 / 去重）+ IM 通道（钉钉、企业微信、飞书、Slack、Telegram）+ SMTP 邮件，统一 `dispatch()` 分发 |
| **IP 白名单** | 环境变量引导名单 + 面板名单（可启停，支持单 IP 与 CIDR）；启用时校验当前访问 IP，防止把自己锁在外面 |
| **自愈** | `GET /api/health` + `scripts/watchdog.py`：指数退避、熔断降级、systemd timer / cron 回退、OOM 保护 |
| **ACME 证书** | RFC 8555 客户端（纯标准库 + openssl 签名）：HTTP-01 与 **DNS-01（通配符）**、账户密钥、CSR/finalize、证书链下载；DNS-01 支持 hook 命令（`present`/`cleanup`）或手动两步（prepare → 加 TXT → complete）；每天检查，到期前 30 天自动续期并重载 nginx |
| **网站模板增强** | 站点类型 static / php / proxy；PHP 版本（php-fpm socket）、反代缓存（`proxy_cache`）、gzip、WebSocket 升级头、限流与 IP 白名单、HSTS 与 80→443 |
| **Web 终端** | 纯标准库 RFC 6455 WebSocket + POSIX PTY（Windows 退化为管道）；前端带 ANSI/VT100 子集屏幕缓冲（光标移动、擦行清屏、SGR 颜色、插删行），按键直发（方向键 / Ctrl+C / Tab 等），窗口大小调整、并发上限、空闲超时、审计 |
| **虚拟主机 / 多租户** | `vhosts` 表（归属用户、域名、根目录、PHP 版本、磁盘配额、状态）；新增 `user` 角色，只能看到自己的虚拟主机；每用户数量上限；**磁盘配额强制**：面板写入 / 上传前校验（超额 403）、每小时巡检超额自动暂停 |
| **Docker / Compose** | 容器列表 / 启停 / 重启 / 暂停 / 删除 / 日志、镜像列表 / 拉取 / 删除 / 清理；Compose 项目配置编辑、up / down / ps / logs；写操作走变更事务 |
| **软件商店** | 内置目录（Nginx、MariaDB、MySQL、PostgreSQL、Redis、PHP 多版本、Node.js、Docker、Certbot、Composer），apt-get 后台任务安装 / 卸载 + 日志；支持第三方 apt 源（NodeSource 公钥 + `signed-by` 源文件） |
| **多机节点** | agent / ssh 两种模式；面板内置 `/api/agent/ping|info|exec`（`X-Node-Token`）；节点测试、单节点执行、批量执行 |
| **在线升级** | 查询 GitHub Release → 比较版本 → 下载 zip → 校验 `.sha256` 与 `VERSION` → 备份当前目录 → 覆盖 → 失败还原；记录升级历史 |
| **前端** | 原生 HTML/CSS/JS，无 npm 构建、无外部 CDN；≤820px 抽屉导航，≤640px 单列堆叠，宽表格横向滚动，趋势图自适应 |

## 架构

```mermaid
flowchart LR
    B["浏览器 / 手机"] -->|"Cookie · CSRF · IP 白名单"| A["app/api.py<br/>HTTP 路由 + 审计"]
    A --> S["鉴权 · RBAC · 审批流"]
    S --> M1["文件管理<br/>files.py"]
    S --> M2["Nginx 站点<br/>nginx_config.py"]
    S --> M3["防火墙 / 计划任务<br/>services.py"]
    S --> M4["systemd<br/>system_ops.py"]
    S --> M5["数据库<br/>database_ops.py"]
    S --> M6["备份 · 恢复 · 异地<br/>backups.py / backup_ops.py / offsite.py"]
    S --> M7["证书 / ACME<br/>certs.py / acme.py"]
    S --> M8["Web 终端<br/>webterm.py（WS + PTY）"]
    S --> M9["虚拟主机<br/>hosts.py"]
    S --> M10["Docker / Compose<br/>docker_ops.py"]
    S --> M11["软件商店<br/>store.py"]
    S --> M12["多机节点<br/>nodes.py"]
    S --> M13["在线升级<br/>updater.py"]
    M1 --> TX["变更事务 change_tx.py<br/>快照 · 失败自动回滚 · 手动回滚"]
    M2 --> TX
    M3 --> TX
    M4 --> TX
    M5 --> TX
    TX --> OS[("Linux: nginx / ufw / cron / systemd<br/>MySQL / PostgreSQL / Redis")]
    S --> DB[("SQLite panel.db")]
    M6 --> DB
    S --> N["通知<br/>Webhook / IM / SMTP"]
```

## 快速开始

要求 **Python 3.10+**（开发环境 Python 3.12）；除 Python 标准库外**没有任何第三方依赖**，不需要 `pip install`。

### 方式 A：本地直接跑

```bash
cd server-panel
python3 run.py
```

默认监听 `127.0.0.1:8787`。首次启动会创建管理员 `admin`，密码优先读取 `PANEL_ADMIN_PASSWORD`，未设置则随机生成并写入 `data/INITIAL_PASSWORD.txt`（权限 600）。

浏览器打开 <http://127.0.0.1:8787/> 即可。自定义端口与目录：

```bash
PANEL_PORT=9000 \
PANEL_FILE_ROOT=./data/fs-root \
PANEL_ADMIN_PASSWORD='change-me-strong-password' \
python3 run.py
```

### 方式 B：Docker / Docker Compose

```bash
docker build -t server-panel:1.2.0 .
docker run -d --name server-panel -p 127.0.0.1:8787:8787 \
  -e PANEL_ADMIN_PASSWORD='change-me-strong-password' \
  -v panel-data:/data server-panel:1.2.0

# 或者：docker compose up -d --build
```

镜像基于 `python:3.12-slim`，以非 root 用户 `panel` 运行，数据在 `/data` 卷，内置 `HEALTHCHECK` 探测 `/api/health`。容器内没有 systemd / ufw / nginx 等宿主机组件，相关能力按设计不可用；文件、备份/恢复、证书、审批、通知、数据库客户端等能力正常。

### 方式 C：一键安装到 Ubuntu / Debian

```bash
sudo ./scripts/install.sh                  # /opt/server-panel + /etc/server-panel/env + systemd 服务 + 看门狗定时器
sudo ./scripts/install.sh --no-watchdog    # 不装看门狗
sudo ./scripts/uninstall.sh                # 卸载（默认保留数据）；加 --purge 一并清除数据与配置
```

安装后：`systemctl status server-panel`、`systemctl list-timers 'server-panel*'`；初始密码在 `/etc/server-panel/env` 的 `PANEL_ADMIN_PASSWORD`。

## 看门狗与自愈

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

## 测试与 CI

```bash
python3 scripts/test_v06_units.py      # cron / 锁 / 备份恢复 / systemd 命令链
python3 scripts/test_v07_units.py      # TOTP / RBAC / 加密 / 预览 / 心跳 / 通知
python3 scripts/test_v08_units.py      # 补偿 / 周月保留 / 密钥轮换 / 演练 / IO / 签名通知
python3 scripts/test_v09_units.py      # 用户迁移 / CRUD / 会话失效 / 管理员保护
python3 scripts/test_v10_units.py      # 事务 / 证书 / 白名单 / 审批 / 通知 / 异地 / 自动恢复
python3 scripts/test_v11_units.py      # 看门狗 / 版本一致性 / 校验和 / 发布脚本
python3 scripts/test_v12_units.py      # LICENSE / 确定性打包 / release.yml / 看门狗熔断降级
python3 scripts/test_v13_units.py      # ACME / Docker / 软件商店 / Web 终端 / 虚拟主机 / 升级 / 节点 / 模板
python3 scripts/test_v14_units.py      # ACME DNS-01 / 配额强制 / 第三方 apt 源
python3 scripts/selftest.py            # 本地 HTTP/API 冒烟（临时目录 + 随机端口）
python3 scripts/verify_version.py      # 版本一致性（VERSION 为唯一来源）
python3 scripts/checksums.py verify    # 校验和（需先生成 SHA256SUMS）
python3 scripts/verify_real_env.py     # 真实 Ubuntu 22.04 组件验证（需要 root，本机无组件时全部 SKIP）
```

### GitHub Actions

**已在仓库 `ikkjz/server-panel` 上跑通（2026-12-31）：4 个作业全绿。**

| 作业 | 环境 | 内容 |
| --- | --- | --- |
| `unit` | `ubuntu-latest` / `windows-latest` 双矩阵 | 版本校验 → `compileall` → `node --check` → v0.6–v1.2 七个单测 → 确定性打包自检 → `selftest`（Linux 另做 `bash -n`） |
| `ubuntu-22.04-real` | **真实 Ubuntu 22.04** + nginx 1.18 / cron / ufw 0.36 / MariaDB 10.6 / PostgreSQL 14 / Redis 6 | `sudo python3 scripts/verify_real_env.py --require-all` → **8/8 PASS，0 SKIP** |
| `docker` | ubuntu-latest + Docker | `docker build` → 启动容器 → `curl /api/health` |

`verify_real_env.py` 覆盖的 8 项：`nginx`（创建站点 / `nginx -t` / reload / 非法配置自动回滚 / 删除）、`cert`（openssl 自签 + HTTPS 模板真实 `nginx -t`）、`cron`（新增 + 事务回滚）、`systemd`（重启 nginx）、`ufw`（规则 + 事务回滚）、`mysql` / `postgresql`（备份 → 改数据 → 自动恢复 → 行数校验）、`redis`（RDB 备份）。可用 `--only nginx,cron` 只跑部分。

发布流水线 `.github/workflows/release.yml`：推送 `v*` tag（tag 必须等于 `VERSION`）→ 校验 → 单测 / selftest → 打包两次比对 SHA-256 → 生成 `SHA256SUMS` → 创建 GitHub Release 并上传 zip、`.sha256`、`BUILD_INFO.txt`、`SHA256SUMS`。

- **确定性打包**：`python3 scripts/package_release.py --out dist --reproducible` 生成 `dist/server-panel-v<ver>.zip` + `.zip.sha256` + `BUILD_INFO.txt`，并在临时目录重建一次比对 SHA-256（`REPRODUCIBLE_OK`）；条目按 POSIX 路径排序、固定 mtime 1980-01-01、固定权限 0644/0755、固定 deflate 9，不写入构建时间 / 主机名。CI（Linux）打出的 zip 与本地（Windows）打出的 zip **SHA-256 完全一致**。
- 最近一次结果：`V06`–`V12_UNIT_TESTS_OK`、`SMOKE_TEST_OK`、`VERSION_OK 1.2.0`、`CHECKSUMS_OK`、`REPRODUCIBLE_OK`。本机（Windows）没有 nginx / systemd / ufw / MySQL 等组件，单元测试使用本地命令替身；真实组件链路由 CI 的 `ubuntu-22.04-real` 作业验证。详细报告见 [docs/TEST_REPORT.md](docs/TEST_REPORT.md)。

## 环境变量

<details>
<summary>点击展开全部环境变量（默认值 / 说明）</summary>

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

</details>

## 目录结构

<details>
<summary>点击展开目录树</summary>

```text
server-panel/
├── run.py                     # 启动入口
├── requirements.txt           # 无第三方依赖
├── app/
│   ├── api.py                 # HTTP 路由、鉴权、CSRF、审计、下载
│   ├── config.py              # 环境变量与路径
│   ├── db.py                  # SQLite 用户/会话/审计/备份/监控/命令历史/任务/告警/事务/审批
│   ├── metrics.py             # CPU/内存/磁盘/网络/运行时间
│   ├── files.py               # 安全文件操作、压缩解压和回收站
│   ├── command_policy.py      # 高危命令与 sudo 白名单策略
│   ├── backups.py             # tar.gz 与 SQLite 备份
│   ├── backup_ops.py          # 校验、巡检、保留策略、恢复预览/报告和数据库恢复脚本
│   ├── backup_crypto.py       # openssl AES-256-CBC/PBKDF2 备份加解密
│   ├── cron.py                # 标准 5 段 cron 解析、时区和下次执行时间
│   ├── database_ops.py        # MySQL/PostgreSQL/Redis 状态、连接测试、备份和自动恢复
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
│   └── static/                # 原生前端（index.html / app.js / styles.css）
├── LICENSE                    # Apache-2.0 全文
├── NOTICE                     # 第三方组件声明
├── Dockerfile                 # python:3.12-slim 镜像（非 root、/data 卷、HEALTHCHECK /api/health）
├── docker-compose.yml         # 单机 compose 示例
├── deploy/                    # systemd 单元：server-panel.service / watchdog.service / watchdog.timer
├── .github/workflows/
│   ├── ci.yml                 # CI：Linux/Windows 矩阵 + ubuntu-22.04 真实组件 + Docker 构建
│   └── release.yml            # 发布：v* tag → 校验 → 确定性打包两次比对 → GitHub Release
├── scripts/
│   ├── selftest.py            # 本地 HTTP/API 冒烟测试
│   ├── test_v06_units.py … test_v12_units.py   # 各版本单元测试
│   ├── watchdog.py            # 看门狗：探测 /api/health，连续失败自动重启（退避 + 熔断降级）
│   ├── install_watchdog.sh    # 看门狗安装器（systemd timer；无 systemd 回退 cron；OOM 保护）
│   ├── verify_version.py      # 版本一致性校验（含 LICENSE/NOTICE）
│   ├── checksums.py           # SHA256SUMS 生成/校验
│   ├── package_release.py     # 确定性打包（可复现 zip + .sha256 + BUILD_INFO.txt）
│   ├── verify_real_env.py     # 真实 Ubuntu 22.04 组件验证（nginx/cert/cron/systemd/ufw/mysql/pg/redis）
│   ├── install.sh             # 一键安装（systemd 服务 + 看门狗 + 健康检查；无 systemd 时 cron 回退）
│   ├── uninstall.sh           # 卸载（默认保留数据，--purge 清除）
│   ├── rollback.sh            # 可选版本回滚脚本
│   └── capture_v09_screenshots.py # 本地 Chromium 桌面/手机截图脚本
└── docs/
    ├── FEATURE_MATRIX.md      # 宝塔功能对照表与优先级
    ├── DEPLOY.md              # 部署、反代、备份和回滚
    ├── CHANGELOG.md           # 版本记录
    ├── TEST_REPORT.md         # 本地测试、CI 实测与未验证项
    ├── NEXT_TODO.md           # 下一版本待办
    └── screenshots/           # v0.9 本地真实界面截图
```

</details>

## 安全边界

- 文件接口默认不能跳出 `PANEL_FILE_ROOT`；设为 `/` 时，面板进程具备该范围的文件读写能力。
- 命令执行等价于以面板进程权限执行 shell；应用层高危模式和 sudo 白名单不是完整沙箱，生产建议低权限账号、最小 sudoers、网络隔离和审计告警。
- 防火墙启用、Nginx 重载、cron 写入、systemd 启停和数据库备份会影响真实系统或产生数据库连接；v1.0 已为这些操作记录事务快照与撤销步骤（失败自动回滚、可手动回滚），但撤销依赖外部命令 / 文件系统可用，不提供跨系统原子性或分布式事务。
- 在线自动恢复会替换 / 覆盖真实数据：SQLite 面板库恢复在恢复前自动备份并可事务回滚；MySQL / PostgreSQL 自动恢复需本机客户端、账号权限和维护窗口，先备份再导入、校验失败自动回滚；Redis RDB 不自动覆盖。
- 数据库密码仅在请求期通过子进程环境变量传递，不写入面板数据库或审计详情；但仍可能出现在进程环境 / 系统日志的极端场景，生产应使用低权限账号、最小权限和秘密管理。
- 本版本提供 IP 白名单、操作审批流、HTTPS 证书与模板、邮件 / IM 通知、加密异地备份（目录 / S3 兼容）与在线自动恢复；仍不包含 ACME 自动申请 / 续期、资源归属 / 细粒度资源授权、单点登录、TOTP 恢复码、批量密钥轮换、真实 S3/MinIO 对接验证与跨主机集群管理。
- 看门狗 / 自愈依赖外部进程（systemd timer、cron 或常驻脚本）重启面板；`--spawn` 模式没有单实例锁，只应在无 systemd 的场景使用；看门狗本身不修复数据，只负责让面板重新可用；熔断降级后不会自动重试，需要人工介入或等健康恢复。
- 容器镜像以非 root 用户运行，只能管理容器内的文件根目录；宿主机级 systemd / ufw / nginx / cron 能力在容器内不可用。
- 未实现模块在界面和文档中明确标记为基础版 / 未实现，不冒充宝塔完整功能。

## 文档与许可证

| 文档 | 内容 |
| --- | --- |
| [宝塔功能对照表](docs/FEATURE_MATRIX.md) | 逐项对照、状态与优先级 |
| [部署与回滚](docs/DEPLOY.md) | 生产部署路径、Nginx 反代、备份与回滚步骤 |
| [版本变更](docs/CHANGELOG.md) | v0.1 → v1.2 全部变更与修复记录 |
| [测试报告](docs/TEST_REPORT.md) | 本地测试、CI 实测结果与未验证项 |
| [下一版本待办](docs/NEXT_TODO.md) | 后续候选能力 |

- 本项目以 **Apache License 2.0** 发布，全文见 [LICENSE](LICENSE)，第三方组件声明见 [NOTICE](NOTICE)。
- 运行期零第三方 Python 依赖；OpenSSL / Nginx / systemd / ufw / cron / MySQL / PostgreSQL / Redis 仅作为外部命令调用，不随包分发。
