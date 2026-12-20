"""0.79: Space Marine 2 — FSR 4 Lite разом з AutoFPS (набір), DLSS у меню гри."""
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
import autotune as AT  # noqa: E402
import autofps_common as C  # noqa: E402


class PresetHlx(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.p = main.Plugin.__new__(main.Plugin)
        self.p.PRESETS_DONE = os.path.join(self.tmp, "done.json")
        self.p.appid, self.p.events = None, []
        self.calls = []
        self.orig = (main.H.install, main.H.load_game, main.H.installed_version, main.H.assess)
        self.ac = ""
        main.H.assess = lambda a, inst, name="": {"anticheat": self.ac}
        self.games = {}
        main.H.install = lambda a, inst, name, log, risk=False, offline=False: self.calls.append((a, risk)) or {}
        main.H.load_game = lambda a: self.games.get(a, {})
        main.H.installed_version = lambda: "3.4.1"
        self.p._game_info = lambda a: (a, "/games/sm2", "Space Marine 2")

    def tearDown(self):
        main.H.install, main.H.load_game, main.H.installed_version, main.H.assess = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_once_without_risk(self):
        self.p._preset_hlx("2183900")
        self.assertEqual(self.calls, [("2183900", False)])           # 0.90: згоду на ризик не обходимо
        self.p._preset_hlx("2183900")                                  # вдруге — ні
        self.assertEqual(len(self.calls), 1)

    def test_anticheat_only_manual(self):
        self.ac = "Easy Anti-Cheat"
        self.p._preset_hlx("2183900")
        self.assertEqual(self.calls, [])
        done = main._load_json(self.p.PRESETS_DONE, {})
        self.assertFalse(done["2183900:hlx"]["ok"])                   # більше сам не пробує
        self.assertTrue(any("лише вручну" in str(e) for e in self.p.events))

    def test_not_after_user_disabled_and_not_other_games(self):
        self.p._preset_hlx_off("2183900")
        self.p._preset_hlx("2183900")
        self.p._preset_hlx("3489700")
        self.assertEqual(self.calls, [])

    def test_not_while_running(self):
        self.p.appid = "2183900"
        self.p._preset_hlx("2183900")
        self.assertEqual(self.calls, [])
        self.assertNotIn("2183900:hlx", C.load_json(self.p.PRESETS_DONE, {}))   # наступного разу спробує


    def test_not_after_auto_cleanup(self):
        self.games["2183900"] = {"enabled": False, "error": "античит не пустив гру"}   # історія HLX є
        self.p._preset_hlx("2183900")
        self.assertEqual(self.calls, [])

    def test_failure_notifies(self):
        main.H.install = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("steam оновлює гру"))
        self.p._preset_hlx("2183900")
        self.assertIn("не встановився", self.p.events[-1]["title"])
        self.assertIsNone(self.p._hlx_bg)


class PresetAA(unittest.TestCase):
    def test_dlss_in_preset(self):
        self.assertEqual(C.game_preset("2183900")["graphics"]["values"]["aa"], "2")
        self.assertIn("aa", AT.SwarmAdapter.preset_keys())
        a = AT.SwarmAdapter("", "", {})
        self.assertEqual(a._uid("aa", "2"), "DLSS")
        a.hlx_on = lambda: True
        lad = a.ladder({"aa": "2", "shadows": "2", "render": "3"})
        self.assertTrue(all(s["aa"] == "2" for s in lad))               # апскейлер не змінюється
        a.hlx_on = lambda: False
        self.assertTrue(all("aa" not in s for s in a.ladder({"aa": "2", "shadows": "2"})))   # без FSR 4 — не чіпаємо


if __name__ == "__main__":
    unittest.main()
