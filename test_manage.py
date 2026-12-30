import http.client
import tempfile
import threading
import unittest
from pathlib import Path

import manage as m

KEY = "k" * 64
UNIT = """[Service]
ExecStart=/opt/llm-server/x/llama-server --model /srv/llm-server/models/a-00001.gguf --alias demo-35b --host 0.0.0.0 --port 8443 \\
  --api-key-file /etc/llm-server/api-key --ctx-size 32768 --threads 12
"""


class Status(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        for path, text in ((m.UNIT_FILE, UNIT), (m.VERSION_FILE, "0.5.0\n"), ("proc/meminfo", "MemTotal: 2000 kB\nMemFree: 5 kB\nMemAvailable: 1500 kB\n"),
                           ("proc/uptime", "3600.5 100\n"), ("proc/loadavg", "1.50 1 1 1/2 3\n"), (f"{m.MODEL_DIR}/a-00001.gguf", "x" * 10),
                           (f"{m.MODEL_DIR}/b.gguf.part", "xy"), (f"{m.MODEL_DIR}/note.txt", "nej")):
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text, encoding="utf-8")
        self.root = str(root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_report_reads_the_unit_the_disk_and_the_memory(self):
        s = m.status(8443, "unused", self.root, service=lambda: "active", api=lambda *_: "ok")
        self.assertEqual((s["version"], s["service"], s["api"], s["model"], s["model_file"], s["context"]),
                         ("0.5.0", "active", "ok", "demo-35b", "a-00001.gguf", 32768))
        self.assertEqual(s["models"], [{"file": "a-00001.gguf", "bytes": 10}, {"file": "b.gguf.part", "bytes": 2}])
        self.assertEqual(s["ram"], {"total": 2048000, "available": 1536000})
        self.assertEqual((s["uptime"], s["load"]), (3600, 1.5))
        self.assertGreater(s["disk"]["total"], 0)

    def test_an_empty_machine_gives_empty_values_not_an_error(self):
        with tempfile.TemporaryDirectory() as empty:
            s = m.status(8443, "unused", empty, service=lambda: "unknown", api=lambda *_: "down")
        self.assertEqual((s["model"], s["models"], s["context"], s["disk"]["total"], s["uptime"]), ("", [], 0, None, None))


class Http(unittest.TestCase):
    def setUp(self):
        self.orders = []

        def submit(raw):
            if raw == b"nej":
                raise m.Refused(409, "optaget")
            self.orders.append(raw)
            return {"ok": True}
        self.server = m.Server(("127.0.0.1", 0), KEY, None, lambda: {"model": "demo"}, submit)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def ask(self, path, auth=None, method="GET", body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        try:
            c.request(method, path, body=body, headers={} if auth is None else {"Authorization": auth})
            r = c.getresponse()
            return r.status, r.read().decode()
        finally:
            c.close()

    def test_only_the_right_key_gets_an_answer(self):
        self.assertEqual(self.ask("/status", f"Bearer {KEY}"), (200, '{"model": "demo"}'))
        for auth in (None, "", "Bearer ", "Bearer " + "x" * 64, KEY, "Bearer æ"):
            code, body = self.ask("/status", auth)
            self.assertEqual(code, 401, auth)
            self.assertNotIn("demo", body)

    def test_nothing_but_status_and_action(self):
        self.assertEqual(self.ask("/", f"Bearer {KEY}")[0], 404)
        self.assertEqual(self.ask("/status?x=1", f"Bearer {KEY}")[0], 404)
        self.assertEqual(self.ask("/status", f"Bearer {KEY}", "POST")[0], 404)
        self.assertEqual(self.ask("/action", f"Bearer {KEY}")[0], 404)
        self.assertEqual(self.ask("/status", f"Bearer {KEY}", "PUT")[0], 501)

    def test_an_order_needs_the_key_and_has_a_size_limit(self):
        self.assertEqual(self.ask("/action", "Bearer forkert", "POST", b"{}")[0], 401)
        self.assertEqual(self.ask("/action", f"Bearer {KEY}", "POST", b"x" * (m.MAX_BODY + 1))[0], 413)
        self.assertEqual(self.orders, [])
        self.assertEqual(self.ask("/action", f"Bearer {KEY}", "POST", b"{}"), (202, '{"ok": true}'))
        self.assertEqual(self.ask("/action", f"Bearer {KEY}", "POST", b"nej"), (409, '{"error": "optaget"}'))


if __name__ == "__main__":
    unittest.main()
