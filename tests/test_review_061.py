"""Знахідки рев'ю 0.61.0: ro не блокує, драбина без дублів (старий OptiScaler прибрано в 0.87)."""
import os
import sys
import unittest

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
import autofps_common as C  # noqa: E402
import autotune as A  # noqa: E402


class Misc(unittest.TestCase):
    def test_no_duplicate_ue_steps(self):
        for lr in (None, 67):
            L = A.ue_ladder(lr)
            self.assertEqual(len(L), 12)
            self.assertFalse([i for i in range(1, len(L)) if L[i] == L[i - 1]])

    def test_drm_is_not_anticheat(self):
        C._FACTS.pop("db", None)
        C.game_facts("0")                               # завантажити базу
        db = C._FACTS["db"]
        bad = [a for a, f in db.items() if f.get("ac", "").lower() in ("steam", "vmprotect", "crackproof")]
        self.assertEqual(bad, [])
        self.assertNotIn("<!--", C.game_facts("730").get("up", ""))

    def test_ro_does_not_lock(self):
        with open(os.path.join(ROOT, "defaults", "bin", "autotune.py"), encoding="utf-8") as f:
            self.assertNotIn('game_facts(appid).get("ro")', f.read())


if __name__ == "__main__":
    unittest.main()
