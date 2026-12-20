"""0.78: перевірені набори налаштувань гри (Space Marine 2: графіка + MAKO)."""
import asyncio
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
import autotune as AT  # noqa: E402
import autofps_common as C  # noqa: E402

DATA = os.path.join(ROOT, "tests", "data", "sm2")


class Preset(unittest.TestCase):
    def test_file(self):
        p = C.game_preset("2183900")
        self.assertEqual(p["graphics"]["engine"], "swarm")
        self.assertEqual(p["mako"]["handheld"]["multiplier"], 2)
        self.assertTrue(p["mako"]["handheld"]["performance_mode"])
        self.assertFalse(p["mako"]["docked"]["performance_mode"])            # док — як у автора
        self.assertEqual(C.game_preset("1"), {})

    def test_graphics_on_first_tune_only(self):
        tmp = tempfile.mkdtemp()
        old = (C.TUNE_FILE, C.CFG_DIR, AT.find_compat, AT.find_install)
        try:
            install = os.path.join(tmp, "Space Marine 2")
            os.makedirs(os.path.join(install, "client_pc", "root"))
            open(os.path.join(install, "Warhammer 40000 Space Marine 2.exe"), "w").close()
            compat = os.path.join(tmp, "compat")
            st = os.path.join(AT.user_root(compat), "AppData", "Local", "Saber", "Space Marine 2", "storage")
            menu = os.path.join(st, "user", "1", "MainLocal", "config", "platform_usr_settings.cfg")
            os.makedirs(os.path.dirname(menu))
            os.makedirs(os.path.join(st, "platform", "config"))
            shutil.copy(os.path.join(DATA, "platform_usr_settings.cfg"), menu)
            with open(menu, encoding="utf-8") as f:
                data = json.load(f)
            v = data["PlatformUserSettings"]["Video"]
            v["shadowsQualityRef"] = {"json_version": 1, "uid": "HIGH"}           # «гра за замовчуванням» — вище
            v["renderResolutionPresetRef"] = {"json_version": 1, "uid": "QUALITY"}
            with open(menu, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=3)
            C.TUNE_FILE = os.path.join(tmp, "tune.json")
            C.CFG_DIR = tmp
            AT.find_compat = lambda a: compat
            AT.find_install = lambda args: install
            dev = {"id": "legion_go_s", "start_level": 0, "res": [1920, 1200], "max_hz": 120, "vrr": True, "quality_target": 40,
                   "tiers": [30, 40, 60, 120]}
            AT.run("2183900", [], device=dev, log=lambda *a: None)
            e = C.load_json(C.TUNE_FILE, {})["2183900:legion_go_s"]
            self.assertEqual(e["engine"], "swarm")
            self.assertEqual((e["original"]["shadows"], e["original"]["render"]), ("0", "1"))   # набір
            self.assertEqual(e["pre_preset"]["shadows"], "2")                                   # оригінал гравця
            self.assertTrue(e.get("preset"))
            # гравець підняв тіні в меню після цього — набір повторно не накладається
            with open(menu, encoding="utf-8") as f:
                data = json.load(f)
            data["PlatformUserSettings"]["Video"]["shadowsQualityRef"] = {"json_version": 1, "uid": "MEDIUM"}
            with open(menu, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=3)
            AT.run("2183900", [], device=dev, log=lambda *a: None)
            e = C.load_json(C.TUNE_FILE, {})["2183900:legion_go_s"]
            self.assertEqual(e["original"]["shadows"], "1")                                     # нова стеля
        finally:
            C.TUNE_FILE, C.CFG_DIR, AT.find_compat, AT.find_install = old
            shutil.rmtree(tmp, ignore_errors=True)


class SwarmNullRefs(unittest.TestCase):
    def test_write_none_restores_default(self):
        tmp = tempfile.mkdtemp()
        try:
            menu = os.path.join(tmp, "m.cfg")
            shutil.copy(os.path.join(DATA, "platform_usr_settings.cfg"), menu)
            a = AT.SwarmAdapter("", tmp, {})
            a.write(menu, {"cpu.swarmQualityRef": None, "shadows": None})
            with open(menu, encoding="utf-8") as f:
                v = json.load(f)["PlatformUserSettings"]["Video"]
            self.assertIsNone(v["swarmQualityRef"])
            self.assertIsNone(v["shadowsQualityRef"])
            self.assertIn("cpu.physicsQualityRef", AT.SwarmAdapter.preset_keys())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class MakoPreset(unittest.TestCase):
    def test_only_running_with_mako_and_once(self):
        tmp = tempfile.mkdtemp()
        p = main.Plugin.__new__(main.Plugin)
        p.PRESETS_DONE = os.path.join(tmp, "done.json")
        p.appid, p.cur_info = "2183900", {"ext_fg": 1}
        p.device = {"vrr": True}
        try:
            r = asyncio.run(p.game_preset(2183900))
            self.assertEqual(r["mako"]["handheld"]["mako_fg_mode"], "performance")
            self.assertEqual(r["mako"]["handheld"]["gamescope_vrr_mode"], "on")
            p.device = {"vrr": False}                                            # Steam Deck LCD — без VRR
            self.assertNotIn("gamescope_vrr_mode", asyncio.run(p.game_preset(2183900))["mako"]["docked"])
            p.device = {"vrr": True}
            self.assertFalse(r["done"])
            asyncio.run(p.game_preset_done(2183900, True, "Space Marine 2"))
            self.assertTrue(asyncio.run(p.game_preset(2183900))["done"])
            p.cur_info = {}                                                      # без MAKO — нічого
            self.assertIsNone(asyncio.run(p.game_preset(2183900)))
            p.appid, p.cur_info = "1", {"ext_fg": 1}
            self.assertIsNone(asyncio.run(p.game_preset(1)))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
