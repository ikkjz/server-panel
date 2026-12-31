# 下一版本待办

当前包：`server-panel-v1.2.0.zip`。

v1.2 已完成：Apache-2.0 LICENSE + NOTICE、确定性打包 `scripts/package_release.py`（两次构建字节一致 + `BUILD_INFO.txt`）、发布流水线 `.github/workflows/release.yml`（v* tag → 校验 → 打包 → GitHub Release）、看门狗指数退避 + 熔断降级（`--max-restarts` / `--restart-window` / `--degrade-cmd`）、`scripts/install_watchdog.sh`（systemd timer；无 systemd 回退 cron；`OOMScoreAdjust=-500`）、`test_v12_units.py`、`checksums.py` 不自包含修复。

v1.1 已完成：GitHub Actions CI（Linux/Windows 矩阵 + ubuntu-22.04 真实组件作业 + Docker 构建作业）、Dockerfile / docker-compose、一键安装脚本（systemd 服务 + 看门狗定时器 + 健康检查）、看门狗/自愈（`/api/health` + `scripts/watchdog.py` + `deploy/*.service|timer`）、真实 Ubuntu 22.04 验证脚本（`scripts/verify_real_env.py`）、版本一致性校验（`scripts/verify_version.py`）与校验和（`scripts/checksums.py` + `SHA256SUMS`）。

## 下一步候选

1. 把 CI 跑起来并补结果：
   - 推送到 GitHub 后确认 `unit`（Linux/Windows）、`ubuntu-22.04-real`、`docker` 三个作业全部通过；
   - 根据真实 Ubuntu 22.04 结果修正 `verify_real_env.py` 中可能的环境差异（ufw/iptables、PostgreSQL 认证、MariaDB root socket 等）；
   - 在 `ubuntu-22.04-real` 作业里顺带跑一遍 `selftest.py`（真实 nginx 配置写入 + reload）。
2. 分发与发布：
   - `install.sh` 支持在线升级（拉取新 release、自动迁移、失败回滚）；
   - 可选：`docker compose` 示例补上反向代理/HTTPS 说明；
   - 发布签名（GPG / minisign）与 SLSA provenance。
3. 看门狗继续增强：
   - `--spawn` 模式加单实例锁/PID 文件，避免重复拉起；
   - 探测失败时先收集诊断（进程是否存在、端口监听、最近日志尾部）写入日志；
   - 看门狗自身的心跳/存活监控（如 systemd watchdog 或 `sd_notify`）；
   - 熔断降级后的半开探测（冷却期后自动试一次重启）。
4. 延续 v1.0 的候选：
   - 审批流：审批单过期自动关闭、MySQL/PG 自动恢复接入审批（一次性凭据令牌）；
   - 证书：ACME/Let's Encrypt 自动申请与续期、证书被站点引用校验；
   - 通知：真实 SMTP / 钉钉 / 企微 / 飞书 / Slack / Telegram 联调、阈值告警与静默窗口；
   - 异地备份：真实 S3/MinIO 联调、分片上传与限速；
   - 资源归属与细粒度授权、在线会话管理、TOTP 恢复码。

## 本地验证命令

```bash
python3 -m compileall -q app run.py scripts
node --check app/static/app.js
bash -n scripts/install.sh
bash -n scripts/rollback.sh
bash -n scripts/uninstall.sh
python3 scripts/verify_version.py
python3 scripts/test_v06_units.py
python3 scripts/test_v07_units.py
python3 scripts/test_v08_units.py
python3 scripts/test_v09_units.py
python3 scripts/test_v10_units.py
python3 scripts/test_v11_units.py
python3 scripts/test_v12_units.py
python3 scripts/selftest.py
python3 scripts/package_release.py --out dist --reproducible
python3 scripts/verify_real_env.py          # 真实 Ubuntu 22.04 上（root）跑；本机无组件时 SKIP
```

Windows 开发机同样可运行以上 Python 测试（脚本自动使用 `.cmd` 命令替身；缺少可用 openssl 时备份加密回退本机 `cryptography`）。

## 打包命令

v1.2 起用确定性打包脚本（同一份源码在任何机器打出的 zip 字节一致）：

```bash
cd server-panel
python3 scripts/checksums.py generate --root . --out SHA256SUMS
python3 scripts/package_release.py --out dist --reproducible
# -> dist/server-panel-v1.2.0.zip
#    dist/server-panel-v1.2.0.zip.sha256
#    dist/BUILD_INFO.txt
```

也可以走发布流水线：`git tag v1.2.0 && git push origin v1.2.0` → `.github/workflows/release.yml` 会自动校验、打包两次比对、生成 `SHA256SUMS` 并创建 GitHub Release。

> `SHA256SUMS` 只记录源码树（`checksums.py verify` 以 `server-panel/` 为根校验，且不再包含自身）；发布 zip 的校验和写在 `dist/server-panel-v1.2.0.zip.sha256`。生成 `SHA256SUMS` 后如果还要改文件，需要重新生成，否则 verify 会报 `MISMATCH`。

不要 SSH 或部署到用户服务器；远程行为需先说明流量、操作、风险和回滚方案并等待明确确认。
