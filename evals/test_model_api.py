"""Run with python -m unittest evals.test_model_api. No external API or database."""

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from app import model_api as api


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path, self.headers, data))
        self.send_response(self.server.code)
        self.send_header("Content-Type", "application/json")
        if self.server.code == 307:
            self.send_header("Location", "/redirected")
        self.end_headers()
        if self.server.code != 200:
            self.wfile.write(b'{"error":{"message":"secret-test-key"}}')
            return
        args = '{"ok":true}'
        if self.path.endswith("/messages"):
            response = {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "test",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "Ping",
                        "input": {"ok": True},
                    }
                ],
                "stop_reason": "tool_use",
                "usage": {"input_tokens": 8, "output_tokens": 4},
            }
        elif self.path.endswith("/responses"):
            response = {
                "id": "resp_1",
                "object": "response",
                "created_at": 1,
                "model": "test",
                "status": "completed",
                "output": [
                    {
                        "type": "function_call",
                        "id": "fc_1",
                        "call_id": "call_1",
                        "name": "Ping",
                        "arguments": args,
                        "status": "completed",
                    }
                ],
            }
        else:
            tool = {
                "id": "call_1",
                "type": "function",
                "function": {"name": "Ping", "arguments": args},
            }
            response = {
                "id": "test",
                "object": "chat.completion",
                "created": 1,
                "model": "test",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [tool],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
            }
        self.wfile.write(json.dumps(response).encode())


class Profiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(
            patch.multiple(
                api,
                FILE=Path(folder.name) / "test.dpapi",
                profiles={},
                selected="local",
                revision="start",
            )
        )
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        self.server.calls = []
        self.server.code = 200
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def test_protocols(self):
        for provider, path in (
            ("claude", "/v1/messages"),
            ("codex", "/v1/responses"),
            ("cloud", "/v1/chat/completions"),
        ):
            with self.subTest(provider=provider):
                profile = api.candidate(provider, self.url + path, "test", "secret-test-key", False)
                api.test(profile)
                actual, headers, data = self.server.calls[-1]
                self.assertEqual(actual, path)
                self.assertEqual(headers["Authorization"], "Bearer secret-test-key")
                if provider == "claude":
                    self.assertIn("anthropic-version", headers)
                if provider == "codex":
                    self.assertFalse(data["store"])
                    self.assertTrue(data["tools"][0]["strict"])
                self.assertEqual(len(data["tools"]), 1)

    def test_encrypted_profiles(self):
        profile = api.candidate("cloud", self.url, "test", "secret-test-key", False)
        state = api.save(profile, "start")
        self.assertNotIn("secret-test-key", json.dumps(state))
        self.assertEqual(api.active(background=True), api.LOCAL)
        self.assertEqual(api.candidate("cloud", self.url, "test", "", False), profile)
        with self.assertRaises(api.ModelError):
            api.candidate("cloud", self.url + "/other", "test", "", False)
        with self.assertRaises(api.ModelError):
            api.save(api.LOCAL, "start")
        api.save(profile.model_copy(update={"background": True}), api.revision)
        self.assertEqual(api.active(background=True), api.active())
        if os.name == "nt":
            self.assertNotIn(b"secret-test-key", api.FILE.read_bytes())
            self.assertEqual(api.load(), (api.profiles, "cloud"))
        api.save(profile, api.revision, remove=True)
        self.assertEqual(api.active(), api.LOCAL)
        self.assertFalse(api.state()["profiles"]["cloud"]["saved"])

    def test_bad_urls(self):
        for url in (
            "http://example.org",
            "https://user@example.com",
            "https://example.com?token=bad",
            "https://example.org/v1/messages",
        ):
            with self.assertRaises(api.ModelError):
                api.normalize("cloud", url)

    def test_failed_checks(self):
        for code in (401, 307):
            self.server.code = code
            for provider in ("codex", "claude", "cloud"):
                with self.subTest(provider=provider, code=code):
                    self.server.calls.clear()
                    profile = api.candidate(provider, self.url, "test", "secret-test-key", False)
                    with self.assertRaises(api.ModelError) as caught:
                        api.test(profile)
                    self.assertNotIn("secret-test-key", str(caught.exception))
                    self.assertEqual(len(self.server.calls), 1)
                    self.assertEqual(api.active(), api.LOCAL)
