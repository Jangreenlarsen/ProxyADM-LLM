import contextlib
import hashlib
import http.client
import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import action as a
import manage as m
import upload as u

PARTS = [f"Min-Model-{i:05d}-of-00002.gguf" for i in (1, 2)]
BODY = [b"GGUF" + b"a" * 5000, b"GGUF" + b"b" * 300]


@contextlib.contextmanager
def unlocked(root):
    yield True


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for folder in (m.MODEL_DIR, m.INCOMING_DIR, Path(m.TICKET_FILE).parent, Path(m.UPLOAD_REQUEST_FILE).parent, Path(m.ACTION_FILE).parent, "proc"):
            (self.root / folder).mkdir(parents=True, exist_ok=True)
        (self.root / "proc/meminfo").write_text("MemTotal: 64000000 kB\n", encoding="utf-8")
        self.clock = 1000.0

    def tearDown(self):
        self.tmp.cleanup()

    def done(self):
        return json.loads((self.root / m.ACTION_FILE).read_text(encoding="utf-8"))


class Page(Base):
    def setUp(self):
        super().setUp()
        self.ticket = m.order(b'{"action": "ticket"}', str(self.root))["ticket"]
        self.server = u.Server(("127.0.0.1", 0), None, str(self.root), lambda: self.clock_now())
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def clock_now(self):
        import time
        return time.time() + self.clock - 1000.0

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def call(self, method, path, body=b"", ticket=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        try:
            conn.request(method, path, body, {} if ticket == "" else {"Authorization": f"Bearer {ticket or self.ticket}"})
            res = conn.getresponse()
            raw = res.read()
            return res.status, (json.loads(raw) if res.getheader("Content-Type") == "application/json" else raw), dict(res.getheaders())
        finally:
            conn.close()

    def check(self, name, size, *more):
        files = [{"name": n, "size": s} for n, s in ((name, size), *more)]
        return self.call("POST", "/check", json.dumps({"files": files}).encode())

    def test_the_page_holds_no_ticket_and_may_load_nothing_from_elsewhere(self):
        status, page, headers = self.call("GET", "/", ticket="")
        self.assertEqual(status, 200)
        self.assertNotIn(self.ticket.encode(), page)
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual(self.call("GET", "/upload.js", ticket="")[0], 200)
        self.assertEqual(self.call("GET", "/ticket.json", ticket="")[0], 404)

    def test_nothing_is_accepted_without_the_ticket(self):
        for ticket in ("", "forkert"):
            self.assertEqual(self.call("PUT", "/file/a.gguf", BODY[0], ticket)[0], 401)
            self.assertEqual(self.call("POST", "/done", b'{"files": ["a.gguf"]}', ticket)[0], 401)
        self.clock += m.TICKET_TTL + 5
        self.assertEqual(self.check("a.gguf", 10)[0], 401)
        self.assertEqual(list((self.root / m.INCOMING_DIR).iterdir()), [])

    def test_an_upload_begun_in_time_may_take_longer_than_the_ticket(self):
        self.assertEqual(self.check("a.gguf", len(BODY[0]))[0], 200)
        self.clock += m.TICKET_TTL + 600
        self.assertEqual(self.call("PUT", "/file/a.gguf", BODY[0])[0], 201)
        self.assertEqual(self.call("POST", "/done", b'{"files": ["a.gguf"]}')[0], 200)
        self.clock += u.FINISH
        self.assertEqual(self.check("a.gguf", 10)[0], 401)

    def test_files_are_received_and_handed_to_root(self):
        both = [(name, len(body)) for name, body in zip(PARTS, BODY)]
        self.assertEqual(self.check(*both[0], both[1])[0], 200)
        for name, body in zip(PARTS, BODY):
            self.assertEqual(self.call("PUT", f"/file/{name}", body)[0], 201)
        self.assertEqual(self.check("andet.gguf", 10)[0], 200)              # samme billet rydder ikke det, der er sendt
        self.assertEqual((self.root / m.INCOMING_DIR / PARTS[0]).read_bytes(), BODY[0])
        self.assertEqual(self.call("POST", "/done", json.dumps({"files": PARTS}).encode())[0], 200)
        a.main(str(self.root), None, lambda unit: "inactive", lambda: 5.0, unlocked)
        self.assertEqual(self.done()["state"], "ok", self.done())
        key = self.done()["model"]
        entry = m.registry(self.root)[key]
        self.assertEqual((entry["name"], [p[2] for p in entry["parts"]]), ("min-model", [hashlib.sha256(b).hexdigest() for b in BODY]))
        self.assertEqual(sorted(p.name for p in (self.root / m.MODEL_DIR).iterdir()), PARTS)
        self.assertFalse((self.root / m.TICKET_FILE).exists())             # billetten gælder én upload
        self.assertEqual(self.check("b.gguf", 10)[0], 401)

    def test_what_is_not_received(self):
        self.assertEqual(self.call("PUT", "/file/a.gguf", b"ikke en model")[0], 400)
        for name in ("..%2Fa.gguf", "a.bin", ".skjult.gguf", "a%20b.gguf"):
            self.assertEqual(self.call("PUT", f"/file/{name}", BODY[0])[0], 400, name)
        self.assertEqual(self.check("a.gguf", 10**15)[0], 400)
        (self.root / m.MODEL_DIR / "findes.gguf").write_bytes(b"GGUF")
        self.assertEqual(self.check("findes.gguf", 10)[0], 409)
        self.assertEqual(self.call("POST", "/done", b'{"files": ["mangler.gguf"]}')[0], 400)
        self.assertFalse((self.root / m.UPLOAD_REQUEST_FILE).exists())
        self.assertEqual([p.name for p in (self.root / m.INCOMING_DIR).iterdir() if p.name != ".ticket"], [])

    def test_what_root_would_refuse_is_refused_before_anything_is_sent(self):
        for args, text in ((("a.gguf", 60 * 10**9), "GB RAM"), ((PARTS[0], 10), "alle delene"), (("a.gguf", 10, ("b.gguf", 10)), "alle delene"),
                           ((m.CATALOG["e4b"]["parts"][0][0], 10), "findes allerede")):
            status, body, _h = self.check(*args)
            self.assertEqual(status, 400, args)
            self.assertIn(text, body["error"])

    def test_all_parts_together_must_fit_on_the_disk(self):
        usage = shutil.disk_usage(self.root)._replace(free=u.SPARE + 5000)
        with mock.patch.object(u.shutil, "disk_usage", return_value=usage):
            self.assertEqual(self.check(PARTS[0], 3000, (PARTS[1], 1000))[0], 200)
            self.assertEqual(self.check(PARTS[0], 3000, (PARTS[1], 3000))[0], 507)

    def test_what_an_abandoned_upload_left_is_removed_after_an_hour(self):
        folder = self.root / m.INCOMING_DIR
        left = folder / "a.gguf.part"
        left.write_bytes(b"GGUF")
        self.server.sweep()
        self.assertTrue(left.exists())                                      # den er ny
        self.clock += u.IDLE + 60
        (self.root / m.UPLOAD_REQUEST_FILE).write_text("{}", encoding="utf-8")
        self.server.sweep()
        self.assertTrue(left.exists())                                      # en bestilling venter
        (self.root / m.UPLOAD_REQUEST_FILE).unlink()
        (self.root / m.ACTION_FILE).write_text(json.dumps({"state": "running", "action": "upload", "started": self.clock_now()}), encoding="utf-8")
        self.server.sweep()
        self.assertTrue(left.exists())                                      # root arbejder med filerne
        (self.root / m.ACTION_FILE).unlink()
        self.server.sweep()
        self.assertFalse(left.exists())

    def test_a_new_ticket_clears_what_an_old_upload_left(self):
        (self.root / m.INCOMING_DIR / "gammel.gguf").write_bytes(b"GGUF")
        self.assertEqual(self.check("a.gguf", 10)[0], 200)
        self.assertFalse((self.root / m.INCOMING_DIR / "gammel.gguf").exists())


class Register(Base):
    def upload(self, files: dict, names=None):
        for name, body in files.items():
            (self.root / m.INCOMING_DIR / name).write_bytes(body)
        (self.root / m.UPLOAD_REQUEST_FILE).write_text(json.dumps({"files": names or list(files)}), encoding="utf-8")
        a.main(str(self.root), None, lambda unit: "inactive", lambda: 5.0, unlocked)
        return self.done()

    def test_nothing_is_left_when_the_second_part_fails(self):
        real = a.inspect

        def failing(path):
            if path.name == PARTS[1]:
                raise OSError(5, "I/O-fejl")
            return real(path)
        with mock.patch.object(a, "inspect", failing), self.assertRaises(OSError):
            self.upload(dict(zip(PARTS, BODY)))
        self.assertEqual((self.left(), m.registry(self.root), self.done()["state"]), ([], {}, "failed"))

    def test_nothing_is_left_when_the_move_is_stopped_halfway(self):
        real = a.move

        def stopped(path, target, info):
            if path.name == PARTS[1]:
                raise KeyboardInterrupt
            real(path, target, info)
        with mock.patch.object(a, "move", stopped), self.assertRaises(KeyboardInterrupt):
            self.upload(dict(zip(PARTS, BODY)))
        self.assertEqual((self.left(), m.registry(self.root)), ([], {}))

    def test_an_uploaded_model_without_a_single_file_is_forgotten(self):
        self.assertEqual(self.upload({"a.gguf": BODY[0]})["state"], "ok")
        self.assertEqual(m.uploaded_files(str(self.root)), ["a.gguf"])
        a.prune(self.root)
        self.assertEqual(len(m.registry(self.root)), 1)
        (self.root / m.MODEL_DIR / "a.gguf").unlink()
        a.prune(self.root)
        self.assertEqual(m.registry(self.root), {})

    def test_an_upload_waits_for_another_change_to_finish(self):
        busy, waited = [True, True], []

        @contextlib.contextmanager
        def lock(root):
            yield not (busy and busy.pop())
        (self.root / m.INCOMING_DIR / "a.gguf").write_bytes(BODY[0])
        self.assertIsNone(a.register_upload(self.root, ["a.gguf"], lock, waited.append))
        self.assertEqual(waited, [a.LOCK_PAUSE] * 2)

        @contextlib.contextmanager
        def never(root):
            yield False
        (self.root / m.INCOMING_DIR / "b.gguf").write_bytes(BODY[0])
        self.assertIn("en time", a.register_upload(self.root, ["b.gguf"], never, lambda _s: None))
        self.assertFalse((self.root / m.INCOMING_DIR / "b.gguf").exists())

    def test_a_folder_with_a_model_name_does_not_stop_the_cleanup(self):
        (self.root / m.INCOMING_DIR / "a.gguf").mkdir()
        (self.root / m.UPLOAD_REQUEST_FILE).write_text('{"files": ["a.gguf"]}', encoding="utf-8")
        a.main(str(self.root), None, lambda unit: "inactive", lambda: 5.0, unlocked)
        self.assertEqual(self.done()["state"], "failed")
        self.assertFalse((self.root / m.INCOMING_DIR / "a.gguf").exists())

    def test_a_long_address_is_not_lost_between_the_service_and_root(self):
        url = "https://huggingface.co/o/r/resolve/main/" + "/".join(["d" * 150] * 4) + "/" + "f" * 150 + ".gguf"
        url += "?download=true"
        order = json.dumps({"action": "add", "url": url, "model": m.url_key(url)}).encode()
        self.assertGreater(len(order), m.MAX_BODY - 200)
        path = self.root / m.UPLOAD_REQUEST_FILE
        path.write_bytes(order + b" " * m.MAX_BODY)                           # længere end det, portalen kan sende
        self.assertEqual(a.read_request(path, {})["url"], url)

    def left(self):
        return sorted(p.name for f in (m.INCOMING_DIR, m.MODEL_DIR) for p in (self.root / f).iterdir())

    def test_root_checks_the_files_again_and_removes_what_it_refuses(self):
        for files, text in (({"a.gguf": b"nej nej"}, "ikke en GGUF"), ({PARTS[0]: BODY[0]}, "alle delene"), ({"a.gguf": BODY[0], "b.gguf": BODY[0]}, "alle delene")):
            done = self.upload(files)
            self.assertEqual(done["state"], "failed", text)
            self.assertIn(text, done["error"])
            self.assertEqual((self.left(), m.registry(self.root)), ([], {}))
            self.assertFalse((self.root / m.UPLOAD_REQUEST_FILE).exists())

    def test_an_existing_model_is_never_overwritten(self):
        (self.root / m.MODEL_DIR / "a.gguf").write_bytes(b"GGUF gammel")
        done = self.upload({"a.gguf": BODY[0]})
        self.assertIn("findes allerede", done["error"])
        self.assertEqual((self.root / m.MODEL_DIR / "a.gguf").read_bytes(), b"GGUF gammel")

    def test_a_model_too_big_for_the_memory_is_refused(self):
        (self.root / "proc/meminfo").write_text("MemTotal: 2000000 kB\n", encoding="utf-8")
        self.assertIn("GB RAM", self.upload({"a.gguf": BODY[0]})["error"])

    def test_a_request_with_other_names_is_ignored(self):
        (self.root / m.UPLOAD_REQUEST_FILE).write_text('{"files": ["../../etc/x.gguf"]}', encoding="utf-8")
        a.main(str(self.root), None, lambda unit: "inactive", lambda: 5.0, unlocked)
        self.assertFalse((self.root / m.ACTION_FILE).exists())
        self.assertFalse((self.root / m.UPLOAD_REQUEST_FILE).exists())


if __name__ == "__main__":
    unittest.main()
