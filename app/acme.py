"""ACME v2（RFC 8555）证书申请 / 自动续期：纯标准库 + 系统 openssl 命令行。

- 账户密钥与元数据存放在 ``DATA_DIR/acme/``（私钥 0600）；
- 签发结果写入 ``DATA_DIR/certs/<name>.crt|.key``，与自签 / 导入证书共用证书库；
- 默认走 Let's Encrypt 生产目录；可用 ``PANEL_ACME_DIRECTORY`` 或 staging 切换；
- HTTP-01 挑战：把 token 写入站点 webroot 的 ``.well-known/acme-challenge/``；
- 调度器每天调用 ``renew_all()``，到期前 30 天自动续期并热重载 nginx；
- 若本机没有 openssl 命令行，可注入 ``signer`` / ``csr_factory``（测试用）或回退到 cryptography。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .config import DATA_DIR
from .system_commands import CommandError, run_command

LE_PRODUCTION = "https://acme-v02.api.letsencrypt.org/directory"
LE_STAGING = "https://acme-staging-v02.api.letsencrypt.org/directory"
RENEW_DAYS = 30
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
DOMAIN_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")


class AcmeError(RuntimeError):
    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.detail = detail


def acme_dir() -> Path:
    base = DATA_DIR / "acme"
    base.mkdir(parents=True, exist_ok=True)
    return base


def account_key_path() -> Path:
    return acme_dir() / "account.key"


def meta_path(name: str) -> Path:
    if not NAME_RE.match(name or ""):
        raise ValueError("证书名只能包含字母、数字、下划线、点和短横线")
    return acme_dir() / f"{name}.json"


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64u_json(obj: Any) -> str:
    return b64u(json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8"))


def openssl_bin() -> str | None:
    return shutil.which("openssl")


def generate_account_key(path: Path | None = None) -> Path:
    path = path or account_key_path()
    if path.exists() and path.stat().st_size > 0:
        return path
    openssl = openssl_bin()
    if not openssl:
        raise AcmeError("本机没有 openssl 命令行，无法生成 ACME 账户密钥")
    path.parent.mkdir(parents=True, exist_ok=True)
    result = run_command([openssl, "genrsa", "-out", str(path), "2048"], timeout=60)
    if result["code"] != 0 or not path.exists():
        raise AcmeError("openssl 生成账户密钥失败", (result.get("stderr") or "")[:500])
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


class OpenSSLSigner:
    """用 openssl 命令行做 RS256 签名；公钥 JWK 由 `openssl rsa -modulus` 推导。"""

    def __init__(self, key_path: Path | None = None):
        self.key_path = Path(key_path) if key_path else generate_account_key()
        self._jwk: dict[str, str] | None = None

    def jwk(self) -> dict[str, str]:
        if self._jwk is None:
            openssl = openssl_bin()
            if not openssl:
                raise AcmeError("本机没有 openssl 命令行，无法读取账户公钥")
            res = run_command([openssl, "rsa", "-in", str(self.key_path), "-noout", "-modulus"], timeout=30)
            if res["code"] != 0:
                raise AcmeError("openssl 读取账户公钥失败", (res.get("stderr") or "")[:500])
            text = (res["stdout"] or "").strip()
            if "=" not in text:
                raise AcmeError("无法解析 openssl 输出", text[:200])
            modulus = int(text.split("=", 1)[1].strip(), 16)
            n = modulus.to_bytes((modulus.bit_length() + 7) // 8, "big")
            self._jwk = {"e": b64u(b"\x01\x00\x01"), "kty": "RSA", "n": b64u(n)}
        return self._jwk

    def thumbprint(self) -> str:
        return b64u(hashlib.sha256(json.dumps(self.jwk(), separators=(",", ":"), sort_keys=True).encode()).digest())

    def sign(self, data: bytes) -> bytes:
        openssl = openssl_bin()
        if not openssl:
            raise AcmeError("本机没有 openssl 命令行，无法签名")
        proc = subprocess.run([openssl, "dgst", "-sha256", "-sign", str(self.key_path)],
                              input=data, capture_output=True, timeout=30)
        if proc.returncode != 0:
            raise AcmeError("openssl 签名失败", proc.stderr.decode("utf-8", "replace")[:500])
        return proc.stdout


class AcmeClient:
    """最小可用的 ACME v2 客户端：newAccount / newOrder / http-01 / finalize / 下载证书。"""

    def __init__(self, directory_url: str, signer: Any, timeout: int = 30):
        self.directory_url = directory_url
        self.signer = signer
        self.timeout = timeout
        self.dir: dict[str, Any] | None = None
        self.nonce: str | None = None
        self.kid: str | None = None

    # -- HTTP ---------------------------------------------------------------
    def _request(self, method: str, url: str, body: bytes | None = None,
                 headers: dict[str, str] | None = None) -> tuple[int, Any, bytes]:
        hdrs = {"User-Agent": "ServerPanel-ACME/1.0"}
        hdrs.update(headers or {})
        req = urllib.request.Request(url, data=body, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = resp.read()
                status = resp.status
                rh = resp.headers
        except urllib.error.HTTPError as exc:
            data = exc.read()
            status = exc.code
            rh = exc.headers
        nonce = rh.get("Replay-Nonce") if rh else None
        if nonce:
            self.nonce = nonce
        return status, rh, data

    def directory(self) -> dict[str, Any]:
        if self.dir is None:
            status, _, data = self._request("GET", self.directory_url)
            if status != 200:
                raise AcmeError(f"获取 ACME 目录失败: HTTP {status}", data.decode("utf-8", "replace")[:300])
            self.dir = json.loads(data.decode("utf-8"))
        return self.dir

    def _fresh_nonce(self) -> str:
        if not self.nonce:
            self._request("HEAD", self.directory()["newNonce"])
        if not self.nonce:
            raise AcmeError("ACME 服务端未返回 Replay-Nonce")
        return self.nonce

    def _jws(self, url: str, payload: Any, use_jwk: bool = False) -> tuple[int, Any, bytes]:
        nonce = self._fresh_nonce()
        protected: dict[str, Any] = {"alg": "RS256", "nonce": nonce, "url": url}
        if use_jwk:
            protected["jwk"] = self.signer.jwk()
        else:
            protected["kid"] = self.kid
        prot_b64 = b64u(json.dumps(protected, separators=(",", ":")).encode("utf-8"))
        if payload is None:  # POST-as-GET
            pay_b64 = ""
        else:
            pay_b64 = b64u(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        signature = self.signer.sign(f"{prot_b64}.{pay_b64}".encode("ascii"))
        body = json.dumps({"protected": prot_b64, "payload": pay_b64, "signature": b64u(signature)}).encode("utf-8")
        status, hdrs, data = self._request("POST", url, body, {"Content-Type": "application/jose+json"})
        if hdrs is not None and hdrs.get("Replay-Nonce"):
            self.nonce = hdrs.get("Replay-Nonce")
        return status, hdrs, data

    # -- ACME ---------------------------------------------------------------
    def register(self, email: str = "") -> dict[str, Any]:
        payload: dict[str, Any] = {"termsOfServiceAgreed": True}
        if email:
            payload["contact"] = [f"mailto:{email}"]
        status, hdrs, data = self._jws(self.directory()["newAccount"], payload, use_jwk=True)
        if status not in (200, 201):
            raise AcmeError(f"注册 ACME 账户失败: HTTP {status}", data.decode("utf-8", "replace")[:500])
        self.kid = hdrs.get("Location") if hdrs else None
        if not self.kid:
            raise AcmeError("ACME 服务端未返回账户地址（Location）")
        return json.loads(data.decode("utf-8") or "{}")

    def new_order(self, domains: list[str]) -> dict[str, Any]:
        identifiers = [{"type": "dns", "value": d} for d in domains]
        status, hdrs, data = self._jws(self.directory()["newOrder"], {"identifiers": identifiers})
        if status not in (200, 201):
            raise AcmeError(f"创建 ACME 订单失败: HTTP {status}", data.decode("utf-8", "replace")[:500])
        order = json.loads(data.decode("utf-8"))
        order["_url"] = hdrs.get("Location") if hdrs else None
        return order

    def post_as_get(self, url: str) -> tuple[int, Any]:
        status, _, data = self._jws(url, None)
        body = json.loads(data.decode("utf-8")) if data else {}
        return status, body

    def challenge_for(self, authz_url: str, webroot: Path | None,
                      challenge_type: str = "http-01") -> tuple[dict[str, Any], dict[str, Any], str]:
        status, authz = self.post_as_get(authz_url)
        if status != 200:
            raise AcmeError(f"读取授权信息失败: HTTP {status}")
        challenge = next((c for c in authz.get("challenges", []) if c.get("type") == challenge_type), None)
        if not challenge:
            raise AcmeError(f"ACME 服务端未提供 {challenge_type} 挑战")
        token = challenge["token"]
        key_auth = f"{token}.{self.signer.thumbprint()}"
        if challenge_type == "http-01" and webroot is not None:
            target = Path(webroot) / ".well-known" / "acme-challenge"
            target.mkdir(parents=True, exist_ok=True)
            (target / token).write_text(key_auth, encoding="utf-8")
        return authz, challenge, key_auth

    def trigger_challenge(self, challenge_url: str) -> tuple[int, Any]:
        status, _, data = self._jws(challenge_url, {})
        return status, (json.loads(data.decode("utf-8")) if data else {})

    def poll(self, url: str, want: str = "valid", timeout: float = 90, interval: float = 1.0) -> dict[str, Any]:
        deadline = time.time() + timeout
        while True:
            _, obj = self.post_as_get(url)
            state = obj.get("status")
            if state == want:
                return obj
            if state in {"invalid", "deactivated", "expired", "revoked"}:
                raise AcmeError(f"ACME 状态异常: {state}", json.dumps(obj, ensure_ascii=False)[:500])
            if time.time() > deadline:
                raise AcmeError("ACME 轮询超时", f"status={state}")
            time.sleep(interval)

    def finalize(self, order: dict[str, Any], csr_der: bytes) -> dict[str, Any]:
        status, _, data = self._jws(order["finalize"], {"csr": b64u(csr_der)})
        if status not in (200, 201):
            raise AcmeError(f"ACME finalize 失败: HTTP {status}", data.decode("utf-8", "replace")[:500])
        return json.loads(data.decode("utf-8"))

    def download_certificate(self, cert_url: str) -> str:
        status, _, data = self._jws(cert_url, None)
        if status != 200:
            raise AcmeError(f"下载证书失败: HTTP {status}", data.decode("utf-8", "replace")[:300])
        return data.decode("utf-8")


# ---------------------------------------------------------------------------
# DNS-01：TXT 值、传播检测、外部 hook（把 DNS 记录增删交给用户自己的脚本/API）
# ---------------------------------------------------------------------------

def dns_txt_value(key_auth: str) -> str:
    """dns-01 的 TXT 记录值 = base64url(sha256(key_auth))。"""
    return b64u(hashlib.sha256(key_auth.encode("ascii")).digest())


def dns_record_name(domain: str) -> str:
    """_acme-challenge.<域名>；通配符 *.example.com 的验证记录在 _acme-challenge.example.com。"""
    base = domain[2:] if domain.startswith("*.") else domain
    return "_acme-challenge." + base


def dns_txt_lookup(record: str) -> list[str]:
    """用 dig / nslookup 查 TXT 记录（仅用于传播等待；本机没有这两个工具时返回空列表）。"""
    values: list[str] = []
    dig = shutil.which("dig")
    if dig:
        res = run_command([dig, "+short", "TXT", record], timeout=10)
        for line in (res.get("stdout") or "").splitlines():
            line = line.strip()
            if not line:
                continue
            values.append(line.replace('" "', "").strip('"'))
        return values
    nslookup = shutil.which("nslookup")
    if nslookup:
        res = run_command([nslookup, "-type=TXT", record], timeout=10)
        for line in (res.get("stdout") or "").splitlines():
            if "text =" in line:
                values.append(line.split("text =", 1)[1].strip().strip('"'))
    return values


def run_dns_hook(hook: str, action: str, record: str, value: str, domain: str) -> dict[str, Any]:
    """执行 DNS 提供商的 hook 命令；环境变量 PANEL_ACME_ACTION=present|cleanup、RECORD、VALUE、DOMAIN。"""
    env = os.environ.copy()
    env.update({
        "PANEL_ACME_ACTION": action, "PANEL_ACME_RECORD": record,
        "PANEL_ACME_VALUE": value, "PANEL_ACME_DOMAIN": domain,
    })
    try:
        if os.name == "nt":
            # Windows 用 shell=True 交给 cmd 解析（列表形式 + cmd /c 对带引号路径处理不一致）
            proc = subprocess.run(hook, shell=True, capture_output=True, text=True, timeout=120, env=env, errors="replace")
        else:
            proc = subprocess.run(["/bin/bash", "-c", hook], capture_output=True, text=True, timeout=120, env=env, errors="replace")
    except subprocess.TimeoutExpired as exc:
        raise AcmeError(f"DNS hook 超时（{action}）") from exc
    except FileNotFoundError as exc:
        raise AcmeError(f"DNS hook 无法执行（{action}）: {exc}") from exc
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[:300]
        raise AcmeError(f"DNS hook 失败（{action}）: {detail}", detail)
    return {"action": action, "record": record, "code": proc.returncode}


def wait_for_txt(record: str, value: str, timeout: float = 120, interval: float = 5,
                 lookup: Callable[[str], list[str]] | None = None) -> bool:
    lookup = lookup or dns_txt_lookup
    deadline = time.time() + timeout
    while True:
        try:
            if value in (lookup(record) or []):
                return True
        except Exception:
            pass
        if time.time() >= deadline:
            return False
        time.sleep(interval)


def _default_csr_factory(domains: list[str], key_path: Path) -> bytes:
    """生成证书私钥并返回 CSR 的 DER 字节。"""
    openssl = openssl_bin()
    if not openssl:
        raise AcmeError("本机没有 openssl 命令行，无法生成 CSR")
    key_path.parent.mkdir(parents=True, exist_ok=True)
    res = run_command([openssl, "genrsa", "-out", str(key_path), "2048"], timeout=90)
    if res["code"] != 0:
        raise AcmeError("openssl 生成证书私钥失败", (res.get("stderr") or "")[:500])
    cn = domains[0]
    san = ",".join(f"DNS:{d}" for d in domains)
    if openssl_version_at_least(openssl, (1, 1, 1)):
        # DER 输出是二进制，不能走 run_command（文本模式会解码损坏），这里直接用 subprocess。
        proc = subprocess.run([
            openssl, "req", "-new", "-key", str(key_path), "-subj", f"/CN={cn}",
            "-addext", f"subjectAltName={san}", "-outform", "DER",
        ], capture_output=True, timeout=60)
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout
        raise AcmeError("openssl 生成 CSR 失败", proc.stderr.decode("utf-8", "replace")[:500])
    # 老版本 openssl（<1.1.1）没有 -addext：写临时配置
    cfg = key_path.with_suffix(".cnf")
    cfg.write_text(
        "[req]\ndistinguished_name=dn\nreq_extensions=v3\nprompt=no\n"
        f"[dn]\nCN={cn}\n[v3]\nsubjectAltName={san}\n",
        encoding="utf-8",
    )
    try:
        proc = subprocess.run([
            openssl, "req", "-new", "-key", str(key_path), "-config", str(cfg), "-outform", "DER",
        ], capture_output=True, timeout=60)
    finally:
        cfg.unlink(missing_ok=True)
    if proc.returncode != 0 or not proc.stdout:
        raise AcmeError("openssl 生成 CSR 失败", proc.stderr.decode("utf-8", "replace")[:500])
    return proc.stdout


def openssl_version_at_least(openssl: str, want: tuple[int, ...]) -> bool:
    try:
        res = run_command([openssl, "version"], timeout=10)
        m = re.search(r"OpenSSL\s+(\d+)\.(\d+)\.(\d+)", res.get("stdout") or "")
        if not m:
            return False
        got = tuple(int(x) for x in m.groups())
        return got >= want
    except Exception:
        return False


def _is_ip(value: str) -> bool:
    import ipaddress

    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def _write_cert_and_meta(name: str, pem: str, domains: list[str], webroot: str, email: str,
                         directory_url: str, challenge: str) -> dict[str, Any]:
    from . import certs

    crt_path, key_path = certs.cert_paths(name)
    if "-----BEGIN CERTIFICATE-----" not in pem:
        raise AcmeError("ACME 返回的证书内容无效")
    crt_path.write_text(pem if pem.endswith("\n") else pem + "\n", encoding="utf-8")
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    info = certs.get_cert(name)
    previous = load_meta(name) or {}
    meta = {
        "name": name, "domains": domains, "webroot": webroot, "email": email,
        "directory": directory_url, "challenge": challenge, "issued_at": time.time(),
        "not_after": info.get("not_after"), "days_left": info.get("days_left"),
        "last_error": "", "renewals": int(previous.get("renewals", 0)) + 1,
    }
    meta_path(name).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"cert": info, "meta": meta}


def _validate(name: str, domains: list[str], allow_wildcard: bool = False) -> list[str]:
    if not NAME_RE.match(name or ""):
        raise ValueError("证书名只能包含字母、数字、下划线、点和短横线")
    cleaned = []
    for raw in domains:
        value = (raw or "").strip().lower()
        if not value:
            continue
        check = value
        if value.startswith("*."):
            if not allow_wildcard:
                raise ValueError("通配符证书（*.example.com）需要 DNS-01 验证（challenge=dns-01）")
            check = value[2:]
        if _is_ip(check):
            raise ValueError(f"ACME 只支持公网域名（不支持 IP）: {value}")
        if not DOMAIN_RE.match(check):
            raise ValueError(f"域名格式无效: {value}")
        if value not in cleaned:
            cleaned.append(value)
    if not cleaned:
        raise ValueError("请至少填写一个域名")
    return cleaned


def default_directory() -> str:
    return (os.getenv("PANEL_ACME_DIRECTORY") or LE_PRODUCTION).strip() or LE_PRODUCTION


def issue_certificate(name: str, domains: list[str], webroot: str = "", email: str = "",
                      directory: str | None = None, signer: Any = None,
                      csr_factory: Callable[[list[str], Path], bytes] | None = None,
                      timeout: float = 90, poll_interval: float = 0.5,
                      write_challenge: bool = True, challenge: str = "http-01",
                      dns_hook: str | None = None, dns_timeout: float = 120,
                      dns_interval: float = 5,
                      dns_lookup: Callable[[str], list[str]] | None = None) -> dict[str, Any]:
    """走一遍 ACME 流程并写入证书；challenge=http-01（默认）或 dns-01（需要 dns_hook 命令）。"""
    from . import certs

    challenge = (challenge or "http-01").strip().lower()
    if challenge not in {"http-01", "dns-01"}:
        raise ValueError("challenge 只能是 http-01 或 dns-01")
    cleaned = _validate(name, domains, allow_wildcard=(challenge == "dns-01"))
    webroot_path: Path | None = None
    if challenge == "http-01":
        if not webroot:
            raise ValueError("HTTP-01 需要站点 webroot（挑战文件写入 <webroot>/.well-known/acme-challenge/）")
        webroot_path = Path(webroot)
        if not webroot_path.is_dir():
            raise ValueError(f"webroot 不存在: {webroot}")
    elif not dns_hook:
        raise ValueError("DNS-01 需要 dns_hook 命令（或使用 /api/acme/dns/prepare + /api/acme/dns/complete 手动两步流程）")
    directory_url = (directory or default_directory()).strip()
    signer = signer or OpenSSLSigner()
    csr_factory = csr_factory or _default_csr_factory

    client = AcmeClient(directory_url, signer, timeout=30)
    client.register(email)

    order = client.new_order(cleaned)
    files_written: list[Path] = []
    hooks_present: list[dict[str, Any]] = []
    try:
        pending: list[tuple[str, dict[str, Any], str]] = []
        for authz_url in order.get("authorizations", []):
            authz, chal, key_auth = client.challenge_for(
                authz_url, webroot_path if (challenge == "http-01" and write_challenge) else None, challenge)
            domain = str((authz.get("identifier") or {}).get("value") or "")
            if challenge == "http-01":
                if write_challenge:
                    files_written.append(webroot_path / ".well-known" / "acme-challenge" / chal["token"])
            else:
                record = dns_record_name(domain or cleaned[0])
                value = dns_txt_value(key_auth)
                run_dns_hook(dns_hook, "present", record, value, domain or cleaned[0])
                hooks_present.append({"record": record, "value": value, "domain": domain or cleaned[0]})
            pending.append((authz_url, chal, key_auth))

        if challenge == "dns-01":
            for item in hooks_present:
                if not wait_for_txt(item["record"], item["value"], timeout=dns_timeout,
                                    interval=dns_interval, lookup=dns_lookup):
                    raise AcmeError(f"等待 DNS TXT 记录生效超时: {item['record']}",
                                    "请确认 TXT 记录已创建并等待 TTL 过期")

        for authz_url, chal, _key_auth in pending:
            status, _ = client.trigger_challenge(chal["url"])
            if status not in (200, 202):
                raise AcmeError(f"触发 {challenge} 挑战失败: HTTP {status}")
            client.poll(authz_url, "valid", timeout=timeout, interval=poll_interval)

        crt_path, key_path = certs.cert_paths(name)
        csr_der = csr_factory(cleaned, key_path)
        client.finalize(order, csr_der)
        order = client.poll(order["_url"] or order["finalize"], "valid", timeout=timeout, interval=poll_interval)
        cert_url = order.get("certificate")
        if not cert_url:
            raise AcmeError("ACME 订单未返回证书地址")
        pem = client.download_certificate(cert_url)
    finally:
        for path in files_written:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        for item in hooks_present:
            try:
                run_dns_hook(dns_hook or "", "cleanup", item["record"], item["value"], item["domain"])
            except Exception:
                pass

    return _write_cert_and_meta(name, pem, cleaned, str(webroot_path) if webroot_path else "", email,
                                directory_url, challenge)


# ---------------------------------------------------------------------------
# DNS-01 手动两步：prepare 给出 TXT 记录，用户到 DNS 服务商添加后再 complete
# ---------------------------------------------------------------------------

def pending_path(name: str) -> Path:
    if not NAME_RE.match(name or ""):
        raise ValueError("证书名只能包含字母、数字、下划线、点和短横线")
    return acme_dir() / f"pending-{name}.json"


def prepare_dns01(name: str, domains: list[str], email: str = "", directory: str | None = None,
                  signer: Any = None) -> dict[str, Any]:
    """创建 ACME 订单并返回需要添加的 TXT 记录；不会触发验证。"""
    cleaned = _validate(name, domains, allow_wildcard=True)
    directory_url = (directory or default_directory()).strip()
    signer = signer or OpenSSLSigner()
    client = AcmeClient(directory_url, signer, timeout=30)
    client.register(email)
    order = client.new_order(cleaned)
    records = []
    for authz_url in order.get("authorizations", []):
        authz, chal, key_auth = client.challenge_for(authz_url, None, "dns-01")
        domain = str((authz.get("identifier") or {}).get("value") or cleaned[0])
        records.append({
            "domain": domain, "record": dns_record_name(domain), "value": dns_txt_value(key_auth),
            "authz_url": authz_url, "challenge_url": chal["url"],
        })
    state = {"name": name, "domains": cleaned, "email": email, "directory": directory_url,
             "order_url": order.get("_url"), "finalize": order.get("finalize"),
             "records": records, "created_at": time.time()}
    pending_path(name).write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"name": name, "records": records, "pending": str(pending_path(name)),
            "instructions": "在 DNS 服务商处添加以上 TXT 记录（类型 TXT，主机记录 _acme-challenge，值为 value），"
                            "等待生效后调用 /api/acme/dns/complete"}


def complete_dns01(name: str, signer: Any = None,
                   csr_factory: Callable[[list[str], Path], bytes] | None = None,
                   timeout: float = 90, poll_interval: float = 0.5,
                   wait_timeout: float = 0, dns_interval: float = 5,
                   dns_lookup: Callable[[str], list[str]] | None = None) -> dict[str, Any]:
    """用户添加 TXT 记录后继续：等待传播（可选）→ 触发挑战 → 校验 → 签发。"""
    from . import certs

    path = pending_path(name)
    if not path.is_file():
        raise FileNotFoundError("没有待完成的 DNS-01 申请；请先调用 prepare")
    state = json.loads(path.read_text(encoding="utf-8"))
    signer = signer or OpenSSLSigner()
    csr_factory = csr_factory or _default_csr_factory
    client = AcmeClient(state.get("directory") or default_directory(), signer, timeout=30)
    client.register(state.get("email", ""))

    if wait_timeout and wait_timeout > 0:
        for rec in state.get("records", []):
            if not wait_for_txt(rec["record"], rec["value"], timeout=wait_timeout,
                                interval=dns_interval, lookup=dns_lookup):
                raise AcmeError(f"等待 DNS TXT 记录生效超时: {rec['record']}")

    for rec in state.get("records", []):
        status, _ = client.trigger_challenge(rec["challenge_url"])
        if status not in (200, 202):
            raise AcmeError(f"触发 dns-01 挑战失败: HTTP {status}")
        client.poll(rec["authz_url"], "valid", timeout=timeout, interval=poll_interval)

    crt_path, key_path = certs.cert_paths(name)
    csr_der = csr_factory(state["domains"], key_path)
    client.finalize({"finalize": state["finalize"]}, csr_der)
    order = client.poll(state.get("order_url") or state["finalize"], "valid", timeout=timeout, interval=poll_interval)
    cert_url = order.get("certificate")
    if not cert_url:
        raise AcmeError("ACME 订单未返回证书地址")
    pem = client.download_certificate(cert_url)
    result = _write_cert_and_meta(name, pem, state["domains"], "", state.get("email", ""),
                                  state.get("directory") or default_directory(), "dns-01")
    path.unlink(missing_ok=True)
    return result


def list_pending() -> list[dict[str, Any]]:
    items = []
    for p in sorted(acme_dir().glob("pending-*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            data["name"] = data.get("name") or p.stem.replace("pending-", "")
            items.append(data)
        except (OSError, ValueError):
            continue
    return items


def load_meta(name: str) -> dict[str, Any] | None:
    try:
        return json.loads(meta_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def list_meta() -> list[dict[str, Any]]:
    base = acme_dir()
    items = []
    for p in sorted(base.glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            data.setdefault("name", p.stem)
            items.append(data)
        except (OSError, ValueError):
            continue
    return items


def renew_due(days: int = RENEW_DAYS) -> list[str]:
    from . import certs

    due = []
    for meta in list_meta():
        name = meta.get("name")
        try:
            info = certs.get_cert(name)
        except Exception:
            due.append(name)
            continue
        if (info.get("days_left") or -1) <= days:
            due.append(name)
    return due


def renew_all(force: bool = False, days: int = RENEW_DAYS) -> list[dict[str, Any]]:
    """续期所有到期（或 force）的 ACME 证书；返回每条结果。"""
    names = [m["name"] for m in list_meta()] if force else renew_due(days)
    results = []
    for name in names:
        meta = load_meta(name) or {}
        try:
            challenge = (meta.get("challenge") or "http-01").strip().lower()
            if challenge == "dns-01":
                # DNS-01 续期需要全局 hook（环境变量 PANEL_ACME_DNS_HOOK）或手动两步；否则跳过并说明原因
                hook = (os.getenv("PANEL_ACME_DNS_HOOK") or "").strip()
                if not hook:
                    results.append({"name": name, "status": "skipped",
                                    "error": "DNS-01 证书需要 PANEL_ACME_DNS_HOOK 或手动 prepare/complete 续期"})
                    continue
                res = issue_certificate(
                    name, meta.get("domains") or [], "",
                    email=meta.get("email") or "", directory=meta.get("directory") or None,
                    challenge="dns-01", dns_hook=hook,
                )
            else:
                res = issue_certificate(
                    name, meta.get("domains") or [], meta.get("webroot") or "",
                    email=meta.get("email") or "", directory=meta.get("directory") or None,
                )
            results.append({"name": name, "status": "renewed", "days_left": res["cert"].get("days_left")})
        except Exception as exc:  # 失败记录但不影响其它证书
            meta["last_error"] = str(exc)[:500]
            meta["last_attempt"] = time.time()
            try:
                meta_path(name).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
            results.append({"name": name, "status": "failed", "error": str(exc)[:300]})
    return results
