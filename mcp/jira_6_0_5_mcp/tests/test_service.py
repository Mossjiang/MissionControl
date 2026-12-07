#!/usr/bin/env python3
"""Tests for the Jira 6.0.5 service against a local mock HTTP server."""
from __future__ import annotations

import base64
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jira_service import JiraError, JiraService, Settings  # noqa: E402

AUTH = "Basic " + base64.b64encode(b"user:pass").decode()


class MockJiraServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, handler):
        super().__init__(addr, handler)
        self.state = {"comments": [], "transitions": [], "attachments": []}


class Handler(BaseHTTPRequestHandler):
    server: MockJiraServer

    def log_message(self, *args):  # silence test logs
        return

    def _send(self, status: int, payload=None):
        body = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        if payload is not None:
            self.send_header("Content-Type", "application/json;charset=UTF-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _auth_ok(self) -> bool:
        if self.headers.get("Authorization") != AUTH:
            self._send(401, {"errorMessages": ["unauthorized"], "errors": {}})
            return False
        return True

    def do_GET(self):
        if not self._auth_ok():
            return
        parsed = urlparse(self.path)
        if parsed.path == "/rest/api/2/serverInfo":
            self._send(200, {"baseUrl": "http://mock", "version": "6.0.5", "buildNumber": 6102, "serverTitle": "Mock JIRA"})
        elif parsed.path == "/rest/api/2/search":
            jql = parse_qs(parsed.query).get("jql", [""])[0]
            if "boom" in jql:
                self._send(400, {"errorMessages": ["bad jql"], "errors": {}})
                return
            self._send(
                200,
                {
                    "total": 1,
                    "issues": [
                        {
                            "key": "DEMO-1",
                            "id": "1",
                            "fields": {
                                "summary": "Test issue",
                                "status": {"name": "进行中"},
                                "issuetype": {"name": "任务"},
                                "project": {"key": "DEMO", "name": "维护"},
                                "assignee": {"displayName": "Tester"},
                                "created": "2026-12-01T10:00:00.000+0800",
                                "updated": "2026-12-04T10:00:00.000+0800",
                                "attachment": [],
                            },
                        }
                    ],
                },
            )
        elif parsed.path == "/rest/api/2/issue/DEMO-1":
            self._send(
                200,
                {
                    "key": "DEMO-1",
                    "id": "1",
                    "fields": {
                        "summary": "Test issue",
                        "description": "A test issue",
                        "status": {"name": "进行中"},
                        "issuetype": {"name": "任务"},
                        "project": {"key": "DEMO", "name": "维护"},
                        "assignee": {"displayName": "Tester"},
                        "reporter": {"displayName": "Reporter"},
                        "priority": {"name": "Medium"},
                        "labels": ["probe"],
                        "components": [{"name": "Backend"}],
                        "created": "2026-12-01T10:00:00.000+0800",
                        "updated": "2026-12-04T10:00:00.000+0800",
                        "attachment": [],
                        "resolution": None,
                        "comment": {
                            "comments": [
                                {
                                    "id": "c1",
                                    "author": {"displayName": "Tester"},
                                    "body": "hello",
                                    "created": "2026-12-04T10:00:00.000+0800",
                                }
                            ]
                        },
                    },
                },
            )
        elif parsed.path == "/rest/api/2/issue/DEMO-1/transitions":
            self._send(
                200,
                {
                    "transitions": [
                        {"id": "4", "name": "开始进行", "to": {"id": "3", "name": "进行中"}},
                        {"id": "2", "name": "关闭问题", "to": {"id": "6", "name": "问题关闭"}},
                    ]
                },
            )
        else:
            self._send(404, {"errorMessages": [f"not found: {parsed.path}"], "errors": {}})

    def do_POST(self):
        if not self._auth_ok():
            return
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        if parsed.path == "/rest/api/2/issue/DEMO-1/comment":
            payload = json.loads(raw.decode("utf-8"))
            comment = {
                "id": "51502",
                "body": payload.get("body"),
                "author": {"displayName": "Tester"},
                "created": "2026-12-04T12:31:41.349+0800",
            }
            self.server.state["comments"].append(comment)
            self._send(201, comment)
        elif parsed.path == "/rest/api/2/issue/DEMO-1/transitions":
            payload = json.loads(raw.decode("utf-8"))
            self.server.state["transitions"].append(payload)
            self._send(204, None)
        elif parsed.path == "/rest/api/2/issue/DEMO-1/attachments":
            token = self.headers.get("X-Atlassian-Token")
            if token not in {"nocheck", "no-check"}:
                self._send(403, {"errorMessages": ["missing X-Atlassian-Token"], "errors": {}})
                return
            content_type = self.headers.get("Content-Type", "")
            if not content_type.startswith("multipart/form-data"):
                self._send(400, {"errorMessages": ["not multipart"], "errors": {}})
                return
            filename = "unknown"
            marker = b'filename="'
            if marker in raw:
                start = raw.index(marker) + len(marker)
                end = raw.index(b'"', start)
                filename = raw[start:end].decode("utf-8", "replace")
            attachment = {
                "id": "att1",
                "filename": filename,
                "size": len(raw),
                "mimeType": "image/png" if filename.endswith(".png") else "application/octet-stream",
                "created": "2026-12-04T12:00:00.000+0800",
                "author": {"displayName": "Tester"},
                "content": "http://mock/attachment/att1",
            }
            self.server.state["attachments"].append(
                {"filename": filename, "raw": raw.decode("latin-1"), "token": token}
            )
            self._send(200, [attachment])
        else:
            self._send(404, {"errorMessages": [f"not found: {parsed.path}"], "errors": {}})


class JiraServiceTests(unittest.TestCase):
    def setUp(self):
        self.httpd = MockJiraServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.settings = Settings(
            base_url=f"http://127.0.0.1:{self.httpd.server_address[1]}",
            user="user",
            password="pass",
            allowed_roots=[self.root],
            transition_allowlist={"DEMO": {"开始进行"}},
        )
        self.service = JiraService(self.settings)

    def tearDown(self):
        self.service.close()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def test_server_info(self):
        info = self.service.server_info()
        self.assertEqual(info["version"], "6.0.5")
        self.assertEqual(info["buildNumber"], 6102)

    def test_search(self):
        issues = self.service.search_issues("assignee = currentUser()", max_results=5)
        self.assertEqual(issues[0]["key"], "DEMO-1")
        self.assertEqual(issues[0]["status"], "进行中")
        self.assertEqual(issues[0]["project"]["key"], "DEMO")
        self.assertTrue(issues[0]["url"].endswith("/browse/DEMO-1"))

    def test_search_error(self):
        with self.assertRaises(JiraError) as ctx:
            self.service.search_issues("boom")
        self.assertIn("400", str(ctx.exception))

    def test_get_issue(self):
        issue = self.service.get_issue("DEMO-1")
        self.assertEqual(issue["summary"], "Test issue")
        self.assertEqual(issue["reporter"], "Reporter")
        self.assertEqual(issue["comments"][0]["body"], "hello")
        self.assertEqual(issue["labels"], ["probe"])

    def test_add_comment(self):
        result = self.service.add_comment("DEMO-1", "MCP probe test")
        self.assertEqual(result["id"], "51502")
        self.assertEqual(self.httpd.state["comments"][0]["body"], "MCP probe test")

    def test_get_transitions(self):
        transitions = self.service.get_transitions("DEMO-1")
        self.assertEqual([t["name"] for t in transitions], ["开始进行", "关闭问题"])

    def test_transition_allowed(self):
        result = self.service.transition_issue("DEMO-1", "开始进行")
        self.assertTrue(result["ok"])
        self.assertEqual(self.httpd.state["transitions"][0]["transition"]["id"], "4")

    def test_transition_denied_by_allowlist(self):
        with self.assertRaises(JiraError) as ctx:
            self.service.transition_issue("DEMO-1", "关闭问题")
        self.assertIn("not allowlisted", str(ctx.exception))

    def test_transition_denied_without_allowlist(self):
        service = JiraService(Settings(base_url=self.settings.base_url, user="user", password="pass"))
        try:
            with self.assertRaises(JiraError) as ctx:
                service.transition_issue("DEMO-1", "开始进行")
            self.assertIn("no transition allowlist", str(ctx.exception))
        finally:
            service.close()

    def test_upload_attachment(self):
        shot = self.root / "shot.png"
        shot.write_bytes(b"\x89PNG\r\n\x1a\nfake-image")
        result = self.service.upload_attachment("DEMO-1", str(shot))
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["attachments"][0]["filename"], "shot.png")
        raw = self.httpd.state["attachments"][0]["raw"]
        self.assertIn("shot.png", raw)
        self.assertIn("fake-image", raw)
        self.assertEqual(self.httpd.state["attachments"][0]["token"], "nocheck")

    def test_upload_outside_root_rejected(self):
        with tempfile.TemporaryDirectory() as other:
            path = Path(other) / "shot.png"
            path.write_bytes(b"png")
            with self.assertRaises(JiraError) as ctx:
                self.service.upload_attachment("DEMO-1", str(path))
            self.assertIn("outside allowed roots", str(ctx.exception))

    def test_upload_extension_rejected(self):
        bad = self.root / "bad.exe"
        bad.write_bytes(b"exe")
        with self.assertRaises(JiraError) as ctx:
            self.service.upload_attachment("DEMO-1", str(bad))
        self.assertIn("not allowed", str(ctx.exception))

    def test_upload_base64(self):
        payload = base64.b64encode(b"\x89PNG\r\n\x1a\ninline").decode()
        result = self.service.upload_attachment_base64("DEMO-1", "inline.png", payload)
        self.assertEqual(result["attachments"][0]["filename"], "inline.png")

    def test_attach_screenshots(self):
        shot = self.root / "checkout.png"
        shot.write_bytes(b"\x89PNG\r\n\x1a\ncheckout")
        log = self.root / "console.log"
        log.write_text("ok", encoding="utf-8")
        result = self.service.attach_screenshots(
            "DEMO-1", [str(shot), str(log)], caption="Frontend adjustment evidence"
        )
        self.assertEqual(result["count"], 2)
        body = self.httpd.state["comments"][0]["body"]
        self.assertIn("Screenshot evidence", body)
        self.assertIn("!checkout.png!", body)
        self.assertIn("[^console.log]", body)

    def test_upload_requires_roots(self):
        service = JiraService(Settings(base_url=self.settings.base_url, user="user", password="pass"))
        try:
            shot = self.root / "shot.png"
            shot.write_bytes(b"png")
            with self.assertRaises(JiraError) as ctx:
                service.upload_attachment("DEMO-1", str(shot))
            self.assertIn("no attachment roots", str(ctx.exception))
        finally:
            service.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
