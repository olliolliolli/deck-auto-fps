"""0.64 за рев'ю: HLX не перевстановлюється щоразу, обірване встановлення лікується, безпечний режим,
HelixSR не перезаписується, DLSS у Engine/Plugins, drop_pending, перегрів, упор у процесор, MAKO-профіль гри."""
import json
import logging
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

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
import hlx  # noqa: E402
import mako  # noqa: E402
import fsr_common as O  # noqa: E402

FFX = b"MZ" + b"".join(hlx.FFX_EXPORTS)


class HlxBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.orig = (hlx.C.HOME, hlx.C.CFG_DIR, hlx.C.game_facts, O.find_target, O.fetch_reframework)
        hlx.C.HOME = self.home
        hlx.C.CFG_DIR = os.path.join(self.home, "cfg")
        hlx.C.game_facts = lambda a: {}
        pkg = hlx.package("9.9.9")
        files = {
            hlx.HLX_REL: b"HLX" * 50 + hlx.MAGIC + b"\0" * 16,
            "helixsr-scaler/OptiScaler.dll": b"opti",
            "helixsr-scaler/OptiScaler.ini": b"[Upscalers]\nDx12Upscaler=auto\n[FSR]\nUpscalerIndex=auto\n",
            "helixsr-scaler/OptiScaler/" + hlx.DLL: b"x" * 40 + hlx.MAGIC + b"\0" * 16,
            # HLX FSR 4 Full — інша мітка в хвості; не має вважатися «зламаним»
            "helixsr-scaler/OptiScaler/custom/HLX FSR 4 Full/ffx/" + hlx.DLL: b"y" * 40 + b"HLXFULL2" + b"\0" * 16,
        }
        for rel, data in files.items():
            os.makedirs(os.path.dirname(os.path.join(pkg, rel)), exist_ok=True)
            with open(os.path.join(pkg, rel), "wb") as f:
                f.write(data)

    def tearDown(self):
        hlx.C.HOME, hlx.C.CFG_DIR, hlx.C.game_facts, O.find_target, O.fetch_reframework = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def game(self, files):
        g = os.path.join(self.tmp, "lib", "common", "game")
        for rel, data in files.items():
            os.makedirs(os.path.dirname(os.path.join(g, rel)), exist_ok=True)
            with open(os.path.join(g, rel), "wb") as f:
                f.write(data)
        return g


class HlxReview(HlxBase):
    def test_scaler_not_reinstalled_every_launch(self):
        g = self.game({"Bin/game.exe": b"MZ", "Bin/nvngx_dlss.dll": b"d"})
        O.find_target = lambda appid, inst, name="", args=None: os.path.join(inst, "Bin")
        hlx.install("1", g)
        t0 = hlx.load_game("1")["t"]
        calls = []
        orig = hlx.install
        hlx.install = lambda *a, **k: calls.append(1) or orig(*a, **k)
        try:
            self.assertEqual(hlx.ensure("1"), ("dxgi", "hlx-scaler"))
            self.assertEqual(hlx.ensure("1"), ("dxgi", "hlx-scaler"))
        finally:
            hlx.install = orig
        self.assertEqual(calls, [])
        self.assertEqual(hlx.load_game("1")["t"], t0)

    def test_broken_install_is_retried_and_remove_disables(self):
        g = self.game({"game.exe": b"MZ", hlx.DLL: FFX, "re_chunk_000.pak": b"x"})     # RE Engine → REFramework
        st = hlx.load_game("3764200")
        O.fetch_reframework = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("мережа"))
        with self.assertRaises(RuntimeError):
            hlx.install("3764200", g)                       # REFramework не завантажився
        with open(os.path.join(g, hlx.DLL), "rb") as f:
            self.assertEqual(f.read(), FFX)                 # відкат: оригінал на місці
        self.assertFalse(os.path.exists(os.path.join(g, hlx.AMD_COPY)))
        self.assertEqual(st, {})
        hlx.save_game("3764200", {"enabled": True, "install": g, "files": [], "dir": g})
        self.assertFalse(hlx._intact(hlx.load_game("3764200")))   # порожній запис — не «цілий»
        hlx.remove("3764200")
        self.assertFalse(hlx.load_game("3764200")["enabled"])

    def test_safe_mode_suspend_and_return(self):
        g = self.game({"game.exe": b"MZ", hlx.DLL: FFX})
        hlx.install("5", g)
        hlx.remove("5", keep=True)                          # те, що робить «suspend»
        with open(os.path.join(g, hlx.DLL), "rb") as f:
            self.assertEqual(f.read(), FFX)
        self.assertTrue(hlx.load_game("5")["enabled"])
        self.assertEqual(hlx.ensure("5"), (None, "hlx-direct"))  # звичайний режим — повернувся
        self.assertTrue(hlx.has_magic(os.path.join(g, hlx.DLL)))

    def test_scaler_survives_logs_and_safe_mode(self):
        g = self.game({"Bin/game.exe": b"MZ", "Bin/nvngx_dlss.dll": b"d"})
        O.find_target = lambda appid, inst, name="", args=None: os.path.join(inst, "Bin")
        hlx.install("11", g)
        for rel in ("Bin/OptiScaler/HLX_FSR.log", "Bin/OptiScaler.log"):   # гра пограла — HLX/Opti пишуть журнали
            with open(os.path.join(g, rel), "w") as f:
                f.write("own runtime active: int8")
        hlx.remove("11", keep=True)                                   # безпечний режим
        self.assertEqual(sorted(os.listdir(os.path.join(g, "Bin"))), ["game.exe", "nvngx_dlss.dll"])
        self.assertEqual(hlx.ensure("11"), ("dxgi", "hlx-scaler"))    # знову звичайний режим — повернувся
        # журнал лишився (напр. гра оновилась) — це не чужий мод
        os.makedirs(os.path.join(g, "Bin", "OptiScaler"), exist_ok=True)
        with open(os.path.join(g, "Bin", "OptiScaler", "HLX_FSR.log"), "w") as f:
            f.write("x")
        hlx.remove("11", keep=True)
        os.makedirs(os.path.join(g, "Bin", "OptiScaler"), exist_ok=True)
        with open(os.path.join(g, "Bin", "OptiScaler", "HLX_FSR.log"), "w") as f:
            f.write("x")
        self.assertEqual(hlx.ensure("11"), ("dxgi", "hlx-scaler"))

    def test_interrupted_replace_restored(self):
        g = self.game({"game.exe": b"MZ", hlx.DLL: FFX})
        orig = hlx.os.replace
        n = {"k": 0}

        def boom(a, b):
            n["k"] += 1
            if n["k"] == 2:                                           # друга заміна — HLX на місце оригіналу
                orig(a, b)
                raise KeyboardInterrupt                               # «процес убили» після заміни
            return orig(a, b)
        hlx.os.replace = boom
        try:
            with self.assertRaises(KeyboardInterrupt):
                hlx.install("12", g)
        finally:
            hlx.os.replace = orig
        hlx.remove("12")                                              # запис наміру є — відкат повний
        with open(os.path.join(g, hlx.DLL), "rb") as f:
            self.assertEqual(f.read(), FFX)
        self.assertFalse(os.path.exists(os.path.join(g, hlx.AMD_COPY)))

    def test_helixsr_game_taken_over(self):
        # 0.71 (вимога користувача): гру після HelixSR AutoFPS перехоплює — свій FSR 4 Lite замість його
        g = self.game({"game.exe": b"MZ", hlx.DLL: FFX, "helixsr-install.json": b"{}"})
        hlx.install("6", g)
        self.assertTrue(hlx.has_magic(os.path.join(g, hlx.DLL)))
        self.assertFalse(os.path.exists(os.path.join(g, "helixsr-install.json")))
        hlx.remove("6")
        with open(os.path.join(g, hlx.DLL), "rb") as f:
            self.assertEqual(f.read(), FFX)

    def test_foreign_ini_refused(self):
        g = self.game({"Bin/game.exe": b"MZ", "Bin/nvngx_dlss.dll": b"d", "Bin/OptiScaler.ini": b"mine"})
        O.find_target = lambda appid, inst, name="", args=None: os.path.join(inst, "Bin")
        with self.assertRaises(RuntimeError):
            hlx.install("7", g)

    def test_dlss_in_engine_plugins_found(self):
        g = self.game({"Game/Binaries/Win64/Game-Win64-Shipping.exe": b"MZ",
                       "Engine/Plugins/Marketplace/DLSS/Binaries/ThirdParty/Win64/nvngx_dlss.dll": b"d"})
        self.assertEqual(hlx.assess("8", g)["route"], "scaler")

    def test_reframework_for_re_engine_by_rule(self):
        # 0.92: правило re-engine-reframework — будь-яка гра на RE Engine (re_chunk_000.pak), а не список
        g = self.game({"game.exe": b"MZ", hlx.DLL: FFX, "re_chunk_000.pak": b"x"})
        self.assertTrue(hlx.assess("883710", g)["ref"])
        self.assertTrue(hlx.assess("2054970", g)["ref"])
        import engine_rules as ER
        with mock.patch.object(ER, "load_rules", lambda: []):        # правила не завантажились — старий список
            self.assertFalse(hlx.assess("883710", g)["ref"])
            self.assertTrue(hlx.assess("2054970", g)["ref"])
        os.remove(os.path.join(g, "re_chunk_000.pak"))
        self.assertFalse(hlx.assess("123", g)["ref"])               # не RE Engine — без REFramework

    def test_steam_updating_refused(self):
        g = self.game({"game.exe": b"MZ", hlx.DLL: FFX})
        lib = os.path.dirname(os.path.dirname(g))
        with open(os.path.join(lib, "appmanifest_9.acf"), "w") as f:
            f.write('"AppState"\n{\n\t"StateFlags"\t\t"1026"\n}\n')
        with self.assertRaises(RuntimeError):
            hlx.install("9", g)


class Logic(unittest.TestCase):
    def test_drop_pending_survives_remember(self):
        p = main.Plugin.__new__(main.Plugin)
        p.appid, p.base, p.mult, p.native_p10 = "1", 40, 1, 0
        p.device = {"id": "legion_go_s"}
        p.settings = {"fg_mode": "external"}
        p.games = {"1": {"base": 60, "drop_pending": {"base": 40, "session": 5}}}
        p._fg_next = lambda *a: None
        orig = main._save_json
        main._save_json = lambda *a: None
        try:
            p._remember()
        finally:
            main._save_json = orig
        self.assertEqual(p.games["1"]["drop_pending"]["base"], 40)

    def test_thermal_85_no_more_steps(self):
        p = main.Plugin.__new__(main.Plugin)
        p.hot, p.hot_since, p.cool_since, p.thermal_t = True, 1.0, 0, 0
        p.tdp_state, p.tdp_cur = "settled", 3
        sets = []
        p._tdp_set = lambda i, why="": sets.append(i)
        p._tdp_save = lambda: None
        temps = iter([85] * 20)
        orig = main.P.telemetry
        main.P.telemetry = lambda: {"temp": next(temps)}
        try:
            for k in range(20):
                p._thermal_tick(100.0 + k * 31)
        finally:
            main.P.telemetry = orig
        self.assertEqual(sets, [])

    def test_cpu_bound_drop_counts(self):
        p = main.Plugin.__new__(main.Plugin)
        p.base, p.perf_typical, p.skip_since = 60, 60.0, 0
        self.assertTrue(p._gameplay_window([35, 36, 34, 35, 37, 33, 35, 36, 34, 35], 60, 1000.0))
        self.assertFalse(p._gameplay_window([5] * 10, 20, 1000.0))       # завантаження
        self.assertTrue(p._gameplay_window([5] * 10, 20, 1300.0))        # 5 хв «завантаження» — це гра


class MakoProfile(unittest.TestCase):
    def test_game_profile_multiplier(self):
        tmp = tempfile.mkdtemp()
        try:
            conf = os.path.join(tmp, "conf.toml")
            with open(conf, "w", encoding="utf-8") as f:
                f.write('version = 2\ncurrent_profile = "mako"\n[[profile]]\nname = "mako"\nmultiplier = 2\n'
                        '[[profile]]\nname = "steam-1"\nmultiplier = 3\n')
            with open(os.path.join(tmp, "profile-metadata.json"), "w", encoding="utf-8") as f:
                json.dump({"profiles": {"steam-1": {"steam_app_id": "1"}, "mako": {"steam_app_id": None}}}, f)
            old = (mako.CONF, mako.META)
            mako.CONF, mako.META = conf, os.path.join(tmp, "profile-metadata.json")
            try:
                self.assertEqual(mako.multiplier(False, "1"), 3)
                self.assertEqual(mako.multiplier(False, "2"), 2)
            finally:
                mako.CONF, mako.META = old
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
