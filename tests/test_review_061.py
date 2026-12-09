"""Знахідки рев'ю 0.61.0: античит прибирає встановлене, міст не ставиться, ro не блокує, драбина без дублів."""
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
import autofps_common as C  # noqa: E402
import autotune as A  # noqa: E402
import optiscaler as O  # noqa: E402


class AntiCheat(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = (O.load_game, O.save_game, O.uninstall, C._FACTS.get("db"))
        self.games = {"730": {"enabled": True, "installed": True, "install": self.tmp, "method": "optiscaler"}}
        self.removed = []
        O.load_game = lambda a: dict(self.games.get(str(a), {}))
        O.save_game = lambda a, g: self.games.__setitem__(str(a), g)
        O.uninstall = lambda a, log=print: self.removed.append(str(a))
        C._FACTS["db"] = {"730": {"ac": "VAC"}}

    def tearDown(self):
        O.load_game, O.save_game, O.uninstall, db = self.saved
        if db is None:
            C._FACTS.pop("db", None)
        else:
            C._FACTS["db"] = db
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_ensure_removes_installed(self):
        self.assertEqual(O.ensure("730", [], settings={}, log=lambda *_: None), (None, False))
        self.assertEqual(self.removed, ["730"])
        self.assertFalse(self.games["730"]["enabled"])

    def test_bridge_refuses(self):
        with self.assertRaises(RuntimeError):
            O.bridge_install("730", self.tmp, "CS2", settings={}, log=lambda *_: None)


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
