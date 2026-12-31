from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _path_env(name: str, default: Path) -> Path:
    value = os.getenv(name)
    return Path(value).expanduser().resolve() if value else default.resolve()


DATA_DIR = _path_env("PANEL_DATA_DIR", BASE_DIR / "data")
DB_PATH = _path_env("PANEL_DB_PATH", DATA_DIR / "panel.db")
FILE_ROOT = _path_env("PANEL_FILE_ROOT", DATA_DIR / "fs-root")
BACKUP_DIR = _path_env("PANEL_BACKUP_DIR", DATA_DIR / "backups")
NGINX_ROOT = _path_env("PANEL_NGINX_ROOT", Path("/etc/nginx"))
STATIC_DIR = BASE_DIR / "app" / "static"

HOST = os.getenv("PANEL_HOST", "127.0.0.1")
PORT = int(os.getenv("PANEL_PORT", "8787"))
TIMEZONE = os.getenv("PANEL_TIMEZONE", "").strip() or None
SESSION_TTL_SECONDS = int(os.getenv("PANEL_SESSION_TTL", "43200"))
PASSWORD_MIN_LENGTH = int(os.getenv("PANEL_PASSWORD_MIN_LENGTH", "8"))
ENABLE_COMMAND_EXEC = os.getenv("PANEL_ENABLE_EXEC", "1") == "1"
# Production deployments should normally keep this false unless the operator
# explicitly accepts root-level file/command execution risk.
ALLOW_SYSTEM_BACKUP_PATHS = os.getenv("PANEL_ALLOW_SYSTEM_BACKUP_PATHS", "0") == "1"

for _dir in (DATA_DIR, FILE_ROOT, BACKUP_DIR, BACKUP_DIR / "nginx"):
    _dir.mkdir(parents=True, exist_ok=True)
