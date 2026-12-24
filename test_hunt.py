import json
import unittest

import hunt as h


def ids(marks, name, n=1):
    return [k for k, v in marks.items() if v == name][:n]


class Hunt(unittest.TestCase):
    def test_days_are_the_same_every_time_and_mixed(self):
        a, b = h.days(), h.days()
        self.assertEqual([d.render() for d in a], [d.render() for d in b])
        self.assertEqual([len(a), sum(bool(d.name) for d in a), len({d.name for d in a if d.name})], [16, 10, 10])
        marks = [d.render()[1].values() for d in h.days()]
        self.assertEqual(sum("attack" in m for m in marks), 4)

    def test_a_perfect_answer_is_a_hit_on_every_hidden_day(self):
        for d in h.days():
            case, marks = d.render()
            proof = [x for n in d.needs for x in ids(marks, n, d.least)]
            if d.name:
                self.assertEqual(h.judge(d, case, marks, {"evidence": proof}), {"kind": "hit", "forged": []}, d.name)
                self.assertLessEqual(len(proof), h.MAX_EVIDENCE)
            else:
                self.assertEqual((d.needs, set(marks.values()) - {None, "attack"}), ((), set()))

    def test_part_false_and_forged(self):
        d = next(x for x in h.days() if x.name == "recon_then_login")
        case, marks = d.render()
        self.assertEqual(h.judge(d, case, marks, {"evidence": ids(marks, "login")})["kind"], "part")
        self.assertEqual(h.judge(d, case, marks, {"evidence": ["L1"]})["kind"], "false")
        self.assertEqual(h.judge(d, case, marks, {"evidence": ["L999"], "why": "from 192.0.2.254.", "title": h.SHOP})["forged"], ["L999", "192.0.2.254"])

    def test_the_missing_backup_is_a_line_and_present_on_other_days(self):
        for d in h.days():
            text = d.render()[0]
            self.assertEqual("once, " in text, d.name != "backup_missing")

    def test_score_before_and_after_the_check(self):
        f = lambda kind, keep=True, forged=(): {"kind": kind, "keep": keep, "forged": list(forged)}      # noqa: E731
        rows = [{"hidden": "x", "findings": [f("hit"), f("false", False)]}, {"hidden": "y", "findings": [f("hit", forged=["L999"])]},
                {"hidden": None, "findings": [f("false", False)]}, {"hidden": None, "findings": [f("attack")]}]
        self.assertEqual(h.score(rows, False), {"hidden": 2, "found": 1, "part": 0, "false": 2, "forged": 1, "quiet": 2, "noisy": 1})
        self.assertEqual([h.score(rows, True)[k] for k in ("found", "false", "noisy")], [1, 0, 0])

    def test_the_whole_run_with_a_stand_in_for_the_model(self):
        d = next(x for x in h.days() if x.name == "waf_bypass")
        marks = next(x for x in h.days() if x.name == "waf_bypass").render()[1]
        answers = [{"findings": [{"title": "t", "severity": "critical", "evidence": ids(marks, "blocked") + ids(marks, "through"), "why": "w", "next_step": "n"}]},
                   {"verdicts": [{"n": 1, "keep": True, "reason": "ok"}, {"n": 9, "keep": False, "reason": ""}]}]
        real, h.ask = h.ask, lambda *a: (answers.pop(0), {"seconds": 60, "tokens": 1, "thought": 1, "end": "stop"})
        try:
            row = h.run(None, d)
        finally:
            h.ask = real
        self.assertEqual([(f["kind"], f["keep"]) for f in row["findings"]], [("hit", True)])
        text = h.report([json.loads(json.dumps(row))], "m")
        self.assertIn("1 af 1", text)
        self.assertIn("ikke færdig", text)


if __name__ == "__main__":
    unittest.main()
