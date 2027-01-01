import hashlib
import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock

import fabric
import plan
import r4


class Planner(unittest.TestCase):
    def test_exact_threshold(self):
        with tempfile.TemporaryDirectory() as root:
            for n, expected in [(12131, []), (12132, ["4G-direct"]),
                                (15715, ["6G-direct", "4G-direct"]),
                                (21000, ["10G-direct", "8G-direct"])]:
                attempts = plan.plan(n, root)["attempts"]
                self.assertEqual([x["profile"] for x in attempts["fabric-qwen35"]], expected)
                self.assertEqual(attempts[fabric.FABRIC], [])
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_base_digest(self):
        digest = hashlib.sha256(Path(fabric.__file__).read_bytes()).hexdigest()
        self.assertIn(digest, Path(r4.__file__).read_text("utf8"))


class Gateway(unittest.TestCase):
    def setUp(self):
        self.dispatch = Mock(server=None)
        self.http = fabric.GatewayHTTP(("127.0.0.1", 0), self.dispatch, "test")
        worker = threading.Thread(target=self.http.serve_forever, args=(0.02,))
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def send(self, path, body=None, key="test"):
        conn = HTTPConnection(*self.http.server_address, timeout=3)
        try:
            conn.request("GET" if body is None else "POST", path,
                         None if body is None else json.dumps(body),
                         {"Authorization": "Bearer " + key})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def test_auth(self):
        self.assertEqual(self.send("/health", key="wrong")[0], 401)
        self.assertEqual(self.send("/health"), (200, {"status": "ok", "backend_loaded": False}))

    def test_catalog(self):
        code, result = self.send("/v1/models")
        self.assertEqual(code, 200)
        self.assertCountEqual([row["id"] for row in result["data"]], r4.ALIASES)

    def test_bad_model(self):
        self.assertEqual(self.send("/v1/chat/completions", {"model": "other"})[0], 400)
        self.dispatch.prepare.assert_not_called()

    def test_busy(self):
        with self.http.request_lock:
            body = {"model": r4.ALIASES[0], "messages": [{"role": "user", "content": "test"}]}
            self.assertEqual(self.send("/v1/chat/completions", body)[0], 429)
        self.dispatch.prepare.assert_not_called()
