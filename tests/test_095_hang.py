"""0.95: зависання й пам'ять. R&C 19.12: GTT 8058 з 8192 МБ → гра застрягла в ядрі (ttm_global_swapout), а MangoHud
ще 213 с писав ті самі рядки — плагін міряв і вирішував на завмерлих кадрах. Детектор завмерлих кадрів, сигнал hang,
причина зависання без root (/proc, журнал ядра, пульс сесії), позначка GTT незалежно від рушія, замок tune.json,
міграція хибних уроків, fast_exit з кодом 0, тихий режим не раніше 2 хв чистої гри."""
import builtins
import io
import json
import logging
import os
import shutil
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
import ue_tweaks as UE  # noqa: E402

GB = 2 ** 30
APP = "1895880"
KEY = APP + ":legion_go_s"
HEADER = ("fps,frametime,cpu_load,cpu_power,gpu_load,cpu_temp,gpu_temp,gpu_core_clock,gpu_mem_clock,gpu_vram_used,"
          "gpu_power,ram_used,swap_used,process_rss,cpu_mhz,elapsed")


def csv_rows(live_s=60, frozen_rows=200, step_ns=250_000_000):
    """Як CSV MangoHud R&C 19.12: жива гра (кадри різні), далі гра зависла — той самий рядок кожні 250 мс."""
    out, el = [], 0
    for i in range(int(live_s * 4)):
        el += step_ns
        ft = 25.0 + (i % 7) * 0.37
        out.append(f"{1000 / ft:.4f},{ft:.4f},{30 + i % 5},6.1,{90 + i % 3},70,66,1800,800,0.5,9,12.{i % 9},0.4,0,3200,{el}")
    for _ in range(frozen_rows):
        el += step_ns
        out.append(f"26.52,37.7065,31,6.0,97,74,70,1900,800,0.5,9,13.1,0.4,0,3300,{el}")
    return out


class SyncExec:
    """Потік спостереження в тестах — одразу."""
    def submit(self, fn):
        fn()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = os.path.join(self.tmp, "cfg")
        self.cache = os.path.join(self.tmp, "cache")
        self.logs = os.path.join(self.cache, "logs")
        for x in (self.cfg, self.cache, self.logs):
            os.makedirs(x)
        for p in (mock.patch.object(C, "HOME", os.path.join(self.tmp, "home")),
                  mock.patch.object(C, "CFG_DIR", self.cfg),
                  mock.patch.object(C, "CACHE_DIR", self.cache),
                  mock.patch.object(C, "TUNE_FILE", os.path.join(self.cfg, "tune.json")),
                  mock.patch.object(C, "SETTINGS_FILE", os.path.join(self.cfg, "settings.json")),
                  mock.patch.object(C, "GAME_SETTINGS_FILE", os.path.join(self.cfg, "game_settings.json")),
                  mock.patch.object(UE, "STATE_FILE", os.path.join(self.cfg, "ue_tweaks.json")),
                  mock.patch.object(main, "CFG_DIR", self.cfg),
                  mock.patch.object(main, "CACHE_DIR", self.cache),
                  mock.patch.object(main, "LOG_DIR", self.logs),
                  mock.patch.object(main, "TUNE_FILE", os.path.join(self.cfg, "tune.json")),
                  mock.patch.object(main, "SETTINGS_FILE", os.path.join(self.cfg, "settings.json")),
                  mock.patch.object(main, "CURRENT_FILE", os.path.join(self.cache, "current.json")),
                  mock.patch.object(main, "LAST_GAME_FILE", os.path.join(self.cache, "last_game.json")),
                  mock.patch.object(main, "LAST_EXIT_FILE", os.path.join(self.cache, "last_exit.json"))):
            p.start()
            self.addCleanup(p.stop)

    def plugin(self):
        p = main.Plugin()
        p.settings = dict(main.DEFAULT_SETTINGS)
        p.events, p.loop, p.io = [], None, None
        p.device = {"id": "legion_go_s", "res": [1920, 1200], "quality_target": 40, "vrr": True, "max_hz": 120,
                    "tiers": [30, 40, 60, 120]}
        p.games = {}
        p.reader = main.LogReader()
        p._reset_game_state()
        p._game_name = lambda a: "Ratchet & Clank"
        return p

    def tune(self):
        return C.load_json(main.TUNE_FILE, {})

    def hits(self):
        return C.load_json(os.path.join(self.cfg, "gtt_hits.json"), {})

    def write_csv(self, rows):
        path = os.path.join(self.logs, "RiftApart_2026-12-19_20-17-16.csv")
        with open(path, "w", encoding="utf-8") as f:
            f.write("os,cpu,gpu,ram,kernel,driver,cpuscheduler\nSteam Runtime 4,AMD,AMD,1,k,,p\n")
            f.write(HEADER + "\n" + "\n".join(rows) + "\n")
        return path


# ------------------------------------------------------------------ 1. детектор завмерлих кадрів

class Frozen(Base):
    def test_reader_drops_frozen_rows_and_reports_hang(self):
        self.write_csv(csv_rows(60, 200))
        r = main.LogReader()
        out = r.read(time.time() - 60)
        self.assertEqual(len(out), 240 + 1)            # 60 с живої гри + перший рядок завмерлої ділянки
        self.assertGreaterEqual(r.frozen_s, 15)
        self.assertAlmostEqual(r.frozen_s, 199 * 0.25, delta=0.01)
        self.assertEqual(len(r.frames), 241)            # плавність не бачить 50 с «одного ривка»
        self.assertEqual(len(r.hw), 241)

    def test_live_repeats_up_to_3s_kept(self):
        # завантаження R&C: 12 однакових рядків поспіль (2,75 с) — це жива гра, рядки лишаються
        rows = csv_rows(10, 0)
        rows += ["30.0,33.3333,40,6,50,60,60,1500,800,0.5,9,12.0,0.4,0,3000,%d" % (11_000_000_000 + i * 250_000_000)
                 for i in range(12)]
        rows += csv_rows(1, 0)
        self.write_csv(rows)
        r = main.LogReader()
        out = r.read(time.time() - 60)
        self.assertEqual(len(out), 40 + 12 + 4)
        self.assertEqual(r.frozen_s, 0.0)

    def test_without_elapsed_counts_rows(self):
        rows = [",".join(x.split(",")[:-1]) for x in csv_rows(5, 80)]
        path = os.path.join(self.logs, "Game_2026-12-19_20-17-16.csv")
        with open(path, "w", encoding="utf-8") as f:
            f.write(HEADER.rsplit(",", 1)[0] + "\n" + "\n".join(rows) + "\n")
        r = main.LogReader()
        r.read(time.time() - 60)
        self.assertAlmostEqual(r.frozen_s, 79 * 0.25, delta=0.01)

    def test_hang_pauses_decisions_and_ends_with_hang_signal(self):
        self.write_csv(csv_rows(60, 200))
        C.save_json(main.TUNE_FILE, {KEY: {"engine": "generic:winreg", "steps": 8, "level": 0, "applied_level": 0}})
        p = self.plugin()
        p.settings["quiet"] = "max_quiet"
        p.appid, p.game_started, p.tuning = APP, time.time() - 120, True
        p.cur_info = {"appid": APP, "session": "9-1000"}
        for fps, gpu in p.reader.read(p.game_started):
            p.tm_raw.append((time.time(), fps, gpu))
        p._hang_tick(time.time())
        self.assertTrue(p.hung and p.hang_seen)
        calls = []
        p._record_tune_locked = lambda *a, **k: calls.append(a)
        p._record_tune(26.5)
        self.assertEqual(calls, [])                      # заміру на завмерлих кадрах немає
        p.live_sm_s = 600.0                              # навіть із чистою грою до зависання
        p._emit = lambda *a: None
        p._fg_advise = lambda *a: None
        p._quiet_mark("fps", "не тримає")
        self.assertNotIn("quiet_res", p.games.get(APP, {}))
        self.assertFalse(p._quiet_tune_tick(26.5))
        # гру вбили (обгортка не дописала кінець) — сигнал hang
        got = []
        p._lessons_record = lambda appid, started, cur, ex, signals: (got.append(signals), "")[1]
        p._detect_game = lambda: None
        p._lessons_end()
        self.assertEqual(got, [["abnormal_end", "hang"]])

    def test_hang_then_steam_exit_rc130(self):
        p = self.plugin()
        p.appid, p.game_started = APP, 1000.0
        p.cur_info = {"appid": APP, "session": "9-1000", "ext_fg": 1}
        p.hang_seen, p.hung = True, True          # висіла до кінця — вбили через Steam
        C.save_json(main.LAST_EXIT_FILE, {"appid": APP, "session": "9-1000", "started": 1001, "t": 1400,
                                          "dur": 399, "rc": 130, "steam_sig": 1, "fast": 0, "mako": 1})
        got = []
        p._lessons_record = lambda appid, started, cur, ex, signals: (got.append(signals), "")[1]
        p._lessons_end()
        self.assertEqual(got, [["hang"]])

    def test_short_freeze_then_alive_no_hang(self):
        # рев'ю 0.95: 20 с без кадрів (довге завантаження), потім гра жила — не зависання
        p = self.plugin()
        p.appid, p.game_started = APP, 1000.0
        p.cur_info = {"appid": APP, "session": "9-1000"}
        p.hang_seen, p.hung = True, False
        p.reader.frozen_max = 20.0
        C.save_json(main.LAST_EXIT_FILE, {"appid": APP, "session": "9-1000", "started": 1001, "t": 1900,
                                          "dur": 899, "rc": 0, "steam_sig": 0, "fast": 0})
        got = []
        p._lessons_record = lambda appid, started, cur, ex, signals: (got.append(signals), "")[1]
        p._lessons_end()
        self.assertEqual(got, [[]])

    def test_hang_with_gtt_no_lesson_signals(self):
        p = self.plugin()
        p.appid, p.game_started = APP, 1000.0
        p.cur_info = {"appid": APP, "session": "9-1000"}
        p.hang_seen, p.gtt_hit = True, True
        p._detect_game = lambda: None
        got = []
        p._lessons_record = lambda appid, started, cur, ex, signals: (got.append(signals), "")[1]
        p._lessons_end()
        self.assertEqual(got, [[]])

    def test_frames_alive_again_resumes(self):
        p = self.plugin()
        p.appid, p.phase, p.phase_t = APP, "probe", 0.0
        p.reader.frozen_s = 20.0
        p._hang_tick(100.0)
        self.assertTrue(p.hung)
        p.reader.frozen_s = 0.0
        p._hang_tick(130.0)
        self.assertFalse(p.hung)
        self.assertTrue(p.hang_seen)
        self.assertEqual(p.phase_t, 130.0)               # замір без обмеження — з нуля, не на мертвих секундах


# ------------------------------------------------------------------ 3–5. причина зависання, пульс, позначка GTT

class Cause(Base):
    STARTED = 1797638509

    def stale(self, **cur):
        C.save_json(main.CURRENT_FILE, dict({"appid": APP, "pid": 4276, "started": self.STARTED, "ext_fg": 1,
                                             "opti_method": "hlx-scaler", "session": "4276-1797638509"}, **cur))
        C.save_json(main.TUNE_FILE, {KEY: {"engine": "generic:winreg", "mem_drop": 0}})
        p = self.plugin()
        p._detect_game = lambda: None
        p._boot_time = lambda: self.STARTED + 600        # система перезавантажилась посеред гри
        return p

    def journal(self, text):
        seen = []

        def run(cmd, **kw):
            seen.append(cmd)
            return types.SimpleNamespace(stdout=text, stderr="", returncode=0)
        return mock.patch.object(main.subprocess, "run", run), seen

    def test_journal_ttm_no_lesson_mem_drop(self):
        p = self.stale()
        log = ("Kernel command line: BOOT_IMAGE=/boot/vmlinuz amdgpu.lockup_timeout=5000,10000\n"
               "INFO: task RiftApart.exe:10942 blocked for more than 122 seconds.\n"
               " ttm_global_swapout+0x21/0xd0 [ttm 36be1e96]\n")
        patch, seen = self.journal(log)
        with patch:
            self.assertEqual(p._stale_session_check(), "vram")
        self.assertIn("-1", seen[0])                     # попереднє завантаження
        self.assertEqual(ER._lessons()["games"].get(APP, {}).get("crash", []), [])
        self.assertEqual(self.tune()[KEY]["mem_drop"], 1)
        self.assertTrue(self.hits().get(APP))
        self.assertTrue(any("відеопам" in e["title"] for e in p.events))
        with open(os.path.join(self.cfg, "sessions.jsonl"), encoding="utf-8") as f:
            rec = [json.loads(x) for x in f]
        self.assertEqual((rec[-1]["end"], rec[-1]["hung"], rec[-1]["vram"]), ("hang", True, True))

    def test_command_line_is_not_gpu_reset(self):
        p = self.stale()
        patch, _seen = self.journal("Kernel command line: amdgpu.lockup_timeout=5000,10000,10000,5000\n")
        with patch:
            self.assertEqual(p._stale_session_check(), "abnormal_end")
        self.assertTrue(any("не завершилась нормально" in e["title"] for e in p.events))

    def test_journal_gpu_reset_separate_toast_and_lesson(self):
        p = self.stale()
        patch, _seen = self.journal("amdgpu 0000:c3:00.0: amdgpu: ring gfx_0.0.0 timeout, signaled seq=1\n")
        with patch:
            self.assertEqual(p._stale_session_check(), "abnormal_end")
        self.assertTrue(any("відеодрайвера" in e["title"] for e in p.events))
        self.assertEqual(ER._lessons()["games"][APP]["crash"][-1]["sig"], ["abnormal_end"])
        self.assertEqual(self.tune()[KEY]["mem_drop"], 0)

    def test_heartbeat_gtt_full_is_known_cause(self):
        p = self.stale()
        C.save_json(os.path.join(self.cache, "heartbeat.json"),
                    {"t": self.STARTED + 200, "appid": APP, "session": "4276-1797638509", "frozen_s": 3,
                     "gtt_used": int(7.9 * GB), "gtt_total": 8 * GB, "gtt_peak": 0.99})
        patch, seen = self.journal("")
        with patch:
            self.assertEqual(p._stale_session_check(), "vram")
        self.assertEqual(seen, [])                       # причина вже відома — журнал ядра не потрібен
        self.assertEqual(self.tune()[KEY]["mem_drop"], 1)
        self.assertEqual(ER._lessons()["games"].get(APP, {}).get("crash", []), [])

    def test_heartbeat_frozen_is_hang_signal(self):
        p = self.stale()
        C.save_json(os.path.join(self.cache, "heartbeat.json"),
                    {"t": self.STARTED + 200, "appid": APP, "session": "4276-1797638509", "frozen_s": 40,
                     "gtt_used": 3 * GB, "gtt_total": 8 * GB})
        patch, _seen = self.journal("")
        with patch:
            self.assertEqual(p._stale_session_check(), "abnormal_end")
        self.assertEqual(ER._lessons()["games"][APP]["crash"][-1]["sig"], ["abnormal_end", "hang"])

    def test_heartbeat_other_session_ignored(self):
        p = self.stale()
        C.save_json(os.path.join(self.cache, "heartbeat.json"),
                    {"t": 1, "appid": APP, "session": "1-1", "frozen_s": 40, "gtt_used": 8 * GB, "gtt_total": 8 * GB})
        patch, _seen = self.journal("")
        with patch:
            self.assertEqual(p._stale_session_check(), "abnormal_end")
        self.assertEqual(ER._lessons()["games"][APP]["crash"][-1]["sig"], ["abnormal_end"])

    def test_gtt_hits_written_for_any_engine(self):
        for tune in ({KEY: {"engine": "re", "mem_drop": 0}}, {}):
            C.save_json(main.TUNE_FILE, tune)
            os.path.exists(os.path.join(self.cfg, "gtt_hits.json")) and os.remove(os.path.join(self.cfg, "gtt_hits.json"))
            p = self.plugin()
            p.appid = APP
            with mock.patch.object(main.Plugin, "_gtt", classmethod(lambda cls: (int(7.6 * GB), 8 * GB))):
                p._gtt_tick(100.0)
            self.assertEqual(len(self.hits()[APP]), 1)
            if tune:
                self.assertEqual(self.tune()[KEY]["mem_drop"], 0)   # рушій без знижки текстур — лише позначка
                self.assertIn("gtt_hit", self.tune()[KEY])
            self.assertTrue(main.Plugin._gtt_hit_since(APP, time.time() - 60))

    def test_gtt_hits_trimmed_to_10(self):
        for i in range(14):
            main.Plugin._gtt_hits_add(APP, 1000 + i)
        self.assertEqual(self.hits()[APP], list(range(1004, 1014)))

    def test_stale_reads_gtt_hits_file(self):
        p = self.stale()
        main.Plugin._gtt_hits_add(APP, self.STARTED + 100)
        patch, _seen = self.journal("")
        with patch:
            self.assertEqual(p._stale_session_check(), "gtt_full")
        self.assertEqual(self.tune()[KEY]["mem_drop"], 0)            # уже знижено під час гри — не вдруге

    def test_heartbeat_written(self):
        p = self.plugin()
        p.appid, p.game_started, p.watch = APP, 1000.0, SyncExec()
        p.cur_info = {"session": "9-1000"}
        p.reader.recent = [40.0, 41.0, 39.0]
        p.tdp_cur = None
        p.psi0 = 1.0
        with mock.patch.object(main.Plugin, "_gtt", classmethod(lambda cls: (5 * GB, 8 * GB))), \
                mock.patch.object(main.Plugin, "_psi_full_s", staticmethod(lambda: 3.5)), \
                mock.patch.object(main.Plugin, "_find_game_pid", staticmethod(lambda c, w=None: None)):
            p._heartbeat_tick(2000.0)
            p._heartbeat_tick(2005.0)                    # раз на 10 с
        hb = C.load_json(os.path.join(self.cache, "heartbeat.json"), {})
        self.assertEqual((hb["appid"], hb["session"], hb["gtt_used"], hb["fps"], hb["psi_stall_s"]),
                         (APP, "9-1000", 5 * GB, 40.0, 2.5))
        for k in ("t", "gtt_total", "ram_avail", "swap_used", "psi_full_total", "frozen_s", "profile", "soc_w", "temp"):
            self.assertIn(k, hb)

    def test_ttm_d_state_marks_like_gtt(self):
        C.save_json(main.TUNE_FILE, {KEY: {"engine": "generic:winreg", "mem_drop": 0}})
        p = self.plugin()
        p.appid, p.game_started, p.gtt_frac = APP, 1000.0, 0.87
        p._game_pid = lambda comm, wpid: 4242
        fs = {"/proc/4242/task/4242/stat": "4242 (RiftApart.exe) S 1 2 3",
              "/proc/4242/task/4250/stat": "4250 (RiftApart.exe) D 1 2 3",
              "/proc/4242/task/4250/wchan": "ttm_global_swapout"}
        real_open, real_listdir = builtins.open, os.listdir

        def fake_open(path, *a, **k):
            if isinstance(path, str) and path.startswith("/proc/4242/"):
                if path not in fs:
                    raise FileNotFoundError(path)
                return io.StringIO(fs[path])
            return real_open(path, *a, **k)

        def fake_listdir(path):
            return ["4242", "4250"] if path == "/proc/4242/task" else real_listdir(path)
        clock = [5000.0]
        with mock.patch("builtins.open", fake_open), mock.patch.object(main.os, "listdir", fake_listdir), \
                mock.patch.object(main.time, "time", lambda: clock[0]):
            p._ttm_job(APP, 1000.0, "RiftApart", 1)
            self.assertFalse(p.gtt_hit)                  # у стані D лише щойно — ще не висновок
            clock[0] += 6
            p._ttm_job(APP, 1000.0, "RiftApart", 1)
        self.assertTrue(p.gtt_hit)
        self.assertEqual(self.tune()[KEY]["mem_drop"], 1)
        self.assertTrue(self.hits().get(APP))
        self.assertTrue(any("відеопам" in e["title"] for e in p.events))

    def test_drm_fdinfo_parse(self):
        texts = {"/proc/7/fdinfo/3": "drm-driver:\tamdgpu\ndrm-client-id:\t7\ndrm-total-gtt:\t2 MiB\n",
                 "/proc/7/fdinfo/4": "drm-driver:\tamdgpu\ndrm-client-id:\t7\ndrm-total-gtt:\t2 MiB\n",   # той самий клієнт
                 "/proc/7/fdinfo/5": "drm-driver:\tamdgpu\ndrm-client-id:\t9\ndrm-total-gtt:\t3 GiB\n",
                 "/proc/7/fdinfo/6": "pos:\t0\n"}
        real_open, real_listdir = builtins.open, os.listdir
        with mock.patch("builtins.open", lambda path, *a, **k: io.StringIO(texts[path]) if path in texts
                        else real_open(path, *a, **k)), \
                mock.patch.object(main.os, "listdir", lambda path: ["3", "4", "5", "6"] if path == "/proc/7/fdinfo"
                                  else real_listdir(path)):
            self.assertEqual(main.Plugin._drm_gtt(7), 2 * 2 ** 20 + 3 * GB)


# ------------------------------------------------------------------ 6. текстури, знижені через GTT, не повертаємо

class NoTextureBack(Base):
    def calm(self, p):
        r = types.SimpleNamespace(swap_min=0.5, swap_peak=0.6, swap_vals=[0.5], spikes=0, spikes_mem=0)
        p.reader, p.game_started, p.psi0, p.gtt_peak = r, 0.0, 0.0, 0.5
        with mock.patch.object(main.Plugin, "_psi_full_s", staticmethod(lambda: 0.0)), \
                mock.patch.object(main.time, "time", lambda: 10_000.0):
            p._memory_check()

    def run3(self):
        p = self.plugin()
        p.appid = APP
        for _ in range(3):
            self.calm(p)
        return self.tune()[KEY]["mem_drop"]

    def test_gtt_marked_game_keeps_lower_textures(self):
        C.save_json(main.TUNE_FILE, {KEY: {"engine": "generic:winreg", "mem_drop": 1}})
        main.Plugin._gtt_hits_add(APP, 1000)
        self.assertEqual(self.run3(), 1)

    def test_gtt_mark_in_tune_only(self):
        C.save_json(main.TUNE_FILE, {KEY: {"engine": "generic:winreg", "mem_drop": 1, "gtt_hit": 1000}})
        self.assertEqual(self.run3(), 1)

    def test_swap_only_drop_returns_after_3(self):
        C.save_json(main.TUNE_FILE, {KEY: {"engine": "generic:winreg", "mem_drop": 1}})
        self.assertEqual(self.run3(), 0)


# ------------------------------------------------------------------ 8. міграція уроків і слабкі сигнали

class Lessons(Base):
    def test_migration_removes_abnormal_end_for_gtt_games(self):
        C.save_json(ER.lessons_file(), {"games": {
            APP: {"crash": [{"t": 1, "sig": ["abnormal_end"], "vars": {"mako": 1}, "sus": ["mako"]},
                            {"t": 2, "sig": ["abnormal_end"], "vars": {"mako": 1}, "sus": ["mako"]},
                            {"t": 3, "sig": ["coredump"], "vars": {}, "sus": []}],
                  "off": {"mako": {"t": 2, "state": "suspect", "why": "гра впала з цим (abnormal_end)"},
                          "hlx": {"t": 3, "state": "suspect", "why": "гра впала з цим (coredump)"}}},
            "5": {"crash": [{"t": 1, "sig": ["abnormal_end"], "vars": {}, "sus": []}]}}, "classes": {}})
        main.Plugin._gtt_hits_add(APP, 1000)
        p = self.plugin()
        p._migrate_hang()
        g = ER._lessons()["games"]
        self.assertEqual([c["sig"] for c in g[APP]["crash"]], [["coredump"]])
        self.assertEqual(list(g[APP]["off"]), ["hlx"])            # справжнє падіння лишилось
        self.assertEqual(len(g["5"]["crash"]), 1)                 # гра без позначки GTT — не чіпаємо
        self.assertTrue(p.settings["hang_v095"])
        self.assertTrue(C.load_json(main.SETTINGS_FILE, {}).get("hang_v095"))

    def test_migration_uses_tune_gtt_hit(self):
        C.save_json(ER.lessons_file(), {"games": {APP: {"crash": [{"t": 1, "sig": ["abnormal_end"]}]}}, "classes": {}})
        C.save_json(main.TUNE_FILE, {KEY: {"engine": "generic:winreg", "gtt_hit": 1000}})
        self.plugin()._migrate_hang()
        self.assertEqual(ER._lessons()["games"][APP]["crash"], [])

    def test_two_weak_do_not_disable_mako_hlx(self):
        ctx = ER.context(APP, adapter="generic:winreg")
        ER.record_session(APP, ctx, {}, [])
        act = {"mako": 1, "hlx": "hlx-scaler"}
        for sig in (["abnormal_end", "hang"], ["hang"]):
            self.assertEqual(ER.record_session(APP, ctx, act, sig), "")
        for v in ("mako", "hlx"):
            ok, _why, watch = ER.allowed(APP, v, ctx)
            self.assertTrue(ok and watch)                         # нагляд, не вимкнення
        ER.record_session(APP, ctx, act, [])                      # чистий запуск — нагляд знято
        self.assertEqual(ER.allowed(APP, "mako", ctx), (True, "", False))

    def test_weak_after_strong_is_repeat(self):
        ctx = ER.context(APP, adapter="generic:winreg")
        ER.record_session(APP, ctx, {}, [])
        g = ER._lessons()
        g["games"][APP]["crash"] = [{"t": 1, "sig": ["coredump"], "vars": {"mako": 1}, "sus": ["mako"]}]
        C.save_json(ER.lessons_file(), g)
        self.assertIn("mako", ER.record_session(APP, ctx, {"mako": 1}, ["hang"]))
        self.assertFalse(ER.allowed(APP, "mako", ctx)[0])

    def test_fast_exit_rc0_is_weak(self):
        p = self.plugin()
        p.appid, p.game_started = "379720", 1000.0
        p.cur_info = {"appid": "379720", "ext_fg": 1, "session": "9-1000"}
        ctx = ER.context("379720")
        ER.record_session("379720", ctx, {}, [])
        C.save_json(main.LAST_EXIT_FILE, {"appid": "379720", "session": "9-1000", "started": 1001, "t": 1006,
                                          "dur": 5, "rc": 0, "steam_sig": 0, "fast": 1, "mako": 1})
        p._lessons_end()
        self.assertEqual(ER._lessons()["games"]["379720"]["crash"][-1]["sig"], ["fast_exit0"])
        self.assertTrue(ER.allowed("379720", "mako", ctx)[0])
        self.assertNotIn("fast_exit0", ER.STRONG)

    def test_fast_exit_rc_nonzero_strong(self):
        p = self.plugin()
        p.appid, p.game_started = "379720", 1000.0
        p.cur_info = {"appid": "379720", "ext_fg": 1, "session": "9-1000"}
        got = []
        p._lessons_record = lambda appid, started, cur, ex, signals: (got.append(signals), "")[1]
        C.save_json(main.LAST_EXIT_FILE, {"appid": "379720", "session": "9-1000", "started": 1001, "t": 1006,
                                          "dur": 5, "rc": 1, "steam_sig": 0, "fast": 1, "mako": 1})
        p._lessons_end()
        self.assertEqual(got, [["fast_exit"]])


# ------------------------------------------------------------------ 10. тихий режим не вирішує за хвилину

class Quiet(Base):
    def qplugin(self):
        p = self.plugin()
        p.settings.update(quiet="max_quiet", autotune=True)
        p.appid = "7"
        p.emits, p.advised = [], []
        p._emit = lambda name, *a: p.emits.append(name)
        p._fg_advise = lambda *a: p.advised.append(a[0])
        p.ios = []
        p._run_io = lambda fn: p.ios.append(fn)
        return p

    def test_no_900p_before_2_min_live(self):
        p = self.qplugin()
        p.live_sm_s = 60.0                                   # хвилина чистої гри (решта — завантаження)
        with mock.patch.object(main, "_save_json"):
            p._quiet_mark("fps", "на стелі не тримає 40 FPS")
            self.assertNotIn("quiet_res", p.games.get("7", {}))
            p.live_sm_s = 130.0
            p._quiet_mark("fps", "на стелі не тримає 40 FPS")
        self.assertEqual(p.games["7"]["quiet_res"], "1440x900")
        self.assertEqual(p.quiet_next, "res")

    def test_one_next_launch_change_per_session(self):
        p = self.qplugin()
        p.live_sm_s = 300.0
        with mock.patch.object(main, "_save_json"):
            p._quiet_mark("fps", "не тримає")                # 1440×900
            p._quiet_mark("hot", "APU 79 °C")                # сходинку графіки — вже ні (наступного разу)
        self.assertEqual(p.games["7"]["quiet_res"], "1440x900")
        self.assertEqual(p.ios, [])

    def test_tune_tick_waits_2_min(self):
        p = self.qplugin()
        p.tuning, p.tm_saved_n = True, 6
        p._tune_entry = lambda appid=None: {"steps": 8, "level": 0, "applied_level": 0, "history": []}
        p.live_tm_s = 60.0
        self.assertFalse(p._quiet_tune_tick(26.0))
        self.assertNotIn("quiet_res", p.games.get("7", {}))

    def test_live_counted_from_clean_windows(self):
        p = self.plugin()
        p.phase, p.sm_t = "locked", 0.0
        p._perf_check = lambda fps, gpus, now, learn=True: (True, 40.0, 95.0)
        p.sm_frames = [(100.0, 25.0, False, False, 95.0)] * 40
        p._smooth_tick(100.0)
        self.assertEqual(p._live_s(), 10.0)


# ------------------------------------------------------------------ 7. замок tune.json

class TuneLock(Base):
    def test_parallel_writes_not_lost(self):
        C.save_json(main.TUNE_FILE, {KEY: {"engine": "generic:winreg", "x": 0, "y": 0}})
        p = self.plugin()
        n = 150

        def worker(k):
            for _ in range(n):
                p._modify_tune(APP, lambda e: e.__setitem__(k, e.get(k, 0) + 1))
        ts = [threading.Thread(target=worker, args=(k,)) for k in ("x", "y")]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        e = self.tune()[KEY]
        self.assertEqual((e["x"], e["y"]), (n, n))

    def test_record_tune_and_gtt_mark_both_kept(self):
        C.save_json(main.TUNE_FILE, {KEY: {"engine": "generic:winreg", "steps": 8, "level": 0, "applied_level": 0,
                                           "mem_drop": 0}})
        p = self.plugin()
        p.appid, p.tuning, p.game_started = APP, True, 0.0
        p._smooth = lambda *a, **k: {}
        stop = threading.Event()

        def marker():
            p._gtt_mark(APP, int(7.6 * GB), 8 * GB)
            stop.set()
        t = threading.Thread(target=marker)
        t.start()
        for _ in range(50):
            p._record_tune(30.0)
        t.join()
        e = self.tune()[KEY]
        self.assertEqual(e["mem_drop"], 1)
        self.assertEqual(e["last"]["p10"], 30.0)

    def test_lock_reentrant(self):
        with main._tune_lock():
            with main._tune_lock():
                C.save_json(main.TUNE_FILE, {"a": 1})
        self.assertEqual(self.tune(), {"a": 1})


# ------------------------------------------------------------------ 11–12. власний журнал, обгортка

class Misc(Base):
    def test_own_log_handler(self):
        lg = logging.getLogger("t95")
        with mock.patch.object(main.decky, "logger", lg):
            h = main._own_log_setup()
            self.assertIsNotNone(h)
            self.assertIsNone(main._own_log_setup())        # удруге не додаємо
            lg.setLevel(logging.INFO)
            lg.info("перевірка журналу")
            h.flush()
            lg.removeHandler(h)
            h.close()
        with open(os.path.join(self.cache, "autofps.log"), encoding="utf-8") as f:
            self.assertIn("перевірка журналу", f.read())
        self.assertEqual((h.maxBytes, h.backupCount), (1_000_000, 1))

    def test_wrapper_logs_steam_signal_once(self):
        with open(os.path.join(ROOT, "defaults", "bin", "autofps"), encoding="utf-8") as f:
            s = f.read()
        self.assertEqual(s.count('log "сигнал від Steam — завершую гру"'), 1)
        self.assertIn('[ "$SIG_LOGGED" = 1 ] && return 0', s)

    def test_measure_log_throttled_after_forecast(self):
        C.save_json(main.TUNE_FILE, {KEY: {"engine": "generic:winreg", "steps": 8, "level": 0, "applied_level": 0}})
        p = self.plugin()
        p.appid, p.tuning, p.game_started = APP, True, 0.0
        p._smooth = lambda *a, **k: {"low1": 18.0, "stutters_min": 9.0, "avg": 26.0}
        lines = []
        with mock.patch.object(main.C, "smooth_verdict", lambda *a, **k: "bad"), \
                mock.patch.object(main.C, "smooth_text", lambda st: "нерівно"), \
                mock.patch.object(main.decky.logger, "info", lambda m: lines.append(m)):
            p._record_tune(26.0)
            p.tm_forecast = (7, False)                    # графіку підібрано
            p._record_tune(26.0)                          # ті самі 2 хв — у журнал ні
            p.tm_log_t -= 200
            p._record_tune(26.0)
        self.assertEqual(sum("замір графіки" in x for x in lines), 2)


if __name__ == "__main__":
    unittest.main()
