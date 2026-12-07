#!/usr/bin/env python3
"""Transcribe full conversations with Polza STT and audio speaker mapping."""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable


POLZA_AUDIO_TRANSCRIPTIONS_URL = "https://polza.ai/api/v1/audio/transcriptions"
POLZA_CHAT_COMPLETIONS_URL = "https://polza.ai/api/v1/chat/completions"
TELEGRAM_API_URL = "https://api.telegram.org"


class SafeError(RuntimeError):
    """Error whose message is safe to print."""


def log(message: str) -> None:
    print(message, flush=True)


def workspace_root() -> Path:
    return Path.cwd().resolve()


def display_path(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root))
    except ValueError:
        return str(path.resolve())


def load_env(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key or key in os.environ:
            continue
        if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
            value = value[1:-1]
        os.environ[key] = value


def first_env(*names: str) -> str | None:
    for name in names:
        value = os.getenv(name, "").strip()
        if value:
            return value
    return None


def require_command(name: str) -> None:
    if shutil.which(name) is None:
        raise SafeError(f"Required command not found: {name}")


def run_command(args: list[str]) -> str:
    try:
        result = subprocess.run(args, check=True, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise SafeError(f"Required command not found: {args[0]}") from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        raise SafeError(f"Command failed: {args[0]} ({stderr})") from exc
    return result.stdout.strip()


def probe_duration(path: Path) -> float:
    output = run_command(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ]
    )
    try:
        return float(output)
    except ValueError as exc:
        raise SafeError(f"Could not parse audio duration for {path}") from exc


def cut_audio(input_path: Path, output_path: Path, start: float, duration: float) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    run_command(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{start:.3f}",
            "-i",
            str(input_path),
            "-t",
            f"{duration:.3f}",
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "64k",
            str(output_path),
        ]
    )
    return output_path


def encode_multipart(fields: list[tuple[str, str]], file_field: str, file_path: Path) -> tuple[bytes, str]:
    boundary = f"----transcribe-polza-{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for name, value in fields:
        chunks.extend(
            [
                f"--{boundary}\r\n".encode("ascii"),
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("ascii"),
                value.encode("utf-8"),
                b"\r\n",
            ]
        )

    mime_type = mimetypes.guess_type(file_path.name)[0] or "audio/mpeg"
    chunks.extend(
        [
            f"--{boundary}\r\n".encode("ascii"),
            (
                f'Content-Disposition: form-data; name="{file_field}"; '
                f'filename="{file_path.name}"\r\n'
            ).encode("utf-8"),
            f"Content-Type: {mime_type}\r\n\r\n".encode("ascii"),
            file_path.read_bytes(),
            b"\r\n",
            f"--{boundary}--\r\n".encode("ascii"),
        ]
    )
    return b"".join(chunks), boundary


def shorten(text: str, limit: int = 900) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 3] + "..."


def http_json_request(
    url: str,
    token: str,
    payload: dict[str, Any],
    timeout: int,
    output_path: Path | None = None,
) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SafeError(f"Polza request failed with HTTP {exc.code}: {shorten(body)}") from exc
    except urllib.error.URLError as exc:
        raise SafeError(f"Polza request failed: {exc.reason}") from exc

    if output_path:
        output_path.write_text(raw, encoding="utf-8")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SafeError(f"Polza returned non-JSON response: {shorten(raw)}") from exc
    if not isinstance(parsed, dict):
        raise SafeError("Polza returned an unexpected JSON shape.")
    return parsed


def http_multipart_request(
    url: str,
    token: str,
    fields: list[tuple[str, str]],
    file_path: Path,
    timeout: int,
    output_path: Path | None = None,
) -> dict[str, Any]:
    body, boundary = encode_multipart(fields, "file", file_path)
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body_text = exc.read().decode("utf-8", errors="replace")
        raise SafeError(f"Polza upload failed with HTTP {exc.code}: {shorten(body_text)}") from exc
    except urllib.error.URLError as exc:
        raise SafeError(f"Polza upload failed: {exc.reason}") from exc

    if output_path:
        output_path.write_text(raw, encoding="utf-8")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SafeError(f"Polza returned non-JSON response: {shorten(raw)}") from exc
    if not isinstance(parsed, dict):
        raise SafeError("Polza returned an unexpected JSON shape.")
    return parsed


def retry_call(label: str, attempts: int, wait_seconds: float, func: Callable[[], Any]) -> Any:
    last_error: SafeError | None = None
    for attempt in range(1, attempts + 1):
        try:
            return func()
        except SafeError as exc:
            last_error = exc
            message = str(exc)
            retryable = any(
                marker in message
                for marker in (
                    "HTTP 429",
                    "HTTP 500",
                    "HTTP 502",
                    "HTTP 503",
                    "HTTP 504",
                    "Could not parse speaker map JSON",
                )
            )
            if not retryable or attempt >= attempts:
                raise
            sleep_for = wait_seconds * attempt
            log(f"{label}: retryable error on attempt {attempt}/{attempts}: {message}")
            log(f"{label}: waiting {sleep_for:.0f}s before retry")
            time.sleep(sleep_for)

    assert last_error is not None
    raise last_error


def transcribe_with_whisper(
    token: str,
    audio_path: Path,
    model: str,
    language: str,
    timeout: int,
    raw_path: Path,
) -> dict[str, Any]:
    fields = [
        ("model", model),
        ("response_format", "verbose_json"),
        ("timestamp_granularities[]", "segment"),
        ("user", "codex-transcribe-polza-conversation"),
    ]
    if language:
        fields.append(("language", language))

    response = http_multipart_request(
        POLZA_AUDIO_TRANSCRIPTIONS_URL,
        token,
        fields,
        audio_path,
        timeout,
        raw_path,
    )
    segments = response.get("segments")
    if not isinstance(segments, list) or not segments:
        raise SafeError("Whisper response did not include verbose_json segments.")
    return response


def transcribe_with_whisper_chunked(
    token: str,
    audio_path: Path,
    output_dir: Path,
    model: str,
    language: str,
    timeout: int,
    stt_chunk_seconds: float,
    retry_attempts: int,
    retry_wait_seconds: float,
    root: Path,
) -> dict[str, Any]:
    duration = probe_duration(audio_path)
    aggregate_path = output_dir / f"{audio_path.stem}.whisper.raw.json"
    if aggregate_path.exists():
        try:
            cached = json.loads(aggregate_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            cached = None
        if isinstance(cached, dict) and isinstance(cached.get("segments"), list) and cached["segments"]:
            log(f"STT: using cached aggregate {display_path(aggregate_path, root)}")
            return cached

    if stt_chunk_seconds <= 0 or duration <= stt_chunk_seconds:
        log(f"STT: transcribing one chunk, duration={duration:.2f}s")
        return retry_call(
            "STT full",
            retry_attempts,
            retry_wait_seconds,
            lambda: transcribe_with_whisper(token, audio_path, model, language, timeout, aggregate_path),
        )

    chunks: list[dict[str, Any]] = []
    start = 0.0
    index = 0
    while start < duration - 0.01:
        chunk_duration = min(stt_chunk_seconds, duration - start)
        chunks.append({"index": index, "start": start, "duration": chunk_duration})
        start += chunk_duration
        index += 1

    all_segments: list[dict[str, Any]] = []
    responses: list[dict[str, Any]] = []
    full_text_parts: list[str] = []
    next_segment_id = 0
    stt_chunks_dir = output_dir / "stt_chunks"
    log(f"STT: transcribing {len(chunks)} chunks of up to {stt_chunk_seconds:.0f}s")

    for chunk in chunks:
        chunk_index = int(chunk["index"])
        chunk_start = float(chunk["start"])
        chunk_duration = float(chunk["duration"])
        chunk_audio_path = stt_chunks_dir / f"{audio_path.stem}.stt_chunk_{chunk_index:03d}.mp3"
        raw_path = output_dir / f"{audio_path.stem}.whisper_chunk_{chunk_index:03d}.response.json"
        log(
            f"STT chunk {chunk_index + 1}/{len(chunks)}: "
            f"{timestamp(chunk_start)}-{timestamp(chunk_start + chunk_duration)}"
        )
        cut_audio(audio_path, chunk_audio_path, chunk_start, chunk_duration)
        response = retry_call(
            f"STT chunk {chunk_index + 1}/{len(chunks)}",
            retry_attempts,
            retry_wait_seconds,
            lambda: transcribe_with_whisper(token, chunk_audio_path, model, language, timeout, raw_path),
        )
        responses.append(response)
        text = response.get("text")
        if isinstance(text, str) and text.strip():
            full_text_parts.append(text.strip())

        for item in response.get("segments", []):
            if not isinstance(item, dict):
                continue
            segment = normalize_segment(item)
            all_segments.append(
                {
                    "id": next_segment_id,
                    "start": round(segment["start"] + chunk_start, 3),
                    "end": round(segment["end"] + chunk_start, 3),
                    "text": segment["text"],
                }
            )
            next_segment_id += 1

    if not all_segments:
        raise SafeError("Chunked Whisper response did not include any segments.")

    cost = collect_usage_cost(*responses)
    billed_duration = 0.0
    for response in responses:
        usage = response.get("usage")
        if isinstance(usage, dict) and isinstance(usage.get("durationSeconds"), (int, float)):
            billed_duration += float(usage["durationSeconds"])

    aggregate = {
        "duration": duration,
        "language": language,
        "model": model.replace("openai/", ""),
        "segments": all_segments,
        "text": "\n".join(full_text_parts),
        "usage": {
            "durationSeconds": billed_duration,
            "cost_rub": cost,
            "cost": cost,
        },
        "chunk_count": len(chunks),
    }
    aggregate_path.write_text(json.dumps(aggregate, ensure_ascii=False, indent=2), encoding="utf-8")
    return aggregate


def normalize_segment(segment: dict[str, Any]) -> dict[str, Any]:
    try:
        segment_id = int(segment["id"])
        start = float(segment["start"])
        end = float(segment["end"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SafeError(f"Invalid Whisper segment shape: {segment}") from exc
    text = str(segment.get("text", "")).strip()
    return {"id": segment_id, "start": start, "end": end, "text": text}


def chunk_segments(segments: list[dict[str, Any]], window_seconds: float) -> list[list[dict[str, Any]]]:
    if not segments:
        return []
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    window_start = float(segments[0]["start"])
    for segment in segments:
        center = (float(segment["start"]) + float(segment["end"])) / 2
        if current and center >= window_start + window_seconds:
            chunks.append(current)
            current = []
            window_start = center
        current.append(segment)
    if current:
        chunks.append(current)
    return chunks


def parse_json_object(text: str) -> dict[str, Any]:
    stripped = text.strip()
    stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
    stripped = re.sub(r"\s*```$", "", stripped)
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start < 0 or end <= start:
            raise
        parsed = json.loads(stripped[start : end + 1])
    if not isinstance(parsed, dict):
        raise SafeError("Speaker map response was not a JSON object.")
    return parsed


def normalize_speaker_label(label: str, speaker_names: list[str]) -> str:
    cleaned = label.strip()
    if cleaned in speaker_names or cleaned == "unknown":
        return cleaned

    match = re.search(r"speaker[\s_-]*(\d+)", cleaned, flags=re.IGNORECASE)
    if match:
        return f"speaker_{int(match.group(1))}"

    lowered = cleaned.casefold()
    for speaker_name in speaker_names:
        speaker_lowered = speaker_name.casefold()
        if speaker_lowered in lowered or lowered in speaker_lowered:
            return speaker_name
    return cleaned or "unknown"


def speaker_prompt(local_segments: list[dict[str, Any]], audio_offset: float, speaker_names: list[str]) -> str:
    named_labels = ", ".join(speaker_names)
    if speaker_names:
        labels = f"{named_labels}, speaker_1, speaker_2, unknown"
        identity_rule = (
            "If provided names are not explicitly identifiable from the conversation, "
            "use them as stable labels in order of first recurring speaker appearance. "
            "Use speaker_1/speaker_2 only when a provided name cannot be assigned confidently."
        )
    else:
        labels = "speaker_1, speaker_2, speaker_3, speaker_4, unknown"
        identity_rule = "Use stable speaker_N labels by recurring voice; keep the same voice on the same label."

    return (
        "You assign speaker labels for a conversation, interview, meeting, or dialogue.\n"
        f"Allowed speaker labels: {labels}.\n"
        f"{identity_rule}\n"
        "Use both voice and utterance content. Do not rewrite or correct transcript text. "
        "Do not explain the analysis.\n"
        f"The audio fragment starts at absolute time {audio_offset:.2f} seconds. "
        "The local_start/local_end values below are relative to this fragment.\n"
        "Return ONLY JSON, no markdown and no leading text: "
        '{"segments":[{"id":0,"speaker":"speaker_1"}]}. Every id is required.\n\n'
        "Segments:\n"
        + json.dumps(local_segments, ensure_ascii=False)
    )


def extract_choice_content(response: dict[str, Any]) -> str:
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    choice = choices[0]
    if not isinstance(choice, dict):
        return ""
    message = choice.get("message")
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts).strip()
    return ""


def parse_speaker_assignments(
    response: dict[str, Any],
    expected_ids: set[int],
    speaker_names: list[str],
    chunk_index: int,
) -> dict[int, str]:
    content = extract_choice_content(response)
    try:
        parsed = parse_json_object(content)
    except (json.JSONDecodeError, SafeError) as exc:
        raise SafeError(f"Could not parse speaker map JSON for chunk {chunk_index}: {shorten(content)}") from exc

    assignments: dict[int, str] = {}
    for item in parsed.get("segments", []):
        if not isinstance(item, dict):
            continue
        try:
            segment_id = int(item["id"])
        except (KeyError, TypeError, ValueError):
            continue
        assignments[segment_id] = normalize_speaker_label(str(item.get("speaker", "unknown")), speaker_names)

    missing = expected_ids - assignments.keys()
    for segment_id in sorted(missing):
        assignments[segment_id] = "unknown"
    return assignments


def map_speakers_for_chunk(
    token: str,
    source_audio: Path,
    output_dir: Path,
    chunk_index: int,
    chunk_segments_: list[dict[str, Any]],
    total_duration: float,
    speaker_model: str,
    speaker_names: list[str],
    context_seconds: float,
    timeout: int,
) -> tuple[dict[int, str], dict[str, Any], Path]:
    first_start = float(chunk_segments_[0]["start"])
    last_end = float(chunk_segments_[-1]["end"])
    audio_start = max(0.0, first_start - context_seconds)
    audio_end = min(total_duration, last_end + context_seconds)
    chunk_audio_path = output_dir / "speaker_chunks" / f"{source_audio.stem}.speaker_chunk_{chunk_index:03d}.mp3"
    cut_audio(source_audio, chunk_audio_path, audio_start, max(0.5, audio_end - audio_start))

    local_segments = [
        {
            "id": int(segment["id"]),
            "local_start": round(float(segment["start"]) - audio_start, 2),
            "local_end": round(float(segment["end"]) - audio_start, 2),
            "text": segment["text"],
        }
        for segment in chunk_segments_
    ]
    audio_b64 = base64.b64encode(chunk_audio_path.read_bytes()).decode("ascii")
    expected_ids = {int(segment["id"]) for segment in chunk_segments_}
    raw_path = output_dir / f"{source_audio.stem}.speaker_map_chunk_{chunk_index:03d}.response.json"
    if raw_path.exists():
        try:
            cached_response = json.loads(raw_path.read_text(encoding="utf-8"))
            if isinstance(cached_response, dict):
                assignments = parse_speaker_assignments(cached_response, expected_ids, speaker_names, chunk_index)
                log(f"Speaker chunk {chunk_index + 1}: using cached response")
                return assignments, cached_response, raw_path
        except (json.JSONDecodeError, SafeError):
            log(f"Speaker chunk {chunk_index + 1}: cached response is not usable, requesting again")

    payload = {
        "model": speaker_model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": speaker_prompt(local_segments, audio_start, speaker_names)},
                    {"type": "input_audio", "input_audio": {"data": audio_b64, "format": "mp3"}},
                ],
            }
        ],
        "temperature": 0,
        "max_tokens": 4000,
        "user": "codex-transcribe-polza-speaker-map",
    }
    response = http_json_request(POLZA_CHAT_COMPLETIONS_URL, token, payload, timeout, raw_path)
    assignments = parse_speaker_assignments(response, expected_ids, speaker_names, chunk_index)
    return assignments, response, raw_path


def collect_usage_cost(*responses: dict[str, Any]) -> float:
    total = 0.0
    for response in responses:
        usage = response.get("usage")
        if isinstance(usage, dict):
            value = usage.get("cost_rub", usage.get("cost"))
            if isinstance(value, (int, float)):
                total += float(value)
    return total


def timestamp(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{sec:02d}"
    return f"{minutes:02d}:{sec:02d}"


def format_transcript(
    source_audio: Path,
    working_audio: Path,
    stt_model: str,
    speaker_model: str,
    stt_response: dict[str, Any],
    speaker_responses: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    speaker_map: dict[int, str],
    warnings: list[str],
    root: Path,
) -> str:
    stt_usage = stt_response.get("usage") if isinstance(stt_response.get("usage"), dict) else {}
    speaker_cost = collect_usage_cost(*speaker_responses)
    stt_cost = collect_usage_cost(stt_response)
    header = [
        "Polza conversation transcription",
        f"Generated: {dt.datetime.now().astimezone().isoformat(timespec='seconds')}",
        f"Source: {display_path(source_audio, root)}",
        f"Working audio: {display_path(working_audio, root)}",
        f"Duration: {probe_duration(working_audio):.2f} sec",
        f"STT model: {stt_model}",
        f"Speaker model: {speaker_model}",
        f"STT cost_rub: {stt_cost:.8f}",
        f"Speaker mapping cost_rub: {speaker_cost:.8f}",
        f"Total cost_rub: {stt_cost + speaker_cost:.8f}",
    ]
    if stt_usage.get("durationSeconds") is not None:
        header.append(f"STT billed duration: {stt_usage.get('durationSeconds')} sec")
    for warning in warnings:
        header.append(f"Warning: {warning}")

    body = ["", "Transcript", "----------"]
    for segment in segments:
        speaker = speaker_map.get(int(segment["id"]), "unknown")
        line = (
            f"[{timestamp(float(segment['start']))}-{timestamp(float(segment['end']))}] "
            f"{speaker}: {segment['text']}"
        )
        body.append(line)
    return "\n".join(header + body).strip() + "\n"


def format_final_transcript(
    source_audio: Path,
    segments: list[dict[str, Any]],
    speaker_map: dict[int, str],
) -> str:
    lines = [source_audio.stem, ""]
    current_speaker: str | None = None
    current_text: list[str] = []

    def flush_current() -> None:
        nonlocal current_speaker, current_text
        if not current_text:
            return
        speaker = current_speaker or "unknown"
        lines.append(f"{speaker}: {' '.join(current_text)}")
        lines.append("")
        current_speaker = None
        current_text = []

    for segment in segments:
        speaker = speaker_map.get(int(segment["id"]), "unknown")
        text = str(segment.get("text", "")).strip()
        if not text:
            continue
        if current_speaker is not None and speaker != current_speaker:
            flush_current()
        current_speaker = speaker
        current_text.append(text)

    flush_current()
    return "\n".join(lines).strip() + "\n"


def parse_allowed_chat_id() -> str:
    raw = os.getenv("TELEGRAM_ALLOWED_USER_IDS", "").strip()
    ids = [item.strip() for item in raw.split(",") if item.strip()]
    if len(ids) != 1:
        raise SafeError(
            "Expected exactly one TELEGRAM_ALLOWED_USER_IDS entry for this command; "
            f"found {len(ids)}."
        )
    return ids[0]


def send_telegram_document(token: str, chat_id: str, document_path: Path, caption: str, timeout: int) -> None:
    body, boundary = encode_multipart([("chat_id", chat_id), ("caption", caption)], "document", document_path)
    request = urllib.request.Request(
        f"{TELEGRAM_API_URL}/bot{token}/sendDocument",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body_text = exc.read().decode("utf-8", errors="replace")
        raise SafeError(f"Telegram sendDocument failed with HTTP {exc.code}: {shorten(body_text)}") from exc
    except urllib.error.URLError as exc:
        raise SafeError(f"Telegram sendDocument failed: {exc.reason}") from exc

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SafeError(f"Telegram returned non-JSON response: {shorten(raw)}") from exc
    if not parsed.get("ok"):
        raise SafeError(f"Telegram sendDocument failed: {shorten(raw)}")


def write_outputs(
    output_dir: Path,
    final_output_dir: Path,
    input_path: Path,
    working_audio: Path,
    stt_response: dict[str, Any],
    speaker_map: dict[int, str],
    transcript: str,
    final_transcript: str,
) -> tuple[Path, Path, Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    final_output_dir.mkdir(parents=True, exist_ok=True)
    stem = working_audio.stem
    stt_path = output_dir / f"{stem}.whisper.response.json"
    speaker_path = output_dir / f"{stem}.speaker_map.json"
    txt_path = output_dir / f"{stem}.diarized.txt"
    final_path = final_output_dir / f"{stem}.final.txt"
    stt_path.write_text(json.dumps(stt_response, ensure_ascii=False, indent=2), encoding="utf-8")
    speaker_path.write_text(json.dumps(speaker_map, ensure_ascii=False, indent=2), encoding="utf-8")
    txt_path.write_text(transcript, encoding="utf-8")
    final_path.write_text(final_transcript, encoding="utf-8")
    return stt_path, speaker_path, txt_path, final_path


def resolve_workspace_path(root: Path, path: Path) -> Path:
    expanded = path.expanduser()
    return expanded if expanded.is_absolute() else root / expanded


def resolved_run_paths(args: argparse.Namespace, root: Path) -> dict[str, Any]:
    input_path = resolve_workspace_path(root, args.input)
    output_dir = resolve_workspace_path(root, args.output_dir)
    final_output_dir = resolve_workspace_path(root, args.final_output_dir)

    if not input_path.exists():
        raise SafeError(f"Input audio not found: {input_path}")

    source_duration = probe_duration(input_path)
    start = max(0.0, float(args.start))
    if start >= source_duration:
        raise SafeError(f"--start is beyond input duration: {start:.2f} >= {source_duration:.2f}")
    duration = source_duration - start if args.seconds <= 0 else min(float(args.seconds), source_duration - start)
    suffix = "full" if args.seconds <= 0 and start == 0 else f"{int(start)}s_{int(duration)}s"
    working_audio = output_dir / f"{input_path.stem}.{suffix}.mp3"

    return {
        "input_path": input_path,
        "output_dir": output_dir,
        "final_output_dir": final_output_dir,
        "source_duration": source_duration,
        "start": start,
        "duration": duration,
        "suffix": suffix,
        "working_audio": working_audio,
        "diarized_txt": output_dir / f"{working_audio.stem}.diarized.txt",
        "final_txt": final_output_dir / f"{working_audio.stem}.final.txt",
    }


def run_dry_run(args: argparse.Namespace, root: Path) -> int:
    require_command("ffmpeg")
    require_command("ffprobe")
    paths = resolved_run_paths(args, root)
    summary = {
        "workspace": str(root),
        "input": display_path(paths["input_path"], root),
        "source_duration_seconds": round(float(paths["source_duration"]), 3),
        "start_seconds": paths["start"],
        "process_duration_seconds": round(float(paths["duration"]), 3),
        "working_audio": display_path(paths["working_audio"], root),
        "diarized_txt": display_path(paths["diarized_txt"], root),
        "final_txt": display_path(paths["final_txt"], root),
        "output_dir": display_path(paths["output_dir"], root),
        "final_output_dir": display_path(paths["final_output_dir"], root),
        "stt_model": args.stt_model,
        "speaker_model": args.speaker_model,
        "language": args.language,
        "speaker_names": args.speaker_name,
        "stt_chunk_seconds": args.stt_chunk_seconds,
        "speaker_window_seconds": args.speaker_window_seconds,
        "speaker_context_seconds": args.speaker_context_seconds,
        "polza_token_present": bool(first_env("POLZA_API_KEY", "POLZA_AI_API_KEY")),
        "send_telegram": args.send_telegram,
        "telegram_token_present": bool(first_env("TELEGRAM_BOT_TOKEN")),
        "telegram_allowed_user_ids_present": bool(os.getenv("TELEGRAM_ALLOWED_USER_IDS", "").strip()),
        "api_calls": "none",
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent(
            """\
            Required env for live Polza runs:
              POLZA_API_KEY or POLZA_AI_API_KEY

            Optional env for --send-telegram:
              TELEGRAM_BOT_TOKEN
              TELEGRAM_ALLOWED_USER_IDS with exactly one user id
            """
        ),
    )
    parser.add_argument("--input", type=Path, required=True, help="Audio/video file to transcribe.")
    parser.add_argument("--output-dir", type=Path, default=Path(".tmp") / "transcription_polza_diarized")
    parser.add_argument("--final-output-dir", type=Path, default=Path(".tmp") / "transcription_final")
    parser.add_argument("--start", type=float, default=0.0)
    parser.add_argument("--seconds", type=float, default=0.0, help="Use 0 to process the full input.")
    parser.add_argument("--stt-model", default="openai/whisper-1")
    parser.add_argument("--speaker-model", default="openai/gpt-audio")
    parser.add_argument("--language", default="ru", help="Language hint. Use empty string to omit.")
    parser.add_argument("--speaker-name", action="append", default=[], help="Known speaker label; repeatable.")
    parser.add_argument("--stt-chunk-seconds", type=float, default=600.0)
    parser.add_argument("--speaker-window-seconds", type=float, default=120.0)
    parser.add_argument("--speaker-context-seconds", type=float, default=2.0)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--retry-attempts", type=int, default=4)
    parser.add_argument("--retry-wait-seconds", type=float, default=20.0)
    parser.add_argument("--send-telegram", action="store_true", help="Send the detailed diarized TXT to Telegram.")
    parser.add_argument("--telegram-caption", default="Polza conversation transcription")
    parser.add_argument("--dry-run", action="store_true", help="Validate paths/settings without API calls.")
    return parser


def main() -> int:
    root = workspace_root()
    load_env(root / ".env")
    args = build_parser().parse_args()

    args.language = args.language.strip()
    args.speaker_name = [name.strip() for name in args.speaker_name if name.strip()]
    if args.language.lower() in {"none", "null", "-"}:
        args.language = ""

    if args.dry_run:
        return run_dry_run(args, root)

    require_command("ffmpeg")
    require_command("ffprobe")
    polza_token = first_env("POLZA_API_KEY", "POLZA_AI_API_KEY")
    if not polza_token:
        raise SafeError("POLZA_API_KEY or POLZA_AI_API_KEY is required.")

    paths = resolved_run_paths(args, root)
    input_path = paths["input_path"]
    output_dir = paths["output_dir"]
    final_output_dir = paths["final_output_dir"]
    working_audio = paths["working_audio"]
    output_dir.mkdir(parents=True, exist_ok=True)

    cut_audio(input_path, working_audio, paths["start"], paths["duration"])
    working_duration = probe_duration(working_audio)

    stt_response = transcribe_with_whisper_chunked(
        polza_token,
        working_audio,
        output_dir,
        args.stt_model,
        args.language,
        args.timeout,
        args.stt_chunk_seconds,
        args.retry_attempts,
        args.retry_wait_seconds,
        root,
    )
    segments = [normalize_segment(item) for item in stt_response["segments"] if isinstance(item, dict)]
    speaker_map: dict[int, str] = {}
    speaker_responses: list[dict[str, Any]] = []
    warnings: list[str] = []

    speaker_chunks = chunk_segments(segments, args.speaker_window_seconds)
    log(f"Speaker mapping: processing {len(speaker_chunks)} chunks")
    for index, chunk in enumerate(speaker_chunks):
        log(
            f"Speaker chunk {index + 1}/{len(speaker_chunks)}: "
            f"{timestamp(float(chunk[0]['start']))}-{timestamp(float(chunk[-1]['end']))}"
        )
        assignments, response, _ = retry_call(
            f"Speaker chunk {index + 1}/{len(speaker_chunks)}",
            args.retry_attempts,
            args.retry_wait_seconds,
            lambda: map_speakers_for_chunk(
                polza_token,
                working_audio,
                output_dir,
                index,
                chunk,
                working_duration,
                args.speaker_model,
                args.speaker_name,
                args.speaker_context_seconds,
                args.timeout,
            ),
        )
        speaker_responses.append(response)
        speaker_map.update(assignments)

    missing = [segment["id"] for segment in segments if int(segment["id"]) not in speaker_map]
    if missing:
        warnings.append(f"Missing speaker assignments for segment ids: {missing}")
        for segment_id in missing:
            speaker_map[int(segment_id)] = "unknown"

    transcript = format_transcript(
        input_path,
        working_audio,
        args.stt_model,
        args.speaker_model,
        stt_response,
        speaker_responses,
        segments,
        speaker_map,
        warnings,
        root,
    )
    final_transcript = format_final_transcript(input_path, segments, speaker_map)
    stt_path, speaker_path, txt_path, final_path = write_outputs(
        output_dir,
        final_output_dir,
        input_path,
        working_audio,
        stt_response,
        speaker_map,
        transcript,
        final_transcript,
    )

    if args.send_telegram:
        telegram_token = first_env("TELEGRAM_BOT_TOKEN")
        if not telegram_token:
            raise SafeError("TELEGRAM_BOT_TOKEN is required when --send-telegram is used.")
        send_telegram_document(telegram_token, parse_allowed_chat_id(), txt_path, args.telegram_caption, 60)

    print(f"Working audio: {display_path(working_audio, root)}")
    print(f"Whisper response: {display_path(stt_path, root)}")
    print(f"Speaker map: {display_path(speaker_path, root)}")
    print(f"Transcript TXT: {display_path(txt_path, root)}")
    print(f"Final TXT: {display_path(final_path, root)}")
    print(f"Telegram sent: {'yes' if args.send_telegram else 'no'}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SafeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
