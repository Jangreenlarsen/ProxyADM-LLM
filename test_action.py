import contextlib
import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path

import action as a
import manage as m

UNIT = "[Service]\nExecStart=/x/llama-server --model /srv/llm-server/models/f.gguf --alias {} --port 8443\n"
IDLE = {"llm-server.service": "active"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for folder in (m.MODEL_DIR, Path(m.UNIT_FILE).parent, Path(m.REQUEST_FILE).parent, Path(m.ACTION_FILE).parent):
            (self.root / folder).mkdir(parents=True, exist_ok=True)
        self.alias("gemma-4-26b-a4b")
        self.have("26b")
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def alias(self, name):
        (self.root / m.UNIT_FILE).write_text(UNIT.format(name), encoding="utf-8")

    def have(self, key, suffix=""):
        for name, _size in m.CATALOG[key]["parts"]:
            (self.root / m.MODEL_DIR / (name + suffix)).write_text("x", encoding="utf-8")

    def files(self):
        return sorted(p.name for p in (self.root / m.MODEL_DIR).iterdir())

    def state(self, unit, table=None):
        return (table or IDLE).get(unit, "inactive")

    def order(self, action, model, table=None):
        return m.order(json.dumps({"action": action, "model": model}).encode(), str(self.root), lambda u: self.state(u, table))

    def request(self, text):
        (self.root / m.REQUEST_FILE).write_text(text, encoding="utf-8")

    def done(self):
        return json.loads((self.root / m.ACTION_FILE).read_text(encoding="utf-8"))


class Catalog(unittest.TestCase):
    def test_the_catalog_is_the_one_install_sh_downloads(self):
        text = (Path(__file__).parent / "install.sh").read_text(encoding="utf-8")
        blocks = dict(re.findall(r'^  (\w+)\) M_REPO=(.*?);;', text, re.S | re.M))
        self.assertEqual(set(blocks), set(m.CATALOG))
        for key, block in blocks.items():
            c = m.CATALOG[key]
            self.assertEqual(re.search(r"M_NAME=([\w.-]+)", block).group(1), c["name"])
            self.assertEqual(int(re.search(r"NEED_RAM=(\d+)", block).group(1)), c["ram_gb"])
            parts = re.findall(r"([\w.-]+\.gguf) (\d+) [0-9a-f]{64}", block)
            self.assertEqual([(f, int(s)) for f, s in parts], list(c["parts"]))


class Order(Base):
    def test_a_valid_order_is_left_for_root(self):
        self.assertEqual(self.order("use", "qwen4"), {"action": "use", "model": "qwen4"})
        self.assertEqual(json.loads((self.root / m.REQUEST_FILE).read_text(encoding="utf-8")), {"action": "use", "model": "qwen4"})
        with self.assertRaisesRegex(m.Refused, "i gang"):
            self.order("use", "e4b")

    def test_what_is_refused(self):
        for raw in (b"", b"[]", b'{"action":"use"}', b'{"action":"rm","model":"26b"}', b'{"action":"use","model":"../x"}', b'{"action":"use","model":["26b"]}',
                    b'{"action":"use","model":"qwen4","url":"http://x"}'):
            with self.assertRaises(m.Refused, msg=raw):
                m.order(raw, str(self.root), self.state)
        for action, model, text in (("delete", "26b", "i brug"), ("delete", "qwen4", "ikke på serveren"), ("use", "26b", "allerede")):
            with self.assertRaisesRegex(m.Refused, text):
                self.order(action, model)
        with self.assertRaisesRegex(m.Refused, "prøve"):
            self.order("use", "qwen4", {"llm-hunt.service": "active"})
        self.assertFalse((self.root / m.REQUEST_FILE).exists())

    def test_an_order_root_has_not_taken_yet_counts_as_running_and_progress_is_counted(self):
        self.order("use", "qwen4")
        self.assertEqual(m.last_action(str(self.root), self.state), {"state": "running", "action": "use", "model": "qwen4"})
        (self.root / m.MODEL_DIR / (m.CATALOG["qwen4"]["parts"][0][0] + ".part")).write_text("abc", encoding="utf-8")
        got = {c["key"]: (c["got"], c["partial"], c["have"]) for c in m.catalog(self.root / m.MODEL_DIR, "gemma-4-26b-a4b")}
        self.assertEqual(got, {"26b": (1, False, True), "e4b": (0, False, False), "qwen4": (3, True, False)})

    def test_the_active_model_can_be_started_again_when_the_service_is_down(self):
        self.assertEqual(self.order("use", "26b", {"llm-server.service": "failed"})["model"], "26b")

    def test_an_interrupted_action_does_not_block_for_ever(self):
        (self.root / m.ACTION_FILE).write_text('{"state":"running","action":"use","model":"qwen4"}', encoding="utf-8")
        self.assertEqual(m.last_action(str(self.root), self.state)["state"], "failed")
        self.order("use", "qwen4")


class Action(Base):
    def run_ok(self, args):
        self.calls.append(args[-2:])
        self.alias(m.CATALOG[args[-1]]["name"])
        return 0, ""

    def main(self, run=None, table=None):
        return a.main(str(self.root), run or self.run_ok, lambda u: self.state(u, table), lambda: 5.0)

    def test_use_runs_the_installer_and_removes_the_request(self):
        self.request('{"action":"use","model":"qwen4"}')
        self.main()
        self.assertEqual(self.calls, [["--model", "qwen4"]])
        self.assertEqual((self.done()["state"], self.done()["model"]), ("ok", "qwen4"))
        self.assertFalse((self.root / m.REQUEST_FILE).exists())

    def test_a_failed_switch_puts_the_old_model_back(self):
        def run(args):
            self.calls.append(args[-1])
            if args[-1] == "qwen4":
                self.alias("qwen4-35b-a3b")
                return 1, "henter\nFEJL: tjenesten kunne ikke starte\n"
            self.alias("gemma-4-26b-a4b")
            return 0, ""
        self.request('{"action":"use","model":"qwen4"}')
        self.main(run, {"llm-server.service": "inactive"})
        self.assertEqual(self.calls, ["qwen4", "26b"])
        self.assertEqual(self.done()["state"], "failed")
        self.assertIn("sat tilbage", self.done()["error"])

    def test_a_download_that_fails_leaves_the_running_model_alone(self):
        def run(args):
            self.calls.append(args[-1])
            return 1, "FEJL: for lidt diskplads i /srv: der skal bruges 37 GB, og der er 3 GB ledig. Med --make-room slettes de andre modeller først\n"
        self.request('{"action":"use","model":"qwen4"}')
        self.main(run)
        self.assertEqual(self.calls, ["qwen4"])
        self.assertIn("Slet en model først", self.done()["error"])
        self.assertNotIn("--make-room", self.done()["error"])

    def test_delete_removes_only_that_model(self):
        self.have("qwen4")
        self.have("e4b", ".part")
        self.request('{"action":"delete","model":"qwen4"}')
        self.main()
        self.assertEqual(self.files(), ["gemma-4-26B-A4B-it-Q4_0.gguf", "gemma-4-E4B-it-Q4_0.gguf.part"])
        self.assertEqual(self.done()["state"], "ok")

    def test_delete_waits_for_a_change_started_elsewhere(self):
        self.have("qwen4")
        self.request('{"action":"delete","model":"qwen4"}')
        a.main(str(self.root), self.run_ok, self.state, lambda: 5.0, contextlib.contextmanager(lambda root: iter([False])))
        self.assertEqual((self.done()["state"], len(self.files())), ("failed", 4))
        self.assertIn("en anden ændring", self.done()["error"])

    def test_a_folder_in_place_of_the_order_is_removed(self):
        (self.root / m.REQUEST_FILE).mkdir()
        (self.root / m.REQUEST_FILE / "x").write_text("x", encoding="utf-8")
        self.main()
        self.assertFalse((self.root / m.REQUEST_FILE).exists())
        self.assertEqual(self.calls, [])

    def test_root_checks_again(self):
        self.request('{"action":"delete","model":"26b"}')
        self.main()
        self.assertEqual((self.done()["state"], len(self.files())), ("failed", 1))
        for bad in ('{"action":"delete","model":"../../etc"}', "ikke json", "x" * 5000):
            (self.root / m.ACTION_FILE).unlink(missing_ok=True)
            self.request(bad)
            self.main()
            self.assertFalse((self.root / m.ACTION_FILE).exists())
            self.assertFalse((self.root / m.REQUEST_FILE).exists())
        self.assertEqual(self.calls, [])


URL = "https://huggingface.co/org/repo/resolve/main/sub/My_Model-Q4-00001-of-00002.gguf"
BODY = (b"GGUF-del-1", b"GGUF-del-to")
PARTS = tuple(f"My_Model-Q4-{i:05d}-of-00002.gguf" for i in (1, 2))


def hugging(url, body=BODY):
    """Hugging Faces to svar for en delt model i en undermappe."""
    if "/revision/" in url:
        return {"sha": "a" * 40}
    return [{"type": "file", "path": f"sub/{n}", "lfs": {"oid": hashlib.sha256(b).hexdigest(), "size": len(b)}} for n, b in zip(PARTS, body)]


class Add(Base):
    def setUp(self):
        super().setUp()
        (self.root / "proc").mkdir()
        (self.root / "proc/meminfo").write_text("MemTotal: 64000000 kB\n", encoding="utf-8")
        self.key = m.url_key(URL)

    def curl(self, args):
        self.calls.append(args[-1])
        out = Path(args[args.index("-o") + 1])
        out.write_bytes(BODY[PARTS.index(out.name[:-len(".part")])])
        return 0, ""

    def add(self, run=None, get=hugging, url=URL):
        self.request(json.dumps({"action": "add", "model": "c0000000000", "url": url}))
        a.main(str(self.root), run or self.curl, self.state, lambda: 5.0, get=get)
        return self.done()

    def test_every_part_is_fetched_checked_and_registered(self):
        done = self.add()
        self.assertEqual((done["state"], done["model"]), ("ok", self.key))          # nøglen kommer af adressen, ikke af bestillingen
        self.assertEqual(self.calls, [f"https://huggingface.co/org/repo/resolve/{'a' * 40}/sub/{n}" for n in PARTS])
        self.assertTrue(set(PARTS) <= set(self.files()))
        entry = next(c for c in m.catalog(self.root / m.MODEL_DIR, "gemma-4-26b-a4b", m.known(self.root)) if c["key"] == self.key)
        self.assertEqual((entry["name"], entry["ram_gb"], entry["have"], entry["partial"], entry["custom"]), ("my_model-q4", 4, True, False, True))
        self.assertEqual(m.model_spec(self.key, str(self.root)).splitlines()[:2],
                         ["my_model-q4 4 16384", f"{PARTS[0]} {len(BODY[0])} {hashlib.sha256(BODY[0]).hexdigest()}"])

    def test_a_broken_download_can_be_resumed_and_shows_as_partial(self):
        done = self.add(lambda args: (22, "curl: fejl"))
        self.assertEqual(done["state"], "failed")
        self.assertIn("fortsætter", done["error"])
        entry = next(c for c in m.catalog(self.root / m.MODEL_DIR, "x", m.known(self.root)) if c["key"] == self.key)
        self.assertEqual((entry["have"], entry["partial"]), (False, True))
        self.assertEqual(self.add(get=lambda url: self.fail("posten findes; der spørges ikke igen"))["state"], "ok")

    def test_using_a_half_fetched_model_finishes_the_download_first(self):
        self.add(lambda args: (22, ""))

        def run(args):
            if args[0] == "curl":
                return self.curl(args)
            self.calls.append("install " + args[-1])
            return 0, ""
        self.request(json.dumps({"action": "use", "model": self.key}))
        a.main(str(self.root), run, self.state, lambda: 7.0)
        self.assertEqual((self.done()["state"], self.calls[-1], len(self.calls)), ("ok", "install " + self.key, 3))

    def test_a_wrong_checksum_deletes_the_file(self):
        done = self.add(get=lambda url: hugging(url, (b"GGUF-noget-", BODY[1])))
        self.assertEqual(done["state"], "failed")
        self.assertIn("kontrolsummen", done["error"])
        self.assertNotIn(PARTS[0] + ".part", self.files())
        self.assertNotIn(PARTS[0], self.files())

    def test_what_is_not_fetched(self):
        cases = [(lambda u: {"sha": "x"}, "kan ikke læses"),
                 (lambda u: hugging(u) if "/revision/" in u else [], "findes ikke"),
                 (lambda u: hugging(u) if "/revision/" in u else [{**t, "lfs": {"oid": t["lfs"]["oid"], "size": 10**11}} for t in hugging(u)], "GB RAM")]
        for get, text in cases:
            done = self.add(get=get)
            self.assertEqual(done["state"], "failed", text)
            self.assertIn(text, done["error"])
        self.assertEqual((self.calls, m.registry(self.root)), ([], {}))

    def test_only_gguf_files_on_hugging_face(self):
        for url in ("http://huggingface.co/o/r/resolve/main/a.gguf", "https://example.org/o/r/resolve/main/a.gguf", "https://huggingface.co/o/r/resolve/main/a.bin",
                    "https://huggingface.co/o/r/resolve/main/../../a.gguf", "https://huggingface.co/o/r/resolve/main/a.gguf?x=1", "https://huggingface.co.example.org/o/r/resolve/main/a.gguf"):
            self.assertEqual(m.url_key(url), "", url)
            with self.assertRaises(m.Refused, msg=url):
                m.order(json.dumps({"action": "add", "url": url}).encode(), str(self.root), self.state)
        self.assertEqual(m.url_key(URL.replace("/resolve/", "/blob/") + "?download=true"), self.key)

    def test_an_added_model_can_be_used_and_deleted(self):
        self.add()
        self.assertEqual(m.order(json.dumps({"action": "use", "model": self.key}).encode(), str(self.root), self.state)["model"], self.key)
        (self.root / m.REQUEST_FILE).unlink()
        self.request(json.dumps({"action": "delete", "model": self.key}))
        a.main(str(self.root), self.curl, self.state, lambda: 6.0)
        self.assertEqual(self.done()["state"], "ok")
        self.assertEqual((m.registry(self.root), [f for f in self.files() if f.startswith("My_")]), ({}, []))

    def test_a_tampered_registry_entry_is_ignored(self):
        good = {"name": "ok", "ram_gb": 4, "parts": [["a.gguf", 1, "0" * 64]]}
        bad = [{**good, "name": "a b"}, {**good, "name": "a\nExecStart=x"}, {**good, "parts": [["../a.gguf", 1, "0" * 64]]}, {**good, "ram_gb": "4"}, []]
        data = {f"c{i:010d}": e for i, e in enumerate(bad)}
        (self.root / m.REGISTRY_FILE).write_text(json.dumps({**data, "c1111111111": good, "26b": good}), encoding="utf-8")
        self.assertEqual(list(m.registry(self.root)), ["c1111111111"])


class ServerUpdate(Base):
    """«Søg efter opdatering» og «opdatér» fra ProxyADM: llm-update gør arbejdet; her prøves bestillingen og resultatet."""

    def setUp(self):
        super().setUp()
        (self.root / m.VERSION_FILE).parent.mkdir(parents=True, exist_ok=True)
        self.installed("0.8.0")

    def installed(self, version):
        (self.root / m.VERSION_FILE).write_text(version + "\n", encoding="utf-8")

    def ask(self, action, table=None):
        return m.order(json.dumps({"action": action}).encode(), str(self.root), lambda u: self.state(u, table))

    def run_main(self, code, output, then=None):
        def run(args):
            self.calls.append(args[-1])
            if then:
                self.installed(then)
            return code, output
        a.main(str(self.root), run, self.state, lambda: 100.0)
        return self.done()

    def test_a_newer_version_is_found_with_its_notes(self):
        self.assertEqual(self.ask("check"), {"action": "check"})
        self.assertEqual(m.last_action(str(self.root), self.state), {"state": "running", "action": "check", "model": ""})
        done = self.run_main(0, "Version 0.9.0 er klar (du har 0.8.0).\n\n- nyt i 0.9.0\n- mere\n")
        self.assertEqual((done["state"], done["action"], self.calls), ("ok", "check", ["--check"]))
        self.assertEqual(m.update_info(self.root), {"checked": 100.0, "latest": "0.9.0", "available": True, "notes": "- nyt i 0.9.0\n- mere", "error": ""})
        self.installed("0.9.0")                            # fx opdateret i menuen bagefter
        self.assertEqual((m.update_info(self.root)["available"], m.update_info(self.root)["notes"]), (False, ""))

    def test_nothing_new_and_a_failure(self):
        self.ask("check")
        self.run_main(3, "Du har den nyeste version (0.8.0).\n")
        self.assertEqual((m.update_info(self.root)["latest"], m.update_info(self.root)["available"]), ("0.8.0", False))
        self.ask("check")
        done = self.run_main(1, "FEJL: opdateringen kunne ikke hentes fra GitHub\n")
        self.assertEqual((done["state"], done["error"]), ("failed", "opdateringen kunne ikke hentes fra GitHub"))
        self.assertEqual(m.update_info(self.root)["error"], "opdateringen kunne ikke hentes fra GitHub")

    def test_the_update_is_installed_and_remembered(self):
        self.ask("update")
        done = self.run_main(0, "Opdateret til version 0.9.0.\n", then="0.9.0")
        self.assertEqual((done["state"], done["action"], self.calls), ("ok", "update", ["--apply"]))
        self.assertEqual((m.update_info(self.root)["latest"], m.update_info(self.root)["available"]), ("0.9.0", False))

    def test_a_failed_update_says_why(self):
        self.ask("update")
        done = self.run_main(1, "FEJL: tjenesten kunne ikke starte\nFEJL: version 0.9.0 kunne ikke installeres; version 0.8.0 kører igen\n")
        self.assertEqual(done["error"], "version 0.9.0 kunne ikke installeres; version 0.8.0 kører igen (årsag: tjenesten kunne ikke starte)")

    def test_nothing_but_the_two_words_and_not_while_the_test_runs(self):
        for raw in (b'{"action":"update","model":"26b"}', b'{"action":"update","url":"https://example.org/x.tar.gz"}', b'{"action":"check","version":"1.0.0"}'):
            with self.assertRaises(m.Refused, msg=raw):
                m.order(raw, str(self.root), self.state)
        with self.assertRaisesRegex(m.Refused, "prøve"):
            self.ask("update", {"llm-hunt.service": "active"})
        self.assertFalse((self.root / m.REQUEST_FILE).exists())
        self.assertEqual(self.ask("check", {"llm-hunt.service": "active"}), {"action": "check"})      # kun et spørgsmål til GitHub
        with self.assertRaisesRegex(m.Refused, "i gang"):
            self.ask("update")
        self.request('{"action":"update","model":"26b"}')
        self.assertIsNone(a.read_request(self.root / m.REQUEST_FILE, m.known(self.root)))


if __name__ == "__main__":
    unittest.main()
