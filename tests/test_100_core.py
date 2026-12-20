"""1.0 (агент B): ядро бекенду й обгортка — пам'ять навчання, замір без даних FPS, пошкоджені файли, вимкнення посеред
гри, кінець сесії при зміні процесу, вивантаження з завислою задачею, лаунчер, бюджет обгортки, невідомий пристрій."""
import asyncio
import concurrent.futures
import importlib.util
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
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
import autofps_common as C  # noqa: E402
import engine_rules as ER  # noqa: E402
import power as P  # noqa: E402
import ue_tweaks as UE  # noqa: E402

APP = "1895880"
WRAPPER = os.path.join(ROOT, "defaults", "bin", "autofps")
BASH_OK = shutil.which("bash") and (sys.platform != "win32" or os.environ.get("AUTOFPS_BASH_TESTS"))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = os.path.join(self.tmp, "cfg")
        self.cache = os.path.join(self.tmp, "cache")
        self.logs = os.path.join(self.cache, "logs")
        for x in (self.cfg, self.cache, self.logs):
            os.makedirs(x)
        tf, gf, sf = (os.path.join(self.cfg, n) for n in ("tune.json", "games.json", "settings.json"))
        self.tf, self.gf, self.sf = tf, gf, sf
        for p in (mock.patch.object(C, "HOME", os.path.join(self.tmp, "home")),
                  mock.patch.object(C, "CFG_DIR", self.cfg),
                  mock.patch.object(C, "CACHE_DIR", self.cache),
                  mock.patch.object(C, "TUNE_FILE", tf),
                  mock.patch.object(C, "GAMES_FILE", gf),
                  mock.patch.object(C, "SETTINGS_FILE", sf),
                  mock.patch.object(C, "GAME_SETTINGS_FILE", os.path.join(self.cfg, "game_settings.json")),
                  mock.patch.object(UE, "STATE_FILE", os.path.join(self.cfg, "ue_tweaks.json")),
                  mock.patch.object(main, "CFG_DIR", self.cfg),
                  mock.patch.object(main, "CACHE_DIR", self.cache),
                  mock.patch.object(main, "LOG_DIR", self.logs),
                  mock.patch.object(main, "TUNE_FILE", tf),
                  mock.patch.object(main, "GAMES_FILE", gf),
                  mock.patch.object(main, "SETTINGS_FILE", sf),
                  mock.patch.object(main, "CURRENT_FILE", os.path.join(self.cache, "current.json")),
                  mock.patch.object(main, "APPS_FILE", os.path.join(self.cfg, "apps.json")),
                  mock.patch.object(main.Plugin, "RESTORE_FILE", os.path.join(self.cfg, "restore_on_start.json"))):
            p.start()
            self.addCleanup(p.stop)

    def plugin(self):
        p = main.Plugin()
        p.settings = dict(main.DEFAULT_SETTINGS, quiet="off", quality_target="40", start_on_button=True,
                          stable_mode=False, mode="auto", bat_mode="same", ac_mode="same", idle_fps=False)
        p.events, p.loop, p.io = [], None, None
        p.device = {"id": "legion_go_s", "res": [1920, 1200], "quality_target": 40, "vrr": True, "max_hz": 120,
                    "tiers": [30, 40, 60, 120]}
        p.games = {}
        p.reader = main.LogReader()
        p._reset_game_state()
        p._game_name = lambda a: "Гра"
        p.appid, p.pid, p.game_started, p.ac = APP, 11, time.time() - 1800, False
        p.cur_info = {"appid": APP, "pid": 11, "mangohud": 1}
        return p

    @staticmethod
    def read(path, mode="r"):
        with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8"})) as f:
            return f.read()

    def write(self, path, text, mode="w"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8"})) as f:
            f.write(text)
        return path

    def calls(self, p, *names):
        """Підмінити методи записом викликів: {назва: [аргументи, …]}."""
        log = {n: [] for n in names}
        for n in names:
            setattr(p, n, (lambda name: lambda *a, **k: log[name].append(a))(n))
        return log

    QUIET = ("_steamui_watch", "_power_tick", "_safe_probe_tick", "_mako_cap_check", "_advisor_tick", "_gtt_tick",
             "_hang_tick", "_heartbeat_tick", "_qres_tick", "_fg_watch", "_cap_check", "_smooth_tick", "_tdp_tick",
             "_gpu_tick", "_fg_advice_tick", "_menu_tick", "_tm_tick", "_report_rollback", "_apply", "_tdp_begin",
             "_monitor_locked")

    def tick(self, p, cur=None, extra=()):
        """Один _tick з вимкненими побічними кроками; cur — current.json (None — гри немає)."""
        log = self.calls(p, *self.QUIET, *extra)
        p._detect_game = lambda: cur
        p._tick()
        return log


# ------------------------------------------------------------------ 1. пам'ять навчання (_remember, роздільність, reprobe)

class Remember(Base):
    def test_remember_keeps_learning_fields(self):
        p = self.plugin()
        p._fg_next = lambda a, m: None
        p.games[APP] = {"sess_n": 7, "marks": {"gpu_fail": {"t": 1, "n": 2, "s": 3}}, "boost": {"on": [1], "off": [2]},
                        "mako_cap_off": True, "mango_cap": True, "tdp": {"k": "p:balanced:n"}, "base": 30}
        p.base, p.mult, p.native_p10 = 40, 1, 42.3
        p._remember()
        g = p.games[APP]
        self.assertEqual((g["base"], g["mult"], g["native_p10"], g["device"]), (40, 1, 42.3, "legion_go_s"))
        self.assertEqual(g["sess_n"], 7)
        self.assertEqual(g["marks"]["gpu_fail"]["n"], 2)
        self.assertEqual(g["boost"], {"on": [1], "off": [2]})
        self.assertTrue(g["mako_cap_off"] and g["mango_cap"])
        self.assertEqual(json.loads(self.read(self.gf))[APP]["sess_n"], 7)

    def test_lock_with_saved_level_does_not_wipe_marks(self):
        p = self.plugin()
        p._fg_next = lambda a, m: None
        p._notify = lambda *a: None
        self.calls(p, "_apply", "_tdp_begin")
        p.games[APP] = {"base": 40, "mult": 1, "device": "legion_go_s", "sess_n": 4,
                        "marks": {"tdp:x": {"t": 1, "n": 1, "s": 0, "ok": 3}}}
        for _ in range(3):                                       # кожен розігрів зі збереженим рівнем
            p._lock(40, 1, time.time(), "Збережений рівень")
        self.assertEqual(p.games[APP]["marks"]["tdp:x"]["ok"], 3)
        self.assertEqual(p.games[APP]["sess_n"], 4)

    def test_set_game_resolution_keeps_unrelated_learning(self):
        p = self.plugin()
        p.games = {APP: {"base": 40, "mult": 1, "tdp": {"k": 1}, "gpu": {"k": 1}, "sess_n": 5, "boost": {"pick": "off"},
                         "mako_cap_off": True, "mango_cap": True, "quiet": "off",
                         "marks": {"tdp:k": {"t": 1}, "gpu_fail": {"t": 1}, "lesson_x": {"t": 1}}},
                   f"{APP}@max_quiet": {"base": 40, "mult": 1}, "999": {"base": 60}}
        asyncio.run(p.set_game_resolution(APP, "1280x800"))
        g = p.games[APP]
        for k in ("base", "mult", "tdp", "gpu"):
            self.assertNotIn(k, g)
        self.assertEqual((g["sess_n"], g["boost"], g["mako_cap_off"], g["mango_cap"], g["quiet"]),
                         (5, {"pick": "off"}, True, True, "off"))
        self.assertEqual(set(g["marks"]), {"lesson_x"})          # позначки живлення / GPU — про старі значення
        self.assertNotIn(f"{APP}@max_quiet", p.games)            # лише рівень — запис порожній, геть
        self.assertEqual(p.games["999"], {"base": 60})

    def test_reprobe_clears_only_level(self):
        p = self.plugin()
        p._start_probe = lambda now: None
        p.games = {APP: {"base": 40, "mult": 1, "drop_pending": {"base": 30}, "tdp": {"k": 1}, "sess_n": 3,
                         "marks": {"tdp:k": {"t": 1}}, "boost": {"on": []}}}
        asyncio.run(p.reprobe())
        g = p.games[APP]
        self.assertNotIn("base", g)
        self.assertNotIn("drop_pending", g)
        self.assertEqual((g["tdp"], g["sess_n"], g["marks"], g["boost"]), ({"k": 1}, 3, {"tdp:k": {"t": 1}}, {"on": []}))


# ------------------------------------------------------------------ 2. замір без даних FPS → рівень без заміру

class ProbeNoData(Base):
    def setup(self, p, mangohud):
        p.cur_info = {"appid": APP, "pid": 11, "mangohud": mangohud}
        p.phase, p.phase_t, p.samples = "probe", time.time() - 100, []
        p.user_started = True                                    # «Почати підбір» натиснуто
        p._lock = lambda base, mult, now, why, detail="", save=True: self.locks.append((base, mult, save)) \
            or setattr(p, "phase", "locked")
        p._notify = lambda t, b: self.notes.append(t)
        self.locks, self.notes = [], []

    def test_mangohud_off_locks_saved_level_at_once(self):
        p = self.plugin()
        self.setup(p, 0)
        p.games[APP] = {"base": 60, "mult": 1, "device": "legion_go_s"}
        self.tick(p, dict(p.cur_info))
        self.assertEqual(self.locks, [(60, 1, False)])           # не зберігаємо — це не замір
        self.assertIn("AutoFPS: немає даних FPS", self.notes)

    def test_two_empty_probes_lock_device_target(self):
        p = self.plugin()
        self.setup(p, 1)
        self.tick(p, dict(p.cur_info))
        self.assertEqual(self.locks, [])
        self.assertEqual(p.phase, "probe")
        p.phase_t = time.time() - 100
        self.tick(p, dict(p.cur_info))
        self.assertEqual(self.locks, [(40, 1, False)])           # типовий рівень пристрою (quality_target 40)

    def test_saved_level_from_other_device_ignored(self):
        p = self.plugin()
        self.setup(p, 0)
        p.games[APP] = {"base": 60, "mult": 1, "device": "deck_oled"}
        self.tick(p, dict(p.cur_info))
        self.assertEqual(self.locks, [(40, 1, False)])


# ------------------------------------------------------------------ 3. пошкоджені файли

class CorruptJson(Base):
    def test_load_json_quarantines_and_keeps_original(self):
        self.write(self.tf, '{"a": 1,')
        with mock.patch.object(C, "bad_log") as bl:
            self.assertEqual(C.load_json(self.tf, {}), {})
            self.assertEqual(C.load_json(self.tf, {}), {})       # той самий файл — копія й рядок один раз
        self.assertEqual(bl.call_count, 1)
        self.assertEqual(self.read(self.tf + ".bad"), '{"a": 1,')
        self.assertEqual(self.read(self.tf), '{"a": 1,')

    def test_null_and_wrong_type(self):
        self.write(self.gf, "null")
        self.assertEqual(C.load_json(self.gf, {}), {})
        self.assertTrue(os.path.exists(self.gf + ".bad"))
        self.write(self.tf, "[1, 2]")
        self.assertEqual(C.load_json(self.tf, {}), {})
        self.assertEqual(C.load_json(self.tf, None), [1, 2])     # без типу за замовчуванням — як є

    def test_start_does_not_rewrite_tune_json(self):
        p = self.plugin()
        self.write(self.tf, '{"x": ')                            # пошкоджений — на старті не затираємо
        p._unlock_on_start()
        self.assertEqual(self.read(self.tf), '{"x": ')
        self.assertTrue(os.path.exists(self.tf + ".bad"))
        self.write(self.tf, json.dumps({f"{APP}:legion_go_s": {"level": 2}}))
        before = os.stat(self.tf).st_mtime_ns
        with mock.patch.object(main, "_save_json") as sv:
            p._unlock_on_start()
        sv.assert_not_called()                                   # без змін — без запису
        self.assertEqual(os.stat(self.tf).st_mtime_ns, before)

    def test_durable_for_learning_files(self):
        n = []
        real = os.fsync
        with mock.patch.object(os, "fsync", lambda fd: n.append(fd) or real(fd)):
            C.save_json(self.gf, {"a": 1})
            k = len(n)
            C.save_json(os.path.join(self.cfg, "apps.json"), {"a": 1})
        self.assertGreaterEqual(k, 1)
        self.assertEqual(len(n), k)                              # звичайні файли — без fsync
        self.assertEqual(C.load_json(self.gf, {}), {"a": 1})

    def test_sessions_append_skips_broken_lines(self):
        p = self.plugin()
        path = os.path.join(self.cfg, "sessions.jsonl")
        self.write(path, '{"a": 1}\n\0\0\0garbage\n{"b": 2}\n', mode="w")
        p._sessions_append({"c": 3})
        lines = self.read(path).splitlines()
        self.assertEqual([json.loads(x) for x in lines], [{"a": 1}, {"b": 2}, {"c": 3}])

    def test_games_null_does_not_crash_loader(self):
        self.write(self.gf, "null")
        games = {k: v for k, v in (main._load_json(self.gf, {}) or {}).items() if isinstance(v, dict)}
        self.assertEqual(games, {})


# ------------------------------------------------------------------ 4. вимкнення посеред гри

class DisableMidGame(Base):
    def test_disable_restores_power_gpu_boost(self):
        p = self.plugin()
        p.phase, p.tdp_state, p.tdp_cur = "locked", "settled", 2
        p.settings["enabled"] = False
        log = self.tick(p, dict(p.cur_info), extra=("_restore_display", "_boost_end", "_tdp_restore", "_gpu_restore"))
        for n in ("_restore_display", "_boost_end", "_tdp_restore", "_gpu_restore"):
            self.assertEqual(len(log[n]), 1, n)
        self.assertEqual((p.phase, p.tdp_state, p.tdp_cur), ("disabled", "off", None))
        log2 = self.tick(p, dict(p.cur_info), extra=("_restore_display", "_tdp_restore"))
        self.assertEqual(log2["_tdp_restore"], [])               # лише один раз


# ------------------------------------------------------------------ 5. скидання стану сесії

class ResetState(Base):
    def test_session_attrs_reset(self):
        p = self.plugin()
        p.tm_gpu, p.mon_avgs, p.cool_since, p.probe_empty, p.resumed = [99.0], [40.0], 5, 2, True
        p._reset_game_state()
        self.assertEqual((p.tm_gpu, p.mon_avgs, p.cool_since, p.probe_empty, p.resumed), ([], [], 0, 0, False))


# ------------------------------------------------------------------ 6. _fg_rough через арбітра

class FgRough(Base):
    ST = {"n": 200, "avg": 38.0, "low1": 25.0, "low1_raw": 24.0, "stutters_min": 8.0}

    def setup(self, p):
        p.tuning, p.base, p.sfg = False, 40, 2
        p._tune_entry = lambda appid=None: {}
        p._quiet_res_ok = lambda: True
        p._quiet_next_ok = lambda: True
        self.res = []
        p._quiet_set_res = lambda on, why: self.res.append(why) or True

    def test_second_change_blocked(self):
        p = self.plugin()
        self.setup(p)
        p.arb = {"kind": "gfx", "why": "інше"}
        p._fg_rough(dict(self.ST))
        self.assertEqual(self.res, [])
        self.assertIsNone(p.quiet_next)

    def test_claims_res(self):
        p = self.plugin()
        self.setup(p)
        p._fg_rough(dict(self.ST))
        self.assertEqual(len(self.res), 1)
        self.assertEqual((p.quiet_next, p.arb["kind"]), ("res", "res"))


# ------------------------------------------------------------------ 7. очікування кнопки

class Gate(Base):
    def test_saved_level_skips_waiting(self):
        p = self.plugin()
        p.phase, p.phase_t = "warmup", time.time()
        p.games[APP] = {"base": 40, "mult": 1, "device": "legion_go_s"}
        self.tick(p, dict(p.cur_info), extra=("_thermal_tick",))
        self.assertNotEqual(p.phase, "waiting")

    def test_waiting_still_guards_heat(self):
        p = self.plugin()
        p.phase, p.phase_t = "warmup", time.time()
        log = self.tick(p, dict(p.cur_info), extra=("_thermal_tick",))
        self.assertEqual(p.phase, "waiting")
        self.assertEqual(len(log["_thermal_tick"]), 1)


# ------------------------------------------------------------------ 8. зміна процесу → кінець сесії

class ProcessSwitch(Base):
    STEPS = ("_opti_selfcheck", "_report_crash", "_level_session_end", "_learn_session_end", "_memory_check",
             "_mem_effect_end", "_arb_session_end", "_crash_check", "_lessons_end", "_advisor_end", "_hlx_risk_check",
             "_boost_end", "_restore_display", "_tdp_restore", "_gpu_restore")

    def test_switch_runs_full_session_end(self):
        p = self.plugin()
        log = self.calls(p, *self.STEPS)
        p._session_end(time.time(), switch=True)
        for n in self.STEPS:
            self.assertEqual(len(log[n]), 1, n)
        self.assertEqual(log["_lessons_end"], [(True,)])
        self.assertIsNone(p.appid)                               # стан скинуто

    def test_tick_calls_session_end_on_pid_change(self):
        p = self.plugin()
        seen = []
        p._session_end = lambda now, switch=False: seen.append(switch) or p._reset_game_state()
        cur = dict(p.cur_info, pid=12, started=time.time())
        p.settings["enabled"] = False                            # далі гілка «вимкнено» — без тостів підключення
        p._notify = lambda *a: None
        with mock.patch.object(main.H, "load_game", lambda a: {}):
            self.tick(p, cur, extra=("_mark_app", "_boost_begin", "_restore_display", "_boost_end", "_tdp_restore",
                                     "_gpu_restore"))
        self.assertEqual(seen, [True])
        self.assertEqual(p.pid, 12)

    def test_lessons_switch_without_exit_records_nothing(self):
        p = self.plugin()
        p.cur_info = {"session": "s1"}
        p._last_exit_for = lambda *a: None
        with mock.patch.object(p, "_lessons_record") as rec:
            p._lessons_end(switch=True)
        rec.assert_not_called()


# ------------------------------------------------------------------ 10. вивантаження з завислою задачею io

class Unload(Base):
    def test_unload_with_hung_io_within_budget(self):
        p = self.plugin()
        p.io = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        release = threading.Event()
        p.io.submit(lambda: release.wait(10))                    # steamosctl, що висить
        p.io.submit(lambda: None)
        self.addCleanup(release.set)
        restored = []
        p._tdp_restore = lambda: restored.append("tdp")
        p._gpu_restore = lambda: restored.append("gpu")
        p._boost_end = lambda: restored.append("boost")
        p._restore_display = lambda: restored.append("disp")
        t0 = time.monotonic()
        asyncio.run(p._unload())
        self.assertLess(time.monotonic() - t0, 3.0)
        self.assertEqual(restored, ["tdp", "gpu", "boost", "disp"])
        self.assertTrue(p.stopping)

    def test_restore_steps_share_deadline(self):
        p = self.plugin()
        p.UNLOAD_BUDGET_S = 0.5
        p._tdp_restore = lambda: time.sleep(5)                   # завис — решта не чекає довше бюджету
        p._gpu_restore = p._boost_end = p._restore_display = lambda: None
        t0 = time.monotonic()
        p._restore_all_sync()
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertIsNone(P.Tdp.deadline)

    def test_tdp_run_respects_deadline(self):
        t = P.Tdp.__new__(P.Tdp)
        t.cli, t.error = "steamosctl-that-does-not-exist", ""
        with mock.patch.object(P.Tdp, "deadline", time.monotonic() - 1):
            self.assertIsNone(t._run("get-tdp-limit"))
        self.assertIn("час", t.error)

    def test_io_job_skips_write_when_stopping(self):
        p = self.plugin()
        applied = []

        class Pw:
            kind, available, levels = "profiles", True, [{"profile": "a"}, {"profile": "b"}]

            def snapshot(self):
                return {"profile": "a", "boost": None}

            def apply(self, i):
                applied.append(i)
                return True

            def label(self, i):
                return str(i)
        p.pw = Pw()
        p.tdp_orig, p.tdp_cur = None, None
        p.stopping = True
        p._tdp_set(1)
        self.assertEqual(applied, [])


# ------------------------------------------------------------------ 11. подвійний старт

class StartDeferred(Base):
    def test_stopping_instance_does_not_touch_system(self):
        p = self.plugin()
        p.stopping = True
        called = []
        p._restore_after_restart = lambda: called.append("restore")

        async def go():
            p.loop = asyncio.get_running_loop()
            with mock.patch.object(main, "install_launcher", lambda: called.append("launcher")):
                return await p._start_deferred()
        self.assertFalse(asyncio.run(go()))
        self.assertEqual(called, [])


# ------------------------------------------------------------------ 12. лаунчер

@unittest.skipUnless(BASH_OK, "bash (на Windows — AUTOFPS_BASH_TESTS=1)")
class Launcher(Base):
    def run_launcher(self, real, body=None):
        if body is not None:
            self.write(real, body)
        launcher = self.write(os.path.join(self.tmp, "autofps-launch"), main.launcher_text(real.replace("\\", "/")))
        r = subprocess.run(["bash", launcher.replace("\\", "/"), "echo", "гра"], capture_output=True, timeout=20)
        return r.stdout.decode("utf-8", "replace").strip()

    def test_missing_real_runs_game(self):
        self.assertEqual(self.run_launcher(os.path.join(self.tmp, "nope", "autofps")), "гра")

    def test_broken_real_runs_game(self):
        self.assertEqual(self.run_launcher(os.path.join(self.tmp, "b", "autofps"), "if then fi (\n"), "гра")

    def test_good_real_wraps(self):
        out = self.run_launcher(os.path.join(self.tmp, "g", "autofps"), 'echo "обгортка"; exec "$@"\n')
        self.assertEqual(out.splitlines(), ["обгортка", "гра"])

    def test_special_chars_in_path_not_expanded(self):
        real = os.path.join(self.tmp, "a$HOME b`x`", "autofps")
        self.assertIn("'", main.launcher_text(real))
        out = self.run_launcher(real, 'echo "обгортка"; exec "$@"\n')
        self.assertEqual(out.splitlines(), ["обгортка", "гра"])


# ------------------------------------------------------------------ 13. обгортка: бюджет, current.json, журнал

def _wrapper_src():
    with open(WRAPPER, encoding="utf-8") as f:
        return f.read()


class WrapperText(unittest.TestCase):
    def test_current_json_atomic(self):
        src = _wrapper_src()
        self.assertIn('>"$CACHE/current.json.$$"', src)
        self.assertIn('mv -f "$CACHE/current.json.$$" "$CACHE/current.json"', src)

    def test_every_pre_launch_step_under_budget(self):
        src = _wrapper_src()
        pre = src[:src.index("# --- запуск (дочірнім процесом")]
        import re
        fixed = re.findall(r"timeout [0-9]+ ", pre)
        self.assertEqual(fixed, [])                              # усі таймаути до старту — з бюджету
        self.assertGreaterEqual(pre.count('_t="$(budget '), 10)

    def test_uninstall_flag_checked_first(self):
        src = _wrapper_src()
        i = src.index('uninstall_prepared')
        self.assertLess(i, src.index("APPID=\"\""))
        self.assertLess(i, src.index("autotune.py"))

    def test_signal_logged_once(self):
        src = _wrapper_src()
        self.assertIn('[ "$SIG_LOGGED" = 1 ] && return 0', src)


@unittest.skipUnless(BASH_OK, "bash (на Windows — AUTOFPS_BASH_TESTS=1)")
class WrapperBash(Base):
    def bash(self, script):
        r = subprocess.run(["bash", "-s"], input=script.encode(), capture_output=True, timeout=30)
        return r.stdout.decode("utf-8", "replace")

    def test_budget(self):
        src = _wrapper_src()
        fn = src[src.index('BUDGET_S="${AUTOFPS_BUDGET_S:-25}"'):src.index("# appid: Steam-гра")]
        log = os.path.join(self.tmp, "w.log").replace("\\", "/")
        out = self.bash(f'AUTOFPS_BUDGET_S=4; log() {{ echo "$*" >>"{log}"; }}\n' + fn +
                        '_t="$(budget 15 a)" && echo "A=$_t"\n'
                        'sleep 2\n'
                        '_t="$(budget 5 b)" && echo "B=$_t"\n'
                        '_t="$(budget 120 c 5)" || echo "C=skip"\n'
                        'sleep 2.2\n'
                        '_t="$(budget 5 d)" || echo "D=skip"\n')
        lines = out.split()
        self.assertEqual(lines[0], "A=4")
        self.assertIn(lines[1], ("B=1", "B=2"))
        self.assertEqual(lines[2:], ["C=skip", "D=skip"])
        self.assertIn("пропускаю: d", self.read(log))

    def test_log_rotation_strips_nul(self):
        src = _wrapper_src()
        snip = src[src.index('if [ -f "$LOG" ] && [ "$(wc -c'):src.index("# --- 1.0: загальний бюджет")]
        log = os.path.join(self.tmp, "wrapper.log")
        with open(log, "wb") as f:
            f.write(b"x" * 100 + b"\0\0\0\n" + (b"line\n" * 70000))
        self.bash(f'LOG="{log.replace(chr(92), "/")}"\n' + snip)
        data = self.read(log, "rb")
        self.assertNotIn(b"\0", data)
        self.assertLess(len(data), 300000)

    def test_uninstall_flag_exec_game_only(self):
        src = _wrapper_src()
        home = os.path.join(self.tmp, "h")
        os.makedirs(os.path.join(home, ".config", "autofps"))
        open(os.path.join(home, ".config", "autofps", "uninstall_prepared"), "w").close()
        wrapper = self.write(os.path.join(self.tmp, "bin", "autofps"), src)
        r = subprocess.run(["bash", wrapper.replace("\\", "/"), "echo", "гра"], capture_output=True, timeout=20,
                           env=dict(os.environ, HOME=home.replace("\\", "/"), SteamAppId="5"))
        self.assertEqual(r.stdout.decode("utf-8", "replace").strip(), "гра")
        self.assertFalse(os.path.exists(os.path.join(home, ".cache", "autofps", "current.json")))


# ------------------------------------------------------------------ 14. невідомий пристрій: роздільність і частота з eDP

def _edid(clock_10khz, ha, hb, va, vb):
    d = bytearray(128)
    b = [clock_10khz & 0xFF, clock_10khz >> 8, ha & 0xFF, hb & 0xFF, ((ha >> 8) << 4) | (hb >> 8),
         va & 0xFF, vb & 0xFF, ((va >> 8) << 4) | (vb >> 8)]
    d[54:54 + len(b)] = bytes(b)
    return bytes(d)


class GenericDevice(Base):
    def drm(self, modes, edid=None):
        root = os.path.join(self.tmp, "drm")
        dev = os.path.join(root, "card1-eDP-1")
        self.write(os.path.join(dev, "modes"), modes)
        if edid:
            self.write(os.path.join(dev, "edid"), edid, mode="wb")
        return root

    def test_edp_1080p_60(self):
        root = self.drm("1920x1080\n1280x720\n", _edid(14850, 1920, 280, 1080, 45))
        self.assertEqual(C.panel_mode(root), (1920, 1080, 60))
        dev = C._generic_device("ROG Ally", root)
        self.assertEqual((dev["res"], dev["max_hz"], dev["tiers"]), ([1920, 1080], 60, [30, 40, 60]))

    def test_edp_120hz(self):
        root = self.drm("1920x1080\n", _edid(29700, 1920, 280, 1080, 45))
        dev = C._generic_device("X", root)
        self.assertEqual((dev["max_hz"], dev["tiers"]), (120, [30, 40, 60, 120]))

    def test_no_edp_as_before(self):
        dev = C._generic_device("X", os.path.join(self.tmp, "none"))
        self.assertEqual((dev["res"], dev["max_hz"], dev["tiers"]), ([1280, 800], 60, [30, 40, 60]))

    def test_legion_go_s_unchanged(self):
        with mock.patch.object(C, "read_text", lambda p: "83L3" if p.endswith("product_name") else ""), \
                mock.patch.object(C, "panel_vrr_range", lambda: (48, 120)):
            dev = C.detect_device()
        self.assertEqual((dev["id"], dev["res"], dev["max_hz"]), ("legion_go_s", [1920, 1200], 120))


# ------------------------------------------------------------------ 16. перевірка налаштувань

class Settings(Base):
    def test_setting_value(self):
        sv = main.setting_value
        self.assertEqual(sv("mode", "40"), (True, "40"))
        self.assertEqual(sv("mode", 40), (True, "40"))
        self.assertEqual(sv("mode", "vrr"), (True, "vrr"))
        self.assertFalse(sv("mode", "abc")[0])
        self.assertFalse(sv("mode", "9999")[0])
        self.assertEqual(sv("bat_mode", "same"), (True, "same"))
        self.assertEqual(sv("enabled", 1), (True, True))
        self.assertFalse(sv("enabled", "yes")[0])
        self.assertFalse(sv("headroom", 3)[0])
        self.assertEqual(sv("tv_max_height", 1440), (True, 1440))
        self.assertFalse(sv("quiet", "loud")[0])
        self.assertEqual(sv("fg_tool", "mako"), (True, "mako"))

    def test_set_setting_rejects_invalid(self):
        p = self.plugin()
        self.assertFalse(asyncio.run(p.set_setting("mode", "abc")))
        self.assertEqual(p.settings["mode"], "auto")
        self.assertTrue(asyncio.run(p.set_setting("mode", "60")))
        self.assertEqual(p.settings["mode"], "60")

    def test_lowres_default_matches(self):
        self.assertIs(main.DEFAULT_SETTINGS["lowres_for_quality"], False)


# ------------------------------------------------------------------ 15. оновлення плагіна посеред гри

class Resumed(Base):
    def start(self, p, started_t):
        p.appid, p.pid = None, None
        p.started_t = started_t
        self.notes = []
        p._notify = lambda t, b: self.notes.append(t)
        for n in ("_mark_app", "_boost_begin", "_psi_full_s"):
            setattr(p, n, lambda *a, **k: None)
        p._graphics_report = lambda: "графіка"
        p.settings["enabled"] = True
        cur = {"appid": APP, "pid": 77, "started": time.time() - 900, "mangohud": 1}
        with mock.patch.object(main.H, "load_game", lambda a: {}):
            self.tick(p, cur, extra=("_thermal_tick",))

    def test_resumed_session_no_toast(self):
        p = self.plugin()
        self.start(p, time.time() - 5)
        self.assertTrue(p.resumed)
        self.assertNotIn("AutoFPS підключено", self.notes)
        self.assertAlmostEqual(p.game_started, time.time() - 900, delta=5)

    def test_normal_start_toasts(self):
        p = self.plugin()
        self.start(p, time.time() - 3600)
        self.assertFalse(p.resumed)
        self.assertIn("AutoFPS підключено", self.notes)


# ------------------------------------------------------------------ 18–25. дрібне

class Misc(Base):
    def test_gtt_rescan_after_empty(self):
        n = []
        with mock.patch.object(main.Plugin, "_gtt_paths", []), mock.patch.object(main.Plugin, "_gtt_scan_t", time.monotonic() - 1000.0), \
                mock.patch("glob.glob", lambda pat: n.append(pat) or []):
            main.Plugin._gtt()
            main.Plugin._gtt()                                   # одразу вдруге — без нового пошуку
        self.assertEqual(len(n), 1)

    def test_json_lock_reentrant_and_lessons_threads(self):
        with C.json_lock(ER.lessons_file()):
            with C.json_lock(ER.lessons_file()):
                pass
        ts = [threading.Thread(target=ER.user_allow, args=("5", v, True)) for v in ("mako", "hlx", "ll", "ue5_tweak")]
        for t in ts:
            t.start()
        for t in ts:
            t.join(10)
        self.assertEqual(set(ER._lessons()["games"]["5"]["user_allow"]), {"mako", "hlx", "ll", "ue5_tweak"})

    def test_stale_game_settings_ignored(self):
        C.save_json(C.GAME_SETTINGS_FILE, {"1": {"enabled": True, "bat_mode": "30"}, "2": {"enabled": False}})
        self.assertIsNone(C.game_profile("1"))
        self.assertEqual(C.settings_for("1", {"bat_mode": "40"})["bat_mode"], "40")
        self.assertEqual(C.stale_game_profiles(), ["1"])

    def test_plugin_usage(self):
        p = self.plugin()
        u = p._plugin_usage(time.monotonic())
        if importlib.util.find_spec("resource") is None:
            self.assertEqual(u, {})
        else:
            self.assertIn("plugin_cpu_s", u)
            self.assertIn("plugin_rss_peak_mb", u)
            u2 = p._plugin_usage(time.monotonic() + 10)
            self.assertIsNotNone(u2["plugin_cpu_pct"])

    def test_migrate_quiet_flag_after_success(self):
        p = self.plugin()
        p.settings.pop("quiet_migrated", None)
        with mock.patch.object(main, "_load_json", side_effect=RuntimeError("диск")):
            p._migrate_quiet()
        self.assertNotIn("quiet_migrated", p.settings)
        p._migrate_quiet()
        self.assertTrue(p.settings["quiet_migrated"])

    def test_uninstall_flag_cleared_by_menu_action(self):
        p = self.plugin()
        C.mark_uninstall_prepared(True)
        self.assertTrue(C.uninstall_prepared())
        self.assertTrue(asyncio.run(p.set_setting("idle_fps", True)))
        self.assertFalse(C.uninstall_prepared())
        C.mark_uninstall_prepared(True)
        self.assertFalse(asyncio.run(p.set_setting("mode", "abc")))   # невалідне — нічого не змінено
        self.assertTrue(C.uninstall_prepared())

    def test_battery_cache_without_loop_reads_now(self):
        p = self.plugin()
        with mock.patch.object(P, "battery_power", lambda: (7.5, 40.0, True)), \
                mock.patch.object(P, "battery_percent", lambda: 55):
            self.assertEqual(p._battery_now(), (7.5, 40.0, True, 55))


class PowerGetters(unittest.TestCase):
    OUT = {"get-available-performance-profiles": "Profiles:\n\n- balanced\n- custom\n- low-power\n- performance",
           "get-performance-profile": "Performance Profile: low-power",
           "get-cpu-boost-state": "CPU Boost State: enabled",
           "get-manual-gpu-clock-min": "Manual GPU Clock Min: 800",
           "get-manual-gpu-clock-max": "Manual GPU Clock Max: 2700",
           "get-gpu-performance-level": "GPU performance level: auto"}

    def fake(self):
        out = self.OUT

        class T:
            cli, available, error, min, max = "steamosctl", False, "", None, None

            def __init__(self, log=print):
                pass

            def _run(self, *a):
                if a[0] == "get-all-properties":
                    raise AssertionError("get-all-properties (~340 КБ) не має викликатись")
                return out.get(a[0])
        return T

    def test_profiles_and_gpu_without_all_properties(self):
        T = self.fake()
        with mock.patch.object(P, "Tdp", T):
            pw = P.PowerCtl({"quiet_profiles": True})
            gc = P.GpuClock(T())
        self.assertEqual([lv["profile"] for lv in pw.levels][::2][:2], ["low-power", "balanced"])
        self.assertEqual(pw.kind, "profiles")
        self.assertTrue(gc.available)
        self.assertEqual((gc.min, gc.max), (800, 2700))


if __name__ == "__main__":
    unittest.main()
