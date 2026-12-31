# syntax=docker/dockerfile:1
# Server Panel 容器镜像：零第三方 Python 依赖，默认监听 0.0.0.0:8787，数据在 /data。
FROM python:3.12-slim

LABEL panel.version="1.4.0" \
      org.opencontainers.image.title="Server Panel" \
      org.opencontainers.image.description="Zero-dependency self-hosted server management panel"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PANEL_HOST=0.0.0.0 \
    PANEL_PORT=8787 \
    PANEL_DATA_DIR=/data \
    PANEL_FILE_ROOT=/data/fs-root \
    PANEL_BACKUP_DIR=/data/backups

WORKDIR /app
COPY . /app

RUN groupadd --system --gid 10001 panel \
 && useradd --system --uid 10001 --gid panel --home-dir /data --shell /usr/sbin/nologin panel \
 && mkdir -p /data/fs-root /data/backups \
 && chown -R panel:panel /data /app \
 && find /app -name '__pycache__' -type d -prune -exec rm -rf {} +

USER panel
VOLUME ["/data"]
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8787/api/health', timeout=4).status == 200 else 1)"]

CMD ["python", "run.py"]
