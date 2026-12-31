from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .config import BACKUP_DIR
from .system_commands import CommandError


def _normalize_key(key: str) -> str:
    return (key or "").strip()


def backup_keys() -> list[str]:
    raw = os.getenv("PANEL_BACKUP_KEYS", "").strip()
    if raw:
        keys = [_normalize_key(x) for x in raw.split(",")]
    else:
        keys = [_normalize_key(os.getenv("PANEL_BACKUP_KEY", ""))]
    seen: set[str] = set()
    result = []
    for key in keys:
        if key and key not in seen:
            seen.add(key)
            result.append(key)
    return result


def key_configured() -> bool:
    return bool(backup_keys())


def key_id_for(key: str) -> str:
    return hashlib.sha256(_normalize_key(key).encode("utf-8")).hexdigest()[:12] if key else ""


def key_id() -> str:
    keys = backup_keys()
    return key_id_for(keys[0]) if keys else ""


def rotation_status() -> dict:
    keys = backup_keys()
    return {
        "configured": bool(keys),
        "current_key_id": key_id(),
        "key_count": len(keys),
        "known_key_ids": [key_id_for(k) for k in keys],
        "note": "密钥通过环境变量注入；面板不保存密钥。轮换时把新密钥放在 PANEL_BACKUP_KEYS 首位并保留旧密钥用于解密，重启后可对旧备份执行重加密。",
    }


def _openssl() -> str:
    path = shutil.which("openssl")
    if not path:
        raise CommandError("本机未安装 openssl，无法使用 AES-256-CBC/PBKDF2 备份加密", 127)
    return path


_PBKDF2_SUPPORT: dict[str, bool] = {}


def _openssl_supports_pbkdf2(path: str) -> bool:
    if path not in _PBKDF2_SUPPORT:
        try:
            proc = subprocess.run([path, "enc", "-help"], capture_output=True, text=True, timeout=15)
            _PBKDF2_SUPPORT[path] = "-pbkdf2" in ((proc.stdout or "") + (proc.stderr or ""))
        except (OSError, subprocess.SubprocessError):
            _PBKDF2_SUPPORT[path] = False
    return _PBKDF2_SUPPORT[path]


def _cryptography_available() -> bool:
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: F401
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC  # noqa: F401
        return True
    except Exception:
        return False


def backend_name() -> str:
    """返回可用的加密后端：优先 openssl CLI（零第三方依赖），否则回退 cryptography。"""
    path = shutil.which("openssl")
    if path and _openssl_supports_pbkdf2(path):
        return "openssl"
    if _cryptography_available():
        return "cryptography"
    return "openssl"  # 保持旧行为：后续调用会报 CommandError


_SALTED_MAGIC = b"Salted__"
_PBKDF2_ITERATIONS = 10_000


def _derive_key_iv(password: str, salt: bytes) -> tuple[bytes, bytes]:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=48, salt=salt, iterations=_PBKDF2_ITERATIONS)
    material = kdf.derive(password.encode("utf-8"))
    return material[:32], material[32:]


def _py_encrypt(source: Path, target: Path, password: str) -> None:
    """与 `openssl enc -aes-256-cbc -pbkdf2 -salt` 字节兼容的纯 Python 回退。"""
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    salt = os.urandom(8)
    key, iv = _derive_key_iv(password, salt)
    padder = padding.PKCS7(128).padder()
    data = source.read_bytes()
    padded = padder.update(data) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    target.write_bytes(_SALTED_MAGIC + salt + ciphertext)


def _py_decrypt(encrypted_path: Path, output_path: Path, password: str) -> bool:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    raw = encrypted_path.read_bytes()
    if len(raw) < 16 or raw[:8] != _SALTED_MAGIC:
        return False
    salt, ciphertext = raw[8:16], raw[16:]
    if not ciphertext or len(ciphertext) % 16:
        return False
    try:
        key, iv = _derive_key_iv(password, salt)
        decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        data = unpadder.update(padded) + unpadder.finalize()
    except Exception:
        output_path.unlink(missing_ok=True)
        return False
    output_path.write_bytes(data)
    return True


def _run_openssl(args: list[str], key: str, timeout: int = 300) -> None:
    env = os.environ.copy()
    env["PANEL_BACKUP_KEY"] = key
    proc = subprocess.run(
        [_openssl(), *args, "-pass", "env:PANEL_BACKUP_KEY"],
        env=env, capture_output=True, text=True, timeout=timeout,
    )
    if proc.returncode != 0:
        raise CommandError((proc.stderr or "openssl 操作失败").strip()[:1000], proc.returncode)


def encrypt_file(source: Path) -> dict:
    keys = backup_keys()
    if not keys:
        raise ValueError("未设置 PANEL_BACKUP_KEY/PANEL_BACKUP_KEYS，不能启用备份加密")
    source = Path(source)
    target = source.with_name(source.name + ".enc")
    try:
        if backend_name() == "cryptography":
            _py_encrypt(source, target, keys[0])
        else:
            _run_openssl([
                "enc", "-aes-256-cbc", "-pbkdf2", "-salt",
                "-in", str(source), "-out", str(target),
            ], keys[0])
    except Exception:
        target.unlink(missing_ok=True)
        raise
    source.unlink(missing_ok=True)
    return {"filename": target.name, "size": target.stat().st_size, "key_id": key_id_for(keys[0])}


def _decrypt_with_key(encrypted_path: Path, output_path: Path, key: str) -> bool:
    if backend_name() == "cryptography":
        return _py_decrypt(encrypted_path, output_path, key)
    try:
        _run_openssl([
            "enc", "-d", "-aes-256-cbc", "-pbkdf2",
            "-in", str(encrypted_path), "-out", str(output_path),
        ], key)
        return output_path.exists() and output_path.stat().st_size > 0
    except CommandError:
        output_path.unlink(missing_ok=True)
        return False


def decrypt_file(encrypted_path: Path, output_path: Path | None = None,
                 expected_key_id: str | None = None) -> Path:
    keys = backup_keys()
    if not keys:
        raise ValueError("缺少 PANEL_BACKUP_KEY/PANEL_BACKUP_KEYS，无法解密备份")
    encrypted_path = Path(encrypted_path)
    if output_path is None:
        fd, name = tempfile.mkstemp(prefix="panel-decrypted-", dir=str(BACKUP_DIR))
        os.close(fd)
        output_path = Path(name)
    candidates = keys
    if expected_key_id:
        matched = [k for k in keys if key_id_for(k) == expected_key_id]
        if matched:
            candidates = matched + [k for k in keys if k not in matched]
    last_error = ""
    for key in candidates:
        if _decrypt_with_key(encrypted_path, output_path, key):
            return output_path
        last_error = f"密钥 {key_id_for(key)} 解密失败"
    output_path.unlink(missing_ok=True)
    raise CommandError(last_error or "openssl 解密失败；请检查密钥和备份完整性", 1)


def reencrypt_file(encrypted_path: Path) -> dict:
    """Decrypt with any configured key and re-encrypt with the current first key."""
    encrypted_path = Path(encrypted_path)
    decrypted = decrypt_file(encrypted_path)
    try:
        if encrypted_path.name.endswith(".enc"):
            final_name = encrypted_path.name[:-4]
        else:
            final_name = encrypted_path.name
        temp_target = encrypted_path.with_name(final_name + ".new.enc")
        if temp_target.exists():
            temp_target.unlink()
        if backend_name() == "cryptography":
            _py_encrypt(decrypted, temp_target, backup_keys()[0])
        else:
            _run_openssl([
                "enc", "-aes-256-cbc", "-pbkdf2", "-salt",
                "-in", str(decrypted), "-out", str(temp_target),
            ], backup_keys()[0])
        encrypted_path.unlink(missing_ok=True)
        temp_target.rename(encrypted_path)
        return {"filename": encrypted_path.name, "size": encrypted_path.stat().st_size,
                "key_id": key_id()}
    finally:
        decrypted.unlink(missing_ok=True)
