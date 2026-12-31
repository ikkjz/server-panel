from __future__ import annotations

import difflib
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from .config import BACKUP_DIR, NGINX_ROOT
from .services import nginx_installed, nginx_test
from .system_commands import CommandError

NAME_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
BACKUP_RE = re.compile(r'^(.+)\.[0-9]{8}-[0-9]{6}(?:\.[a-z]+)?\.conf$')
UPSTREAM_RE = re.compile(r'^[A-Za-z0-9_.-]+(?::[0-9]{1,5})?$')
DOMAIN_RE = re.compile(r'^[A-Za-z0-9_.*-]+(?:\s+[A-Za-z0-9_.*-]+)*$')
CACHE_EXT = 'js|css|png|jpg|jpeg|gif|svg|webp|ico|woff2?'


def _available_dir() -> Path:
    p = NGINX_ROOT / 'sites-available'
    p.mkdir(parents=True, exist_ok=True)
    return p


def site_path(name: str) -> Path:
    if not NAME_RE.match(name or ''):
        raise ValueError('非法站点名')
    return _available_dir() / name


def config_backup_dir() -> Path:
    p = BACKUP_DIR / 'nginx'
    p.mkdir(parents=True, exist_ok=True)
    return p


def backup_current(name: str, reason: str = 'save') -> dict[str, Any] | None:
    src = site_path(name)
    if not src.is_file():
        return None
    stamp = time.strftime('%Y%m%d-%H%M%S')
    suffix = f'.{stamp}.{reason}.conf' if reason != 'save' else f'.{stamp}.conf'
    target = config_backup_dir() / f'{name}{suffix}'
    shutil.copy2(src, target)
    return {'filename': target.name, 'path': str(target), 'size': target.stat().st_size, 'created_at': target.stat().st_mtime}


def list_backups(name: str) -> list[dict[str, Any]]:
    if not NAME_RE.match(name or ''):
        raise ValueError('非法站点名')
    items = []
    for p in sorted(config_backup_dir().glob(f'{name}.*.conf'), reverse=True):
        items.append({'filename': p.name, 'size': p.stat().st_size, 'created_at': p.stat().st_mtime})
    return items


def diff_config(old: str, new: str) -> str:
    return '\n'.join(difflib.unified_diff(
        old.splitlines(), new.splitlines(), fromfile='current', tofile='proposed', lineterm=''
    ))


def _validate_if_installed() -> dict[str, Any]:
    if os.getenv('PANEL_NGINX_VALIDATE', '1') != '1' or not nginx_installed():
        return {'validated': False, 'reason': 'nginx 未安装或已禁用自动校验；当前仅写入本地配置文件'}
    result = nginx_test()
    if result['code'] != 0:
        raise CommandError('nginx -t 失败', result['code'], result.get('stdout', ''), result.get('stderr', ''))
    return {'validated': True, 'result': result}


def save_config(name: str, content: str) -> dict[str, Any]:
    if not isinstance(content, str) or not content.strip():
        raise ValueError('配置内容不能为空')
    if len(content) > 200_000:
        raise ValueError('配置过大')
    path = site_path(name)
    old = path.read_text(encoding='utf-8') if path.exists() else ''
    backup = backup_current(name, 'save')
    tmp = path.with_suffix('.tmp')
    tmp.write_text(content, encoding='utf-8')
    tmp.replace(path)
    try:
        validation = _validate_if_installed()
    except CommandError:
        if backup:
            shutil.copy2(config_backup_dir() / backup['filename'], path)
        else:
            path.unlink(missing_ok=True)
        raise
    return {'name': name, 'path': str(path), 'backup': backup, 'validation': validation, 'size': path.stat().st_size}


def rollback_config(name: str, backup_filename: str) -> dict[str, Any]:
    if not NAME_RE.match(name or ''):
        raise ValueError('非法站点名')
    if not re.match(rf'^{re.escape(name)}\.[A-Za-z0-9_.-]+\.conf$', backup_filename):
        raise ValueError('备份文件名不合法')
    backup_path = config_backup_dir() / backup_filename
    if backup_path.parent != config_backup_dir().resolve() or not backup_path.is_file():
        raise FileNotFoundError('备份不存在')
    path = site_path(name)
    pre = backup_current(name, 'prerollback')
    shutil.copy2(backup_path, path)
    try:
        validation = _validate_if_installed()
    except CommandError:
        if pre:
            shutil.copy2(config_backup_dir() / pre['filename'], path)
        raise
    return {'name': name, 'restored_from': backup_filename, 'pre_rollback': pre, 'validation': validation}


def ensure_rate_limit_zone() -> dict[str, Any]:
    conf_d = NGINX_ROOT / 'conf.d'
    conf_d.mkdir(parents=True, exist_ok=True)
    path = conf_d / '00-panel-rate-limit.conf'
    line = 'limit_req_zone $binary_remote_addr zone=panel_limit:10m rate=10r/s;\n'
    if path.exists() and 'zone=panel_limit' in path.read_text(encoding='utf-8', errors='replace'):
        return {'path': str(path), 'created': False}
    path.write_text(line, encoding='utf-8')
    return {'path': str(path), 'created': True, 'note': '该片段位于 http 上下文；若 Nginx 主配置未 include conf.d，需要手动引入。'}


def _allow_lines(allow_ips: list[str] | None) -> list[str]:
    lines = []
    for raw in allow_ips or []:
        value = str(raw).strip()
        if not value:
            continue
        try:
            import ipaddress

            if "/" in value:
                ipaddress.ip_network(value, strict=False)
            else:
                ipaddress.ip_address(value)
        except ValueError as exc:
            raise ValueError(f"IP 白名单条目无效: {value}") from exc
        lines.append(f"    allow {value};")
    if lines:
        lines.append("    deny all;")
    return lines


def ensure_proxy_cache_zone() -> dict[str, Any]:
    """反代缓存需要 http 上下文的 proxy_cache_path；写入 conf.d 片段（只读环境返回错误信息）。"""
    conf_d = NGINX_ROOT / 'conf.d'
    conf_d.mkdir(parents=True, exist_ok=True)
    path = conf_d / '01-panel-proxy-cache.conf'
    line = ('proxy_cache_path /var/cache/nginx/panel_cache levels=1:2 keys_zone=panel_cache:10m '
            'max_size=200m inactive=60m;\n')
    if path.exists() and 'panel_cache' in path.read_text(encoding='utf-8', errors='replace'):
        return {'path': str(path), 'created': False}
    path.write_text(line, encoding='utf-8')
    return {'path': str(path), 'created': True}


def render_template(
    name: str, domain: str, root: str = '', upstream: str = '',
    cache: bool = True, rate_limit: bool = True, security_headers: bool = True,
    https: bool = False, cert_name: str = '', redirect_https: bool = True,
    allow_ips: list[str] | None = None, site_type: str = 'auto',
    php_version: str = '', proxy_cache: bool = False, gzip: bool = True,
) -> dict[str, Any]:
    """渲染站点配置。

    site_type: auto（有 upstream 即 proxy，否则 static/php）/ static / php / proxy。
    php_version: 例如 8.2 → fastcgi_pass unix:/run/php/php8.2-fpm.sock。
    """
    if not NAME_RE.match(name or ''):
        raise ValueError('非法站点名')
    domain = (domain or '').strip()
    if not domain:
        raise ValueError('请输入域名')
    if not DOMAIN_RE.match(domain):
        raise ValueError('域名包含非法字符；多个域名请用空格分隔')
    if upstream and not UPSTREAM_RE.match(upstream):
        raise ValueError('上游地址格式应为 host:port，例如 127.0.0.1:18082')
    if root and not re.match(r'^(?:[A-Za-z]:)?[/\\][A-Za-z0-9_./\\-]*$', root):
        raise ValueError('网站根目录包含非法字符')
    site_type = (site_type or 'auto').strip().lower()
    if site_type not in {'auto', 'static', 'php', 'proxy'}:
        raise ValueError('站点类型只能是 static / php / proxy')
    if site_type == 'auto':
        site_type = 'proxy' if upstream else ('php' if php_version else 'static')
    if site_type == 'proxy' and not upstream:
        raise ValueError('反向代理站点必须填写上游地址 host:port')
    php_version = (php_version or '').strip()
    if site_type == 'php':
        php_version = php_version or '8.1'
        if not re.match(r'^\d\.\d$', php_version):
            raise ValueError('PHP 版本格式应为 x.y，例如 8.2')
    web_root = root or f'/var/www/{name}'
    crt_path = key_path = ''
    if https:
        from . import certs

        if not cert_name:
            raise ValueError('启用 HTTPS 需要选择一张证书')
        crt, key = certs.cert_paths(cert_name)
        if not crt.is_file() or not key.is_file():
            raise ValueError(f'证书 {cert_name} 不存在，请先生成自签证书或导入证书')
        crt_path, key_path = str(crt), str(key)

    location_lines: list[str] = []
    if site_type == 'proxy':
        proxy_lines = [
            '    location / {',
            f'        proxy_pass http://{upstream};',
            '        proxy_http_version 1.1;',
            '        proxy_set_header Host $host;',
            '        proxy_set_header X-Real-IP $remote_addr;',
            '        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;',
            '        proxy_set_header X-Forwarded-Proto $scheme;',
            '        proxy_set_header Upgrade $http_upgrade;',
            '        proxy_set_header Connection "upgrade";',
            '        proxy_read_timeout 60s;',
        ]
        if proxy_cache:
            proxy_lines.extend([
                '        proxy_cache panel_cache;',
                '        proxy_cache_valid 200 302 10m;',
                '        proxy_cache_valid 404 1m;',
                '        proxy_cache_use_stale error timeout updating http_500 http_502 http_503 http_504;',
                '        add_header X-Cache-Status $upstream_cache_status;',
            ])
        proxy_lines.append('    }')
        location_lines.extend(proxy_lines)
    elif site_type == 'php':
        location_lines.extend([
            '    location / {',
            '        try_files $uri $uri/ /index.php?$query_string;',
            '    }',
            '    location ~ \\.php$ {',
            '        try_files $uri =404;',
            '        fastcgi_pass unix:/run/php/php' + php_version + '-fpm.sock;',
            '        fastcgi_index index.php;',
            '        fastcgi_param SCRIPT_FILENAME $document_root$fastcgi_script_name;',
            '        include fastcgi_params;',
            '        fastcgi_read_timeout 60s;',
            '    }',
        ])
    else:
        location_lines.extend([
            '    location / {',
            '        try_files $uri $uri/ =404;',
            '    }',
        ])
    if cache:
        cache_line = '    location ~* ' + chr(92) + '.(' + CACHE_EXT + ')$ {'
        location_lines.extend([
            '',
            cache_line,
            '        expires 30d;',
            '        add_header Cache-Control "public, immutable";',
            '        try_files $uri =404;',
            '    }',
        ])

    def _server_core(listen_line: str) -> list[str]:
        lines = [
            'server {',
            f'    {listen_line}',
            f'    server_name {domain};',
        ]
        if https and listen_line.startswith('listen 443'):
            lines.extend([
                f'    ssl_certificate {crt_path};',
                f'    ssl_certificate_key {key_path};',
                '    ssl_protocols TLSv1.2 TLSv1.3;',
                '    ssl_prefer_server_ciphers off;',
                '    ssl_session_cache shared:SSL:10m;',
                '    ssl_session_timeout 10m;',
            ])
        lines.extend(_allow_lines(allow_ips))
        lines.extend([
            f'    root {web_root};',
            '    index index.html index.htm' + (' index.php' if site_type == 'php' else '') + ';',
            '    client_max_body_size 100m;',
        ])
        if gzip:
            lines.extend([
                '    gzip on;',
                '    gzip_min_length 1024;',
                '    gzip_types text/plain text/css application/json application/javascript '
                'text/xml application/xml image/svg+xml;',
            ])
        if security_headers:
            lines.extend([
                '    add_header X-Frame-Options "SAMEORIGIN" always;',
                '    add_header X-Content-Type-Options "nosniff" always;',
                '    add_header Referrer-Policy "strict-origin-when-cross-origin" always;',
            ])
            if https and listen_line.startswith('listen 443'):
                lines.append('    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;')
        if rate_limit:
            lines.append('    limit_req zone=panel_limit burst=20 nodelay;')
        lines.extend(location_lines)
        lines.append('}')
        return lines

    config_lines: list[str] = []
    if https:
        if redirect_https:
            config_lines.extend([
                'server {',
                '    listen 80;',
                f'    server_name {domain};',
                '    return 301 https://$host$request_uri;',
                '}',
                '',
            ])
        config_lines.extend(_server_core('listen 443 ssl http2;'))
    else:
        config_lines.extend(_server_core('listen 80;'))
    http_snippet = 'limit_req_zone $binary_remote_addr zone=panel_limit:10m rate=10r/s;\n' if rate_limit else ''
    rate_zone: dict[str, Any] | None = None
    if rate_limit:
        # 模板引用了 zone=panel_limit，必须确保 http 上下文有对应定义，否则真实 nginx -t 会报
        # “zero size shared memory zone”。之前只有 /api/sites/save 会补写，直接调用 render_template 的路径会漏。
        # 只读环境（如 CI 里以普通用户跑单测、/etc/nginx 不可写）不因此失败，只在结果里带上原因。
        try:
            rate_zone = ensure_rate_limit_zone()
        except OSError as exc:
            rate_zone = {'error': str(exc), 'path': str(NGINX_ROOT / 'conf.d' / '00-panel-rate-limit.conf')}
    cache_zone: dict[str, Any] | None = None
    if proxy_cache and site_type == 'proxy':
        try:
            cache_zone = ensure_proxy_cache_zone()
        except OSError as exc:
            cache_zone = {'error': str(exc), 'path': str(NGINX_ROOT / 'conf.d' / '01-panel-proxy-cache.conf')}
    return {
        'config': '\n'.join(config_lines) + '\n',
        'http_snippet': http_snippet,
        'rate_zone': rate_zone,
        'rate_zone_path': str(NGINX_ROOT / 'conf.d' / '00-panel-rate-limit.conf'),
        'cache_zone': cache_zone,
        'site_type': site_type,
        'php_version': php_version if site_type == 'php' else '',
        'https': bool(https),
        'cert_name': cert_name if https else '',
        'cert_path': crt_path,
        'key_path': key_path,
    }
