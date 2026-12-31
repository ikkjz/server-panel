from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

from .api import create_server
from .config import DATA_DIR, HOST, PORT
from .db import ensure_admin, init_db


def bootstrap_admin() -> tuple[str, str, bool]:
    username = os.getenv("PANEL_ADMIN_USER", "admin")
    password = os.getenv("PANEL_ADMIN_PASSWORD", "")
    created = False
    password_file = DATA_DIR / "INITIAL_PASSWORD.txt"
    if not password:
        if password_file.exists():
            password = password_file.read_text(encoding="utf-8").strip()
        else:
            password = secrets.token_urlsafe(18)
            password_file.write_text(
                f"username={username}\npassword={password}\n"
                "请登录后尽快修改；此文件仅用于首次启动。\n",
                encoding="utf-8",
            )
            os.chmod(password_file, 0o600)
    created = ensure_admin(username, password)
    return username, password, created


def main() -> int:
    init_db()
    username, password, created = bootstrap_admin()
    httpd = create_server(HOST, PORT)
    print(f"Server Panel listening on http://{HOST}:{PORT}")
    if created:
        print(f"已创建管理员 {username}；初始密码已写入 {DATA_DIR / 'INITIAL_PASSWORD.txt'}（也可通过 PANEL_ADMIN_PASSWORD 指定）")
    elif os.getenv("PANEL_ADMIN_PASSWORD"):
        print("管理员已存在；环境变量密码不会覆盖已有密码。")
    if HOST == "0.0.0.0":
        print("安全提示: 0.0.0.0 暴露前请配置 HTTPS、防火墙白名单和强密码。")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止...")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
