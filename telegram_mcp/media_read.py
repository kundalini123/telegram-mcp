"""Retrieve a message's photo or document through the stock Telegram CLI."""

from pathlib import Path

from .access import MAX_BYTES


def identify(path: Path) -> tuple[str, str, str]:
    """Identify the downloaded container, which cannot reveal Telegram voice or round flags."""
    with path.open("rb") as media:
        head = media.read(4096)
    if head.startswith(b"\xff\xd8\xff"):
        return "image", "image/jpeg", "jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image", "image/png", "png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image", "image/gif", "gif"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image", "image/webp", "webp"
    if head.startswith(b"OggS"):
        if b"OpusHead" in head or b"vorbis" in head:
            return "audio", "audio/ogg", "ogg"
        return "file", "application/ogg", "ogg"
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "audio", "audio/wav", "wav"
    if head.startswith(b"fLaC"):
        return "audio", "audio/flac", "flac"
    if head.startswith(b"ID3"):
        return "audio", "audio/mpeg", "mp3"
    if head[4:8] == b"ftyp":
        if head[8:12] in {b"M4A ", b"M4B "}:
            return "audio", "audio/mp4", "m4a"
        return "media", "video/mp4", "mp4"
    if head.startswith(b"%PDF-"):
        return "file", "application/pdf", "pdf"
    return "file", "application/octet-stream", "bin"


def register_media_read(mcp, runner, access, require_scope, grant_id):
    @mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True})
    def telegram_get_message(peer: str, message_id: int) -> dict:
        """Look up a message in one chat. A stock-CLI document may be audio or video."""
        require_scope("telegram:read")
        return runner.get_message(peer, message_id)

    @mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True})
    def telegram_download_attachment(peer: str, message_id: int):
        """Get the original attachment. Identifies the file format, including audio and video containers."""
        require_scope("telegram:media")
        with access.store_media(grant_id()) as (file_id, path):
            metadata = runner.download_message(peer, message_id, path, max_bytes=MAX_BYTES)
            kind, mime, extension = identify(path)
            return access.publish(file_id, path, {
                **metadata,
                "filename": f"telegram-{message_id}.{extension}",
                "mime_type": mime,
                "file_kind": kind,
            })
