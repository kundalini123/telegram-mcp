"""Server-side settings. MCP clients cannot select a CLI or account."""

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
import json
import os


@dataclass(frozen=True)
class Settings:
    base_url: str
    state_dir: Path
    binary: Path
    gotd_config: Path
    static_clients: dict[str, list[str]]
    stage: int = 0

    @classmethod
    def from_env(cls) -> "Settings":
        base = os.environ.get("TELEGRAM_MCP_BASE_URL", "")
        origin = urlsplit(base)
        if (
            origin.scheme != "https"
            or not origin.hostname
            or origin.username
            or origin.password
            or origin.path
            or origin.query
            or origin.fragment
        ):
            raise ValueError("TELEGRAM_MCP_BASE_URL must be an HTTPS origin")
        state = Path(os.environ.get("TELEGRAM_MCP_STATE", "/var/lib/telegram-mcp"))
        binary = Path(os.environ.get("TELEGRAM_MCP_TG", "/opt/telegram-mcp/bin/tg"))
        config = Path(os.environ.get(
            "TELEGRAM_MCP_TG_CONFIG", str(state / "gotd" / "gotd.cli.yaml")
        ))
        if not all(path.is_absolute() for path in (state, binary, config)):
            raise ValueError("Telegram MCP paths must be absolute")
        static_clients = json.loads(os.environ.get("TELEGRAM_MCP_STATIC_CLIENTS") or "{}")
        if not isinstance(static_clients, dict) or any(
            not isinstance(client_id, str)
            or not isinstance(uris, list)
            or not uris
            or not all(isinstance(uri, str) for uri in uris)
            for client_id, uris in static_clients.items()
        ):
            raise ValueError("TELEGRAM_MCP_STATIC_CLIENTS must map client IDs to redirect URLs")
        stage = int(os.environ.get("TELEGRAM_MCP_STAGE", "0"))
        if stage not in (0, 1, 2, 3):
            raise ValueError("TELEGRAM_MCP_STAGE must be 0, 1, 2, or 3")
        return cls(base, state, binary, config, static_clients, stage)
