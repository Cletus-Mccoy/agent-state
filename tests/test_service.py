import base64
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from agent_state.config import Agent, Config, Notify, Schedule
from agent_state.service import Service, next_run
from agent_state.web import serve


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


class ScheduleTests(unittest.TestCase):
    def test_daily(self):
        s = Schedule(daily_at="03:15")
        self.assertEqual(next_run(datetime(2026, 1, 1, 1, 0), s), datetime(2026, 1, 1, 3, 15))
        self.assertEqual(next_run(datetime(2026, 1, 1, 4, 0), s), datetime(2026, 1, 2, 3, 15))

    def test_interval_and_none(self):
        self.assertEqual(next_run(datetime(2026, 1, 1, 0, 0), Schedule(every_minutes=90)), datetime(2026, 1, 1, 1, 30))
        self.assertIsNone(next_run(datetime(2026, 1, 1), Schedule()))


class Mock(BaseHTTPRequestHandler):
    got = []

    def do_POST(self):  # noqa: N802
        Mock.got.append((self.path, self.rfile.read(int(self.headers["Content-Length"])).decode()))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.src = root / "src"
        write(self.src, "SOUL.md", "be kind")
        write(self.src, "memories/leak.md", "token: abcdef0123456789abcdef0123")
        (root / "pw").write_text("hunter2\n")
        (root / "gt").write_text("tok123\n")
        agent = Agent("hermes", self.src, ["SOUL.md", "memories/*.md"], review=["SOUL.md"])
        self.mock = HTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=self.mock.serve_forever, daemon=True).start()
        Mock.got = []
        cfg = Config(
            root / "store", "t", "t@t", {"hermes": agent},
            notify=Notify(f"http://127.0.0.1:{self.mock.server_port}", root / "gt"),
            ui_password_file=root / "pw",
        )
        self.svc = Service(cfg)
        self.httpd = serve(self.svc, "127.0.0.1", 0)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"
        self.auth = {"Authorization": "Basic " + base64.b64encode(b"u:hunter2").decode()}

    def tearDown(self):
        self.httpd.shutdown()
        self.mock.shutdown()
        self.tmp.cleanup()

    def req(self, path, method="GET", headers=None):
        r = urllib.request.Request(self.base + path, method=method, headers=headers or {}, data=b"" if method == "POST" else None)
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as ex:
            return ex.code, ex.read().decode()

    def test_auth(self):
        self.assertEqual(self.req("/healthz")[0], 200)
        self.assertEqual(self.req("/")[0], 401)
        self.assertEqual(self.req("/", headers={"Authorization": "Basic " + base64.b64encode(b"u:wrong").decode()})[0], 401)
        self.assertEqual(self.req("/", headers=self.auth)[0], 200)

    def test_post_needs_header_and_runs(self):
        self.assertEqual(self.req("/api/harvest", "POST", self.auth)[0], 403)
        code, body = self.req("/api/harvest", "POST", {**self.auth, "X-Requested-With": "agent-state"})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["summary"]["blocked"], 1)

    def test_pages_and_diff(self):
        self.svc.run(trigger="test")
        code, body = self.req("/", headers=self.auth)
        self.assertIn("hermes", body)
        code, body = self.req("/agent/hermes", headers=self.auth)
        self.assertIn("memories/leak.md", body)
        self.assertNotIn("abcdef0123", body)
        sha = self.svc.repo("hermes").log(1)[0]["sha"]
        code, body = self.req(f"/agent/hermes/commit/{sha[:12]}", headers=self.auth)
        self.assertIn("be kind", body)
        self.assertEqual(self.req("/agent/nope", headers=self.auth)[0], 404)
        self.assertEqual(self.req("/agent/hermes/commit/..%2f..", headers=self.auth)[0], 404)

    def test_escaping(self):
        write(self.src, "SOUL.md", "<script>alert(1)</script>")
        self.svc.run(trigger="test")
        sha = self.svc.repo("hermes").log(1)[0]["sha"]
        _, body = self.req(f"/agent/hermes/commit/{sha[:12]}", headers=self.auth)
        self.assertNotIn("<script>alert(1)", body)
        self.assertIn("&lt;script&gt;", body)

    def test_notification_has_no_secret_value(self):
        self.svc.run(trigger="test")
        self.assertEqual(len(Mock.got), 1)
        path, body = Mock.got[0]
        self.assertIn("token=tok123", path)
        self.assertNotIn("abcdef0123", body)
        self.assertIn("withheld", body)

    def test_metrics_and_state_survive_restart(self):
        self.svc.run(trigger="test")
        self.assertIn('agent_state_files{agent="hermes"} 1', self.svc.metrics())
        self.assertEqual(len(Service(self.svc.cfg).runs()), 1)

    def test_concurrent_run_rejected(self):
        self.svc.lock.acquire()
        try:
            self.assertIsNone(self.svc.run())
            self.assertEqual(self.req("/api/harvest", "POST", {**self.auth, "X-Requested-With": "agent-state"})[0], 409)
        finally:
            self.svc.lock.release()


if __name__ == "__main__":
    unittest.main()
