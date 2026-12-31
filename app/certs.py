"""HTTPS 证书管理：自签生成、导入校验、到期检查。

- 证书与私钥存放在 DATA_DIR/certs/（私钥 0600），面板不把私钥内容通过 API 返回；
- 自签优先用系统 openssl CLI；缺少 openssl 时回退到本机已安装的 cryptography（可选依赖）；
- 到期状态：ok / expiring（<=30 天）/ expired。
"""
from __future__ import annotations

import calendar
import os
import re
import shutil
import ssl
import tempfile
import time
from pathlib import Path
from typing import Any

from .config import DATA_DIR
from .system_commands import CommandError, run_command

CERT_DIR = DATA_DIR / "certs"
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
DOMAIN_RE = re.compile(r"^(\*\.)?[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
EXPIRING_DAYS = 30


def _cert_dir() -> Path:
    CERT_DIR.mkdir(parents=True, exist_ok=True)
    return CERT_DIR


def cert_paths(name: str) -> tuple[Path, Path]:
    if not NAME_RE.match(name or ""):
        raise ValueError("证书名只能包含字母、数字、下划线、点和短横线")
    base = _cert_dir()
    return base / f"{name}.crt", base / f"{name}.key"


def _parse_time(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return float(calendar.timegm(time.strptime(value, "%b %d %H:%M:%S %Y %Z")))
    except (ValueError, TypeError):
        return None


def _decode(cert_path: Path) -> dict[str, Any]:
    info = ssl._ssl._test_decode_cert(str(cert_path))  # type: ignore[attr-defined]
    subject = {k: v for k, v in (item[0] for item in info.get("subject", ()))}
    issuer = {k: v for k, v in (item[0] for item in info.get("issuer", ()))}
    san = [value for kind, value in info.get("subjectAltName", ()) if kind == "DNS"]
    return {
        "subject": subject.get("commonName", ""),
        "issuer": issuer.get("commonName", ""),
        "not_before": _parse_time(info.get("notBefore")),
        "not_after": _parse_time(info.get("notAfter")),
        "domains": san,
    }


def get_cert(name: str) -> dict[str, Any]:
    crt, key = cert_paths(name)
    if not crt.is_file():
        raise FileNotFoundError("证书不存在")
    meta = _decode(crt)
    now = time.time()
    not_after = meta.get("not_after") or 0
    days_left = int((not_after - now) // 86400) if not_after else -1
    if days_left < 0:
        status = "expired"
    elif days_left <= EXPIRING_DAYS:
        status = "expiring"
    else:
        status = "ok"
    return {
        "name": name, "cert_path": str(crt), "key_path": str(key), "has_key": key.is_file(),
        "subject": meta["subject"], "issuer": meta["issuer"], "domains": meta["domains"],
        "not_before": meta["not_before"], "not_after": meta["not_after"],
        "days_left": days_left, "status": status, "size": crt.stat().st_size,
    }


def list_certs() -> list[dict[str, Any]]:
    base = _cert_dir()
    items = []
    for crt in sorted(base.glob("*.crt")):
        try:
            items.append(get_cert(crt.stem))
        except Exception as exc:  # 损坏的证书不应让列表接口整体失败
            items.append({"name": crt.stem, "status": "invalid", "message": str(exc)[:200], "days_left": -1})
    return items


def _validate_domains(domains: list[str]) -> list[str]:
    cleaned = []
    for raw in domains:
        value = (raw or "").strip()
        if not value:
            continue
        if not DOMAIN_RE.match(value):
            raise ValueError(f"域名格式无效: {value}")
        cleaned.append(value)
    if not cleaned:
        raise ValueError("请至少填写一个域名或 IP")
    return cleaned


def _openssl_bin() -> str | None:
    return shutil.which("openssl")


def _generate_with_cryptography(domains: list[str], days: int, crt: Path, key: Path) -> None:
    try:
        import datetime
        import ipaddress

        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except Exception as exc:  # pragma: no cover - 仅在缺少 openssl 且无 cryptography 时触发
        raise CommandError("本机缺少 openssl，且未安装 cryptography，无法生成自签证书", 127) from exc
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, domains[0][:64])])
    now = datetime.datetime.now(datetime.timezone.utc)
    alt = []
    for item in domains:
        try:
            alt.append(x509.IPAddress(ipaddress.ip_address(item)))
        except ValueError:
            alt.append(x509.DNSName(item))
    builder = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName(alt), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    )
    cert = builder.sign(private_key, hashes.SHA256())
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key.write_bytes(private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ))


def generate_self_signed(name: str, domains: list[str], days: int = 365) -> dict[str, Any]:
    crt, key = cert_paths(name)
    if crt.exists():
        raise ValueError(f"证书 {name} 已存在，请先删除或换个名字")
    cleaned = _validate_domains(domains)
    days = int(days or 365)
    if not 1 <= days <= 3650:
        raise ValueError("有效期需在 1-3650 天之间")
    openssl = _openssl_bin()
    if openssl:
        cfg_fd, cfg_name = tempfile.mkstemp(prefix="panel-cert-", suffix=".cnf")
        os.close(cfg_fd)
        cfg_path = Path(cfg_name)

        def _san_part(item: str) -> str:
            try:
                import ipaddress
                ipaddress.ip_address(item)
                return f"IP:{item}"
            except ValueError:
                return f"DNS:{item}"

        san = ",".join(_san_part(d) for d in cleaned)
        cfg_path.write_text(
            "[req]\ndistinguished_name=dn\nx509_extensions=v3_req\nprompt=no\n"
            f"[dn]\nCN={cleaned[0]}\n"
            "[v3_req]\n"
            f"subjectAltName={san}\n"
            "basicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=serverAuth\n",
            encoding="utf-8",
        )
        try:
            result = run_command([
                openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", str(key), "-out", str(crt), "-days", str(days),
                "-config", str(cfg_path), "-extensions", "v3_req",
            ], timeout=90)
            if result["code"] != 0:
                crt.unlink(missing_ok=True)
                key.unlink(missing_ok=True)
                raise CommandError((result["stderr"] or "openssl 生成自签证书失败").strip()[:1000], result["code"])
        finally:
            cfg_path.unlink(missing_ok=True)
    else:
        _generate_with_cryptography(cleaned, days, crt, key)
    try:
        os.chmod(key, 0o600)
    except OSError:
        pass
    return get_cert(name)


def import_cert(name: str, cert_pem: str, key_pem: str) -> dict[str, Any]:
    crt, key = cert_paths(name)
    cert_pem = (cert_pem or "").strip()
    key_pem = (key_pem or "").strip()
    if "-----BEGIN CERTIFICATE-----" not in cert_pem:
        raise ValueError("证书内容需要 PEM 格式（-----BEGIN CERTIFICATE-----）")
    if "PRIVATE KEY-----" not in key_pem:
        raise ValueError("私钥内容需要 PEM 格式（-----BEGIN ... PRIVATE KEY-----）")
    if len(cert_pem) > 200_000 or len(key_pem) > 200_000:
        raise ValueError("证书或私钥内容过大")
    tmp_dir = Path(tempfile.mkdtemp(prefix="panel-cert-import-"))
    tmp_crt, tmp_key = tmp_dir / "c.crt", tmp_dir / "c.key"
    try:
        tmp_crt.write_text(cert_pem + "\n", encoding="utf-8")
        tmp_key.write_text(key_pem + "\n", encoding="utf-8")
        try:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=str(tmp_crt), keyfile=str(tmp_key))
        except ssl.SSLError as exc:
            raise ValueError(f"证书与私钥不匹配或格式错误: {exc}") from exc
        _decode(tmp_crt)  # 确认可解析出有效期
        shutil.copy2(tmp_crt, crt)
        shutil.copy2(tmp_key, key)
        try:
            os.chmod(key, 0o600)
        except OSError:
            pass
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return get_cert(name)


def delete_cert(name: str) -> dict[str, Any]:
    crt, key = cert_paths(name)
    if not crt.exists() and not key.exists():
        raise FileNotFoundError("证书不存在")
    crt.unlink(missing_ok=True)
    key.unlink(missing_ok=True)
    return {"deleted": name}


def expiring_certs(days: int = 14) -> list[dict[str, Any]]:
    result = []
    for item in list_certs():
        if item.get("status") in {"expiring", "expired", "invalid"} and (item.get("days_left", 0) <= days):
            result.append(item)
    return result
