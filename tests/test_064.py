"""0.64: монітор без хибних знижень, графіка лише вниз, живлення без суперечок з гравцем, ТВ окремо,
HLX FSR 4 Lite (встановлення/відкат), множник MAKO."""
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
import autotune as A  # noqa: E402
import hlx  # noqa: E402
import mako  # noqa: E402
import fsr_common as O  # noqa: E402


def monitor_plugin():
    p = main.Plugin.__new__(main.Plugin)
    p.base, p.mult, p.sfg = 60, 1, 1
    p.phase, p.phase_t = "locked", 0.0
    p.samples, p.bad_windows, p.idle_windows = [], 0, 0
    p.gpu_state, p.last_apply, p.last_probe = "off", 1e12, 0
    p.settings = {"drop_ratio": 0.88}
    p.device = {"tiers": [30, 40, 60, 120]}
    p.downs = []
    p.up_tries = 0
    p._apply = lambda: None
    p._gpu_rescue = lambda *a: False
    p._tdp_rescue = lambda: False
    p._record_tune = lambda *a, **k: None
    p._step_down = lambda now, v: p.downs.append(round(v, 1))
    return p


class Monitor(unittest.TestCase):
    def play(self, p, seconds, fps, gpu=99, jitter=0):
        for i in range(int(seconds)):
            for k in range(4):
                p.samples.append((self.t + k * 0.25, fps + (jitter if (i + k) % 2 else -jitter), gpu))
            self.t += 1
            if int(self.t) % 10 == 0:
                main.Plugin._monitor_locked(p, self.t)

    def setUp(self):
        self.t = 20.0

    def test_loading_screens_ignored(self):
        p = monitor_plugin()
        for _ in range(4):
            self.play(p, 40, 61)
            self.play(p, 20, 8, gpu=30)          # екран завантаження
        self.assertEqual(p.downs, [])

    def test_cutscene_30_ignored(self):
        p = monitor_plugin()
        self.play(p, 60, 61)
        self.play(p, 120, 30, gpu=40)            # катсцена з власним лімітом 30
        self.assertEqual(p.downs, [])

    def test_real_drop_still_lowers(self):
        p = monitor_plugin()
        self.play(p, 60, 60)
        self.play(p, 80, 45, jitter=2)
        self.assertEqual(len(p.downs), 1)


class StepDown(unittest.TestCase):
    def plugin(self, started):
        p = main.Plugin.__new__(main.Plugin)
        p.appid, p.base, p.mult, p.sfg = "1", 60, 1, 0
        p.device = {"id": "legion_go_s", "tiers": [30, 40, 60, 120]}
        p.games, p.game_started, p.session_drops = {}, started, 0
        p.locks = []
        p._lock = lambda base, mult, now, why, detail="", save=True: p.locks.append((base, save))
        return p

    def test_one_level_and_saved_only_after_repeat(self):
        orig = main._save_json
        main._save_json = lambda *a: None
        try:
            p = self.plugin(1000.0)
            p._step_down(1100.0, 30.0)                # навіть при 30 FPS — лише на один рівень
            self.assertEqual(p.locks, [(40, False)])  # перша сесія — не зберігаємо
            p._step_down(1200.0, 50.0)                # друге (не критичне) зниження в тій самій сесії — ні
            self.assertEqual(len(p.locks), 1)
            p._level_session_end()                    # 0.95: кінець сесії рахує її (drop_seq)
            q = self.plugin(5000.0)
            q.games = p.games
            q._step_down(5100.0, 50.0)
            self.assertEqual(q.locks, [(40, True)])   # повтор в іншій сесії — зберігаємо
        finally:
            main._save_json = orig


class Graphics(unittest.TestCase):
    def test_never_above_user_settings(self):
        e = {"level": 4, "history": [{"level": 4, "p10": 90}], "last": {"level": 4, "p10": 90}}
        lvl, _ = A.decide(e, 40, 12, floor=4)
        self.assertEqual(lvl, 4)                       # запас великий, але вище гравця — ні

    def test_lowers_when_short(self):
        e = {"level": 4, "history": [], "last": {"level": 4, "p10": 30}}
        lvl, _ = A.decide(e, 40, 12, floor=4)
        self.assertGreater(lvl, 4)


class Power(unittest.TestCase):
    def plugin(self, mode, ac):
        p = main.Plugin.__new__(main.Plugin)
        p.pw = types.SimpleNamespace(available=True)
        p.settings = {"auto_tdp": "battery", "mode": mode, "bat_mode": mode, "ac_mode": mode,
                      "power_profiles": True}
        p.device = {"id": "legion_go_s", "vrr": True, "max_hz": 120, "tiers": [30, 40, 60, 120]}
        p.ac = ac
        p.sfg = 0
        return p

    def test_vrr_not_managed(self):
        p = self.plugin("vrr", False)
        p._vrr = lambda: True
        self.assertEqual(p._tdp_wanted(), "off")

    def test_charger_not_managed(self):
        p = self.plugin("60", True)
        p._vrr = lambda: False
        self.assertEqual(p._tdp_wanted(), "off")
        p.ac = False
        self.assertEqual(p._tdp_wanted(), "auto")

    def test_custom_profile_respected(self):
        p = self.plugin("60", False)
        p._vrr = lambda: False
        p.power_user, p.tdp_state, p.tdp_orig, p.tuning = False, "off", None, False
        p.appid, p.games, p.tdp_cur = "1", {}, None
        p._tdp_saved_key = lambda: "k"
        p._remember_orig = lambda *a: self.fail("не мав запам'ятовувати")
        # 0.87: профіль custom бачить перша задача _tdp_set (знімок у потоці io)
        p.pw.kind, p.pw.levels = "profiles", [{"profile": "low-power"}, {"profile": "performance"}]
        p.pw.snapshot = lambda: {"profile": "custom", "boost": None}
        p.pw.apply = lambda i: self.fail("не мав керувати")
        p.pw.label = lambda i: str(i)
        main.Plugin._tdp_begin(p)
        self.assertTrue(p.power_user)
        self.assertEqual(p.tdp_state, "off")
        self.assertIsNone(p.tdp_orig)


class TvKeys(unittest.TestCase):
    def test_separate_level_key(self):
        p = main.Plugin.__new__(main.Plugin)
        p.appid = "42"
        p.device = {"id": "legion_go_s"}
        self.assertEqual(p._level_key(), "42")
        p.device = main.tv_profile({"id": "legion_go_s"}, 120, False)
        self.assertEqual(p._level_key(), "42@tv120")


class Hlx(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.orig = (hlx.C.HOME, hlx.C.CFG_DIR, hlx.C.game_facts, O.find_target, O.fetch_reframework)
        hlx.C.HOME = self.home
        hlx.C.CFG_DIR = os.path.join(self.home, "cfg")
        hlx.C.game_facts = lambda a: {}
        # пакет HLX 9.9.9: бібліотека з маркером у хвості + збірка OptiScaler HelixSR
        pkg = hlx.package("9.9.9")
        os.makedirs(os.path.join(pkg, "HLX-FSR4"))
        with open(os.path.join(pkg, hlx.HLX_REL), "wb") as f:
            f.write(b"HLX" * 100 + hlx.MAGIC + b"\0" * 16)
        sc = os.path.join(pkg, "helixsr-scaler")
        os.makedirs(os.path.join(sc, "OptiScaler"))
        for rel, data in (("OptiScaler.dll", b"opti"), ("OptiScaler.ini", b"[Upscalers]\nDx12Upscaler=auto\n"),
                          ("OptiScaler/amd_fidelityfx_upscaler_dx12.dll", b"x" * 50 + hlx.MAGIC + b"\0" * 16)):
            with open(os.path.join(sc, rel), "wb") as f:
                f.write(data)

    def tearDown(self):
        hlx.C.HOME, hlx.C.CFG_DIR, hlx.C.game_facts, O.find_target, O.fetch_reframework = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def game(self, files):
        g = os.path.join(self.tmp, "game")
        for rel, data in files.items():
            os.makedirs(os.path.dirname(os.path.join(g, rel)), exist_ok=True)
            with open(os.path.join(g, rel), "wb") as f:
                f.write(data)
        return g

    def test_direct_roundtrip(self):
        ffx = b"MZ" + b"".join(hlx.FFX_EXPORTS) + b"orig"
        g = self.game({"Bin/game.exe": b"MZ", "Bin/" + hlx.DLL: ffx})
        self.assertEqual(hlx.installed_version(), "9.9.9")
        a = hlx.assess("7", g)
        self.assertEqual(a["route"], "direct")
        st = hlx.install("7", g, "Гра")
        self.assertTrue(hlx.has_magic(os.path.join(g, "Bin", hlx.DLL)))
        with open(os.path.join(g, "Bin", hlx.AMD_COPY), "rb") as f:
            self.assertEqual(f.read(), ffx)                      # оригінал AMD поруч
        self.assertEqual(hlx.ensure("7"), (None, "hlx-direct"))
        # оновлення гри повернуло оригінал → ensure перевстановлює
        with open(os.path.join(g, "Bin", hlx.DLL), "wb") as f:
            f.write(ffx + b"v2")
        hlx.ensure("7")
        self.assertTrue(hlx.has_magic(os.path.join(g, "Bin", hlx.DLL)))
        hlx.remove("7")
        with open(os.path.join(g, "Bin", hlx.DLL), "rb") as f:
            self.assertEqual(f.read(), ffx + b"v2")              # нова версія гри лишилась
        self.assertFalse(os.path.exists(os.path.join(g, "Bin", hlx.AMD_COPY)))
        self.assertEqual(st["route"], "direct")

    def test_scaler_and_refuse_foreign_proxy(self):
        g = self.game({"Bin/game.exe": b"MZ", "Bin/nvngx_dlss.dll": b"dlss"})
        O.find_target = lambda appid, inst, name="", args=None: os.path.join(inst, "Bin")
        self.assertEqual(hlx.assess("8", g)["route"], "scaler")
        hlx.install("8", g)
        self.assertTrue(os.path.isfile(os.path.join(g, "Bin", "dxgi.dll")))
        with open(os.path.join(g, "Bin", "OptiScaler.ini"), encoding="utf-8") as f:
            ini = f.read()
        self.assertIn("Dx12Upscaler=ffx", ini)
        self.assertIn("UpscalerIndex=0", ini)
        self.assertEqual(hlx.ensure("8"), ("dxgi", "hlx-scaler"))
        hlx.remove("8")
        self.assertEqual(sorted(os.listdir(os.path.join(g, "Bin"))), ["game.exe", "nvngx_dlss.dll"])
        # чужий dxgi.dll (інший мод) — не ставимо поверх
        with open(os.path.join(g, "Bin", "dxgi.dll"), "wb") as f:
            f.write(b"reshade")
        with self.assertRaises(RuntimeError):
            hlx.install("8", g)
        with open(os.path.join(g, "Bin", "dxgi.dll"), "rb") as f:
            self.assertEqual(f.read(), b"reshade")

    def test_capcom_gets_reframework(self):
        ffx = b"MZ" + b"".join(hlx.FFX_EXPORTS)
        g = self.game({"game.exe": b"MZ", hlx.DLL: ffx, "re_chunk_000.pak": b"x"})
        ref = os.path.join(self.tmp, "dinput8.dll")
        with open(ref, "wb") as f:
            f.write(b"REF")
        O.fetch_reframework = lambda kind, asset, log=print: (ref, "nightly-1")
        st = hlx.install("3764200", g)
        self.assertTrue(st["ref"])
        self.assertTrue(os.path.isfile(os.path.join(g, "dinput8.dll")))
        self.assertEqual(hlx.ensure("3764200")[0], "dinput8")
        hlx.remove("3764200")
        self.assertFalse(os.path.exists(os.path.join(g, "dinput8.dll")))

    def test_anticheat_blocks(self):
        g = self.game({"game.exe": b"MZ", "EasyAntiCheat/x": b"", hlx.DLL: b"".join(hlx.FFX_EXPORTS)})
        a = hlx.assess("9", g)
        self.assertTrue(a["anticheat"])
        self.assertIn("ризик", a["why"])

    def test_anticheat_only_on_own_risk(self):
        ffx = b"MZ" + b"".join(hlx.FFX_EXPORTS)
        g = self.game({"game.exe": b"MZ", "EasyAntiCheat/x": b"", hlx.DLL: ffx})
        with self.assertRaises(RuntimeError):
            hlx.install("9", g)                                   # без згоди — ні
        self.assertFalse(hlx.load_game("9").get("enabled"))
        st = hlx.install("9", g, risk=True)                       # «на свій ризик»
        self.assertEqual(st["ac_risk"], "EasyAntiCheat")
        self.assertTrue(hlx.ensure("9")[1])                       # перед запуском не прибирається
        self.assertTrue(hlx.load_game("9").get("enabled"))
        hlx.remove("9")


class Mako(unittest.TestCase):
    def test_multiplier_from_conf(self):
        text = '''version = 2
current_profile = "mako"
[[profile]]
name = "mako"
frame_generation_enabled = true
multiplier = 3
adaptive = false
[profile.docked]
multiplier = 2
'''
        tmp = tempfile.mkdtemp()
        try:
            conf = os.path.join(tmp, "conf.toml")
            with open(conf, "w", encoding="utf-8") as f:
                f.write(text)
            old = mako.CONF
            mako.CONF = conf
            try:
                self.assertEqual(mako.multiplier(False), 3)
                self.assertEqual(mako.multiplier(True), 2)
                with open(conf, "w", encoding="utf-8") as f:
                    f.write(text.replace("frame_generation_enabled = true", "frame_generation_enabled = false"))
                self.assertEqual(mako.multiplier(False), 1)
            finally:
                mako.CONF = old
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
