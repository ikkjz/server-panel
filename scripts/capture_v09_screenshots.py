#!/usr/bin/env python3
"""Capture local v0.9 UI screenshots. Uses an isolated temporary database and
does not connect to a remote host. Requires a local Chromium/Playwright."""
from __future__ import annotations


import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

# Windows 控制台默认 cp1252，直接 print 中文会 UnicodeEncodeError；统一把输出流切成 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "screenshots"
OUT.mkdir(parents=True, exist_ok=True)
PORT = 8793
BASE = f"http://127.0.0.1:{PORT}"


def wait_ready(proc: subprocess.Popen) -> None:
    for _ in range(80):
        if proc.poll() is not None:
            raise RuntimeError(proc.stderr.read().decode(errors="replace"))
        try:
            urllib.request.urlopen(BASE + "/", timeout=1).read()
            return
        except Exception:
            time.sleep(0.25)
    raise RuntimeError("server did not become ready")


def login(page, password: str) -> None:
    page.goto(BASE, wait_until="networkidle")
    page.fill("#login-username", "admin")
    page.fill("#login-password", password)
    page.click("#login-form button[type=submit]")
    page.wait_for_selector("#app:not(.hidden)", timeout=15000)
    page.wait_for_selector("#metric-cards .card", timeout=15000)


def create_demo_user(page) -> None:
    page.click('#nav button[data-view="users"]')
    page.wait_for_selector("#user-rows tr")
    if page.locator('#user-rows tr:has-text("demo_user")').count() == 0:
        page.fill("#user-username", "demo_user")
        page.fill("#user-password", "Demo12345")
        page.select_option("#user-role", "operator")
        page.click('#user-create-form button[type="submit"]')
        page.wait_for_selector('#user-rows tr:has-text("demo_user")', timeout=10000)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="panel-v09-shots-") as tmp:
        data = Path(tmp) / "data"
        data.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env.update({
            "PANEL_DATA_DIR": str(data),
            "PANEL_FILE_ROOT": str(data / "fs"),
            "PANEL_BACKUP_DIR": str(data / "backups"),
            "PANEL_HOST": "127.0.0.1",
            "PANEL_PORT": str(PORT),
            "PANEL_ADMIN_USER": "admin",
            "PANEL_ADMIN_PASSWORD": "LocalPass123!",
            "PANEL_ENABLE_EXEC": "0",
        })
        log = (data / "server.log").open("w")
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "run.py")], cwd=ROOT, env=env,
            stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            wait_ready(proc)
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    executable_path="/usr/local/bin/chromium",
                    args=["--no-sandbox", "--disable-dev-shm-usage"],
                )

                desktop = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
                login(desktop, "LocalPass123!")
                desktop.screenshot(path=str(OUT / "v0.9-desktop-overview.png"), full_page=True)
                create_demo_user(desktop)
                desktop.screenshot(path=str(OUT / "v0.9-desktop-users.png"), full_page=True)
                desktop.close()

                mobile = browser.new_page(
                    viewport={"width": 390, "height": 844},
                    device_scale_factor=2,
                    is_mobile=True,
                    has_touch=True,
                )
                login(mobile, "LocalPass123!")
                mobile.wait_for_timeout(500)
                mobile.screenshot(path=str(OUT / "v0.9-mobile-overview.png"), full_page=True)
                mobile.click("#nav-toggle")
                mobile.wait_for_selector("#sidebar.open")
                mobile.wait_for_timeout(300)
                mobile.screenshot(path=str(OUT / "v0.9-mobile-drawer.png"))
                mobile.click('#nav button[data-view="users"]')
                mobile.wait_for_selector("#user-rows tr")
                mobile.wait_for_timeout(300)
                mobile.screenshot(path=str(OUT / "v0.9-mobile-users.png"), full_page=True)
                mobile.close()
                browser.close()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            log.close()
    print(f"SCREENSHOTS_OK {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
