"""0.65: звук (буфер для гри, динаміки без засинання), батарея (вати, прогноз), MAKO з самого запуску."""
import logging
import os
import shutil
import subprocess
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
import audio  # noqa: E402
import power  # noqa: E402


class Audio(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.orig = (audio.C.CFG_DIR, audio.C.HOME, audio._restart)
        audio.C.CFG_DIR = os.path.join(self.tmp, "cfg")
        audio.C.HOME = self.tmp
        self.calls = []
        audio._restart = lambda units: self.calls.append(units)

    def tearDown(self):
        audio.C.CFG_DIR, audio.C.HOME, audio._restart = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_known_and_override(self):
        self.assertEqual(audio.effective("3489700"), 60)      # Stellar Blade — за замовчуванням
        self.assertEqual(audio.effective("1"), 0)
        audio.set_latency("3489700", 0)                       # гравець вимкнув
        self.assertEqual(audio.effective("3489700"), 0)
        audio.set_latency("1", 50)
        self.assertEqual(audio.effective("1"), 50)

    def test_speakers_rule_roundtrip(self):
        self.assertFalse(audio.speakers_awake())
        audio.set_speakers_awake(True)
        with open(audio.rule_path(), encoding="utf-8") as f:
            rule = f.read()
        self.assertIn("session.suspend-timeout-seconds = 0", rule)
        self.assertIn('alsa.components = "~HDA:10ec.*"', rule)       # лише вбудована карта, не HDMI/USB
        audio.set_speakers_awake(False)
        self.assertFalse(os.path.exists(audio.rule_path()))
        self.assertEqual(self.calls, [["wireplumber"], ["wireplumber"]])


class Wrapper(unittest.TestCase):
    def test_wrapper_reads_latency(self):
        script = os.path.join(ROOT, "defaults", "bin", "autofps")
        with open(script, encoding="utf-8") as f:
            text = f.read()
        for appid, ms in audio.KNOWN.items():                  # список у обгортці = audio.KNOWN
            self.assertIn(f"{appid}) AUDIO_MS={ms}", text)
        if sys.platform != "win32":
            self.assertEqual(subprocess.run(["bash", "-n", script]).returncode, 0)


class Battery(unittest.TestCase):
    def test_estimate_smoothed(self):
        p = main.Plugin.__new__(main.Plugin)
        vals = iter([(10.0, 40.0, True), (20.0, 40.0, True)])
        orig = power.battery_power
        main.P.battery_power = lambda: next(vals)
        try:
            a = p._battery_info()
            self.assertEqual(a["minutes"], 240)                # 40 Вт·год / 10 Вт
            p.bat_ema_t -= 30                                  # через 30 с — 20 Вт: згладжено
            b = p._battery_info()
            self.assertTrue(10 < b["watts"] < 20)
        finally:
            main.P.battery_power = orig

    def test_on_charger_no_estimate(self):
        p = main.Plugin.__new__(main.Plugin)
        orig = power.battery_power
        main.P.battery_power = lambda: (5.0, 30.0, False)
        try:
            self.assertIsNone(p._battery_info()["minutes"])
        finally:
            main.P.battery_power = orig


class MakoDetect(unittest.TestCase):
    def test_current_json_wins(self):
        tmp = tempfile.mkdtemp()
        try:
            cur = os.path.join(tmp, "current.json")
            import json
            with open(cur, "w") as f:
                json.dump({"appid": "1", "fg_tool": "mako"}, f)
            orig = (main.CURRENT_FILE, main.M.multiplier)
            main.CURRENT_FILE = cur
            main.M.multiplier = lambda ac=False, appid=None: 3
            try:
                self.assertEqual(main.their_multiplier(False), 3)    # хоча в налаштуваннях fg_tool=lsfg
            finally:
                main.CURRENT_FILE, main.M.multiplier = orig
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
