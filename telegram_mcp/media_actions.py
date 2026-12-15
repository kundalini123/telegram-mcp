"""Controlled file uploads and explicitly requested transcription jobs."""
from __future__ import annotations

import hashlib
import ipaddress
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Literal
from typing_extensions import NotRequired, TypedDict
from urllib.parse import urlsplit

from .tools import GotdError, _number, _peer

MAX_FILE = 250 * 1024 * 1024
HOSTS = ("oaidalleapiprodscus.blob.core.windows.net", "files.oaiusercontent.com", "files.openai.com")


class ChatFile(TypedDict):
    download_url: str
    file_id: str
    mime_type: NotRequired[str]
    file_name: NotRequired[str]


def _download_input(item: ChatFile, destination: Path, max_bytes: int = MAX_FILE) -> None:
    """Fetch only OpenAI file hosts, with DNS pinned and redirects disabled."""
    url = item.get("download_url", "")
    parts = urlsplit(url)
    host = parts.hostname or ""
    allowed_host = host in HOSTS
    if (parts.scheme != "https" or not allowed_host or parts.username or parts.password
            or parts.port not in (None, 443) or parts.fragment or not item.get("file_id")):
        raise ValueError("Unsupported file source")
    try:
        addresses = {entry[4][0] for entry in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
        if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
            raise ValueError("File source did not resolve to public addresses")
        address = sorted(addresses)[0]
        pin = f"{host}:443:{'[' + address + ']' if ':' in address else address}"
        result = subprocess.run(
            ["curl", "--fail", "--silent", "--show-error", "--proto", "=https", "--noproxy", "*",
             "--resolve", pin, "--max-time", "300", "--max-filesize", str(max_bytes),
             "--output", str(destination), "--write-out", "%{http_code}", "--", url],
            capture_output=True, timeout=310, check=False,
        )
        if result.returncode or result.stdout != b"200" or not 0 < destination.stat().st_size <= max_bytes:
            raise ValueError("File download failed or exceeded the size limit")
    except (OSError, subprocess.TimeoutExpired, socket.gaierror):
        raise ValueError("File download failed") from None


def _file_name(item: ChatFile) -> str:
    name = item.get("file_name") or "attachment"
    if not isinstance(name, str) or not re.fullmatch(r"[^/\\\x00-\x1f]{1,150}", name) or name in {".", ".."}:
        raise ValueError("Invalid filename")
    return name


def register_media_actions(mcp: Any, runner: Any, require_scope: Callable[[str], None],
                           download_message: Callable, state_dir: Path,
                           owner_peer: str = "me") -> None:
    _peer(owner_peer)
    file_meta = {"openai/fileParams": ["file"]}

    @mcp.tool(meta=file_meta, annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False})
    def telegram_send_file(file: ChatFile, kind: Literal["photo", "document", "video", "voice", "audio"],
                           peer: str = "owner", caption: str = "") -> Any:
        """Send a ChatGPT file to Telegram. Owner is the user's personal account.
        Use kind="video" for in-chat playback with original proportions. Use "document"
        for an explicit file attachment. Photos are sent as files unless in an album.
        """
        require_scope("telegram:compose")
        target = _peer(owner_peer if peer == "owner" else peer)
        if len(caption) > 1024 or "\x00" in caption:
            raise ValueError("Invalid caption")
        filename = _file_name(file)
        with tempfile.TemporaryDirectory(prefix="upload-", dir=state_dir) as directory:
            path = Path(directory) / filename
            _download_input(file, path)
            args = ["upload", "--peer", target, "--type", "file" if kind in ("document", "photo") else kind, "--filename", filename]
            if caption:
                args += ["--message", caption]
            try:
                return runner._run(args + ["--", str(path)], timeout=180)
            except GotdError:
                raise GotdError("Upload result unknown. Check chat history before retrying.") from None

    @mcp.tool(meta={"openai/fileParams": ["files"]}, annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False})
    def telegram_send_album(files: list[ChatFile], peer: str = "owner", caption: str = "") -> Any:
        """Send two to ten supplied files as a Telegram album."""
        require_scope("telegram:compose")
        target = _peer(owner_peer if peer == "owner" else peer)
        if not 2 <= len(files) <= 10 or len(caption) > 1024 or "\x00" in caption:
            raise ValueError("Invalid album or caption")
        with tempfile.TemporaryDirectory(prefix="album-", dir=state_dir) as directory:
            paths = []
            remaining = MAX_FILE
            for index, item in enumerate(files):
                name = _file_name(item)
                path = Path(directory) / f"{index}-{name}"
                if remaining <= 0:
                    raise ValueError("The album exceeded the total upload size limit")
                _download_input(item, path, remaining)
                remaining -= path.stat().st_size
                paths.append(str(path))
            args = ["album", "--peer", target]
            if caption:
                args += ["--caption", caption]
            try:
                return runner._run(args + ["--", *paths], timeout=180)
            except GotdError:
                raise GotdError("Album result unknown. Check chat history before retrying.") from None


def register_transcription(mcp: Any, require_scope: Callable[[str], None], download_message: Callable,
                           state_dir: Path, *, grant_id: Callable[[], str]) -> None:
    jobs: dict[str, dict] = {}
    lock = threading.Lock()

    def worker(job_id: str, peer: str, message_id: int, diarize: bool, language: str) -> None:
        try:
            with tempfile.TemporaryDirectory(prefix="transcribe-", dir=state_dir) as directory:
                work = Path(directory)
                source = work / "source"
                download_message(peer, message_id, source, max_bytes=MAX_FILE)
                audio = work / "audio.mp3"
                parts = work / "part-%04d.mp3"
                conversion = [
                    "ffmpeg", "-nostdin", "-v", "error",
                    "-protocol_whitelist", "file,pipe",
                    "-format_whitelist", "ogg,mp3,mov,matroska,wav,flac,aac",
                    "-i", str(source), "-map", "0:a:0", "-vn",
                    "-ac", "1", "-ar", "16000", "-b:a", "48k",
                ]
                conversion += ([str(audio)] if diarize else [
                    "-f", "segment", "-segment_time", "900", str(parts),
                ])
                subprocess.run(conversion, check=True, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=900,
                               env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
                script_dir = Path(os.environ.get(
                    "TELEGRAM_MCP_TRANSCRIBE_SCRIPTS", "/opt/telegram-mcp/transcribe"
                ))
                provider_env = {key: os.environ[key] for key in (
                    "PATH", "LANG", "SSL_CERT_FILE", "OPENAI_API_KEY", "POLZA_API_KEY",
                    "POLZA_AI_API_KEY",
                ) if key in os.environ}
                provider_env.update(HOME=str(work), TMPDIR=str(work))
                language_args = ["--language", language] if language else []

                def run_provider(args):
                    subprocess.run(args + language_args, check=True, cwd=work, env=provider_env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1200)

                if diarize:
                    final = work / "final"
                    run_provider(["python3", str(script_dir / "transcribe_polza_conversation.py"),
                                  "--input", str(audio), "--seconds", "0",
                                  "--output-dir", str(work / "detailed"), "--final-output-dir", str(final)])
                    candidates = list(final.glob("*.full.final.txt"))
                    if len(candidates) != 1:
                        raise RuntimeError("Transcription result unavailable")
                    text = candidates[0].read_text(encoding="utf-8")
                else:
                    chunks = sorted(work.glob("part-*.mp3"))
                    if not chunks or len(chunks) > 16 or any(
                        chunk.stat().st_size >= 25_000_000 for chunk in chunks
                    ):
                        raise RuntimeError("Audio is too long or exceeds the transcription limit")
                    texts = []
                    for index, chunk in enumerate(chunks):
                        output = work / f"transcript-{index}.txt"
                        run_provider(["python3", str(script_dir / "transcribe_diarize.py"), str(chunk),
                                      "--model", "gpt-transcribe", "--response-format", "text",
                                      "--out", str(output)])
                        texts.append(output.read_text(encoding="utf-8").strip())
                    text = "\n\n".join(texts)
                if len(text) > 2_000_000:
                    raise RuntimeError("Transcription result exceeded limit")
                with lock:
                    jobs[job_id].update(status="complete", text=text)
        except Exception:
            with lock:
                jobs[job_id].update(status="failed", error="Transcription failed or is not configured")

    @mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False})
    def telegram_transcribe(peer: str, message_id: int, diarize: bool = False, language: str = "") -> dict:
        """Transcribe a Telegram voice or video on explicit request; audio is sent to OpenAI or Polza."""
        require_scope("telegram:transcribe")
        if diarize:
            configured = os.getenv("POLZA_API_KEY") or os.getenv("POLZA_AI_API_KEY")
            provider = "Polza"
        else:
            configured = os.getenv("OPENAI_API_KEY")
            provider = "OpenAI"
        if not configured:
            raise ValueError(f"{provider} transcription is not configured on the server")
        owner = grant_id()
        if not isinstance(owner, str) or not owner:
            raise ValueError("Grant identity unavailable")
        _peer(peer)
        _number(message_id, "message_id", 1, 2_147_483_647)
        if language and not re.fullmatch(r"[a-z]{2,3}", language):
            raise ValueError("language must be a lowercase ISO code")
        with lock:
            now = time.time()
            for key in list(jobs):
                if now - jobs[key]["created"] > 86400 and jobs[key]["status"] != "running":
                    del jobs[key]
            if len(jobs) >= 100:
                finished = sorted((v["created"], k) for k, v in jobs.items() if v["status"] != "running")
                if finished:
                    del jobs[finished[0][1]]
            if sum(j["status"] == "running" for j in jobs.values()) >= 2:
                raise RuntimeError("Too many transcription jobs")
            job_id = secrets.token_urlsafe(24)
            jobs[job_id] = {"status": "running", "created": now, "owner": owner}
        threading.Thread(target=worker, args=(job_id, peer, message_id, diarize, language), daemon=True).start()
        return {"job_id": job_id, "status": "running"}

    @mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True})
    def telegram_transcription_status(job_id: str) -> dict:
        """Retrieve status and result of an explicitly requested transcription."""
        require_scope("telegram:transcribe")
        owner = grant_id()
        if not isinstance(owner, str) or not owner:
            raise ValueError("Grant identity unavailable")
        if not re.fullmatch(r"[A-Za-z0-9_-]{32}", job_id):
            raise ValueError("Invalid job ID")
        with lock:
            if job_id not in jobs or jobs[job_id]["owner"] != owner:
                raise ValueError("Job not found or expired")
            return {key: value for key, value in jobs[job_id].items() if key not in {"created", "owner"}}


def register_photo_actions(mcp: Any, runner: Any, require_scope: Callable[[str], None],
                           confirm: Callable, state_dir: Path) -> None:
    @mcp.tool(meta={"openai/fileParams": ["file"]}, annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False})
    def telegram_set_photo(file: ChatFile, target: Literal["profile", "chat"], peer: str = "",
                           confirmation: str | None = None) -> Any:
        """Change own profile or a chat photo after owner confirmation tied to the uploaded file."""
        require_scope("telegram:admin")
        if target == "chat":
            _peer(peer)
        elif target == "profile" and not peer:
            pass
        else:
            raise ValueError("Specify a peer only for a chat photo")
        with tempfile.TemporaryDirectory(prefix="photo-", dir=state_dir) as directory:
            path = Path(directory) / _file_name(file)
            _download_input(file, path)
            digest = hashlib.sha256()
            with path.open("rb") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(chunk)
            confirmed_target = {"target": target, "peer": peer, "sha256": digest.hexdigest()}
            confirm("telegram_set_photo", confirmed_target, confirmation)
            args = ["profile", "set-photo", "--", str(path)] if target == "profile" else ["set-photo", "--", peer, str(path)]
            try:
                return runner._run(args)
            except GotdError:
                raise GotdError("Photo change result unknown. Check the profile before retrying.") from None
