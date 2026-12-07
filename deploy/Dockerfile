FROM python:3.12-slim AS gotd
ARG TARGETARCH
RUN set -eu; \
    apt-get update; apt-get install -y --no-install-recommends ca-certificates curl; \
    version=0.11.0; filename="tg_${version}_linux_${TARGETARCH}.tar.gz"; \
    cd /tmp; url="https://github.com/gotd/cli/releases/download/v${version}"; \
    curl --fail --silent --show-error --location --retry 2 --max-time 60 "$url/$filename" -o "$filename"; \
    curl --fail --silent --show-error --location --retry 2 --max-time 60 "$url/checksums.txt" -o checksums.txt; \
    awk -v filename="$filename" '$2 == filename {print; found=1} END {if (!found) exit 1}' checksums.txt > gotd.sha256; \
    sha256sum -c gotd.sha256; \
    tar -xzf "$filename" tg; install -m 755 tg /usr/local/bin/tg

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.9.29 /uv /usr/local/bin/uv
WORKDIR /opt/telegram-mcp
COPY pyproject.toml uv.lock ./
COPY telegram_mcp ./telegram_mcp
RUN uv sync --locked --no-dev --no-editable

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl ffmpeg \
    && rm -rf /var/lib/apt/lists/*
RUN groupadd -g 10001 telegram-mcp && useradd --no-create-home -u 10001 -g 10001 telegram-mcp \
    && install -o 10001 -g 10001 -m 0700 -d /var/lib/telegram-mcp /var/lib/telegram-mcp/gotd
COPY --from=gotd /usr/local/bin/tg /opt/telegram-mcp/bin/tg
COPY --from=build /opt/telegram-mcp/.venv /opt/telegram-mcp/.venv
COPY deploy/transcribe /opt/telegram-mcp/transcribe
ENV PATH="/opt/telegram-mcp/.venv/bin:$PATH" HOME="/var/lib/telegram-mcp" \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
CMD ["uvicorn", "telegram_mcp.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers", "--limit-concurrency", "32"]
