import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from telegram_mcp.tools import GotdError, GotdRunner, register_tools


class ToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cli = self.root / 'fake-cli'
        self.cli.write_text('''#!/usr/bin/env python3
import json, os, sys, time
args = sys.argv[1:]
if 'timeout' in args: time.sleep(2)
if 'huge' in args: print('x' * 10000); sys.exit()
if 'fail' in args: print('secret stderr', file=sys.stderr); sys.exit(1)
if 'badjson' in args: print('secret invalid'); sys.exit()
if 'send' in args: print(json.dumps({'schema': 1, 'data': {'message_id': 123, 'peer': 'private'}})); sys.exit()
print(json.dumps({'schema': 1, 'data': {'args': args}}))
''')
        self.cli.chmod(0o700)
        self.runner = GotdRunner(str(self.cli), str(self.root / 'config'), str(self.root / 'lock'), timeout=1, max_output_bytes=1000)

    def test_fixed_commands(self):
        self.assertEqual(self.runner.list_chats('archive', 100)['args'], ['--config', str(self.root / 'config'), '--output', 'json', 'chats', 'list', '--limit', '100', '--archived'])
        self.assertEqual(self.runner.history('id:123')['args'], ['--config', str(self.root / 'config'), '--output', 'json', 'history', '--limit', '30', '--', 'id:123'])
        self.assertEqual(self.runner.search('--global')['args'], ['--config', str(self.root / 'config'), '--output', 'json', 'search', '--limit', '30', '--global', '--', '--global'])
        self.assertEqual(self.runner.search('hello', '@test')['args'], ['--config', str(self.root / 'config'), '--output', 'json', 'search', '--limit', '30', '--', '@test', 'hello'])
        self.assertEqual(self.runner.context('me', 1)['args'], ['--config', str(self.root / 'config'), '--output', 'json', 'context', '--radius', '5', '--', 'me', '1'])
        self.assertEqual(self.runner.send_message('@test', 'hello'), {'message_id': 123})

    def test_validation(self):
        for peer in ['--help', 'id:0', '@x --global', 'id:-1', 'self', '', '@x\x00']:
            with self.subTest(peer=peer), self.assertRaises(ValueError): self.runner.history(peer)
        for limit in [0, 101, True, '3']:
            with self.subTest(limit=limit), self.assertRaises(ValueError): self.runner.list_chats(limit=limit)
        with self.assertRaises(ValueError): self.runner.context('me', 0)
        with self.assertRaises(ValueError): self.runner.context('me', 1, 21)
        with self.assertRaises(ValueError): self.runner.search('  ')
        with self.assertRaises(ValueError): self.runner.send_message('me', 'x' * 4097)
        with self.assertRaises(ValueError): self.runner.send_message('me', '\x00')

    def test_redacted_errors_and_bounds(self):
        for query in ['fail', 'badjson', 'huge', 'timeout']:
            with self.subTest(query=query), self.assertRaises(GotdError) as cm: self.runner.search(query)
            self.assertNotIn('secret', str(cm.exception))
        self.assertEqual(self.runner.search('ok')['args'][-1], 'ok')

    def test_send_unknown(self):
        # A failure may happen after Telegram accepts a send; never suggest a retry.
        with self.assertRaisesRegex(GotdError, 'Check chat history before retrying'):
            self.runner.send_message('me', 'timeout')

    def test_registration_and_write_gate(self):
        class FakeMCP:
            def __init__(self): self.tools = {}
            def tool(self, **kwargs):
                def register(fn):
                    self.tools[fn.__name__] = (fn, kwargs)
                    return fn
                return register
        mcp = FakeMCP()
        def denied(): raise PermissionError('disabled')
        register_tools(mcp, self.runner, denied)
        self.assertEqual(len(mcp.tools), 5)
        send, meta = mcp.tools['telegram_send_message']
        self.assertFalse(meta['annotations']['readOnlyHint'])
        self.assertFalse(meta['annotations']['idempotentHint'])
        with self.assertRaises(PermissionError): send('hello', 'me')
        calls = []
        class RecordingRunner:
            def send_message(self, peer, text):
                calls.append((peer, text))
                return {'message_id': 7}
        allowed = FakeMCP()
        register_tools(allowed, RecordingRunner(), lambda: None, owner_peer='id:123')
        send_allowed = allowed.tools['telegram_send_message'][0]
        self.assertEqual(send_allowed('hello'), {'message_id': 7})
        send_allowed('note', 'me')
        self.assertEqual(calls, [('id:123', 'hello'), ('me', 'note')])
        for name, (_, metadata) in mcp.tools.items():
            if name != 'telegram_send_message': self.assertTrue(metadata['annotations']['readOnlyHint'])

if __name__ == '__main__': unittest.main()
