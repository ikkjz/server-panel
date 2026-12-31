---
AIGC:
  Label: "1"
  ContentProducer: 001191340100MA8QP9WJ5400000
  ProduceID: 86c75d41-ddaa-4e78-b5e6-aa1225da93bb:ffbcb9fb-97e0-4b3c-8f88-5b213f2bafbe
  ReservedCode1: ""
  ContentPropagator: 001191340100MA8QP9WJ5400000
  PropagateID: 86c75d41-ddaa-4e78-b5e6-aa1225da93bb:ffbcb9fb-97e0-4b3c-8f88-5b213f2bafbe
  ReservedCode2: ""
---
# Changelog

本项目采用增量版本交付。v0.1–v0.9 的代码在同一本地工作批次中合并为可测试包；未单独打 tag 的版本不代表已经远程部署。

## v1.4.0 — 2026-12-31

补齐 v1.3 遗留的边界：ACME DNS-01 / 通配符 / 手动两步、Web 终端 ANSI 仿真 + 原始按键、虚拟主机配额强制、软件商店第三方 apt 源、真实环境验证扩展到 docker / 软件商店 / PHP 站点 / 配额。

### 新增

- **ACME DNS-01（`app/acme.py`）**：`challenge="dns-01"` 支持通配符证书（`*.example.com`）；TXT 值 = `base64url(sha256(key_auth))`，记录名 `_acme-challenge.<域名>`；`dns_hook` 命令通过环境变量 `PANEL_ACME_ACTION=present|cleanup`、`PANEL_ACME_RECORD`、`PANEL_ACME_VALUE`、`PANEL_ACME_DOMAIN` 增删记录；用 `dig` / `nslookup` 轮询传播（`dns_timeout` / `dns_interval`）；校验失败自动 cleanup。
- **ACME 手动两步**：`prepare_dns01()` 创建订单并返回待添加的 TXT 记录（状态存 `data/acme/pending-<name>.json`）；`complete_dns01()` 在用户添加记录后触发挑战、校验并签发；API `/api/acme/dns/prepare`、`/api/acme/dns/complete`，`/api/acme/status` 返回 `pending`。
- **ACME 续期**：`renew_all()` 识别 `challenge=dns-01` 的证书，使用 `PANEL_ACME_DNS_HOOK` 自动续期；未配置 hook 时标记 `skipped` 并提示手动两步。
- **Web 终端 ANSI 仿真（前端）**：新增屏幕缓冲与 VT100 子集解析（光标移动 `H/A/B/C/D/G/d`、擦行 `K`、清屏 `J`、SGR 颜色 / 粗体、删字符 `P`、插字符 `@`、插行 `L` / 删行 `M`、OSC 忽略）；`#webterm-screen` 获得焦点后**按键直接发送**（方向键 / Home / End / Delete / PageUp / PageDown / Ctrl+C 等控制键映射为转义序列）；保留行输入框给手机；窗口尺寸变化自动 `resize` 并重绘。
- **虚拟主机磁盘配额强制（`app/hosts.py` + `files.py`）**：`vhost_for_path()` 按根目录最长前缀匹配归属；`enforce_quota()` 在面板写入 / 上传前检查（超额抛 `PermissionError`，HTTP 403）；`quota_status()` 返回用量 / 百分比；`enforce_quotas()` 每小时巡检，超额自动暂停虚拟主机并写告警；`GET /api/vhosts/quota`。
- **软件商店第三方 apt 源（`app/store.py`）**：`add_apt_repo()` 下载 GPG 公钥到 keyring 目录并写 `sources.list.d/<name>.list`（`signed-by` 自动替换）；Node.js 20 / 22 使用 NodeSource 源（目录新增 `repos` / `repo_versions`）；安装任务在 `apt-get update` 前自动应用源。
- **真实环境验证扩展（`scripts/verify_real_env.py` + CI）**：新增 `docker`（真实 `docker run alpine echo` → 容器 / 镜像列表）、`store`（真实 apt-get 幂等安装 nginx 任务链路）、`php`（虚拟主机 PHP 8.1 站点 → 真实 `nginx -t`）、`quota`（1MB 配额写入 1.2MB 被拒绝）；CI 的 `ubuntu-22.04` 作业增装 `php8.1-fpm` 并确保 docker 可用。

### 变更

- 版本号统一升到 `1.4.0`。
- 前端证书页新增「验证方式（http-01 / dns-01）」「DNS hook 命令」输入，以及 DNS-01 手动两步按钮与 TXT 记录输出区。

### 测试

- 新增 `scripts/test_v14_units.py`：假 ACME 服务同时提供 http-01 / dns-01 → hook 命令写入 present/cleanup 日志 → 注入 `dns_lookup` 等待传播 → 通配符签发；http-01 下通配符被拒；dns-01 无 hook 被拒；手动 prepare → complete；虚拟主机 1MB 配额写入 1.2MB 文本 / 上传被拒、小文件可写、超额自动暂停；`add_apt_repo` 本地 HTTP 公钥 + keyring / sources 文件校验、NodeSource 源映射、非法源名拒绝。

## v1.3.0 — 2026-12-31

对标主流面板（宝塔 / 1Panel / Coolify）补齐 8 块核心能力：ACME 自动证书、网站模板增强（PHP / 反代缓存 / gzip / WebSocket）、Web 终端、虚拟主机多租户、面板在线升级、多机节点、Docker / Compose、软件商店。

### 新增

- **ACME 证书自动申请与续期（`app/acme.py`）**：RFC 8555 ACME v2 客户端（纯标准库 + openssl 命令行签名 RS256）：账户密钥、newAccount、newOrder、HTTP-01 挑战文件写入 webroot、finalize CSR、下载证书链；支持 Let's Encrypt 生产 / 暂存目录（可配置）；证书元数据存 `DATA_DIR/acme/<name>.json`；调度器每天检查一次，到期前 30 天自动续期并热重载 nginx；失败记录 `last_error` 并告警。
- **网站模板增强（`app/nginx_config.py`）**：站点类型 static / php / proxy；PHP 版本（`php-fpm` unix socket）、`proxy_cache` 反代缓存、gzip、WebSocket 升级头、`client_max_body_size`、`X-Forwarded-*`、限流与 IP 白名单、HSTS 与 80→443 跳转；模板新增 `site_type`、`php_version`、`proxy_cache`、`gzip` 参数。
- **真实 Web 终端（`app/webterm.py` + `/api/terminal/ws`）**：纯标准库实现 RFC 6455 WebSocket 握手与帧编解码，POSIX 下用 `pty.openpty()` 起交互式 shell，Windows 下退化为管道；支持窗口大小调整（`SIGWINCH`/`TIOCSWINSZ`）、心跳、会话超时回收、并发上限、审计记录；前端为无依赖的终端视图（键盘输入、输出渲染、清屏、重连）。
- **多用户 + 资源隔离 / 虚拟主机（`app/hosts.py`）**：新增 `vhosts` 表（归属用户、域名、根目录、PHP 版本、配额 MB、状态）；新增 `user` 角色（只能看到自己的虚拟主机）；创建虚拟主机时自动建根目录 + nginx 站点 + 配额校验（站点数、磁盘用量），支持暂停 / 恢复 / 删除 / 改配额；管理员与普通用户的列表按归属过滤。
- **面板在线升级（`app/updater.py`）**：读取 GitHub Release（可配 `PANEL_UPDATE_API`），比较版本、下载 zip、校验 `.sha256` 与包内 `VERSION`、备份当前安装目录、覆盖更新、失败自动还原；记录 `updates` 表；更新后提示重启（systemd / 看门狗）。
- **多机管理 / 节点（`app/nodes.py`）**：节点表（agent / ssh 两种模式）；面板内置 agent 端点（`/api/agent/ping|info|exec`，`X-Node-Token` 校验）；`node_agent` 模式可直接用面板进程作为节点；SSH 模式调用系统 `ssh`；支持节点测试、单节点执行、批量执行、结果落审计。
- **Docker / Compose 管理（`app/docker_ops.py`）**：容器列表/启停/重启/暂停/删除/日志、镜像列表/拉取/删除/清理、`docker compose` 项目的列表/启停/日志/配置文件编辑；所有写操作走变更事务与审计；未安装 docker 时给出明确提示。
- **软件商店 / 一键安装（`app/store.py`）**：内置软件目录（Nginx、MariaDB、MySQL、PHP 多版本 + 扩展、Node.js 多版本、Redis、PostgreSQL、Docker、Certbot、Composer 等）；检测已安装状态、一键安装/卸载（apt-get，后台任务 + 实时日志 + 状态）、安装后自动刷新服务状态。

### 测试

- 新增 `scripts/test_v13_units.py`：ACME（本地假 ACME 服务全流程）、Docker / Compose（假 docker）、软件商店（假 apt-get / dpkg-query）、Web 终端（RFC 6455 向量 + PTY 回显）、虚拟主机（配额 / 归属 / 暂停恢复 / 删除）、在线升级（本地 Release 服务 + sha256 校验失败拒绝）、多机节点（本地假 agent + 令牌校验）、Nginx 模板（PHP / 反代缓存 / gzip）。
- `scripts/selftest.py` 新增 v1.3 段落：ACME 状态、Docker 信息、软件商店目录、升级历史、节点、虚拟主机 CRUD、`user` 角色隔离（可读自己的 vhost、写其它接口 403）、**WebSocket 终端真实握手 + 命令回显**。
- 本机结果：`V06~V13_UNIT_TESTS_OK`、`SMOKE_TEST_OK`、`VERSION_OK 1.3.0`、`CHECKSUMS_OK`、`REPRODUCIBLE_OK`。

### 变更

- 版本号统一升到 `1.3.0`。
- `app/api.py` 新增路由：`/api/acme/*`、`/api/docker/*`、`/api/store/*`、`/api/vhosts/*`、`/api/updates/*`、`/api/nodes/*`、`/api/terminal/ws`、`/api/agent/*`。
- 前端新增导航：虚拟主机、Docker、软件商店、节点、在线升级、Web 终端；证书页新增 ACME 申请表单。

## v1.2.0 — 2026-12-31

补齐 v1.1 对比 KWAF 后仍缺的工程化项：许可证、发布流水线、可复现构建、看门狗深度。

### 新增

- **LICENSE + NOTICE**：Apache-2.0 全文与第三方组件声明（运行期零第三方 Python 依赖；OpenSSL / Nginx / systemd / ufw / cron / MySQL / PostgreSQL / Redis 仅作为外部命令调用，不随包分发）。
- **可复现（确定性）打包 `scripts/package_release.py`**：条目按路径排序、统一固定 mtime 1980-01-01、固定权限 0644 / `.sh` 0755、固定 deflate 级别 9、不写入构建时间/主机名；产出 `server-panel-v<ver>.zip` + `.zip.sha256` + `BUILD_INFO.txt`（文件数、大小、SHA-256、源码 commit、打包参数）；默认打包后立刻在临时目录重建一次并比对 SHA-256（`REPRODUCIBLE_OK`）。
- **发布流水线 `.github/workflows/release.yml`**：推送 `v*` tag（或手动触发）→ 校验 tag 与 `VERSION` 一致 → 跑版本校验/单测/selftest → 打包两次比对 SHA-256 → 生成 `SHA256SUMS` 与 `BUILD_INFO.txt` → 创建 GitHub Release 并上传 zip、`.sha256`、`SHA256SUMS`、`BUILD_INFO.txt`。
- **看门狗深度升级（`scripts/watchdog.py`）**：
  - 指数退避：第 n 次重启后需等 `min_restart_interval * 2^(n-1)`，上限 `--backoff-max`（默认 600s）；
  - 熔断降级：`--restart-window`（默认 1800s）内重启达到 `--max-restarts`（默认 5）次仍未恢复 → 打开断路器、进入 `degraded` 状态、执行一次 `--degrade-cmd`（或 `PANEL_WATCHDOG_DEGRADE_CMD`，例如交还直连/停面板/只告警）并通知，之后不再反复重启；健康恢复后自动复位；退出码 3 表示熔断降级中；
  - 状态文件新增 `window_start`、`window_restarts`、`degraded`、`last_degrade`。
- **`scripts/install_watchdog.sh install|uninstall|status`**：安装 systemd timer（每 10 秒 `watchdog.py --once --failures 3 --notify`）；**无 systemd 时回退 cron**（`/etc/cron.d/server-panel-watchdog`，每分钟一次）；同时给主服务单元补 `Restart=always`、`RestartSec=2`、`StartLimitIntervalSec=0`、`OOMScoreAdjust=-500`（降低被 OOM killer 优先杀掉的概率），可重复执行、`uninstall` 可完全撤掉。
- **`deploy/server-panel.service`** 增加 `OOMScoreAdjust=-500`；`scripts/install.sh` 在无 systemd 的环境自动改用 cron 回退，并在有 systemd 时安装 `server-panel-watchdog.timer`。
- **`scripts/test_v12_units.py`**：确定性打包（两次构建 SHA-256 一致、mtime/权限固定、BUILD_INFO 字段、不含 `__pycache__`/`data/`）、看门狗指数退避、熔断降级只执行一次、健康恢复复位、`install_watchdog.sh` / `uninstall.sh` / `release.yml` 语法与关键字段、LICENSE/NOTICE 存在。
- **`verify_version.py`** 增加 LICENSE / NOTICE 检查；CI `unit` 作业增加 `package_release.py --reproducible` 自检步骤，并运行 `test_v12_units.py`。

### 修复（首次 GitHub Actions 运行后，2026-12-31）

推送 `ikkjz/server-panel` 后 CI 四个作业中 `docker` 通过，其余三个失败，按日志修复：

- **MySQL 备份在 POSIX Python 3.12 报 `ValueError: flush of closed file`**：原来用 `mysqldump | gzip` 双进程管道，`gzip_proc.communicate()` 会 flush 已关闭的 stdin。改为 `subprocess.Popen(mysqldump)` + Python `gzip.GzipFile` 流式压缩（1 MiB 分块、300 秒超时），不再依赖外部 `gzip` 命令。
- **MySQL / PostgreSQL 自动恢复无法重复执行**：普通 dump 不带 `DROP ... IF EXISTS`，目标库已有同名表时报 `relation "t1" already exists`，且失败后的回滚同样失败。新增 `_reset_target()`：MySQL 先 `DROP DATABASE` + `CREATE DATABASE`，PostgreSQL 先 `DROP SCHEMA public CASCADE` + `CREATE SCHEMA public`，再导入 dump；恢复与回滚都走这条路径。
- **HTTPS 模板真实 `nginx -t` 报 `zero size shared memory zone "panel_limit"`**：`render_template()` 引用了 `limit_req zone=panel_limit`，但只有 `/api/sites/save` 会补写 `conf.d/00-panel-rate-limit.conf`。现在 `render_template(rate_limit=True)` 内部直接调用 `ensure_rate_limit_zone()`，任何调用方都不会漏。
- **`scripts/verify_real_env.py` 报 `no such table: change_tx`**：脚本开头没有建表。`main()` 里先 `db.init_db()` 再跑各项检查。
- **Windows runner 上 `verify_version.py` 报 `UnicodeEncodeError: 'charmap' codec can't encode`**：Windows 控制台默认 cp1252，打印含中文的检查项会崩。所有 `scripts/*.py` 开头统一 `sys.stdout/stderr.reconfigure(encoding="utf-8", errors="replace")`；CI `unit` 作业另设 `PYTHONIOENCODING=utf-8`、`PYTHONUTF8=1` 兜底。
- CI 作业名 `Unit tests (v0.6 - v1.1)` 更正为 `v0.6 - v1.2`。

第二次 CI 运行（`7 pass / 1 fail`，`unit-ubuntu` 与 `unit-windows` 仍失败）后继续修复：

- **只读环境下 `render_template()` 直接抛 `PermissionError`**：`ensure_rate_limit_zone()` 写 `/etc/nginx/conf.d` 时在 Linux 普通用户（CI 单测）下无权限。改为 `try/except OSError`，失败只把原因放进返回值的 `rate_zone.error`，不再让模板渲染失败。
- **PostgreSQL 恢复在 PG 14 报 `must be owner of schema public`**：PG 14 的 `public` schema 属于 `postgres`（PG 15 起才归 `pg_database_owner`），库主无权 `DROP SCHEMA`。改为 `DROP OWNED BY CURRENT_USER CASCADE;`（只删当前角色名下对象，不动 schema 本身）。
- **Windows 无 `tzdata` 时 `ZoneInfo("UTC")` 抛 `ZoneInfoNotFoundError`**：GitHub Windows runner 的 Python 3.12 没装 `tzdata`，`selftest` 的定时任务接口直接 500。`app/cron.py` 增加 `FALLBACK_OFFSETS` 固定偏移表（UTC、Asia/Shanghai 等 30 个常用时区，不含夏令时）并在最后兜底 `datetime.timezone.utc`；`describe()` 不再假定有 `.key` 属性。

### 文档

- README 重写美化：CI / 许可证 / 版本 / Python / 零依赖 / Docker 徽章，目录，特性一览表，mermaid 架构图，三种启动方式，折叠式环境变量表与目录树，安全边界与文档索引。

### 变更

- 版本号统一升到 `1.2.0`（`VERSION`、`app/__init__.py`、`app/api.py`、前端、Dockerfile、docker-compose、文档）。
- `scripts/checksums.py` 生成 `SHA256SUMS` 时不再把自己写进清单（此前重复生成会把自身旧哈希写进去，导致 `verify` 误报 `MISMATCH`）。

## v1.1.0 — 2026-12-31

### 新增

- **GitHub Actions CI（`.github/workflows/ci.yml`）**：`unit` 作业在 `ubuntu-latest` / `windows-latest` 双矩阵上运行版本一致性校验、`compileall`、`node --check`、v0.6–v1.1 六个单元测试与 `selftest.py`（Linux 另做 `bash -n` 检查）；`ubuntu-22.04-real` 作业在真实 Ubuntu 22.04 runner 上安装 nginx / cron / ufw / mariadb / postgresql / redis 并执行 `scripts/verify_real_env.py --require-all`；`docker` 作业构建镜像并探测容器内 `/api/health`。
- **Docker 支持**：`Dockerfile`（`python:3.12-slim`、非 root 用户 `panel`、`/data` 数据卷、`HEALTHCHECK` 探测 `/api/health`）、`.dockerignore`、`docker-compose.yml`。
- **一键安装脚本升级**：`scripts/install.sh` 增加 Python 版本检查、安装 systemd 服务与看门狗定时器、启动后健康检查（最多 15 秒）、`--no-watchdog` / `--no-start` 选项；新增 `scripts/uninstall.sh`（默认保留数据，`--purge` 一并清除）；新增 `deploy/server-panel.service`、`deploy/server-panel-watchdog.service`、`deploy/server-panel-watchdog.timer`（每 10 秒探测一次，连续 3 次失败自动重启）。
- **看门狗 / 自愈**：新增免登录、不受 IP 白名单影响的 `GET /api/health`（返回 `status=alive` 与版本）；新增 `scripts/watchdog.py`：常驻循环与 `--once`（systemd timer / cron）两种模式，连续失败达到阈值触发重启（`--restart-cmd` / `systemctl restart server-panel` / `--spawn` 直接拉起 `run.py`），带重启节流（默认 60 秒）、状态文件 `watchdog_state.json`、日志 `watchdog.log`（超 1MB 轮转）、恢复日志与 `--notify` 通知；systemd 服务改为 `Restart=always`。
- **真实 Ubuntu 22.04 验证脚本**：`scripts/verify_real_env.py` 在真实组件上验证 nginx 站点创建/`nginx -t`/reload/非法配置自动回滚/删除、openssl 自签证书 + HTTPS 模板真实 `nginx -t`、crontab 新增 + 事务回滚、systemd 服务重启、ufw 规则 + 事务回滚、MySQL 备份→改数据→自动恢复→行数校验、PostgreSQL 同链路、Redis RDB 备份；输出 `PASS/SKIP/FAIL` 汇总与 `REAL_ENV_OK`，`--require-all` 时 SKIP 也视为失败。
- **版本一致性校验与校验和**：`scripts/verify_version.py` 以 `VERSION` 为唯一来源，校验 `app/__init__.py`、`app/api.py` 的 `server_version`、前端版本标记、README / FEATURE_MATRIX / TEST_REPORT / NEXT_TODO / CHANGELOG / selftest / Dockerfile 共 11 处；`scripts/checksums.py` 生成/校验与 `sha256sum -c` 兼容的 `SHA256SUMS`（支持 `--zip` 附带发布包校验和、缺文件与篡改检测）。
- 新增 `scripts/test_v11_units.py`：看门狗探测（200 alive / 500 / 非 alive / 端口关闭）、阈值触发重启、重启节流、恢复日志、重启命令失败返回码、无重启手段时不静默成功；版本一致性校验（含故意改坏副本应失败）；校验和生成/校验/篡改/缺文件；systemd 单元与 shell 语法检查。

### 变更

- 版本号统一升到 `1.1.0`：`VERSION`、`app/__init__.py`（原 `0.1.0`）、`app/api.py` 的 `server_version`（原 `ServerPanel/0.1`）、前端侧栏/设置页版本标记、文档标题与测试标记。
- `scripts/selftest.py` 增加 `/api/health` 冒烟（免登录 200 且 `status=alive`）与版本标记更新。

### 已知限制

- 本云电脑没有 Linux 运行时（无 Docker / WSL / 真实 nginx、systemd、ufw、MySQL 等），因此 `scripts/verify_real_env.py` 与 `ubuntu-22.04-real` CI 作业**尚未在本机实际执行**；它们已配置为在 GitHub Actions 的 `ubuntu-22.04` runner 上运行，需推送仓库后由 CI 给出真实结果。
- `Dockerfile` 未在本机构建（无 Docker），已配置 `docker` CI 作业做构建 + 启动 + `/api/health` 探测。
- 容器内以非 root 用户运行，systemd/ufw/nginx/cron 等宿主机能力在容器中不可用（按设计）；容器场景以文件/备份/数据库客户端/审批等能力为主。
- 看门狗的 `--spawn` 模式没有进程存活校验，只应在没有 systemd 的场景配合单实例使用；有 systemd 时优先走 `systemctl restart server-panel`。

## v1.0.0 — 2026-12-31

### 新增

- **变更事务与回滚（`app/change_tx.py`）**：为防火墙、Nginx 站点/重载、crontab、systemd 服务、数据库备份/恢复统一记录事务（`change_tx` 表）：操作前保存快照与可序列化的撤销步骤（文件恢复/删除、软链重建、crontab 恢复、逆向命令、sqlite 快照恢复）；执行失败自动逆序回滚并标记 `rolled_back`/`failed`；已提交事务可在「变更事务」页或 `POST /api/transactions/rollback` 手动回滚（admin）。
- **HTTPS 证书管理（`app/certs.py`）**：自签证书生成（优先 openssl，缺少时回退本机 `cryptography`；SAN 支持域名与 IP）、PEM 证书/私钥导入（ssl 模块校验匹配）、列表、删除、到期状态（ok / expiring ≤30 天 / expired）；私钥存 `data/certs`（0600）且不经 API 返回；Nginx 模板新增 HTTPS 模式（443 ssl http2、TLSv1.2/1.3、HSTS、80→443 跳转）与站点级 IP 白名单 allow/deny 片段；调度器每小时检查证书，14 天内到期每天告警一次。
- **IP 白名单（`app/ip_acl.py`）**：面板访问控制，环境变量 `PANEL_IP_ALLOWLIST` 作为引导名单始终生效，面板内名单存 `settings` 表可随时启停；支持单 IP 与 CIDR；启用时校验当前访问 IP 在名单内（或名单为空），避免把自己锁在外面；被拒请求返回 403 并写审计 `ip_blocked`；仅在 `PANEL_TRUST_PROXY=1` 时采信 `X-Forwarded-For`。
- **操作审批流（`app/approvals.py`）**：可配置审批策略（`PANEL_APPROVAL_ACTIONS` 或面板内设置，默认 `firewall,service_action,process_kill,restore_files,restore_database`）；命中策略的写操作只生成审批单（`approvals` 表）不执行，需另一名管理员批准后自动执行一次（四眼原则，`PANEL_APPROVAL_SELF_APPROVE=1` 可放开）；支持驳回、申请人撤回、策略查看/修改与审批历史；审批请求会分发到已配置通知通道。
- **邮件与 IM 通知（`app/mailer.py`、`app/notifications.py`）**：`dispatch()` 统一分发到通用 Webhook（HMAC 签名、重试、去重保留）、IM 通道（`PANEL_IM_CHANNELS` JSON：钉钉、企业微信、飞书、Slack、Telegram、generic）与 SMTP 邮件（`PANEL_SMTP_*`，支持 starttls/ssl/none）；任务失败告警、审批请求、证书到期共用同一分发；安全中心显示各通道配置状态并可发送全通道测试。
- **加密异地备份（`app/offsite.py`）**：异地目标存 `offsite_targets`（`dir` 挂载目录或 `s3` S3 兼容对象存储，路径风格 + 纯标准库 SigV4 签名，凭据只从 `PANEL_OFFSITE_S3_*` 环境变量读取）；上传可选先用 `PANEL_BACKUP_KEY` 加密副本（本地原备份不变），上传后核对 sha256 并写入 `offsite_uploads`；支持目标连通性测试、删除目标、手动上传与「备份任务」可选异地目标（备份校验通过后自动上传）。
- **在线自动恢复**：SQLite 面板库 `POST /api/backup/restore-database-auto`——先自动备份当前库，再用 `sqlite3` backup API 在线覆盖并 `integrity_check`，失败自动用恢复前快照回滚；恢复后补写迁移、快照记录、事务记录与恢复报告，事务可手动回滚。MySQL/PostgreSQL `POST /api/databases/restore-auto`——先备份当前库 → 导入备份 → 校验表数量 → 失败自动用恢复前备份回滚；Redis RDB 仍明确拒绝自动覆盖，保留恢复计划人工执行。
- **事务化系统操作**：`services.firewall_rule`（规则文件快照或逆向 ufw 命令）、`services.nginx_reload`（`nginx -t` 通过才 reload）、站点创建/启停/删除（恢复配置与软链）、`services.cron_add/cron_delete`（crontab 快照）、`system_ops.service_action`（恢复操作前的 active/enabled 状态）、`database_ops.backup_database`（事务记录）均已接入事务。
- **API 与前端**：新增 `/api/certs*`、`/api/security/ip-allowlist*`、`/api/approvals*`、`/api/transactions*`、`/api/offsite/*`、`/api/notifications/channels`、`/api/backup/restore-database-auto`、`/api/databases/restore-auto`；前端新增「证书 / HTTPS」「审批流」「变更事务」页面，站点表单支持 HTTPS/证书/IP 白名单，安全中心增加 IP 白名单表单，备份页增加异地备份与 SQLite 在线自动恢复，数据库页增加 MySQL/PG 自动恢复按钮。
- **开发机兼容（Windows）**：`pwd/grp`、`/proc` 指标、`os.chmod`、命令解析（`shutil.which`）、shell 调用、SQLite 连接关闭等做跨平台兼容；缺少可用 openssl 时备份加密可回退本机 `cryptography`（仍保持 OpenSSL `Salted__` + AES-256-CBC/PBKDF2-SHA256/10000 轮格式兼容）。

### 修复

- 修复 MySQL 备份管道在 `communicate()` 前关闭 `stdout` 导致子进程读线程抛 `ValueError: read of closed file` 的问题，并补充超时清理。
- 修复同一秒内重复数据库备份导致 `backups.filename` 唯一约束冲突（同秒文件名追加毫秒后缀）。
- 修复 `create_files_backup` 先判断存在再判断越界导致根目录外路径返回 404 而非 403 的问题。
- 修复 `crontab` 不存在时 `GET /api/cron` 返回 502 的问题（现返回 `available:false` 空列表）。
- 修复 `/tmp` 硬编码在无该目录的系统上写入 crontab 临时文件失败的问题（改用系统临时目录）。

### 已知限制

- 审批流不存储数据库密码：MySQL/PostgreSQL 在线自动恢复需 admin 直接执行，不走审批单参数；`restore_database` 审批仅覆盖 SQLite 面板库恢复。
- Redis RDB 仍需停机替换数据文件，面板不自动覆盖在线数据集。
- 事务回滚依赖外部命令/文件系统可用；跨系统原子性、分布式事务、回滚失败后的自动修复未实现。
- 异地备份为整文件上传（无增量/带宽限速/断点续传/对象生命周期）；S3 仅验证了本地 HTTP 替身与 SigV4 头格式，未对接真实 S3/MinIO 服务。
- 证书仅自签与导入，未集成 ACME/Let's Encrypt 自动申请与续期。
- 邮件通道只验证了未配置时返回 `skipped` 与分发逻辑，未连接真实 SMTP 服务器；IM 通道用本地 HTTP 接收端验证载荷格式，未对接真实钉钉/企微/飞书/Slack/Telegram。
- MySQL/PostgreSQL/Redis 真实服务端组件仍未在云电脑验证（仅用本地命令替身覆盖成功/失败回滚链路）；systemd/ufw/nginx 仍为命令替身或本地配置写入验证。

## v0.9.0-alpha — 2026-12-31

### 新增

- 移动端响应式修复：窄屏（≤820px）侧栏改为真正隐藏的抽屉，新增汉堡按钮、遮罩层、Esc/遮罩关闭、导航点击后自动收起和窗口放大自动关闭；≤640px 时指标卡片、双栏网格、用户表单和工具栏改为单列/纵向布局，表格保留在横向滚动容器中，弹窗与 toast 适配窄屏。
- 管理员用户管理闭环：新增用户列表、创建用户、重置密码、调整 `admin/operator/viewer` 角色、启用/停用和删除用户；用户列表不返回密码哈希或盐值，前端按管理员角色显示入口和操作控件。
- 会话安全联动：停用用户或重置密码后删除该用户既有会话；`GET /api/me` 返回当前用户身份、角色和权限，前端据此隐藏非管理员的用户管理入口。
- 自我保护与最后管理员保护：禁止当前登录账号自行降级、停用或删除；角色调整、停用和删除均保护最后一个启用状态的管理员。删除用户时清理其会话，并把历史审计日志和命令历史中的 `user_id` 置空以保留审计/命令记录。
- 旧库升级兼容：初始化时检测 v0.8 及更早 `users` 表的 `CHECK (id = 1)` 约束，通过重建表迁移为可多用户的 `INTEGER PRIMARY KEY AUTOINCREMENT`，同时补齐 `enabled` 字段；原管理员 id、用户名、密码哈希、盐、角色和 TOTP 字段保留。
- 测试与界面证据：新增 `scripts/test_v09_units.py` 覆盖旧表迁移、用户校验、重复用户、密码重置会话失效、最后管理员保护、停用登录/会话失效、删除审计保留和 viewer 权限拒绝；`scripts/selftest.py` 增加用户管理 HTTP 冒烟路径；新增本地 Chromium 截图脚本和桌面/移动端截图。

### 修复

- 修复移动端趋势图 canvas 按固定像素宽度初始化、撑大布局视口的问题；图表现在限制为容器宽度，并在窗口尺寸变化后重绘。
- 修复 `GET /api/users` 的权限异常未进入统一 JSON 错误处理而可能断开连接的问题；现在 viewer 请求返回标准 403 JSON。
- 修复 HTTP 冒烟中新增 viewer 失败登录影响既有 IP 锁定用例计数的测试顺序问题。

### 已知限制

- v0.9 的用户管理是管理员级基础账号生命周期和粗粒度角色管理，尚未实现资源归属、资源级授权、字段级权限、操作审批、IP 白名单、单点登录、完整会话管理 UI、TOTP 恢复码、管理员重置他人 TOTP 或密码策略配置页。
- 角色变更后现有会话会在后续请求中按数据库中的最新角色鉴权，但不会像密码重置/停用那样主动删除全部会话；是否需要“改密/改角色立即下线”的完整策略仍待确认。
- 移动端验证基于本地 Chromium 390px 视口和截图，未覆盖真实 iOS/Android 设备、触控手势、安全区域、不同浏览器内核和弱网环境。
- 数据库迁移只在本地临时库和单元测试中验证；升级生产 SQLite 前仍必须按部署文档备份，并准备代码回滚与数据库备份恢复方案。代码回滚不会自动把 v0.9 重建后的 `users` 表恢复为 v0.8 的 `CHECK (id = 1)` 旧结构。

## v0.8.0-alpha — 2026-12-31

### 新增

- 错过任务补偿与调度健康：备份/面板任务新增 `skip`、`run_once`、`catch_up` 三种启动补偿策略和最大补偿窗口配置；启动时可跳过过期窗口、记录错过窗口数，或在到期扫描中补跑一次。新增 `/api/scheduler/health`，返回调度线程、最近 tick、运行中任务、锁数量、过期锁和到期任务。
- 周/月备份保留：`apply_retention()` 在份数和天数之外支持按本地 ISO 周、自然月分桶保留；保留集合取“全局最新份数 + 每周最新 N 份 + 每月最新 M 份”的并集，避免周/月策略互相误删。备份任务表单和 API 增加 `retention_weekly`、`retention_monthly`。
- 备份密钥环与轮换：新增 `PANEL_BACKUP_KEYS=新密钥,旧密钥` 兼容配置，支持新密钥加密、按密钥 ID/密钥环尝试解密；安全状态只返回密钥 ID、数量和当前 ID，不返回明文。新增单个 `.enc` 备份的当前密钥重加密 API/前端入口；批量轮换仍需逐个确认和先验证备份。
- 加密备份恢复演练：新增只读 `drill_backup()`，对加密备份先解密到临时文件，再检查 tar 条目/越界路径或 SQLite `PRAGMA integrity_check`，演练后清理临时文件；前端备份页提供“加密备份只读演练”。
- 数据库恢复校验/回滚计划：MySQL/PostgreSQL/Redis 恢复计划新增恢复前备份命令、恢复后表/行数/键数量校验命令和失败回滚命令模板；仍只生成计划，不在线执行数据库覆盖、备份或校验。
- 磁盘可观测性：磁盘信息新增 inode 总量/已用/可用/使用率，以及基于 `/proc/diskstats` 差分的读写速率；概览表格增加对应列。
- 告警通道增强：Webhook 支持 `PANEL_WEBHOOK_SECRET` HMAC-SHA256 签名头、最多两次重试和退避；相同来源/级别/消息在 5 分钟内去重。未配置 URL 时仍明确返回 `skipped`。

### 已知限制

- `catch_up` 当前只记录错过窗口数并在启动后补跑一次，不会按历史窗口逐次重放 N 个任务；持久化任务队列、并发上限、执行中取消和多实例分布式调度仍未实现。
- 周/月保留按面板本地时区和备份创建时间分桶，不是真实 GFS 归档、异地存储、对象生命周期策略或长期归档；跨时区、时钟回拨和手动改时间可能影响分桶。
- 密钥轮换只支持密钥环解密和单个备份手动重加密；尚未实现批量重加密编排、密钥版本元数据迁移、KMS/HSM、密钥过期、自动轮换、轮换失败保留旧文件或加密备份异地恢复演练。
- 恢复演练只验证解密、文件结构、tar 路径安全和 SQLite 完整性，不代表已恢复到真实业务目录或数据库；MySQL/PostgreSQL/Redis 仍未真实执行恢复、行数比对、业务一致性检查或自动回滚。
- 磁盘 IO 速率依赖 `/proc/diskstats` 设备名与挂载设备名的基础匹配和两次采样差分；设备名变化、计数器溢出/重置、容器虚拟盘和 RAID/LVM 映射未做完整归一化。inode 阈值告警、IO 阈值告警、历史 IO 持久化和聚合尚未实现。
- Webhook 签名和重试是通用 HTTP 能力；邮件、企业微信、钉钉、飞书、Slack 专用模板、渠道凭据管理、限流、告警升级、静默窗口和渠道健康探测仍未实现。
- 数据库恢复前备份、校验和回滚仍是人工执行模板；真实执行需要数据库客户端、账号权限、维护窗口、兼容版本和明确授权，当前未连接或操作任何远程数据库。

## v0.7.0-alpha — 2026-12-31

### 新增

- 任务可靠性：持久化任务锁新增心跳时间，调度器运行中每 20 秒续期；启动和周期巡检会回收过期/心跳超时锁，并把面板重启时仍处于 `running` 的备份任务与面板任务标记为 `interrupted`。
- 备份加密：新增基于系统 `openssl enc -aes-256-cbc -pbkdf2` 的备份加密/解密模块；手动文件/SQLite 备份和定时备份任务可在配置 `PANEL_BACKUP_KEY` 后加密，备份记录保存加密状态和密钥 ID。校验、文件恢复预览、文件恢复和 SQLite 暂存恢复可读取 `.enc` 备份。
- 文件恢复差异预览：恢复前可比较 tar 成员与目标目录现有文件，输出新增、变更、未变分类和明细；预览不写盘、不覆盖。
- 数据库恢复助手：新增 MySQL/PostgreSQL/Redis 连接测试（仅客户端连通性/认证探测）和恢复计划生成；计划包含命令预览、人工步骤和“不在线执行覆盖”警告。SQLite 继续使用停服后执行的恢复脚本，并支持加密备份解密。
- 系统操作增强：服务操作新增 `enable`/`disable`；进程列表页新增受控终止入口，仅允许数字 PID，拒绝终止 PID 1、面板自身和父进程，`KILL` 等危险信号要求显式确认。
- 通知通道：新增可选 JSON Webhook（`PANEL_WEBHOOK_URL`），备份/面板任务失败时在本地告警之外尝试发送；未配置时明确返回 `skipped`，不伪造外部送达。安全中心提供测试发送。
- 安全骨架：新增 `admin/operator/viewer` 角色与服务端权限集合；所有已登录写请求按粗粒度角色拦截，viewer 只读。新增无第三方依赖 TOTP（RFC 6238 风格 HMAC-SHA1、30 秒窗口、±1 窗口）、`otpauth://` 绑定链接、启用/关闭和登录二次验证；未完成 TOTP 验证的会话只能访问状态/CSRF/验证接口。
- 审计导出：审计日志支持导出带 UTF-8 BOM 的 CSV，可按动作和状态过滤；安全中心提供下载入口。
- 前端新增“安全中心”页面，覆盖角色状态、Webhook 测试、TOTP 绑定/启用/关闭、审计 CSV；备份页增加加密选项与恢复差异预览，系统页增加开机启动/取消开机启动和进程终止，数据库页增加连接测试与恢复计划。
- 测试新增 TOTP 生成/正确码/错误码/启用关闭、RBAC 权限、Webhook 未配置跳过与本地 HTTP 接收、加密往返、恢复预览分类、锁心跳/僵尸回收/中断标记、数据库非法类型、关键 PID 和未确认 kill 防护；HTTP 冒烟验证登录、安全状态、审计 CSV、数据库探测、进程保护和完整 TOTP 登录拦截/验证流程。

### 已知限制

- RBAC 目前是接口级粗粒度角色骨架和单一内置管理员账号；尚未实现多用户管理、用户创建/停用/改密、角色分配 UI、资源归属、细粒度操作授权、审批流或审计字段级权限。现有 `admin` 账号仍拥有全部权限。
- TOTP 只覆盖登录二次验证和基础绑定流程；尚未实现恢复码、设备信任、失败锁定、TOTP 重放防护、管理员重置、强制所有用户启用或审计 2FA 失败的独立风控。
- 备份加密依赖目标机 `openssl` 和 `PANEL_BACKUP_KEY`；密钥不入库、不随压缩包分发，密钥丢失后无法解密。当前未实现密钥轮换、密钥托管、HSM/KMS、加密备份的异地复制、周/月保留策略或加密备份的完整恢复演练。
- 恢复差异预览只比较普通文件字节，不比较目录权限、属主、符号链接、硬链接和扩展属性；实际恢复仍会按 tar 成员执行并依赖文件根目录约束。
- MySQL/PostgreSQL/Redis 恢复计划只生成人工命令和步骤，不执行数据库覆盖、不验证备份逻辑一致性，也不处理版本兼容、复制中断、 binlog、字符集、权限或 Redis 集群分片；密码仅通过子进程环境变量临时传递，不做凭据持久化。
- 进程终止和 systemd `enable/disable` 依赖真实系统权限、systemd 和服务单元；本地仅验证参数校验和拒绝路径，未在真实服务器验证。
- Webhook 仅支持通用 JSON POST，未实现签名、重试、限流、邮件/短信/企业微信/钉钉/Slack 专用模板、告警升级或通知渠道健康检查；未配置时不会有外部通知。
- 调度心跳只在面板进程内运行；多实例/分布式锁、任务队列、错过任务多次补偿、崩溃后自动重跑和告警去重仍未完成。`interrupted` 是启动时的状态修正，不代表任务已被安全重放。
- 前端新增入口已做基础交互，但尚未达到宝塔完整向导、批量操作、实时图表下钻、移动端完整适配和所有错误态覆盖；未完成模块不会以“已完成”按钮呈现。

## v0.6.0-alpha — 2026-12-31

### 新增

- 标准 cron 调度：新增无第三方依赖的 5 段 cron 解析、范围/步进/列表、周日别名、时区和未来执行时间计算；备份任务与面板任务均可选择 `interval` 或 `cron`，支持 `PANEL_TIMEZONE` 默认时区。
- 启动补偿与持久化锁：调度器启动时立即扫描到期任务；新增 `job_locks` 表和 SQLite 持久化互斥锁，避免同一面板进程内重复执行，锁带 owner 与过期时间；手动执行使用独立锁键。
- 备份策略与巡检：保留策略同时支持份数和保留天数；新增全量备份巡检，识别正常、损坏、文件缺失状态，并记录巡检时间；MySQL gzip SQL、PostgreSQL SQL、Redis RDB 文件头可被基础识别。
- 恢复报告：文件恢复和 SQLite 暂存恢复写入 `restore_reports`，记录恢复条目数、字节数、恢复前快照、状态和结构化报告；前端新增恢复报告列表。
- SQLite 恢复向导增强：生成恢复脚本时先备份当前数据库，复制暂存副本后执行 `PRAGMA integrity_check`；校验失败自动回滚到恢复前数据库。面板仍不在线替换运行中的 SQLite，需停服后执行脚本并人工重启。
- systemd 基础管理：新增服务状态、启动/停止/重启/reload、最近日志和按 CPU 排序的进程列表；危险操作必须显式 `confirm=true`。无 `systemctl`/`journalctl` 时明确返回不可用，不伪造成功。
- 数据库基础能力：新增 MySQL、PostgreSQL、Redis 客户端状态探测；支持 MySQL `mysqldump | gzip`、PostgreSQL `pg_dump`、Redis `--rdb` 基础备份。数据库密码仅通过子进程环境变量传递，不写入面板数据库或审计详情。
- 前端新增“系统服务”和“数据库”页面；备份任务表单支持 cron/时区/按天保留，备份页支持巡检和恢复报告，SQLite 恢复结果展示当前库备份、暂存文件和脚本路径。
- 测试新增 cron 下次执行/时区/日周 OR 语义、持久化锁互斥与过期、启动补偿、天数+份数清理、损坏/缺失巡检、恢复报告、SQLite 脚本生成与回滚片段、假 systemctl/journalctl 本地命令链、数据库参数校验；HTTP 冒烟测试覆盖新 API。

### 已知限制

- cron 只由面板进程内调度器执行，不是系统 crontab/systemd timer；面板停机期间不会累计执行，启动补偿只在下次启动时执行一次到期扫描，没有错过任务多次补偿、分布式多实例选主或持久化任务队列。
- 持久化锁只适合单面板进程/单 SQLite 实例；多副本、跨主机锁、锁续期、执行心跳和僵尸任务恢复仍未实现。
- 备份巡检是文件头、tar/gzip/SQLite 完整性和大小层面的基础检查；MySQL/PostgreSQL/Redis 备份尚未做真实数据库恢复演练、逻辑一致性校验、加密、异地存储、增量备份或备份过期清理的数据库专属策略。
- SQLite 恢复脚本只覆盖单机停服后的基础复制和完整性校验；WAL/SHM、多数据库附件、集群/复制、迁移版本兼容性和服务自动重启仍需人工处理。
- systemd 操作依赖真实目标机的 systemd、journalctl、权限和 sudo/PolicyKit 配置；当前仅用假可执行文件验证本地命令参数链，未在真实服务器验证。进程列表来自 `ps`，不包含完整资源限制、容器、cgroup、句柄或磁盘 IO 分析。
- 数据库备份依赖目标机已安装对应客户端、数据库账号权限和网络连通性；当前不保存密码，也不提供连接测试成功后的凭据持久化、密钥管理、SSL 证书配置、主从复制或恢复向导。
- 前端新增页面仍以基础表单和表格为主，未实现完整宝塔式向导、图表下钻、批量任务、权限细分、多用户角色或操作审批流。

## v0.5.0-alpha — 2026-12-31

### 新增

- Nginx 配置工作台：支持配置读取、统一 diff 预览、保存前自动备份、备份列表、指定备份一键回滚；本机存在 `nginx` 且未关闭校验时保存/回滚后执行 `nginx -t`，校验失败自动恢复保存前配置。
- 站点模板增强：反向代理上游、静态资源缓存、基础 `limit_req` 限流片段和常用安全响应头模板；保存时可自动写入面板限流 HTTP 片段。
- 备份调度与恢复：新增文件/SQLite 定时备份任务、间隔调度、保留策略清理、备份 SHA256 与 gzip/tar/SQLite 完整性校验、文件备份恢复到文件根目录内目标目录、恢复前自动快照；SQLite 备份仅生成暂存副本和手动替换说明，不在线覆盖运行中的数据库。
- 任务执行中心：新增面板托管任务、手动执行、超时/重试状态、执行历史、stdout/stderr 输出下载；失败和超时写入本地告警记录，告警状态明确为 `simulated`，不发送外部通知。
- 前端补齐站点编辑、备份任务/执行记录/恢复向导、面板任务/执行历史/告警区域，并适配窄屏表格横向滚动。
- 自测扩展覆盖模板生成、diff、保存备份、回滚、备份校验、文件恢复、数据库暂存恢复、定时备份任务、任务成功/超时/告警和输出下载。
- 修复同一秒连续创建 SQLite 备份时文件名唯一约束冲突。

### 已知限制

- 内置调度器只支持面板进程内 `interval` 间隔任务；未实现完整 cron 表达式、指定时区、错过任务补偿、分布式锁、高可用和持久化调度队列。
- Nginx 校验/重载仍依赖目标机真实安装 `nginx`；当前云电脑测试通过 `PANEL_NGINX_VALIDATE=0` 验证本地写入、备份、diff 和回滚逻辑，不代表真实 Nginx 配置可加载。
- 反向代理、缓存、限流和安全头是基础模板；尚未覆盖 SSL/ACME、WebSocket 专项参数、复杂 rewrite、防盗链、访问日志分析、上游健康检查和多站点证书管理。
- 文件恢复只允许恢复到文件根目录内；恢复前快照仅在目标目录非空时生成，且快照本身存放在面板备份目录。数据库恢复不自动替换运行中的 SQLite，需要人工停服、备份、替换和重启。
- 面板任务仍经过 v0.4 的高危命令和 sudo 策略；重试为进程内简单退避，没有任务队列、并发上限、凭据托管、审批流或外部通知通道。
- 备份保留策略按备份类型和数量清理，不支持按天/周/月、异地存储、加密、带宽限速和增量备份。

## v0.4.0-alpha — 2026-12-31

### 新增

- 文件管理增强：重命名、移动、复制、八进制权限修改、勾选批量压缩、zip/tar/tar.gz 解压。
- 回收站：删除文件默认移动到面板数据目录，支持列表、恢复和彻底删除；恢复时校验原始路径仍位于文件根目录。
- 命令历史：终端执行记录写入 SQLite，支持历史列表和单条输出下载。
- 命令安全策略：默认拒绝 `rm -rf /`、格式化、磁盘写入、关机/重启、防火墙清空、远程脚本管道执行等高危模式；默认拒绝 sudo，只有设置 `PANEL_ALLOW_SUDO=1` 且命令二进制位于 `PANEL_SUDO_WHITELIST` 时才放行。
- 监控持久化：采样点写入 `monitor_samples`，支持 Unix 时间范围查询、前端范围查询和 CSV 导出。
- 安全测试补强：路径穿越、缺失 CSRF、连续错误登录锁定、系统路径备份拒绝、文件高级操作、回收站、sudo 拒绝、监控持久化和 CSV 导出均加入本地冒烟测试。
- 修复未捕获 `ApiError` 时 POST/PUT/DELETE 可能断开连接而不返回 JSON 的问题。

### 已知限制

- 回收站不是文件系统级回收站，不支持跨挂载点、自动过期、容量配额和文件版本快照。
- 命令策略是应用层兜底，不是完整沙箱；白名单命令自身仍可能有参数级风险，不能替代最小权限、审批和审计。
- 监控仅保存 CPU/内存/网络速率，不包含磁盘 IO、进程、温度、GPU、告警和自动聚合清理。
- 压缩包解压未实现完整加密包、分卷包和压缩包内符号链接白名单之外的复杂安全策略；当前拒绝越界路径和越界链接。
- 所有功能仍只在本地临时目录测试；真实 Nginx、UFW、cron、sudo、文件权限和浏览器交互未在生产服务器验证。

## v0.3.0-alpha — 2026-12-31

### 新增

- 防火墙基础管理：UFW 状态、allow/deny/delete、enable/disable/reset，危险操作二次确认。
- 计划任务：当前用户 crontab 查询、新增、按序号删除。
- 备份中心：文件路径 tar.gz 备份、SQLite 在线一致性备份、列表、下载、删除。
- 审计日志页面：展示登录和主要写操作记录。
- 前端新增站点、防火墙、计划任务、备份、审计、设置页面。
- 本地冒烟测试扩展到备份下载和只读系统模块。
- 新增宝塔功能对照表、部署/回滚文档和下一版本待办。

### 已知限制

- 防火墙仅适配 UFW；未适配 firewalld/iptables/nftables 和云安全组。
- cron 仅管理面板进程所属用户；不支持 root 任务、执行历史和失败告警。
- 备份仅支持手动创建、下载和删除；没有自动调度、加密、异地存储和恢复向导。
- 站点管理仅覆盖基础静态 Nginx 配置；没有 SSL、反向代理、PHP/Node 运行时和完整站点编辑。

## v0.2.0-alpha — 2026-12-31

### 新增

- Nginx 站点列表、创建、启用、停用、删除和 reload。
- 创建站点前备份同名配置；`nginx -t` 失败时恢复原配置。
- 站点配置在前端可查看，域名和根目录有基础校验。

### 已知限制

- 未实现证书申请、续期、HTTPS 强制跳转、反向代理和常用运行时安装。
- 站点删除会备份配置，但不会删除网站根目录或数据库。

## v0.1.0-alpha — 2026-12-31

### 新增

- 本地可启动的 Python 3.10+ 标准库 HTTP 服务，无第三方依赖。
- 单管理员登录、PBKDF2 密码哈希、随机会话、CSRF、登录失败锁定。
- 系统概览：CPU、内存、磁盘、网络、运行时间、负载和内存历史曲线。
- 文件管理：列表、读取、文本保存、上传、下载、新建目录、删除和路径越界限制。
- 降级命令执行接口：单条 shell 命令、超时和输出返回。
- 原生 HTML/CSS/JS 管理界面，无 npm 构建。
- `scripts/selftest.py` 本地冒烟测试。

### 修复

- 修复登录 Set-Cookie 在 HTTP 状态行前发送导致的协议解析错误。
- 修正备份下载测试对 SQLite 文件头的断言。

## 版本原则

- 每个可运行切片更新版本号、变更记录、功能对照表和压缩包。
- 未完成模块标记为“部分实现”或“未实现”，不使用“已完整复刻宝塔”等表述。
- 所有测试均在本地临时目录运行，不连接生产服务器。
