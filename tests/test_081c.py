"""0.81: пропуск вступних заставок — перейменування з відкатом, ini, загальний Unreal."""
import json
import os
import shutil
import sys
import tempfile
import unittest

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
import intro as I  # noqa: E402
import autotune as T  # noqa: E402
import autofps_common as C  # noqa: E402


class Intro(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.orig = (I.STATE_FILE, T.find_install, T.find_compat, C.settings_for)
        I.STATE_FILE = os.path.join(self.tmp, "state.json")
        self.install = os.path.join(self.tmp, "Lies of P")
        self.compat = os.path.join(self.tmp, "compat")
        T.find_install = lambda args: self.install
        T.find_compat = lambda a: self.compat
        self.on = True
        C.settings_for = lambda a: {"skip_intros": self.on}

    def tearDown(self):
        I.STATE_FILE, T.find_install, T.find_compat, C.settings_for = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_rename_and_revert(self):
        d = os.path.join(self.install, "LiesofP", "Content", "Movies", "Splash")
        os.makedirs(d)
        for n in ("a.bk2", "b.bk2"):
            open(os.path.join(d, n), "w").close()
        I.apply("1627720", [], log=lambda *a: None)
        self.assertEqual(sorted(os.listdir(d)), ["a.bk2.autofps-skip", "b.bk2.autofps-skip"])
        I.apply("1627720", [], log=lambda *a: None)                         # вдруге — без змін
        self.assertEqual(len(os.listdir(d)), 2)
        open(os.path.join(d, "a.bk2"), "w").close()                         # оновлення гри повернуло файл
        I.apply("1627720", [], log=lambda *a: None)
        self.assertIn("a.bk2.autofps-skip", os.listdir(d))
        self.on = False
        I.apply("1627720", [], log=lambda *a: None)                         # вимкнено — назад
        self.assertTrue(os.path.isfile(os.path.join(d, "b.bk2")))

    def test_ini_and_revert(self):
        os.makedirs(self.install)
        path = os.path.join(T.user_root(self.compat), "Documents", "My Games", "Fallout4", "Fallout4Custom.ini")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            f.write("[Display]\niSize W=1280\n[General]\nsIntroSequence=x\n")
        I.apply("377160", [], log=lambda *a: None)
        with open(path) as f:
            t = f.read()
        self.assertIn("sIntroSequence=\n", t)
        self.assertIn("uMainMenuDelayBeforeAllowSkip=0", t)
        I.remove("377160", log=lambda *a: None)
        with open(path) as f:
            t = f.read()
        self.assertIn("sIntroSequence=x", t)                                # колишнє значення
        self.assertNotIn("uMainMenuDelayBeforeAllowSkip", t)                # нашого не лишилось
        self.assertIn("iSize W=1280", t)

    def test_anticheat_untouched(self):
        d = os.path.join(self.install, "LiesofP", "Content", "Movies", "Splash")
        os.makedirs(d)
        open(os.path.join(d, "a.bk2"), "w").close()
        os.makedirs(os.path.join(self.install, "EasyAntiCheat"))
        I.apply("1627720", [], log=lambda *a: None)
        self.assertEqual(os.listdir(d), ["a.bk2"])

    def test_db_paths_relative(self):
        for appid, rec in I.db().items():
            if appid.startswith("_"):
                continue
            for p in rec.get("rename", []):
                self.assertFalse(p.startswith("/") or ".." in p, p)
            self.assertTrue(rec.get("source", "").startswith("https://"), appid)
        json.dumps(I.db())


if __name__ == "__main__":
    unittest.main()
