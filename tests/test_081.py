"""0.81: «Чиста картинка» (Unreal), прогноз часу від батареї."""
import json
import logging
import os
import shutil
import sys
import tempfile
import types
import unittest

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
d = types.ModuleType("decky")
d.logger = logging.getLogger("t")
d.DECKY_USER_HOME = _home.isolate()
d.DECKY_PLUGIN_DIR = ROOT


async def _emit(*a, **k):
    pass


d.emit = _emit
sys.modules.setdefault("decky", d)
import main  # noqa: E402
import ue_tweaks as U  # noqa: E402


class CleanPicture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ini = os.path.join(self.tmp, "Engine.ini")
        with open(self.ini, "w") as f:
            f.write("[SystemSettings]\nr.FilmGrain=1\n")

    def tearDown(self):
        for p in (self.ini,):
            try:
                os.chmod(p, 0o644)
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def read(self):
        with open(self.ini) as f:
            return f.read()

    def test_block_and_user_keys(self):
        U.apply_to(self.ini, U.CLEAN, U.CLEAN_BEGIN, U.CLEAN_END)
        t = self.read()
        self.assertIn(U.CLEAN_BEGIN, t)
        self.assertIn("r.MotionBlurQuality=0", t)
        self.assertEqual(t.count("r.FilmGrain"), 1)                     # власний рядок гравця не дублюємо
        U.apply_to(self.ini)                                            # твік UE5 поруч — свій блок
        t = self.read()
        self.assertIn(U.BEGIN, t)
        self.assertEqual(t.count("r.MotionBlurQuality"), 1)             # ключ лише в одному блоці
        U.remove_from(self.ini, U.CLEAN_BEGIN, U.CLEAN_END)
        t = self.read()
        self.assertNotIn(U.CLEAN_BEGIN, t)
        self.assertIn(U.BEGIN, t)                                       # блок UE5 лишився

    def test_reapply_idempotent(self):
        U.apply_to(self.ini, U.CLEAN, U.CLEAN_BEGIN, U.CLEAN_END)
        a = self.read()
        U.apply_to(self.ini, U.CLEAN, U.CLEAN_BEGIN, U.CLEAN_END)
        self.assertEqual(self.read(), a)


class Forecast(unittest.TestCase):
    def test_from_sessions(self):
        tmp = tempfile.mkdtemp()
        p = main.Plugin.__new__(main.Plugin)
        p.SESSIONS_FILE = os.path.join(tmp, "s.jsonl")
        p.games = {}
        rows = [{"appid": "7", "bat_s": 1800, "prof": {"p:x": {"s": 1800, "sys": w}}} for w in (30, 36, 33)]
        rows.append({"appid": "7", "bat_s": 100, "prof": {"p:x": {"s": 100, "sys": 99}}})   # коротка — ні
        with open(p.SESSIONS_FILE, "w") as f:
            f.write("\n".join(json.dumps(r) for r in rows))
        orig = (main.P.battery_power, main.EN.battery_full_wh)
        main.P.battery_power = lambda: (20.0, 27.5, True)
        main.EN.battery_full_wh = lambda: 55.0
        try:
            fc = p._forecast("7")
            self.assertEqual(fc["w"], 33.0)
            self.assertEqual(fc["min_now"], 50)
            self.assertEqual(fc["min_full"], 100)
            self.assertIsNone(p._forecast("8"))
        finally:
            main.P.battery_power, main.EN.battery_full_wh = orig
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()


class CleanKeepsLock(unittest.TestCase):
    def test_remove_keeps_readonly(self):
        tmp = tempfile.mkdtemp()
        ini = os.path.join(tmp, "Engine.ini")
        try:
            with open(ini, "w") as f:
                f.write("[SystemSettings]\nr.X=1\n")
            os.chmod(ini, 0o444)                                    # заблоковано твіком UE5
            U.remove_from(ini, U.CLEAN_BEGIN, U.CLEAN_END, keep_lock=True)
            self.assertTrue(U._locked(ini))
            U.apply_to(ini, U.CLEAN, U.CLEAN_BEGIN, U.CLEAN_END, lock=U._locked(ini))
            self.assertTrue(U._locked(ini))
            U.remove_from(ini, U.CLEAN_BEGIN, U.CLEAN_END, keep_lock=True)
            self.assertTrue(U._locked(ini))
        finally:
            os.chmod(ini, 0o644)
            shutil.rmtree(tmp, ignore_errors=True)
