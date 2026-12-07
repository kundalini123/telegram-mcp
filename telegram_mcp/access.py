"""Grant-bound media and one-time operator confirmations."""

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import html
import json
import logging
import mimetypes
import re
import secrets
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import AudioContent, ImageContent, TextContent

from .oauth import BROWSER_COOKIE, form, page

_ID = re.compile(r"[a-zA-Z0-9_-]{32}")
MAX_BYTES = 250 * 1024 * 1024
_PREVIEW_BYTES = 256 * 1024
_MEDIA_TTL = 3600
_APPROVAL_TTL = 600
_LOG = logging.getLogger(__name__)


def bearer(value):
    if not value or len(value) > 1024:
        return None
    scheme, _, token = value.partition(" ")
    return token if scheme.lower() == "bearer" and token.isascii() and token else None


def _signature(tool, args):
    payload = json.dumps([tool, args], sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()


def _display(args):
    return {key: value for key, value in args.items()
            if key not in {"confirmation", "confirmation_code"}}


def _friendly_name(name, fallback):
    if not isinstance(name, str):
        return fallback
    name = re.sub(r"[\x00-\x1f\x7f]", "", name.replace("\\", "/").split("/")[-1]).strip(". ")
    return name[:180] or fallback


class Access:
    def __init__(self, oauth, state_dir: Path):
        self.oauth = oauth
        self.root = state_dir / "media"
        self.root.mkdir(mode=0o700, parents=False, exist_ok=True)
        with oauth.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS mcp_media (
                    id TEXT PRIMARY KEY, grant_id TEXT NOT NULL, expires REAL NOT NULL,
                    name TEXT, mime TEXT, size INTEGER
                );
                CREATE TABLE IF NOT EXISTS mcp_approvals (
                    id TEXT PRIMARY KEY, grant_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    operation TEXT NOT NULL, display TEXT NOT NULL, expires REAL NOT NULL,
                    status TEXT NOT NULL
                );
            """)
        self.router = self._routes()

    def prune(self):
        now = time.time()
        with self.oauth.db() as db:
            db.execute("BEGIN IMMEDIATE")
            expired = db.execute(
                "DELETE FROM mcp_media WHERE expires<=? RETURNING id", (now,)
            ).fetchall()
            db.execute("DELETE FROM mcp_approvals WHERE expires<=?", (now,))
        for row in expired:
            (self.root / row["id"]).unlink(missing_ok=True)

    @contextmanager
    def store_media(self, grant_id):
        self.prune()
        file_id = secrets.token_urlsafe(24)
        destination = self.root / file_id
        with self.oauth.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT count(*) FROM mcp_media").fetchone()[0] >= 8:
                raise ToolError("Telegram media storage is full. Try again after files expire.")
            db.execute("INSERT INTO mcp_media(id, grant_id, expires) VALUES(?,?,?)",
                       (file_id, grant_id, time.time() + _MEDIA_TTL))
        try:
            yield file_id, destination
        except BaseException:
            destination.unlink(missing_ok=True)
            with self.oauth.db() as db:
                db.execute("DELETE FROM mcp_media WHERE id=?", (file_id,))
            raise

    def publish(self, file_id, path, metadata):
        if path.is_symlink() or not path.is_file():
            raise ToolError("Telegram did not return a media file.")
        size = path.stat().st_size
        if not 0 < size <= MAX_BYTES:
            raise ToolError("Telegram media exceeded the size limit or was empty.")
        name = _friendly_name(metadata.get("filename", metadata.get("name")), "telegram-file")
        mime = metadata.get("mime_type") or mimetypes.guess_type(name)[0] or "application/octet-stream"
        if not isinstance(mime, str) or not re.fullmatch(r"[a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+", mime):
            mime = "application/octet-stream"
        with self.oauth.db() as db:
            db.execute("UPDATE mcp_media SET name=?,mime=?,size=? WHERE id=?", (name, mime, size, file_id))
        url = f"{self.oauth.base}/media/{file_id}"
        details = {"filename": name, "mime_type": mime, "size": size, "download_url": url,
                   "expires_in_seconds": _MEDIA_TTL,
                   "file_kind": metadata.get("file_kind"), "telegram_media": metadata.get("telegram_media")}
        blocks = [TextContent(type="text", text=json.dumps(details, ensure_ascii=False))]
        if size <= _PREVIEW_BYTES:
            import base64
            head = path.read_bytes()
            if (mime == "image/jpeg" and head.startswith(b"\xff\xd8\xff")
                or mime == "image/png" and head.startswith(b"\x89PNG\r\n\x1a\n")
                or mime == "image/webp" and head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
                blocks.append(ImageContent(type="image", data=base64.b64encode(head).decode(), mimeType=mime))
            if (mime in {"audio/ogg", "application/ogg"} and head.startswith(b"OggS")
                or mime in {"audio/wav", "audio/x-wav"} and head[:4] == b"RIFF" and head[8:12] == b"WAVE"):
                blocks.append(AudioContent(type="audio", data=base64.b64encode(head).decode(), mimeType=mime))
        return blocks

    def confirm(self, grant_id, tool, args, confirmation):
        signature = _signature(tool, args)
        if confirmation not in (None, ""):
            if not isinstance(confirmation, str) or not _ID.fullmatch(confirmation):
                raise ToolError("Invalid Telegram confirmation ID.")
            with self.oauth.db() as db:
                claim = db.execute(
                    "UPDATE mcp_approvals SET status='used',display='{}' "
                    "WHERE id=? AND grant_id=? AND fingerprint=? AND status='approved' AND expires>?",
                    (confirmation, grant_id, signature, time.time()),
                )
                if claim.rowcount:
                    return
            raise ToolError("Telegram confirmation was not approved, expired, already used, or the arguments changed.")
        approval_id = secrets.token_urlsafe(24)
        display = json.dumps(_display(args), ensure_ascii=False, indent=2)
        self.prune()
        with self.oauth.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT count(*) FROM mcp_approvals WHERE grant_id=?", (grant_id,)).fetchone()[0] >= 20:
                raise ToolError("Too many pending Telegram confirmations.")
            db.execute("INSERT INTO mcp_approvals VALUES(?,?,?,?,?,?,'pending')",
                       (approval_id, grant_id, signature, tool, display, time.time() + _APPROVAL_TTL))
        raise ToolError(
            f"Owner confirmation is required. Open {self.oauth.base}/confirm/{approval_id}. "
            f"After approval, call the same tool with the same arguments and confirmation={approval_id}."
        )

    def _browser(self, request, *, allow_bearer=False):
        grant = None
        if allow_bearer and (token := bearer(request.headers.get("authorization"))):
            grant = self.oauth.authenticate(token)
        return grant or self.oauth.authenticate_browser(request.cookies.get(BROWSER_COOKIE))

    def _routes(self):
        routes = APIRouter()

        @routes.get("/media/{file_id}")
        def get_media(file_id: str, request: Request):
            grant = self._browser(request, allow_bearer=True)
            if not grant or "telegram:media" not in grant["scope"].split():
                raise HTTPException(401, "Открой ссылку в браузере, где подтверждал доступ к Telegram MCP.")
            if not _ID.fullmatch(file_id):
                raise HTTPException(404)
            with self.oauth.db() as db:
                row = db.execute(
                    "SELECT name FROM mcp_media WHERE id=? AND grant_id=? AND expires>? AND size IS NOT NULL",
                    (file_id, grant["id"], time.time()),
                ).fetchone()
            path = self.root / file_id
            if not row or not path.is_file() or path.is_symlink():
                raise HTTPException(404)
            return FileResponse(path, filename=row["name"], media_type="application/octet-stream",
                                headers={"Cache-Control": "private, no-store",
                                         "X-Content-Type-Options": "nosniff"})

        def get_approval(approval_id, request):
            grant = self._browser(request)
            if not grant:
                raise HTTPException(401, "Открой ссылку в браузере, где подтверждал доступ к Telegram MCP.")
            if not _ID.fullmatch(approval_id):
                raise HTTPException(404)
            with self.oauth.db() as db:
                row = db.execute(
                    "SELECT * FROM mcp_approvals WHERE id=? AND grant_id=? AND expires>? AND status='pending'",
                    (approval_id, grant["id"], time.time()),
                ).fetchone()
            if not row:
                raise HTTPException(404)
            return row

        @routes.get("/confirm/{approval_id}")
        def get_confirmation(approval_id: str, request: Request):
            row = get_approval(approval_id, request)
            return page(
                "<h2>Подтверждение действия</h2><p>" + html.escape(row["operation"])
                + "</p><pre>" + html.escape(row["display"])
                + "</pre><form method='post'><button name='decision' value='approve'>Подтвердить</button> "
                "<button name='decision' value='deny'>Отклонить</button></form>"
            )

        @routes.post("/confirm/{approval_id}")
        async def post_confirmation(approval_id: str, request: Request):
            if request.headers.get("origin") != self.oauth.base:
                raise HTTPException(403)
            row = get_approval(approval_id, request)
            decision = (await form(request)).get("decision")
            if decision not in {"approve", "deny"}:
                raise HTTPException(400)
            status = "approved" if decision == "approve" else "denied"
            with self.oauth.db() as db:
                update = db.execute(
                    "UPDATE mcp_approvals SET status=?,display='{}' "
                    "WHERE id=? AND grant_id=? AND status='pending' AND expires>?",
                    (status, approval_id, row["grant_id"], time.time()),
                )
                if not update.rowcount:
                    raise HTTPException(404)
            if status == "approved":
                return page("<p>Действие подтверждено. Вернись в чат и попроси выполнить его.</p>")
            return page("<p>Действие отклонено.</p>")

        return routes


def audit(tool, target, result):
    if isinstance(target, dict):
        target = {key: value for key, value in target.items()
                  if key in {"peer", "target", "user", "user_id", "message_id", "topic_id", "folder_id"}}
    elif not isinstance(target, (int, type(None))):
        target = None
    _LOG.info("telegram_mcp action=%s target=%s result=%s", tool, target, result)
