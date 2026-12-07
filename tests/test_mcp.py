import json

from fastapi.testclient import TestClient

from telegram_mcp.app import create_app
from telegram_mcp.oauth import OAuth
from telegram_mcp.settings import Settings
from test_oauth import authorize


def test_mcp_tools_use_correct_scope_and_personal_recipient(tmp_path):
    origin = "https://telegram.example.test"
    binary = tmp_path / "fake-gotd"
    binary.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "assert args[0] == '--config' and args[2:4] == ['--output', 'json']\n"
        "path = pathlib.Path(args[1])\n"
        "with path.open('a') as out:\n"
        "    print(json.dumps(args[4:]), file=out)\n"
        "if args[4] == 'send':\n"
        "    data = {'message_id': 77, 'peer': args[6]}\n"
        "else:\n"
        "    data = {'messages': [{'id': 123, 'text': 'example'}]}\n"
        "print(json.dumps({'schema': 1, 'data': data}))\n"
    )
    binary.chmod(0o700)
    calls = tmp_path / "calls"
    static = {"static": ["https://client.test/callback"]}
    settings = Settings(origin, tmp_path, binary, calls, static)
    oauth = OAuth(origin, tmp_path / "oauth.sqlite3", static_clients=static)
    with TestClient(create_app(settings), base_url=origin) as client:
        def rpc(method, params=None, token=None):
            headers = {"accept": "application/json, text/event-stream"}
            if token:
                headers["authorization"] = "Bearer " + token
            return client.post(
                "/mcp", headers=headers,
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
            )

        assert rpc("tools/list").status_code == 401
        assert "/.well-known/oauth-protected-resource/mcp" in rpc("tools/list").headers["WWW-Authenticate"]

        ro = client.post("/oauth/token", data=authorize(oauth, client, "telegram:read")).json()["access_token"]
        rw = client.post("/oauth/token", data=authorize(oauth, client)).json()["access_token"]
        listing = rpc("tools/list", token=ro)
        assert listing.headers["Cache-Control"] == "no-store"
        tools = {tool["name"]: tool for tool in listing.json()["result"]["tools"]}
        assert set(tools) == {
            "telegram_list_chats", "telegram_history", "telegram_search", "telegram_context", "telegram_send_message"
        }
        assert tools["telegram_send_message"]["annotations"]["readOnlyHint"] is False

        send = {"name": "telegram_send_message", "arguments": {"text": "test message"}}
        assert rpc("tools/call", send, ro).json()["result"]["isError"]
        assert not calls.exists()

        read = {"name": "telegram_history", "arguments": {"peer": "me"}}
        assert rpc("tools/call", read, ro).json()["result"]["isError"] is False
        result = rpc("tools/call", send, rw).json()["result"]
        assert result["isError"] is False
        assert result["structuredContent"]["message_id"] == 77
        records = [json.loads(line) for line in calls.read_text().splitlines()]
        assert records[-1] == ["send", "--peer", "me", "--", "test message"]

        grant_id = oauth.authenticate(rw)["id"]
        assert oauth.revoke_grant(grant_id)
        assert rpc("tools/call", send, rw).status_code == 401
        assert rpc("tools/list", token=ro).status_code == 200
