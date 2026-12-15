from pathlib import Path
from unittest.mock import patch

import pytest
from mcp.server.fastmcp import FastMCP

from telegram_mcp.media_actions import _download_input, _file_name, register_media_actions, register_transcription
from telegram_mcp.tools import GotdRunner, register_tools


def test_file_url_rejects_private_redirects_and_credentials(tmp_path):
    for url in ['http://files.openai.com/x', 'https://127.0.0.1/a', 'https://evil.test/a',
                'https://user@files.openai.com/x', 'https://files.openai.com:444/x']:
        with pytest.raises(ValueError):
            _download_input({'download_url': url, 'file_id': 'f'}, tmp_path / 'x')
    with patch('socket.getaddrinfo', return_value=[(None, None, None, None, ('127.0.0.1', 443))]):
        with pytest.raises(ValueError):
            _download_input({'download_url': 'https://files.openai.com/x', 'file_id': 'f'}, tmp_path / 'x')
    with pytest.raises(ValueError):
        _file_name({'download_url':'x', 'file_id':'f', 'file_name':'../../x'})


def test_real_mcp_registration_exposes_file_metadata(tmp_path):
    mcp = FastMCP('test')
    register_media_actions(mcp, object(), lambda scope: None, lambda *args, **kw: None, tmp_path)
    register_transcription(mcp, lambda scope: None, lambda *args, **kw: None, tmp_path, grant_id=lambda: "test-grant")
    tools = {tool.name: tool for tool in mcp._tool_manager.list_tools()}
    assert tools['telegram_send_file'].meta['openai/fileParams'] == ['file']
    assert tools['telegram_send_album'].meta['openai/fileParams'] == ['files']
    schema = tools['telegram_send_file'].parameters
    file_schema = schema['$defs']['ChatFile']
    assert set(file_schema['required']) == {'download_url', 'file_id'}
    assert set(file_schema['properties']) == {'download_url', 'file_id', 'mime_type', 'file_name'}


def test_video_upload_and_history_preserve_video_metadata(tmp_path):
    binary = tmp_path / "fake-tg"
    binary.write_text("""#!/usr/bin/env python3
import json
from pathlib import Path
import sys

args = sys.argv[5:]
state = Path(sys.argv[2])
if args[0] == "upload":
    assert args[1:-1] == ["--peer", "me", "--type", "video", "--filename", "wide clip.mp4", "--"]
    path = Path(args[-1])
    assert path.read_bytes() == b"unchanged video bytes"
    state.write_text(json.dumps({"id": 42, "media": "document",
                                 "video": {"width": 1920, "height": 1080, "duration": 12.5}}))
    result = {"files": [{"path": str(path), "message_id": 42}]}
else:
    assert args == ["history", "--limit", "1", "--", "me"]
    result = {"messages": [json.loads(state.read_text())]}
print(json.dumps({"schema": 1, "data": result}))
""")
    binary.chmod(0o700)
    runner = GotdRunner(str(binary), str(tmp_path / "config"), str(tmp_path / "lock"))
    mcp = FastMCP("test")
    register_tools(mcp, runner, lambda: None)
    register_media_actions(mcp, runner, lambda scope: None, runner.download_message, tmp_path)
    tools = {tool.name: tool.fn for tool in mcp._tool_manager.list_tools()}
    file = {"file_id": "test", "download_url": "https://files.openai.com/test", "file_name": "wide clip.mp4"}
    with patch("telegram_mcp.media_actions._download_input",
               side_effect=lambda item, path: path.write_bytes(b"unchanged video bytes")):
        upload = tools["telegram_send_file"](file=file, kind="video", peer="me")["files"][0]
    assert not Path(upload["path"]).exists()
    message = tools["telegram_history"](peer="me", limit=1)["messages"][0]
    assert message["id"] == upload["message_id"]
    assert message["video"] == {"width": 1920, "height": 1080, "duration": 12.5}


def test_jobs_bound_to_grant(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    import asyncio
    import threading
    mcp = FastMCP("test")
    who = ["grant-a"]
    started, finish = threading.Event(), threading.Event()
    def download(*args, **kwargs):
        started.set()
        finish.wait(3)
        raise RuntimeError("private error")
    register_transcription(mcp, lambda scope: None, download, tmp_path, grant_id=lambda: who[0])
    tools = {t.name: t for t in mcp._tool_manager.list_tools()}
    create = tools["telegram_transcribe"].fn
    status = tools["telegram_transcription_status"].fn
    job = create("me", 12)
    assert started.wait(1)
    assert status(job["job_id"])["status"] == "running"
    who[0] = "grant-b"
    with pytest.raises(ValueError, match="not found"):
        status(job["job_id"])
    finish.set()


def test_photo_change_confirmation_binds_bytes_and_peer(tmp_path):
    import hashlib
    from telegram_mcp.media_actions import register_photo_actions
    mcp = FastMCP('test')
    calls = []
    class Runner:
        def _run(self, args):
            calls.append(args)
            return {'ok': True}
    def confirm(action, target, code):
        assert action == 'telegram_set_photo'
        assert target == {'target': 'chat', 'peer': '@example', 'sha256': hashlib.sha256(b'photo').hexdigest()}
        assert code == 'approved'
    register_photo_actions(mcp, Runner(), lambda scope: None, confirm, tmp_path)
    fn = mcp._tool_manager.get_tool('telegram_set_photo').fn
    def download(item, path):
        path.write_bytes(b'photo')
    with patch('telegram_mcp.media_actions._download_input', download):
        result = fn({'download_url':'https://files.openai.com/x','file_id':'f'}, 'chat', '@example', 'approved')
    assert result == {'ok': True}
    assert calls[0][:3] == ['set-photo', '--', '@example']
    assert not Path(calls[0][3]).exists()
