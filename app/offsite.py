"""加密异地备份：把备份文件（可选先加密）上传到挂载目录或 S3 兼容对象存储。

- 目标配置存 DB（offsite_targets）：type=dir（本地/挂载目录）或 type=s3（S3 兼容，路径风格）；
- S3 凭据只从环境变量读取：PANEL_OFFSITE_S3_ACCESS_KEY / PANEL_OFFSITE_S3_SECRET_KEY / PANEL_OFFSITE_S3_REGION；
- 上传前可选先用 PANEL_BACKUP_KEY 加密（本地原备份保持不变，上传加密副本）；
- 每次上传记录到 offsite_uploads，并核对上传后 sha256。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import shutil
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import backup_crypto, backups
from .db import (
    add_offsite_upload, delete_offsite_target, get_offsite_target,
    list_offsite_targets, list_offsite_uploads, save_offsite_target,
)

TARGET_TYPES = {"dir", "s3"}
PREFIX_RE = None


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _validate_config(target_type: str, config: dict[str, Any]) -> dict[str, Any]:
    if target_type == "dir":
        raw = str(config.get("path", "")).strip()
        if not raw:
            raise ValueError("目录目标需要填写 path")
        path = Path(raw).expanduser()
        if not path.is_absolute():
            raise ValueError("目录目标 path 必须是绝对路径")
        return {"path": str(path)}
    if target_type == "s3":
        endpoint = str(config.get("endpoint", "")).strip().rstrip("/")
        bucket = str(config.get("bucket", "")).strip().strip("/")
        if not endpoint.startswith(("http://", "https://")):
            raise ValueError("S3 endpoint 需以 http:// 或 https:// 开头")
        if not bucket or "/" in bucket:
            raise ValueError("请填写合法的 S3 bucket 名")
        prefix = str(config.get("prefix", "") or "").strip().lstrip("/")
        if prefix and not prefix.endswith("/"):
            prefix += "/"
        return {"endpoint": endpoint, "bucket": bucket, "region": str(config.get("region") or "us-east-1"),
                "prefix": prefix}
    raise ValueError("仅支持 dir 或 s3 类型的异地目标")


def save_target(name: str, target_type: str, config: dict[str, Any], enabled: bool = True,
                target_id: int | None = None) -> dict[str, Any]:
    name = (name or "").strip()
    if not name or len(name) > 64:
        raise ValueError("目标名称需为 1-64 个字符")
    target_type = (target_type or "").strip().lower()
    cleaned = _validate_config(target_type, config or {})
    new_id = save_offsite_target(name, target_type, cleaned, enabled, target_id)
    return get_offsite_target(new_id) or {}


def list_targets() -> list[dict[str, Any]]:
    items = []
    for row in list_offsite_targets():
        item = dict(row)
        item["enabled"] = bool(item.get("enabled"))
        items.append(item)
    return items


def _credentials() -> tuple[str, str, str]:
    access = os.getenv("PANEL_OFFSITE_S3_ACCESS_KEY", "").strip()
    secret = os.getenv("PANEL_OFFSITE_S3_SECRET_KEY", "").strip()
    region = os.getenv("PANEL_OFFSITE_S3_REGION", "").strip()
    return access, secret, region


# ------------------------------- AWS SigV4 ---------------------------------


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sign_request(method: str, url: str, headers: dict[str, str], payload_hash: str,
                  region: str, service: str, access_key: str, secret_key: str) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    parsed = urllib.parse.urlparse(url)
    canonical_uri = urllib.parse.quote(parsed.path or "/", safe="/-_.~")
    to_sign = {k.lower(): " ".join(str(v).strip().split()) for k, v in headers.items()}
    to_sign["host"] = parsed.netloc
    to_sign["x-amz-date"] = amz_date
    to_sign["x-amz-content-sha256"] = payload_hash
    signed_keys = sorted(to_sign)
    canonical_headers = "".join(f"{k}:{to_sign[k]}\n" for k in signed_keys)
    signed_headers = ";".join(signed_keys)
    canonical_request = "\n".join([method.upper(), canonical_uri, "", canonical_headers, signed_headers, payload_hash])
    scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256", amz_date, scope,
        hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
    ])
    k_date = _hmac(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac(k_date, region)
    k_service = _hmac(k_region, service)
    k_signing = _hmac(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    authorization = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    result = {k: v for k, v in to_sign.items() if k not in {"host", "x-amz-date", "x-amz-content-sha256"}}
    result.update({"Host": parsed.netloc, "X-Amz-Date": amz_date, "X-Amz-Content-Sha256": payload_hash,
                   "Authorization": authorization})
    return result


def _s3_object_url(config: dict[str, Any], key: str) -> str:
    endpoint = config["endpoint"].rstrip("/")
    bucket = config["bucket"]
    return f"{endpoint}/{bucket}/{urllib.parse.quote(key, safe='/')}"


def _s3_request(method: str, config: dict[str, Any], key: str, payload: bytes = b"") -> dict[str, Any]:
    access, secret, env_region = _credentials()
    if not access or not secret:
        raise ValueError("未配置 PANEL_OFFSITE_S3_ACCESS_KEY / PANEL_OFFSITE_S3_SECRET_KEY")
    region = config.get("region") or env_region or "us-east-1"
    url = _s3_object_url(config, key)
    payload_hash = hashlib.sha256(payload).hexdigest()
    headers = {"Content-Type": "application/octet-stream"} if payload else {}
    signed = _sign_request(method, url, headers, payload_hash, region, "s3", access, secret)
    req = urllib.request.Request(url, data=payload if payload else None, headers=signed, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return {"status": resp.status, "url": url}
    except urllib.error.HTTPError as exc:
        body = exc.read(300).decode(errors="replace")
        raise RuntimeError(f"S3 {method} 失败: HTTP {exc.code} {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"S3 连接失败: {exc.reason}") from exc


# ------------------------------- 上传与测试 --------------------------------


def _upload_to_dir(config: dict[str, Any], source: Path) -> dict[str, Any]:
    base = Path(config["path"])
    base.mkdir(parents=True, exist_ok=True)
    dest = base / source.name
    shutil.copy2(source, dest)
    digest = _sha256_file(dest)
    (base / f"{source.name}.sha256").write_text(f"{digest}  {source.name}\n", encoding="utf-8")
    return {"remote_path": str(dest), "sha256": digest, "size": dest.stat().st_size}


def _upload_to_s3(config: dict[str, Any], source: Path) -> dict[str, Any]:
    key = f"{config.get('prefix', '')}{source.name}"
    payload = source.read_bytes()
    result = _s3_request("PUT", config, key, payload)
    return {"remote_path": result["url"], "sha256": hashlib.sha256(payload).hexdigest(),
            "size": len(payload), "status_code": result["status"]}


def upload_backup(filename: str, target_id: int, encrypt: bool = False,
                  actor: dict[str, Any] | None = None) -> dict[str, Any]:
    target = get_offsite_target(target_id)
    if not target:
        raise FileNotFoundError("异地目标不存在")
    if not target.get("enabled"):
        raise ValueError("异地目标已停用")
    source = backups.backup_file_path(filename)
    tmp_dir: Path | None = None
    upload_source = source
    try:
        if encrypt and not source.name.endswith(".enc"):
            if not backup_crypto.key_configured():
                raise ValueError("未设置 PANEL_BACKUP_KEY/PANEL_BACKUP_KEYS，无法上传加密副本")
            tmp_dir = Path(tempfile.mkdtemp(prefix="panel-offsite-"))
            copy_path = tmp_dir / source.name
            shutil.copy2(source, copy_path)
            encrypted = backup_crypto.encrypt_file(copy_path)
            upload_source = tmp_dir / encrypted["filename"]
        if target["type"] == "dir":
            result = _upload_to_dir(target["config"], upload_source)
        else:
            result = _upload_to_s3(target["config"], upload_source)
        record = {
            "target_id": target["id"], "target_name": target["name"], "filename": upload_source.name,
            "status": "success", "size": result.get("size", 0), "sha256": result.get("sha256", ""),
            "remote_path": result.get("remote_path", ""), "encrypted": upload_source.name.endswith(".enc"),
        }
        add_offsite_upload(target["id"], target["name"], upload_source.name, "success",
                           record["size"], record["sha256"], record["remote_path"], "")
        return record
    except Exception as exc:
        add_offsite_upload(target["id"], target["name"], upload_source.name, "failed", 0, "", "", str(exc))
        raise
    finally:
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def test_target(target_id: int) -> dict[str, Any]:
    target = get_offsite_target(target_id)
    if not target:
        raise FileNotFoundError("异地目标不存在")
    if target["type"] == "dir":
        base = Path(target["config"]["path"])
        base.mkdir(parents=True, exist_ok=True)
        probe = base / f".panel-write-test-{os.getpid()}-{int(time.time())}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return {"ok": True, "type": "dir", "path": str(base), "message": "目录可写"}
    key = f"{target['config'].get('prefix', '')}.panel-write-test"
    result = _s3_request("PUT", target["config"], key, b"ok")
    try:
        _s3_request("DELETE", target["config"], key)
    except Exception:
        pass
    return {"ok": True, "type": "s3", "status": result["status"], "message": "S3 测试对象写入成功"}


def delete_target(target_id: int) -> dict[str, Any]:
    if not get_offsite_target(target_id):
        raise FileNotFoundError("异地目标不存在")
    delete_offsite_target(target_id)
    return {"deleted": target_id}


def uploads(limit: int = 100) -> list[dict[str, Any]]:
    return list_offsite_uploads(limit)


def status_summary() -> dict[str, Any]:
    access, secret, region = _credentials()
    return {
        "targets": len(list_offsite_targets()),
        "s3_credentials_configured": bool(access and secret),
        "s3_region_env": region or "",
        "note": "S3 凭据只从环境变量读取，不写入面板数据库；上传记录见 offsite_uploads。",
    }
