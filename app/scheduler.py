from __future__ import annotations

import json
import os
import threading
import time
import uuid
from typing import Any

from . import backup_crypto, backups, backup_ops, command_policy, notifications
from .cron import next_run as cron_next_run
from .db import (
    acquire_job_lock, add_alert, add_backup_run, add_job_run, connect,
    get_panel_job, get_setting, heartbeat_job_lock, list_backup_jobs, list_panel_jobs,
    mark_interrupted_runs, recover_stale_job_locks, release_job_lock,
    set_setting, update_backup_file,
)
from .config import BACKUP_DIR
from .system_commands import CommandError, run_shell


def _heartbeat(lock_key: str, owner: str, stop: threading.Event) -> None:
    while not stop.wait(20):
        try:
            heartbeat_job_lock(lock_key, owner)
        except Exception:
            pass


class Scheduler:
    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._running: set[str] = set()
        self._lock = threading.Lock()
        self.owner = f"scheduler-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self._last_recover = time.time()
        self._last_tick = time.time()
        self._last_cert_check = 0.0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        try:
            mark_interrupted_runs()
            recover_stale_job_locks()
            self.compensate_overdue()
        except Exception:
            pass
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name='panel-scheduler', daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        self.tick()
        while not self._stop.wait(5):
            try:
                if time.time() - self._last_recover > 300:
                    recover_stale_job_locks()
                    self._last_recover = time.time()
                self.tick()
            except Exception:
                pass

    def _start_heartbeat(self, lock_key: str, owner: str) -> threading.Event:
        stop = threading.Event()
        threading.Thread(target=_heartbeat, args=(lock_key, owner, stop), daemon=True).start()
        return stop

    def tick(self) -> None:
        self._last_tick = time.time()
        now = time.time()
        if now - self._last_cert_check > 3600:
            self._last_cert_check = now
            self._check_certs()
            self._check_quotas()
        for job in list_backup_jobs():
            if job['enabled'] and job.get('next_run_at') and job['next_run_at'] <= now:
                key = f"backup-{job['id']}"
                if self._claim(key):
                    threading.Thread(target=self._run_backup_safe, args=(job['id'], key), daemon=True).start()
        for job in list_panel_jobs():
            if job['enabled'] and job.get('next_run_at') and job['next_run_at'] <= now:
                key = f"job-{job['id']}"
                if self._claim(key):
                    threading.Thread(target=self._run_panel_safe, args=(job['id'], key), daemon=True).start()

    def _check_quotas(self) -> None:
        """每小时巡检虚拟主机磁盘配额，超额自动暂停。"""
        try:
            from . import hosts

            hosts.enforce_quotas()
        except Exception:
            pass

    def _check_certs(self) -> None:
        """证书维护：ACME 自动续期（到期前 30 天）+ 到期提醒（每天最多一次）。"""
        try:
            from . import acme

            if get_setting("acme_last_renew_date") != time.strftime("%Y-%m-%d"):
                set_setting("acme_last_renew_date", time.strftime("%Y-%m-%d"))
                results = acme.renew_all()
                for item in results:
                    if item.get("status") == "renewed":
                        add_alert("certificate", "acme", f"ACME 证书已自动续期: {item.get('name')}（剩余 {item.get('days_left')} 天）", "info")
                        try:
                            from . import services

                            services.nginx_reload()
                        except Exception:
                            pass
                    elif item.get("status") == "failed":
                        add_alert("certificate", "acme", f"ACME 证书续期失败: {item.get('name')} - {item.get('error', '')[:200]}", "warning")
                        notifications.notify_alert("certificate", "acme", f"ACME 续期失败: {item.get('name')}", "warning")
        except Exception:
            pass
        try:
            from . import certs

            items = certs.expiring_certs(14)
            if not items:
                return
            today = time.strftime("%Y-%m-%d")
            if get_setting("cert_alert_date") == today:
                return
            names = ", ".join(f"{i['name']}({i.get('status')},{i.get('days_left')}天)" for i in items)
            add_alert("certificate", "tls", f"证书即将过期或已过期: {names}", "warning")
            notifications.notify_alert("certificate", "tls", f"证书需要处理: {names}", "warning")
            set_setting("cert_alert_date", today)
        except Exception:
            pass

    def _missed_windows(self, job: dict[str, Any], now: float) -> int:
        scheduled = float(job.get("next_run_at") or 0)
        if scheduled <= 0 or scheduled >= now:
            return 0
        cap = min(max(int(job.get("max_catchup", 3) or 3), 1), 20)
        if job.get("schedule_type") == "cron":
            cursor = scheduled
            count = 0
            while cursor <= now and count < cap:
                cursor = cron_next_run(str(job.get("schedule_value")), cursor, job.get("timezone") or None)
                count += 1
            return count
        interval = max(60, int(job.get("schedule_value", 3600)))
        return min(cap, int((now - scheduled) // interval) + 1)

    def compensate_overdue(self) -> dict[str, Any]:
        now = time.time()
        result = {"skipped": [], "catch_up": [], "run_once": []}
        for table, source, jobs in (
            ("backup_jobs", "backup_job", list_backup_jobs()),
            ("panel_jobs", "panel_job", list_panel_jobs()),
        ):
            for job in jobs:
                if not job.get("enabled") or not job.get("next_run_at") or job["next_run_at"] > now:
                    continue
                policy = job.get("missed_policy", "run_once")
                missed = self._missed_windows(job, now)
                if policy == "skip":
                    self._schedule_next(table, job)
                    add_alert(source, str(job["id"]), f"启动补偿：跳过 {missed} 个错过窗口并重新排程", "info")
                    result["skipped"].append({"id": job["id"], "missed_windows": missed})
                elif policy == "catch_up":
                    add_alert(source, str(job["id"]),
                              f"启动补偿：检测到 {missed} 个错过窗口；当前策略只立即补跑一次，不逐次重放", "warning")
                    result["catch_up"].append({"id": job["id"], "missed_windows": missed})
                else:
                    result["run_once"].append({"id": job["id"], "missed_windows": missed})
        return result

    def health(self) -> dict[str, Any]:
        now = time.time()
        with connect() as conn:
            locks = conn.execute("SELECT COUNT(*) c, SUM(CASE WHEN expires_at < ? THEN 1 ELSE 0 END) expired FROM job_locks", (now,)).fetchone()
        overdue = []
        for source, jobs in (("backup", list_backup_jobs()), ("panel", list_panel_jobs())):
            for job in jobs:
                if job.get("enabled") and job.get("next_run_at") and job["next_run_at"] <= now:
                    overdue.append({"source": source, "id": job["id"], "name": job.get("name", "")})
        return {
            "thread_alive": bool(self._thread and self._thread.is_alive()),
            "last_tick_at": self._last_tick,
            "seconds_since_tick": round(now - self._last_tick, 1),
            "running": sorted(self._running),
            "locks": {"total": locks[0], "expired": locks[1] or 0},
            "overdue_jobs": overdue,
            "note": "健康状态为面板进程内本地状态；不是分布式调度健康检查。",
        }

    def _claim(self, key: str) -> bool:
        with self._lock:
            if key in self._running:
                return False
            if not acquire_job_lock(key, self.owner, 3600):
                return False
            self._running.add(key)
            return True

    def _release(self, key: str) -> None:
        with self._lock:
            self._running.discard(key)
        release_job_lock(key, self.owner)

    def _schedule_next(self, table: str, job: dict[str, Any]) -> None:
        now = time.time()
        if job.get('schedule_type') == 'cron':
            nxt = cron_next_run(str(job.get('schedule_value')), now, job.get('timezone') or None)
        else:
            nxt = now + max(60, int(job.get('schedule_value', 3600)))
        with connect() as conn:
            conn.execute(f'UPDATE {table} SET next_run_at=? WHERE id=?', (nxt, job['id']))

    def _run_backup_safe(self, job_id: int, key: str) -> None:
        beat = self._start_heartbeat(key, self.owner)
        try:
            self.run_backup_job(job_id)
        except Exception as exc:
            add_alert('backup_job', str(job_id), f'调度执行异常: {exc}', 'error')
            notifications.notify_alert('backup_job', str(job_id), str(exc), 'error')
        finally:
            beat.set()
            self._release(key)

    def run_manual_backup_job(self, job_id: int) -> dict[str, Any]:
        lock_key = f"backup-{job_id}"
        key = f"backup-{job_id}-manual-{uuid.uuid4().hex[:8]}"
        if not acquire_job_lock(lock_key, key, 3600):
            return {'status': 'skipped', 'message': '任务正在执行或锁未释放'}
        beat = self._start_heartbeat(lock_key, key)
        try:
            return self.run_backup_job(job_id)
        finally:
            beat.set()
            release_job_lock(lock_key, key)

    def run_backup_job(self, job_id: int) -> dict[str, Any]:
        from .db import list_backup_jobs
        job = next((x for x in list_backup_jobs() if x['id'] == job_id), None)
        if not job:
            raise FileNotFoundError('备份任务不存在')
        started = time.time()
        filename = ''
        status = 'failed'
        message = ''
        sha = ''
        report: dict[str, Any] = {}
        try:
            paths = json.loads(job.get('paths') or '[]')
            if job['kind'] == 'database':
                result = backups.create_database_backup()
            else:
                result = backups.create_files_backup(paths, f"scheduled:{job['name']}")
            filename = result['filename']
            if job.get('encrypted'):
                if not backup_crypto.key_configured():
                    raise ValueError('任务要求加密，但未设置 PANEL_BACKUP_KEY')
                encrypted = backup_crypto.encrypt_file(BACKUP_DIR / filename)
                update_backup_file(filename, encrypted['filename'], encrypted['size'], encrypted['key_id'])
                filename = encrypted['filename']
                report['encrypted'] = True
                report['encryption_key_id'] = encrypted['key_id']
            verified = backup_ops.verify_backup(filename)
            sha = verified['sha256']
            report['verify'] = verified
            if verified['status'] != 'ok':
                raise ValueError(verified['message'])
            retention = backup_ops.apply_retention(
                job['kind'], job.get('retention', 7), int(job.get('retention_days') or 0),
                int(job.get('retention_weekly') or 0), int(job.get('retention_monthly') or 0),
            )
            report['retention'] = retention
            message = f"备份成功并通过校验；清理 {len(retention.get('removed', []))} 份过期备份"
            target_id = job.get('offsite_target_id')
            if target_id:
                from . import offsite

                upload = offsite.upload_backup(filename, int(target_id), encrypt=False)
                report['offsite'] = upload
                message += f"；已上传异地目标 {upload.get('target_name', target_id)}"
            status = 'success'
        except Exception as exc:
            message = str(exc)
            add_alert('backup_job', job['name'], f'定时备份失败: {message}', 'error')
            notifications.notify_alert('backup_job', job['name'], message, 'error')
        finished = time.time()
        run_id = add_backup_run(
            job_id, filename, status, started, finished,
            int((finished - started) * 1000), message, sha, report,
        )
        self._schedule_next('backup_jobs', job)
        return {'run_id': run_id, 'status': status, 'filename': filename, 'message': message, 'report': report}

    def _run_panel_safe(self, job_id: int, key: str) -> None:
        beat = self._start_heartbeat(key, self.owner)
        try:
            self.run_panel_job(job_id)
        except Exception as exc:
            add_alert('panel_job', str(job_id), f'调度执行异常: {exc}', 'error')
            notifications.notify_alert('panel_job', str(job_id), str(exc), 'error')
        finally:
            beat.set()
            self._release(key)

    def run_manual_panel_job(self, job_id: int) -> dict[str, Any]:
        lock_key = f"job-{job_id}"
        key = f"job-{job_id}-manual-{uuid.uuid4().hex[:8]}"
        if not acquire_job_lock(lock_key, key, 3600):
            return {'status': 'skipped', 'message': '任务正在执行或锁未释放'}
        beat = self._start_heartbeat(lock_key, key)
        try:
            return self.run_panel_job(job_id)
        finally:
            beat.set()
            release_job_lock(lock_key, key)

    def run_panel_job(self, job_id: int) -> dict[str, Any]:
        job = get_panel_job(job_id)
        if not job:
            raise FileNotFoundError('任务不存在')
        final_run_id = None
        final_status = 'failed'
        last_error = ''
        attempts = max(1, int(job.get('retries', 0)) + 1)
        for attempt in range(1, attempts + 1):
            started = time.time()
            code = -1
            stdout = ''
            stderr = ''
            status = 'failed'
            try:
                command_policy.validate(job['command'])
                result = run_shell(job['command'], min(max(int(job.get('timeout_seconds', 30)), 1), 300))
                code = result['code']
                stdout = result.get('stdout', '')
                stderr = result.get('stderr', '')
                status = 'success' if code == 0 else 'failed'
            except CommandError as exc:
                code = exc.code
                stdout = exc.stdout or ''
                stderr = exc.stderr or str(exc)
                status = 'timeout' if code == 124 else 'failed'
            except Exception as exc:
                stderr = str(exc)
            finished = time.time()
            if status == 'success':
                final_status = 'success'
                final_run_id = add_job_run(
                    job_id, attempt, job['command'], code, stdout, stderr, status,
                    started, finished, int((finished - started) * 1000), 0,
                )
                break
            last_error = stderr or f'exit {code}'
            if attempt == attempts:
                add_alert('panel_job', job['name'], f'任务失败（第 {attempt} 次）: {last_error}', 'error')
                notifications.notify_alert('panel_job', job['name'], last_error, 'error')
                final_run_id = add_job_run(
                    job_id, attempt, job['command'], code, stdout, stderr, status,
                    started, finished, int((finished - started) * 1000), 1,
                )
                final_status = status
            else:
                add_job_run(
                    job_id, attempt, job['command'], code, stdout, stderr, status,
                    started, finished, int((finished - started) * 1000), 0,
                )
                time.sleep(min(2, attempt))
        self._schedule_next('panel_jobs', job)
        return {'run_id': final_run_id, 'status': final_status, 'message': last_error}


scheduler = Scheduler()
