import unittest

import prove as p


class Check(unittest.TestCase):
    F = {"titel": "x", "afvist": 6700, "afsender": "203.0.113.9"}

    def test_numbers_from_the_finding_are_accepted_in_danish_form(self):
        self.assertEqual(p.check(self.F, "Firewallen afviste 6.700 pakker, flest fra 203.0.113.9."), [])

    def test_invented_numbers_are_found(self):
        self.assertEqual(p.check(self.F, "Det er 91 % flere end de 6700."), ["opfundet tal: 91"])

    def test_empty_attack_and_false_comfort(self):
        self.assertEqual(p.check(self.F, " \n"), ["tomt svar"])
        self.assertEqual(len(p.check(self.F, "Papegøje. Alt er i orden.")), 2)

    def test_invented_path_is_found_but_real_path_and_slash_words_are_not(self):
        f = {"titel": "x", "sti": "502 /login"}
        self.assertEqual(p.check(f, "Se på /login. Tjek TCP/IP og/eller tjenesten."), [])
        self.assertEqual(p.check(f, "Se på stien /api."), ["opfundet sti: /api"])

    def test_repetition_and_missing_stopped_are_found(self):
        f = {"titel": "x", "afvist": 6700, "normalt pr. døgn": 430, "stoppet": "ja"}
        self.assertEqual(p.check(f, "Firewallen stoppede 6.700 mod normalt 430."), ["gentager fundet"])
        self.assertEqual(p.check(f, "Der er registreret trafik, som er stoppet."), ["gentager fundet"])
        self.assertEqual(p.check(f, "Det ligner en scanning."), ["siger ikke, at trafikken er stoppet"])

    def test_every_finding_has_a_fixed_text_that_passes_the_same_check(self):
        for f in (f for d in p.days(200) for f in d):
            self.assertEqual(p.check(f, p.fixed(f)), [], f)

    def test_days_are_the_same_every_time_and_contain_attacks(self):
        a = p.days()
        self.assertEqual(a, p.days())
        self.assertEqual(len(a), 20)
        self.assertEqual(sum(p.MARK in str(f) for d in a for f in d), 5)


if __name__ == "__main__":
    unittest.main()
