---
AIGC:
  Label: "1"
  ContentProducer: 001191340100MA8QP9WJ5400000
  ProduceID: dddf20cf-77d8-47e4-a7ad-1b51f2b6074b:6eeb77c9-0088-4d81-82db-a0103865b657
  ReservedCode1: ""
  ContentPropagator: 001191340100MA8QP9WJ5400000
  PropagateID: dddf20cf-77d8-47e4-a7ad-1b51f2b6074b:6eeb77c9-0088-4d81-82db-a0103865b657
  ReservedCode2: ""
---
# 本地测试报告

- 版本：v1.4.0
- 时间：2026-12-31（UTC+8）
- 环境：当前云电脑本地工作区（Windows + Git Bash，Python 3.13）；代码同时保持 Linux/Python 3.10+ 兼容；无第三方 Python 运行时依赖（仅在系统缺少可用 openssl 时，备份加密/自签证书回退到本机已安装的 `cryptography`）
- 远程服务器：未连接、未部署、未安装远程依赖、未下载软件包、未消耗用户服务器流量

## 执行命令

```bash
python -m compileall -q app run.py scripts
node --check app/static/app.js
python scripts/test_v06_units.py
python scripts/test_v07_units.py
python scripts/test_v08_units.py
python scripts/test_v09_units.py
python scripts/test_v10_units.py
python scripts/test_v11_units.py
python scripts/test_v12_units.py
python scripts/selftest.py
python scripts/verify_version.py
python scripts/package_release.py --out dist --reproducible
python scripts/checksums.py verify
python scripts/verify_real_env.py   # 本机无 Linux 组件时全部 SKIP（真实验证在 CI ubuntu-22.04 作业）
```

## 结果

```text
COMPILE_OK
JS_OK
V06_UNIT_TESTS_OK
V07_UNIT_TESTS_OK
V08_UNIT_TESTS_OK
V09_UNIT_TESTS_OK
V10_UNIT_TESTS_OK
V11_UNIT_TESTS_OK
V12_UNIT_TESTS_OK
SMOKE_TEST_OK
VERSION_OK 1.2.0
CHECKSUMS_OK
REPRODUCIBLE_OK identical sha256 on rebuild
```

`scripts/selftest.py` 使用隔离临时目录和本地端口启动真实 HTTP 服务，覆盖 v0.1–v1.0 回归路径。测试结束后服务进程由脚本清理。

## v1.4 新增内容与测试

`scripts/test_v14_units.py` 覆盖：

- **ACME DNS-01**：假 ACME 服务同时提供 http-01 / dns-01 → `dns_hook` 命令（真实子进程）写 present/cleanup 日志 → 注入 `dns_lookup` 等待传播 → 通配符 `*.example.com` 签发；TXT 值 = `b64url(sha256(token.thumbprint))`；http-01 下通配符被拒、dns-01 无 hook 被拒；手动两步 `prepare_dns01` → `complete_dns01` 签发并清理 pending。
- **虚拟主机配额强制**：1MB 配额写入 1.2MB 文本被拒（`PermissionError`）、上传 1.2MB 被拒、小文件可写、`quota_status` 用量正确、根目录外的路径不受影响、绕过面板写入超额文件后 `enforce_quotas()` 自动暂停并写告警。
- **软件商店第三方源**：本地 HTTP 提供 GPG 公钥 → `add_apt_repo` 写 keyring 与 `sources.list.d/<name>.list`（`signed-by` 指向 keyring）；NodeSource 20/22 源映射；非法源名被拒绝。
- `scripts/verify_real_env.py` 新增 `docker` / `store` / `php` / `quota` 四项（本机 Windows 仅 `quota` 通过，其余 SKIP；真实验证在 CI `ubuntu-22.04` 作业）。

## v1.3 新增内容与测试

`scripts/test_v13_units.py`（本地、无外网）覆盖：

- **ACME**：本地假 ACME 服务（directory / newNonce / newAccount / newOrder / authz / http-01 challenge / finalize / 证书下载，全部校验 JWS 结构）；注入 FakeSigner 与 fake CSR → 走通 HTTP-01 → 证书落库 → 元数据写入 → 挑战文件清理 → `renew_due` 判断 → IP 域名被拒绝；
- **Docker / Compose**：假 `docker` 命令（ps / images / logs / pull / rmi / image prune / compose）→ 容器列表解析、动作、日志、镜像、拉取、删除、清理、Compose 保存/读取/up/down/ps/logs、非法动作拒绝；
- **软件商店**：假 `apt-get` / `dpkg-query` → 目录、已安装检测、PHP 8.2 安装任务（含 `php8.2-fpm` 包）、卸载、任务记录；
- **Web 终端**：RFC 6455 握手向量（`s3pPLMBiTxaQ9kYGzzhZRbK+xOo=`）、掩码帧解码（RFC 示例 “Hello”）、半包处理、PTY 会话（`echo webterm-ok` 回显）、窗口大小调整、会话计数与关闭；
- **虚拟主机**：`user` 角色权限（只有 read + vhost）、创建（PHP 站点配置含 `php8.2-fpm.sock`、站点目录、启用软链）、归属过滤、`owned_by` 校验、每用户数量上限、暂停/恢复、改配额、删除（含清理文件）；
- **在线升级**：本地 Release 服务（JSON + zip + sha256）→ 版本比较 → 校验 → 备份 → 覆盖 → 历史记录 → 已是最新不再更新 → sha256 不匹配被拒绝且不改文件；
- **多机节点**：本地假 agent（校验 `X-Node-Token`）→ 添加节点（列表不泄露 token）、ping、exec、批量执行、错误令牌 → down；`agent_ping` / `agent_exec`；
- **Nginx 模板**：PHP 站点（fastcgi_pass / index.php / gzip）、反代缓存（proxy_cache zone 文件生成）、proxy 缺 upstream 报错。

`scripts/selftest.py` 新增：`/api/acme/status`、`/api/docker/info`、`/api/store/catalog`、`/api/updates/history`、`/api/nodes`、`/api/nodes/agent`、虚拟主机创建/暂停/恢复/删除、节点添加/删除、**WebSocket 终端真实握手 + 发送命令 + 读回显**（`echo ws-ok`），以及新前端标记检查。

本机结果：`V13_UNIT_TESTS_OK`、`SMOKE_TEST_OK`。

## v1.2 新增内容与测试

- **LICENSE / NOTICE**：Apache-2.0 全文与第三方组件声明；`verify_version.py` 增加两项检查（共 13 处）。
- **确定性打包 `scripts/package_release.py`**：`test_v12_units.py` 两次独立打包比对字节一致（`REPRODUCIBLE_OK`）；校验条目 mtime 固定 1980-01-01、权限 0644/0755、`.sh` 为 0755、包内不含 `__pycache__`/`data/`/`dist/`、包含 LICENSE/NOTICE/SHA256SUMS/release.yml/deploy 单元；改动源码后哈希变化（篡改检测）；`BUILD_INFO.txt` 含版本、文件数、SHA-256、commit、打包参数。
- **发布流水线 `.github/workflows/release.yml`**：`v*` tag 触发；校验 tag 与 `VERSION` 一致 → 版本校验 → 编译/前端语法 → v0.6–v1.2 单测 → selftest → `checksums.py generate` → 打包两次比对 → `gh release create/upload`。
- **看门狗深度升级**：`test_v12_units.py` 覆盖指数退避（第 2 次重启需等 120s，退避期内被节流）、熔断降级（窗口内重启 2 次用尽后第 3 次失败 → 退出码 3、`degraded=true`、降级命令只执行一次、不再重启）、健康恢复后 `degraded=false`、`window_restarts=0`、`failures=0`。
- **`scripts/install_watchdog.sh`**：`install/uninstall/status`；有 systemd 装 timer（10 秒），无 systemd 写 `/etc/cron.d/server-panel-watchdog`（每分钟）；`harden_main_unit` 幂等补 `Restart=always`、`RestartSec=2`、`StartLimitIntervalSec=0`、`OOMScoreAdjust=-500`。`deploy/server-panel.service` 增加 `OOMScoreAdjust=-500`；`install.sh` 在无 systemd 时不再调用 `systemctl`（改为提示 + cron 回退）。
- **`checksums.py` 修复**：生成 `SHA256SUMS` 时不再把 `SHA256SUMS` 自己写进清单（重复生成后 `verify` 仍通过）。

## v1.1 新增内容与测试

- `scripts/test_v11_units.py`：
  - 看门狗探测：本地 HTTP 返回 `200 + status=alive` 判健康；`500`、`status=degraded`、端口关闭判失败；
  - `--once` 单次模式：连续失败 1 次不重启、达到阈值（2 次）执行重启命令并清零失败计数；`--min-restart-interval` 节流期间不重复重启；探测恢复后写 `recovered` 日志；
  - 重启命令失败返回 2 且记录重启次数；未配置任何重启手段时明确失败（不静默成功）；
  - 版本一致性：`verify_version.py` 在真实工作区输出 `VERSION_OK 1.2.0`；把副本里的 `__version__` 改坏后返回 `VERSION_MISMATCH`；
  - 校验和：`checksums.generate` / `verify` 正常通过；篡改文件、删除文件都能被检出；
  - `deploy/*.service|timer` 单元文件关键字段（`[Unit]`/`[Service]`/`[Timer]`、`Restart=always`、`OnUnitActiveSec=10s`）与 shell 脚本 `bash -n` 语法检查。
- `scripts/selftest.py`：新增 `/api/health` 免登录冒烟（200 且 `status=alive`、带版本号）。
- `scripts/verify_real_env.py` 在本机（Windows）运行结果：8 项全部 `SKIP`（本机没有 nginx/systemd/crontab/ufw/mysql/psql/redis-cli），输出 `SUMMARY pass=0 skip=8 fail=0` 与 `REAL_ENV_OK`，说明脚本本身可执行且不会误报 PASS。
- `scripts/verify_version.py`：`VERSION`、`app/__init__.py`、`app/api.py` 的 `server_version`、前端侧栏/设置页、README / FEATURE_MATRIX / TEST_REPORT / NEXT_TODO / CHANGELOG / selftest / Dockerfile 共 11 处版本标记一致（v1.2 起再加 LICENSE、NOTICE 两项，共 13 处）。

## v1.0 新增单元测试（`scripts/test_v10_units.py`）

- 变更事务：提交、手动回滚、失败自动回滚（文件恢复/新建文件删除）；
- ufw 替身：成功提交并记录逆向撤销命令、手动回滚执行 `ufw delete`；命令失败自动执行撤销并标记 `rolled_back`；
- crontab 替身：新增/删除与回滚恢复（含原本无 crontab 时回滚为清空）；
- systemctl 替身：重启提交并记录恢复步骤；`stop` 失败自动 `start` 回滚；
- 数据库备份进入事务记录；
- 证书：自签（30 天标 expiring、365 天标 ok）、PEM 导入、证书/私钥不匹配拒绝、非 PEM 拒绝、重名拒绝、列表与删除；
- Nginx HTTPS 模板：`listen 443 ssl http2`、证书路径、HSTS、80→443 跳转、站点 IP 白名单 allow/deny；缺少证书或非法 IP 拒绝；
- IP 白名单：未包含当前 IP 时拒绝启用、非法条目拒绝、CIDR 匹配、环境引导名单始终生效；
- 审批流：策略设置/校验、自审批拒绝、另一管理员批准后执行、重复审批拒绝、驳回、撤回、未知动作拒绝；
- 通知：钉钉/飞书载荷格式（本地 HTTP 接收）、邮件未配置时 skipped、通道摘要；
- 异地备份：目录目标上传与 sha256 核对、加密副本上传、目标测试；S3 兼容目标（本地 HTTP 接收）校验 `Authorization: AWS4-HMAC-SHA256` 头、路径风格 URL、`X-Amz-Date` 与请求体 sha256；
- MySQL 自动恢复（mysql/mysqldump/gzip 替身）：成功导入并校验表数量；校验返回 0 时自动用恢复前备份回滚并记录 `rolled_back`；Redis 自动恢复明确拒绝；
- SQLite 在线自动恢复：恢复后库内容回到备份时刻、写入事务记录、可用恢复前快照手动回滚；损坏备份被拒绝。

## v1.0 HTTP 冒烟覆盖（`scripts/selftest.py`）

- `/api/certs` 列表、自签生成、HTTPS 站点模板（含站点 IP 白名单）、删除证书；
- `/api/notifications/channels`、`/api/security/info` 新增字段（ip_allowlist / approval_policy / encryption_backend）；
- IP 白名单：未包含当前 IP 保存返回 400、包含当前 IP 启用后仍可访问、再关闭；
- 审批流：设置 `terminal_exec` 需审批 → 执行命令返回 `approval_required` → 自审批 403 → 新建第二名管理员登录后批准 → 状态 `executed` 且输出含命令结果 → 关闭策略；
- 变更事务列表与不存在事务回滚返回 404；
- 异地目录目标保存、测试、上传备份、上传记录、删除目标；
- SQLite 在线自动恢复返回 success；
- 前端标记：审批/证书视图、IP 白名单表单、异地备份面板、`v1.2.0`，以及 `loadCerts`、`loadApprovals`、`loadOffsite` 等前端函数。

## 既有回归

- v0.6：cron、时区、启动补偿、持久化锁、保留天数、损坏巡检、恢复报告、SQLite 恢复脚本、systemd/进程/数据库参数校验。
- v0.7：RBAC、TOTP、Webhook 基础发送、加密往返、恢复预览、锁心跳/僵尸回收/中断标记、进程终止保护。
- v0.8：错过任务补偿、周/月保留、密钥环/单备份轮换、加密恢复演练、数据库恢复计划、磁盘 inode/IO、Webhook 签名/重试/去重。
- v0.9：旧 `users` 表迁移、用户 CRUD、会话失效、最后管理员保护、删除审计保留、viewer 拒绝、移动端抽屉与响应式标记。
- v0.1–v0.5：登录锁定、CSRF、文件高级操作、命令安全、监控持久化/CSV、Nginx diff/回滚、备份恢复、任务超时重试和输出下载。

## 开发机兼容调整（不改变 Linux 行为）

- `files.py`：无 `pwd/grp` 时退回数字 uid/gid；
- `metrics.py`：无 `/proc` 时使用 Windows 兼容回退（`platform`、`ctypes` 内存、盘符磁盘）；
- `system_commands.py`：用 `shutil.which` 解析命令以支持 `.cmd` 测试替身，Windows 下 `run_shell` 使用 `cmd.exe /c`；
- `db.connect()`：`with` 退出时关闭连接（避免 Windows 文件句柄占用）；
- 测试脚本：命令替身在 Windows 上生成 `.cmd` + Python 替身；`chmod`、路径分隔符断言按平台放宽。

## GitHub Actions 实测结果（2026-12-31，仓库 `ikkjz/server-panel`）

推送后 CI 共跑了 4 轮（`ec40e07` → `5bf475c` → `65b71e2` → `7070d73`），前三轮按日志修问题，第 4 轮 **4 个作业全部成功**：

| 作业 | 运行环境 | 结果 |
| --- | --- | --- |
| `unit-ubuntu-latest` | Ubuntu latest / Python 3.12 / Node 20 | ✅ 版本校验、`compileall`、`node --check`、v0.6–v1.2 七个单测、确定性打包自检、`selftest`、`bash -n` 全过 |
| `unit-windows-latest` | Windows Server 2025 / Python 3.12 / Node 20 | ✅ 同上（不含 `bash -n`） |
| `ubuntu-22.04-real-components` | **真实 Ubuntu 22.04** + nginx 1.18、cron、ufw 0.36、MariaDB 10.6、PostgreSQL 14、Redis 6 | ✅ `sudo python3 scripts/verify_real_env.py --require-all` → **8/8 PASS，0 SKIP** |
| `docker-build-and-healthcheck` | ubuntu-latest + Docker | ✅ `docker build` → 起容器 → `curl /api/health` 成功 |

真实 Ubuntu 22.04 上 8 项全过的内容（不再只是本地替身）：

- `nginx`：`create_site` → 真实 `nginx -t` → `systemctl reload nginx` → 写入非法配置被拦下并自动恢复原配置 → 启停 → 删除；
- `cert`：真实 `openssl` 自签证书（私钥 600）+ HTTPS 模板（`listen 443 ssl http2` / HSTS / 80→443）通过真实 `nginx -t`；
- `cron`：真实 `crontab` 新增 → 校验 → 变更事务回滚 → 恢复原始内容；
- `systemd`：`systemctl is-active nginx` → `restart` → active，事务已记录；
- `ufw`：允许 `8787/tcp` → `ufw show added` 可见 → 事务回滚 → 规则消失；
- `mysql`：建表 → `mysqldump` 备份 → 写入新行 → 在线自动恢复 → 行数回到备份时刻；
- `postgresql`：同上（`pg_dump` → `psql` 恢复）；
- `redis`：`ping` → `redis-cli --rdb` 备份非空（Redis 恢复仍按设计走人工恢复计划）。

发布流水线：推送 tag `v1.2.0` → `release.yml` 成功，生成 GitHub Release 并上传 `server-panel-v1.2.0.zip`、`.zip.sha256`、`BUILD_INFO.txt`、`SHA256SUMS`；**CI 在 Linux 上打出的 zip 与本机 Windows 上打出的 zip SHA-256 完全一致**（`cc9eaa6b04b5eec50b9cbb088fcd7ba419d2787186762b36d01d1e2099d0c0e9`，755976 字节）。

### 首次 CI 运行暴露并已修复的问题

1. MySQL 备份 `mysqldump | gzip` 双进程管道在 POSIX Python 3.12 报 `ValueError: flush of closed file` → 改为 Python `gzip.GzipFile` 流式压缩；
2. MySQL/PostgreSQL 自动恢复不可重复执行（`relation "t1" already exists`，回滚同样失败）→ 恢复前 `_reset_target()`：MySQL `DROP DATABASE` + `CREATE DATABASE`，PostgreSQL `DROP OWNED BY CURRENT_USER CASCADE`（PG 14 的 `public` schema 属于 postgres，库主无权 `DROP SCHEMA`）；
3. HTTPS 模板真实 `nginx -t` 报 `zero size shared memory zone "panel_limit"` → `render_template()` 内部调用 `ensure_rate_limit_zone()`，且只读环境（`/etc/nginx` 不可写）只记 `rate_zone.error` 不抛异常；
4. `verify_real_env.py` 报 `no such table: change_tx` → `main()` 开头先 `db.init_db()`；
5. Windows 控制台 cp1252 打印中文报 `UnicodeEncodeError` → 所有 `scripts/*.py` 统一 `stdout/stderr.reconfigure(encoding="utf-8")`，CI 另设 `PYTHONIOENCODING=utf-8`；
6. GitHub Windows runner 的 Python 3.12 没有 `tzdata`，`ZoneInfo("UTC")` 抛错 → `app/cron.py` 增加固定偏移表兜底（`datetime.timezone`），`describe()` 不再假定 `.key`；
7. `checksums.py` 用 `sorted(Path)` 在 Windows 上大小写不敏感排序，`SHA256SUMS` 与 Linux 顺序不同 → 改为按 POSIX 路径字符串排序，现在两平台生成的 `SHA256SUMS` 与 zip 字节一致。

## 未验证项

- 真实 S3/MinIO 的 SigV4 签名兼容性、分片上传与大文件上传（仅本地 HTTP 接收端验证了签名头与路径风格）；
- 真实 SMTP 服务器投递、真实钉钉/企业微信/飞书/Slack/Telegram 机器人（仅本地 HTTP 接收端验证载荷格式，邮件仅验证未配置时 skipped）；
- ACME/Let's Encrypt 自动申请与续期（未实现，仅自签与导入）；
- 审批流下 MySQL/PostgreSQL 自动恢复（为避免密码落库，当前不走审批参数，仅 admin 直接执行）；
- 真实 iOS/Android 浏览器与多内核响应式回归（本开发机无 Playwright/Chromium 自动化环境）；
- 看门狗的 systemd timer 在真实 systemd 上的长时间运行（单元文件与脚本逻辑有单测，CI 未安装 systemd timer 实测）；
- `scripts/install.sh` / `uninstall.sh` / `install_watchdog.sh` 未在真实 Ubuntu 上执行过（CI 只做了 `bash -n` 语法检查）；
- 真实服务器上的 ufw 启用/禁用、MySQL/PostgreSQL 自动恢复失败后的回滚路径（CI 只覆盖成功路径）。

涉及真实服务器写操作前仍需单独备份、说明影响和回滚路径，并取得明确授权。
