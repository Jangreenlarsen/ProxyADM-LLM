import contextlib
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


if __name__ == "__main__":
    unittest.main()
