import json
import re

from fastapi.testclient import TestClient

from telegram_mcp.app import create_app
from telegram_mcp.oauth import OAuth
from telegram_mcp.settings import Settings
from test_oauth import authorize


def test_extended_mcp_checks_scope_chat_files_confirmation_and_revocation(tmp_path):
    origin = "https://telegram.example.test"
    binary = tmp_path / "fake-tg"
    binary.write_text("""#!/usr/bin/env python3
import json
from pathlib import Path
import sys
args = sys.argv[5:]
if args[0] == 'context':
    result = {'messages': [{'id': 42, 'media': 'document'}] if '@right' in args else []}
elif args[0] == 'download':
    assert '@right' in args
    Path(args[2]).write_bytes(b'OggS' + b'\\0' * 16 + b'OpusHead')
    result = {}
elif args[0] == 'delete':
    result = {'deleted': 1}
else:
    result = {}
print(json.dumps({'schema': 1, 'data': result}))
""")
    binary.chmod(0o700)
    static = {"static": ["https://client.test/callback"]}
    oauth = OAuth(origin, tmp_path / "oauth.sqlite3", static)
    settings = Settings(origin, tmp_path, binary, tmp_path / "config", static, stage=3)

    with TestClient(create_app(settings), base_url=origin) as client:
        def connection(scope):
            params = authorize(oauth, client, scope)
            return client.post("/oauth/token", data=params).json()["access_token"]

        def tool(token, name, args):
            response = client.post("/mcp", headers={
                "authorization": "Bearer " + token, "accept": "application/json, text/event-stream",
            }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                     "params": {"name": name, "arguments": args}})
            assert response.status_code == 200
            return response.json()["result"]

        old = connection("telegram:read telegram:send")
        new = connection("telegram:read telegram:media telegram:manage")
        args = {"peer": "@right", "message_id": 42}
        assert tool(old, "telegram_download_attachment", args)["isError"]
        assert tool(new, "telegram_download_attachment", {**args, "peer": "@wrong"})["isError"]
        media = tool(new, "telegram_download_attachment", args)
        assert not media["isError"]
        details = json.loads(media["content"][0]["text"])
        assert details["file_kind"] == "audio"
        assert details["telegram_media"] == "document"
        url = details["download_url"]
        assert client.get(url).content.startswith(b"OggS")
        assert client.get(url, headers={"Authorization": "Bearer " + old}).status_code in {401, 404}
        with TestClient(create_app(settings), base_url=origin) as anonymous:
            assert anonymous.get(url).status_code == 401

        attempt = tool(new, "telegram_delete_message", args)
        assert attempt["isError"]
        approval = re.search(r"/confirm/([\w-]+)", attempt["content"][0]["text"]).group(1)
        assert tool(new, "telegram_delete_message", {**args, "confirmation": approval})["isError"]
        assert client.post(f"/confirm/{approval}", data={"decision": "approve"},
                           headers={"origin": "https://unrelated.test"}).status_code == 403
        assert client.post(f"/confirm/{approval}", data={"decision": "approve"},
                           headers={"origin": origin}).status_code == 200
        assert not tool(new, "telegram_delete_message", {**args, "confirmation": approval})["isError"]
        assert tool(new, "telegram_delete_message", {**args, "confirmation": approval})["isError"]

        assert oauth.revoke_grant(oauth.authenticate(new)["id"])
        assert client.get(url).status_code == 401
