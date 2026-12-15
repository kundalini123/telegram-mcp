FROM python:3.12-slim AS gotd
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl gzip \
    && rm -rf /var/lib/apt/lists/*
COPY cli/install.sh cli/checksums.txt /build/cli/
RUN sh /build/cli/install.sh /usr/local/bin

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
COPY --from=gotd /usr/local/bin/tg /usr/local/bin/tg-upstream /opt/telegram-mcp/bin/
RUN ffprobe -version >/dev/null && /opt/telegram-mcp/bin/tg upload --help | grep -q ffprobe \
    && /opt/telegram-mcp/bin/tg-upstream --help >/dev/null
COPY --from=build /opt/telegram-mcp/.venv /opt/telegram-mcp/.venv
COPY deploy/transcribe /opt/telegram-mcp/transcribe
ENV PATH="/opt/telegram-mcp/.venv/bin:$PATH" HOME="/var/lib/telegram-mcp" \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
CMD ["uvicorn", "telegram_mcp.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers", "--limit-concurrency", "32"]
