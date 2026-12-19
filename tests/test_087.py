"""0.87: цикл подій не блокується (steamosctl / xprop / sysfs — у потоці io), чесні тексти,
«Повернути всі ігри як було», UE5 твік для окремої гри, вати лише від батареї, номер збірки."""
import asyncio
import concurrent.futures
import json
import logging
import os
import shutil
import stat
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
d = types.ModuleType("decky")
d.logger = logging.getLogger("t")
d.DECKY_USER_HOME = os.path.expanduser("~")
d.DECKY_PLUGIN_DIR = ROOT


async def _emit(*a, **k):
    pass


d.emit = _emit
sys.modules.setdefault("decky", d)
import main  # noqa: E402
import autofps_common as C  # noqa: E402
import ue_tweaks as UE  # noqa: E402
import intro as IN  # noqa: E402


def bare():
    p = main.Plugin.__new__(main.Plugin)
    p.settings = dict(main.DEFAULT_SETTINGS, mode="auto", bat_mode="auto", ac_mode="auto",
                      start_on_button=False, idle_fps=False, auto_gpu_clock=True, auto_tdp="battery")
    p.device = {"id": "legion_go_s", "label": "Legion", "vrr": True, "max_hz": 120, "min_hz": 48,
                "tiers": [30, 40, 60, 120], "quality_target": 40, "refresh_control": False, "res": [1920, 1200],
                "start_level": 4}
    p.ac = False
    p.games = {}
    p.events = []
    p.telemetry = {}
    return p


class Version(unittest.TestCase):
    def test_build_pair(self):
        N = main.Plugin._newer
        self.assertTrue(N("0.87.0", 170, "0.87.0", 169))       # та сама версія, новіша збірка
        self.assertFalse(N("0.87.0", 169, "0.87.0", 169))
        self.assertFalse(N("0.86.0", 200, "0.87.0", 169))
        self.assertTrue(N("0.88.0", 1, "0.87.0", 169))
        self.assertFalse(N("0.87.0", 170, "0.87.0", None))     # зібрано вручну — лише за версією

    def test_latest_picks_highest_pair(self):
        rels = [{"tag_name": "v0.87.0-b170", "assets": [{"name": "AutoFPS.zip", "browser_download_url": "a"}]},
                {"tag_name": "v0.87.0-b171", "assets": [{"name": "AutoFPS.zip", "browser_download_url": "b",
                                                         "digest": "sha256:ff"}]}]
        tmp = tempfile.mkdtemp()
        try:
            with open(os.path.join(tmp, "package.json"), "w") as f:
                json.dump({"version": "0.87.0", "build": 170}, f)
            with mock.patch.object(main, "_PLUGIN_DIR", tmp), \
                    mock.patch.object(main.F if hasattr(main, "F") else main.O, "http_get",
                                      lambda *a, **k: json.dumps(rels)):
                r = main.Plugin.__new__(main.Plugin)._autofps_latest()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual((r["latest"], r["latest_build"], r["url"], r["sha256"]), ("0.87.0", 171, "b", "ff"))
        self.assertTrue(r["update"])


class GoalText(unittest.TestCase):
    def test_mako_x2(self):
        p = bare()
        p.base, p.mult, p.tdp_ref = 40, 2, None
        p._vrr = lambda: False
        self.assertEqual(p._fps_goal_text(), "40 FPS гри (80 на екрані з ×2)")
        p.mult = 1
        self.assertEqual(p._fps_goal_text(), "40 FPS гри")
        p._vrr, p.tdp_ref = (lambda: True), 71.6
        self.assertEqual(p._fps_goal_text(), "VRR ~72 FPS")


class AcWatts(unittest.TestCase):
    def test_no_watts_on_charger(self):
        p = bare()
        p.ac = True
        p.appid, p.tdp_cur, p.tdp_key, p.tdp_last = "1", 0, "k", 0
        with mock.patch.object(main.P, "battery_power", return_value=(30.0, 50.0, True)):
            p._tdp_watts_record()
            p._sess_record({"avg": 40, "p5": 35})
        self.assertNotIn("1", p.games)
        self.assertEqual(p.sess_win, [(40, 35, None)])          # FPS для A/B турбо — так, вати — ні


class SlowSystem(unittest.TestCase):
    """Повільний steamos-manager / xprop / sysfs (3 с) не тримає цикл подій: tick < 0,5 с."""

    def test_tick_does_not_block(self):
        slow = lambda *a, **k: time.sleep(3)          # noqa: E731
        p = bare()
        p.loop = asyncio.new_event_loop()
        p.io = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        p._reset_game_state()
        p.reader = types.SimpleNamespace(read=lambda since: [(60.0, 95.0)] * 4, hw=[], path=None,
                                         reset=lambda: None)
        pw = types.SimpleNamespace(available=True, kind="profiles", boost_ok=True, error="",
                                   levels=[{"profile": "low-power", "boost": False},
                                           {"profile": "balanced", "boost": False},
                                           {"profile": "performance", "boost": True}],
                                   tdp=types.SimpleNamespace(_run=lambda *a: time.sleep(3)),
                                   snapshot=lambda: (time.sleep(3), {"profile": "performance", "boost": "enabled"})[1],
                                   apply=lambda i: (time.sleep(3), True)[1],
                                   current_profile=lambda: (time.sleep(3), "performance")[1],
                                   restore=slow, label=lambda i: str(i), key=lambda i: f"p:{i}",
                                   index_of=lambda k: None)
        gc = types.SimpleNamespace(available=True, min=800, max=2700, error="",
                                   snapshot=lambda: (time.sleep(3), {"level": "auto"})[1],
                                   set_clock=lambda m: (time.sleep(3), True)[1], set_auto=slow,
                                   level=lambda: (time.sleep(3), "auto")[1], clock=lambda: None, restore=slow)
        p.pw, p.gc, p.started_t, p.ac_checked = pw, gc, time.time(), 0.0
        p.tdp_orig = p.gpu_orig = None
        now = time.time()
        cur = {"appid": "7", "pid": 1234, "started": now - 600, "mode": "full", "mangohud": 1}
        p.appid, p.pid, p.game_started, p.cur_info = "7", 1234, now - 600, cur
        p.phase, p.phase_t, p.base, p.mult, p.user_started = "locked", now - 300, 60, 1, True
        p.tdp_state, p.tdp_cur, p.tdp_last, p.tdp_check_t = "descending", 2, 0.0, 0.0
        p.samples = [(now - 11 + i * 0.1, 60.0, 95.0) for i in range(110)]
        p.tdp_samples = [(now - 11 + i * 0.1, 60.0) for i in range(110)]
        p.limit_user, p.applied_key = None, None
        p._detect_game = lambda: cur
        p._steamui_watch = lambda now: None
        p._menu_tick = p._tm_tick = p._advisor_tick = lambda now: None
        p._notify = lambda *a: None
        calls = []
        with mock.patch.object(main.subprocess, "run", side_effect=lambda *a, **k: (calls.append(a), time.sleep(3))), \
                mock.patch.object(main.P, "on_ac", side_effect=lambda: (calls.append("ac"), time.sleep(3), False)[2]), \
                mock.patch.object(main.P, "battery_power", return_value=(None, None, False)), \
                mock.patch.object(main.P, "telemetry", return_value={"temp": 60}), \
                mock.patch.object(main, "write_mango_limit", return_value=False), \
                mock.patch.object(main, "_save_json"), \
                mock.patch.object(main.Plugin, "_remember_orig"), \
                mock.patch.object(main.Plugin, "_forget_orig"):
            t0 = time.monotonic()
            p._tick()
            p._tdp_set(1, "(тест)")
            p._gpu_set(1900, "(тест)")
            p._tdp_restore()
            p._gpu_restore()
            p._apply()
            dt = time.monotonic() - t0
            time.sleep(0.2)
        p.io.shutdown(wait=False, cancel_futures=True)
        p.loop.close()
        self.assertLess(dt, 0.5)
        self.assertTrue(calls)                                    # повільні виклики таки пішли — у потоці io


class IoOrder(unittest.TestCase):
    """Живлення через потік io: знімок «як було» першим, відкат — останнім, без знімка — без змін."""

    def test_fifo_snapshot_apply_restore(self):
        p = bare()
        log = []
        p.pw = types.SimpleNamespace(available=True, kind="profiles", levels=[{"profile": "a"}, {"profile": "b"}],
                                     snapshot=lambda: (log.append("snap"), {"profile": "b", "boost": None})[1],
                                     apply=lambda i: (log.append(f"apply{i}"), True)[1],
                                     current_profile=lambda: "a", restore=lambda s: log.append(("restore", s["profile"])),
                                     label=lambda i: str(i))
        p.tdp_orig, p.tdp_cur = None, None
        p._remember_orig = lambda k, s: log.append("remember")
        p._forget_orig = lambda k: log.append("forget")
        p.io = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        p.loop = asyncio.new_event_loop()
        p._tdp_set(1)
        p._tdp_set(0)
        p._tdp_restore()
        p.io.shutdown(wait=True)
        p.loop.close()
        self.assertEqual(log, ["snap", "remember", "apply1", "apply0", ("restore", "b"), "forget"])

    def test_no_snapshot_no_change(self):
        p = bare()
        p.pw = types.SimpleNamespace(available=True, kind="profiles", levels=[{"profile": "a"}, {"profile": "b"}],
                                     snapshot=lambda: {"profile": None},
                                     apply=lambda i: self.fail("без знімка не міняємо"), label=str)
        p.tdp_orig, p.tdp_cur, p.tdp_state = None, None, "descending"
        p._tdp_set(1)
        p._tdp_set(0)                                  # друга задача теж не має права міняти
        self.assertEqual(p.tdp_state, "off")
        self.assertIsNone(p.tdp_orig)


class RevertAll(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(os.path.join(self.cfg, "hlx_games"))
        self.ini = os.path.join(self.tmp, "Engine.ini")
        with open(self.ini, "w") as f:
            f.write("[SystemSettings]\n")
        UE.apply_to(self.ini)                             # блок твіку + «лише читання»
        UE.apply_to(self.ini, UE.CLEAN, UE.CLEAN_BEGIN, UE.CLEAN_END, lock=True)
        self.locked = os.path.join(self.tmp, "GameUserSettings.ini")
        with open(self.locked, "w") as f:
            f.write("x")
        os.chmod(self.locked, stat.S_IREAD)
        C.save_json(os.path.join(self.cfg, "hlx_games", "10.json"), {"enabled": True, "files": [{"rel": "a"}], "name": "G"})
        C.save_json(os.path.join(self.cfg, "hlx_games", "11.json"), {"enabled": False, "files": []})
        C.save_json(os.path.join(self.cfg, "ue.json"), {"20": {"path": self.ini, "applied": True, "locked": True}})
        C.save_json(os.path.join(self.cfg, "unity.json"), {})
        C.save_json(os.path.join(self.cfg, "intro.json"), {"30": {"install": self.tmp}})
        C.save_json(os.path.join(self.cfg, "tune.json"), {"20:legion_go_s": {"locked": [self.locked],
                                                                             "applied_values": {"a": "1"}}})
        self.removed, self.intro = [], []
        patches = [mock.patch.object(main.H, "game_file", lambda a: os.path.join(self.cfg, "hlx_games", f"{a}.json")),
                   mock.patch.object(main.H, "remove", lambda a, log=print, keep=False: self.removed.append(a)),
                   mock.patch.object(UE, "STATE_FILE", os.path.join(self.cfg, "ue.json")),
                   mock.patch.object(UE, "UNITY_STATE", os.path.join(self.cfg, "unity.json")),
                   mock.patch.object(IN, "STATE_FILE", os.path.join(self.cfg, "intro.json")),
                   mock.patch.object(IN, "remove", lambda a, log=print: self.intro.append(a)),
                   mock.patch.object(main, "TUNE_FILE", os.path.join(self.cfg, "tune.json")),
                   mock.patch.object(main, "GAMES_FILE", os.path.join(self.cfg, "games.json")),
                   mock.patch.object(main.Plugin, "PRESETS_DONE", os.path.join(self.cfg, "presets.json"))]
        if hasattr(main, "LEG"):
            patches.append(mock.patch.object(main.LEG, "games_dir", lambda: os.path.join(self.cfg, "none")))
        else:
            patches.append(mock.patch.object(main.LEG, "games_dir", lambda: os.path.join(self.cfg, "none")))
        for pt in patches:
            pt.start()
            self.addCleanup(pt.stop)

    def tearDown(self):
        os.chmod(self.locked, stat.S_IREAD | stat.S_IWRITE)
        os.chmod(self.ini, stat.S_IREAD | stat.S_IWRITE)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_revert_everything_keep_config(self):
        p = bare()
        p.appid = None
        p._detect_game = lambda: None
        r = p._revert_all_sync()
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.removed, ["10"])                       # лише гра з файлами FSR 4
        self.assertEqual(self.intro, ["30"])
        with open(self.ini) as f:
            text = f.read()
        self.assertNotIn("AutoFPS UE5 tweak", text)
        self.assertNotIn("AutoFPS clean picture", text)
        self.assertTrue(os.access(self.ini, os.W_OK))
        self.assertTrue(os.access(self.locked, os.W_OK))              # «лише читання» знято
        tune = C.load_json(os.path.join(self.cfg, "tune.json"), {})["20:legion_go_s"]
        self.assertTrue(tune["restore_pending"])
        self.assertNotIn("locked", tune)
        self.assertTrue(os.path.isdir(self.cfg))                     # налаштування AutoFPS лишаються

    def test_running_game_skipped(self):
        p = bare()
        p.appid = "10"
        r = p._revert_all_sync()
        self.assertEqual(self.removed, [])
        self.assertTrue(any("запущена" in x for x in r["skipped"]))


class Ue5PerGame(unittest.TestCase):
    def test_enable_only_this_game(self):
        tmp = tempfile.mkdtemp()
        sf = os.path.join(tmp, "ue.json")
        C.save_json(sf, {"1": {"crashed": 5, "crash_dir": "x"}, "2": {"crashed": 6}})
        try:
            with mock.patch.object(UE, "STATE_FILE", sf):
                p = bare()
                r = asyncio.run(p.ue5_enable_game("1"))
                st = C.load_json(sf, {})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertTrue(r["ok"])
        self.assertNotIn("crashed", st["1"])
        self.assertEqual(st["2"]["crashed"], 6)

    def test_global_toggle_keeps_crash_mark(self):
        tmp = tempfile.mkdtemp()
        sf = os.path.join(tmp, "ue.json")
        C.save_json(sf, {"1": {"crashed": 5}})
        try:
            with mock.patch.object(UE, "STATE_FILE", sf):
                p = bare()
                p.appid = "1"
                p._after_setting("ue5_tweak", True)
                st = C.load_json(sf, {})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(st["1"]["crashed"], 5)


class MemToast(unittest.TestCase):
    def test_once_per_week(self):
        tmp = tempfile.mkdtemp()
        try:
            with mock.patch.object(main.Plugin, "ADVICE_FILE", os.path.join(tmp, "adv.json")):
                p = bare()
                self.assertTrue(p._mem_toast_due("5"))
                self.assertFalse(p._mem_toast_due("5"))
                self.assertTrue(p._mem_toast_due("6"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class LegacyOptiScaler(unittest.TestCase):
    """0.87: старий OptiScaler AutoFPS прибрано — на старті повертаємо оригінальні файли ігор."""

    def setUp(self):
        import opti_legacy as LEG
        self.LEG = LEG
        self.tmp = tempfile.mkdtemp()
        self.cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(os.path.join(self.cfg, "optiscaler_games"))
        self.game = os.path.join(self.tmp, "game")
        os.makedirs(self.game)
        with open(os.path.join(self.game, "dxgi.dll"), "w") as f:
            f.write("optiscaler")
        with open(os.path.join(self.game, "dxgi.dll.b"), "w") as f:
            f.write("original")
        with open(os.path.join(self.game, "OptiScaler.ini"), "w") as f:
            f.write("x")
        C.save_json(os.path.join(self.cfg, "optiscaler_games", "1.json"),
                    {"enabled": True, "target": self.game, "install": self.game,
                     "files": ["dxgi.dll", "OptiScaler.ini"], "backups": ["dxgi.dll"]})
        C.save_json(os.path.join(self.cfg, "optiscaler_games", "2.json"),
                    {"enabled": True, "target": os.path.join(self.tmp, "sd-card-gone"), "files": ["dxgi.dll"]})
        C.save_json(os.path.join(self.cfg, "optiscaler_games", "3.json"), {"enabled": False})
        open(os.path.join(self.cfg, "dlloverride_5"), "w").close()
        pt = mock.patch.object(C, "CFG_DIR", self.cfg)
        pt.start()
        self.addCleanup(pt.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_migrate_restores_and_defers_unreachable(self):
        done, left = self.LEG.migrate(log=lambda *a: None)
        self.assertEqual((done, left), (["1"], ["2"]))
        with open(os.path.join(self.game, "dxgi.dll")) as f:
            self.assertEqual(f.read(), "original")
        self.assertFalse(os.path.exists(os.path.join(self.game, "OptiScaler.ini")))
        self.assertFalse(self.LEG.load_game("1")["enabled"])
        self.assertTrue(self.LEG.load_game("2")["enabled"])          # бекапи не загублено — наступного разу
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "dlloverride_5")))

    def test_running_game_waits(self):
        done, left = self.LEG.migrate(log=lambda *a: None, running="1")
        self.assertEqual(done, [])
        self.assertIn("1", left)


class Removed(unittest.TestCase):
    def test_settings_and_wrapper(self):
        for k in main.REMOVED_SETTINGS:
            self.assertNotIn(k, main.DEFAULT_SETTINGS)
        with open(os.path.join(ROOT, "defaults", "bin", "autofps"), encoding="utf-8") as f:
            text = f.read()
        for bad in ("optiscaler.py", "profiles_db", "dlloverride", '"lsfg":'):
            self.assertNotIn(bad, text)
        self.assertIn('"$DIR/hlx.py" ensure', text)
        for name in ("optiscaler.py", "profiles_db.py"):
            self.assertFalse(os.path.exists(os.path.join(ROOT, "defaults", "bin", name)))
        for name in ("share_profile", "opti_status", "opti_enable", "set_game_profile", "forget_all",
                     "health_report", "_sched_begin", "_counts_generated"):
            self.assertFalse(hasattr(main.Plugin, name), name)
        self.assertFalse(hasattr(main.P, "CpuSched"))

    def test_hlx_cli_prints_ll(self):
        import io
        import contextlib
        import hlx
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["hlx.py", "ensure", "1"]), \
                mock.patch.object(hlx, "load_game", return_value={}), contextlib.redirect_stdout(out):
            hlx.main()
        self.assertEqual(out.getvalue().split(), ["DLL=", "METHOD=", "LL=0"])


if __name__ == "__main__":
    unittest.main()
