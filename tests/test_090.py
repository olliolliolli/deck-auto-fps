"""0.90: рішення за плавністю кадрів (1% low, ривки), а не лише за середнім FPS; поради щодо MAKO."""
import logging
import os
import sys
import tempfile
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
import autotune as AT  # noqa: E402

FIX = os.path.join(ROOT, "tests", "fixtures", "sb_mako30_frametimes.txt")
LEVELS = [{"profile": "low-power"}, {"profile": "balanced"}, {"profile": "performance"}]


def steady(n, ft=33.33):
    """n кадрів з легким тремтінням ліміту (±0,3 мс), значення не повторюються."""
    return [ft + ((i * 7) % 13 - 6) * 0.05 for i in range(n)]


class Metrics(unittest.TestCase):
    def test_steady_cap(self):
        st = C.smooth_stats(steady(240), 30)
        self.assertAlmostEqual(st["avg"], 30, delta=0.3)
        self.assertGreater(st["low1"], 29.5)
        self.assertEqual((st["events"], st["stutters_min"]), (0, 0.0))
        self.assertEqual(st["secs"], 60.0)

    def test_dips_lower_1pct_low_but_not_mean(self):
        # скарга Stellar Blade: середнє ~29, але кожен 10-й кадр 40 мс — 1% low з одиночних кадрів падає до 25
        fr = [40.0 if i % 10 == 0 else 33.0 for i in range(480)]
        st = C.smooth_stats(fr, 30)
        self.assertGreater(st["avg"], 29)
        self.assertLess(st["low1_raw"], 25.5)
        self.assertEqual(st["events"], 0)                  # 40 мс — ще не ривок (поріг 66 мс)
        # 30 + MAKO без VRR (суворий поріг 0.90): кожен довгий кадр генерація розтягує — вирок з одиночних кадрів
        self.assertEqual(C.smooth_verdict(st, 30, strict=True), "bad")
        # 0.96.1: без генерації при базі 30 одиночні кадри 40 мс серед 33 — тремтіння, посекундно 1% low ≈ 28,8
        self.assertAlmostEqual(st["low1"], 28.8, delta=0.2)
        self.assertNotEqual(C.smooth_verdict(st, 30), "bad")

    def test_sustained_dips_bad(self):
        # 0.96.1: справжні просідання — цілі секунди по 40 мс кожні 2,5 с — і посекундний 1% low їх бачить
        fr = [40.0 if (i // 4) % 10 == 0 else 33.0 for i in range(480)]
        st = C.smooth_stats(fr, 30)
        self.assertLess(st["low1"], 25.5)
        self.assertEqual(C.smooth_verdict(st, 30), "bad")
        self.assertEqual(C.smooth_verdict(st, 30, strict=True), "bad")

    def test_short_hitch_scaled_by_sampling(self):
        fr = steady(240)
        for k in (50, 120, 200):
            fr[k] = 90.0                                   # > 2× медіани і > 33,3 + 8
        st = C.smooth_stats(fr, 30)
        self.assertEqual(st["events"], 3)
        # кожен помічений короткий ривок ≈ 250 / 33,3 = 7,5 справжніх; 3 за хвилину → ~22/хв
        self.assertAlmostEqual(st["stutters_min"], 3 * 250 / st["med_ft"], delta=0.5)
        self.assertEqual(C.smooth_verdict(st, 30), "bad")

    def test_single_sample_is_noise(self):
        fr = steady(240)
        fr[100] = 90.0
        st = C.smooth_stats(fr, 30)
        self.assertGreater(st["stutters_min"], C.STUTTER_MAX_MIN)   # оцінка велика…
        self.assertNotEqual(C.smooth_verdict(st, 30), "bad")       # …але одна подія — не вирок

    def test_consecutive_and_freeze(self):
        fr = steady(240)
        fr[10:13] = [120.0, 120.0, 300.0]                  # один ривок у трьох рядках — одна подія
        fr[100], fr[101] = 33.0, 33.0                      # повтор значення — гра не дала кадру ≥ 250 мс
        rows = [(f, False, i > 0 and fr[i] == fr[i - 1]) for i, f in enumerate(fr)]
        st = C.smooth_stats(rows, 30)
        self.assertEqual(st["events"], 2)
        self.assertAlmostEqual(st["stutters_min"], 2.0, delta=0.01)   # обидва довгі — без поправки

    def test_memory_hitches_ignored(self):
        fr = [(f, False, False) for f in steady(240)]
        for k in (30, 90, 150, 210):
            fr[k] = (150.0, True, False)                   # сплеск підкачки
        st = C.smooth_stats(fr, 30)
        self.assertEqual((st["events"], st["events_mem"]), (0, 4))
        self.assertGreater(st["low1"], 29.5)               # і в 1% low не йдуть
        self.assertEqual(C.smooth_verdict(st, 30), "good")

    def test_base_term_menu(self):
        # меню 200 FPS: кадр 10 мс при медіані 5 мс — не ривок (ціль 60: 16,7 + 8 мс)
        fr = [5.0] * 100 + [20.0] + [5.0] * 100
        self.assertEqual(C.smooth_stats(fr, 60)["events"], 0)
        # 0.96.1: і без цілі 20 мс — не ривок: видима затримка — від 50 мс (HITCH_MIN_MS)
        self.assertEqual(C.smooth_stats(fr, 0)["events"], 0)
        self.assertEqual(C.smooth_stats([5.0] * 100 + [60.0] + [5.0] * 100, 0)["events"], 1)

    def test_empty_and_garbage(self):
        st = C.smooth_stats([0, -1, 73452300.0], 30)
        self.assertEqual(st["n"], 0)
        self.assertIsNone(C.smooth_verdict(st, 30))

    def test_verdict_bands(self):
        st = {"secs": 60, "low1": 26.0, "stutters_min": 0, "events": 0}
        self.assertEqual(C.smooth_verdict(st, 30), "mid")              # 0.85·30=25.5 … 0.9·30=27
        self.assertEqual(C.smooth_verdict(st, 30, strict=True), "bad")  # з MAKO < 40: 27
        self.assertEqual(C.smooth_verdict(dict(st, low1=29), 30, strict=True), "good")
        self.assertIsNone(C.smooth_verdict(dict(st, secs=20), 30))
        self.assertEqual(C.smooth_verdict(dict(st, low1=5), 30, use_low=False), "good")   # VRR
        self.assertEqual(C.smooth_verdict(dict(st, low1=5, stutters_min=9, events=3), 30, use_low=False), "bad")

    def test_real_stellar_blade_csv(self):
        """Справжній журнал MangoHud: 30 + MAKO ×2 на повному живленні — у CSV кадри гри (33,3 мс),
        не згенеровані (16,7); середнє 30, ривків немає, 1% low ~27 — «на межі» для суворого порогу MAKO."""
        with open(FIX, encoding="utf-8") as f:
            raw = [x.strip() for x in f if x.strip() and not x.startswith("#")]
        rows = [(float(r), False, i > 0 and r == raw[i - 1]) for i, r in enumerate(raw)]
        st = C.smooth_stats(rows, 30)
        self.assertAlmostEqual(st["med_ft"], 33.3, delta=0.3)
        self.assertAlmostEqual(st["avg"], 30, delta=1)
        self.assertEqual(st["events"], 0)
        self.assertEqual(C.smooth_verdict(st, 30, strict=True), "mid")
        self.assertEqual(C.smooth_verdict(st, 30), "good")


class Reader(unittest.TestCase):
    def test_frames_flags(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(main, "LOG_DIR", tmp):
            path = os.path.join(tmp, "Game_2026-12-15_10-00-00.csv")
            rows = ["fps,frametime,gpu_load,swap_used,elapsed",
                    "30.0,33.3333,90,0.50,1", "30.1,33.2223,90,0.50,2",
                    "30.1,33.2223,91,0.50,3",                 # повтор — нового кадру не було
                    "12.0,83.3333,91,0.70,4"]                 # підкачка +0,2 ГБ за мить — сплеск
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(rows) + "\n")
            r = main.LogReader()
            out = r.read(time.time() - 60)
        self.assertEqual(len(out), 4)
        self.assertEqual([round(x[0], 1) for x in r.frames], [33.3, 33.2, 33.2, 83.3])
        self.assertEqual([x[2] for x in r.frames], [False, False, True, False])
        self.assertEqual([x[1] for x in r.frames], [False, False, False, True])
        self.assertEqual(r.frames[0][3], 90.0)


class Decide(unittest.TestCase):
    def entry(self, lvl, p10, smooth=None, **kw):
        last = {"level": lvl, "p10": p10}
        if smooth is not None:
            last.update(smooth=smooth, low1=24.0)
        return dict({"level": lvl, "last": last, "history": []}, **kw)

    def test_rough_level_lowered(self):
        e = self.entry(3, 30.5, smooth=False)
        lvl, note = AT.decide(e, 30, 12)
        self.assertEqual(lvl, 4)
        self.assertIn("нерівні", note)
        self.assertEqual(e["rough"], [3])
        self.assertIn(3, e["failed"])
        self.assertNotIn(3, e["ok"])
        self.assertFalse(e.get("converged"))

    def test_smooth_level_converges(self):
        e = self.entry(3, 30.5, smooth=True)
        lvl, _ = AT.decide(e, 30, 12)
        self.assertEqual(lvl, 3)
        self.assertTrue(e.get("converged"))
        self.assertNotIn("rough", e)

    def test_next_level_smooth_converges(self):
        e = self.entry(3, 30.5, smooth=False)
        AT.decide(e, 30, 12)
        e["level"], e["last"] = 4, {"level": 4, "p10": 33.0, "smooth": True}
        lvl, _ = AT.decide(e, 30, 12)
        self.assertEqual(lvl, 4)
        self.assertTrue(e.get("converged"))

    def test_rough_at_bottom(self):
        e = self.entry(11, 30.2, smooth=False)
        lvl, note = AT.decide(e, 30, 12)
        self.assertEqual(lvl, 11)
        self.assertIn("MAKO", note)

    def test_without_smooth_data_as_before(self):
        e = self.entry(3, 30.5)
        lvl, _ = AT.decide(e, 30, 12)
        self.assertEqual(lvl, 3)
        self.assertTrue(e.get("converged"))


def bare(now):
    p = main.Plugin.__new__(main.Plugin)
    p.settings = {"mode": "30", "power_profiles": False, "stable_mode": True, "auto_tdp": "battery",
                  "autotune": True}
    p.device = {"id": "legion_go_s", "vrr": True, "tiers": [30, 40, 47, 60, 90, 120], "max_hz": 120}
    p.ac, p.appid, p.base, p.mult, p.sfg = False, "7", 30, 2, 2
    p.phase, p.phase_t, p.game_started = "manual", now - 600, now - 600
    p.games, p.events = {}, []
    p.notes = []
    p._notify = lambda t, b: p.notes.append((t, b))
    p.sm_clean, p.sm_gpu = [], []
    p.sm_level_t = p.sm_power_t = 0.0
    return p


def feed(p, now, fts, span=None, gpu=90.0, mem=False):
    """Чисті кадри (4 за секунду) за останні span с до now."""
    span = span or len(fts) / 4.0
    n = len(fts)
    p.sm_clean += [(now - span + i * span / n, f, mem, False, gpu) for i, f in enumerate(fts)]


class Strict(unittest.TestCase):
    def test_fg_strict_and_power(self):
        now = time.time()
        p = bare(now)
        p.pw = types.SimpleNamespace(available=True, levels=LEVELS)
        self.assertTrue(p._fg_strict())
        self.assertEqual(p._tdp_wanted(), "max")          # 30 + MAKO: базу тримаємо рівно — повне живлення
        p.base = 40
        self.assertFalse(p._fg_strict())
        self.assertEqual(p._tdp_wanted(), "auto")
        p.base, p.sfg = 30, 0
        self.assertEqual(p._tdp_wanted(), "auto")         # без генерації — як раніше
        p.sfg, p.settings["mode"] = 2, "vrr"
        p.settings["stable_mode"] = False
        self.assertFalse(p._fg_strict())                  # VRR — частота екрана йде за грою

    def test_off_stays_off(self):
        now = time.time()
        p = bare(now)
        p.settings.update(stable_mode=False, auto_tdp="off")
        p.pw = types.SimpleNamespace(available=True, levels=LEVELS)
        self.assertEqual(p._tdp_wanted(), "off")          # вибір гравця «не керувати» — не перебиваємо


class TdpGate(unittest.TestCase):
    def plugin(self, now, base=40):
        p = bare(now)
        p.base, p.phase = base, "manual"
        p.tdp_state, p.tdp_cur, p.tdp_last, p.tdp_floor = "descending", 2, 0.0, -1
        p.tdp_good, p.tdp_bad, p.tdp_check_t, p.tdp_key = 3, 0, now, "k"
        p.hot, p.gpu_state, p.gpu_cur = False, "off", None
        p.log = []
        p.pw = types.SimpleNamespace(available=True, levels=LEVELS, label=lambda i: str(i))
        p._thermal_tick = lambda now: None
        p._perf_window = lambda now, span=12.0: (True, float(base), 95.0)
        p._tdp_watts_record = lambda: None
        p._not_cheaper = lambda i: False
        p._tdp_set = lambda i, why="": p.log.append(("set", i))
        p._tdp_save = lambda: p.log.append("save")
        p._gpu_rescue = lambda why: False
        p._tdp_rescue = lambda: p.log.append("rescue") or True
        p.sm_power_t = now - 120
        return p

    def tick(self, p, now, p10):
        p.tdp_samples = [(now - 11 + i * 0.25, p10) for i in range(44)]
        p.tdp_last = 0.0
        p._tdp_tick(now)

    def test_good_smoothness_descends(self):
        now = time.time()
        p = self.plugin(now)
        feed(p, now, steady(240, 25.0))
        self.tick(p, now, 40.0)
        self.assertEqual(p.log, [("set", 1)])

    def test_mid_settles_after_two_windows_without_saving(self):
        now = time.time()
        p = self.plugin(now)
        # 0.96.1: MAKO при базі 40 — поріг 75 % (30), «добре» від 32; секунда по 32,3 мс (31 FPS) — на межі
        feed(p, now, [32.3 if (i // 4) % 6 == 0 else 25.0 for i in range(240)])
        self.assertEqual(p._smooth_power(), "mid")
        self.tick(p, now, 40.0)
        self.assertEqual((p.log, p.tdp_state), ([], "descending"))     # одне вікно — ще не вирок
        self.tick(p, now, 40.0)
        self.assertEqual((p.log, p.tdp_state), ([], "settled"))        # без _tdp_save

    def test_mako_p10_edge_needs_two_windows(self):
        now = time.time()
        p = self.plugin(now)
        feed(p, now, steady(240, 25.0))
        self.tick(p, now, 39.0)                    # p10 < 40 − 0,5 з MAKO (латка 0.89)
        self.assertEqual(p.tdp_state, "descending")
        self.tick(p, now, 39.0)
        self.assertEqual((p.log, p.tdp_state), ([], "settled"))

    def test_bad_smoothness_rescues(self):
        now = time.time()
        p = self.plugin(now)
        p.tdp_state = "settled"
        feed(p, now, [36.0 if (i // 4) % 8 == 0 else 25.0 for i in range(240)])    # секунди по 28 FPS < 30
        self.assertEqual(p._smooth_power(), "bad")
        self.tick(p, now, 40.0)                    # p10 тримає, але кадри нерівні
        self.assertEqual(p.log, [])
        self.tick(p, now, 40.0)
        self.assertEqual(p.log, ["rescue"])

    def test_waits_for_data_after_change(self):
        now = time.time()
        p = self.plugin(now)
        p.sm_power_t = now - 20                    # щойно змінили сходинку — плавності ще не видно
        feed(p, now, steady(240, 25.0), span=60)
        self.tick(p, now, 40.0)
        self.assertEqual((p.log, p.tdp_state), ([], "descending"))


class MonitorSmooth(unittest.TestCase):
    def plugin(self, now):
        p = bare(now)
        p.settings["mode"] = "auto"
        p.sfg, p.mult, p.base, p.phase = 0, 1, 60, "locked"
        p.gpu_state, p.session_drops = "off", 0
        p.downs, p.rescues = [], []
        p._gpu_rescue = lambda why: False
        p._tdp_rescue = lambda: False
        p._step_down = lambda now, v, why=None: p.downs.append(why)
        return p

    def test_three_bad_windows_step_down_once(self):
        now = time.time()
        p = self.plugin(now)
        rough = [22.0 if (i // 4) % 6 == 0 else 16.7 for i in range(400)]   # секунди по 45 FPS < 0,85·60
        for k in range(3):
            t = now + k * 30
            p.sm_clean = []
            feed(p, t, rough, span=100)
            self.assertEqual(p._smooth_monitor(t, 59.0), k == 2)
        self.assertEqual(len(p.downs), 1)
        self.assertIn("рівно", p.downs[0])
        p.sm_bad = 3
        p.sm_mon_t = 0
        self.assertFalse(p._smooth_monitor(now + 200, 59.0))             # другий раз за сесію — ні

    def test_power_first(self):
        now = time.time()
        p = self.plugin(now)
        p._tdp_rescue = lambda: p.rescues.append(1) or True
        feed(p, now, [22.0 if (i // 4) % 6 == 0 else 16.7 for i in range(400)], span=100)
        p.sm_bad = 2
        self.assertTrue(p._smooth_monitor(now, 59.0))
        self.assertEqual((p.rescues, p.downs), ([1], []))

    def test_mid_keeps_counter(self):
        now = time.time()
        p = self.plugin(now)
        p.sm_bad = 2
        feed(p, now, [18.9 if (i // 4) % 6 == 0 else 16.7 for i in range(240)])   # секунди по 53 FPS: на межі
        self.assertFalse(p._smooth_monitor(now, 59.0))
        self.assertEqual(p.sm_bad, 2)                                    # гістерезис: не скинули

    def test_memory_stutter_not_counted(self):
        now = time.time()
        p = self.plugin(now)
        p.sm_bad = 2
        fr = steady(240, 16.7)
        for k in range(0, 240, 20):
            fr[k] = 200.0
        feed(p, now, fr, mem=True)
        self.assertFalse(p._smooth_monitor(now, 59.0))
        self.assertEqual(p.sm_bad, 0)


class FgAdvice(unittest.TestCase):
    def plugin(self, now, tmp):
        p = bare(now)
        p.tdp_state, p.tdp_cur, p.gpu_cur, p.tuning = "max", 2, None, False
        p.pw = types.SimpleNamespace(available=True, levels=LEVELS)
        p.sm_level_t = now - 200
        self.games = os.path.join(tmp, "games.json")
        return p

    def run_ticks(self, p, now, fts, gpu, n=1):
        for k in range(n):
            t = now + k * 30
            p.sm_clean = []
            feed(p, t, fts, span=len(fts) / 4.0, gpu=gpu)
            p.sm_gpu = [(t - 10 * i, gpu, 30.0) for i in range(10)]
            p.fg_adv_t = 0.0
            p._fg_advice_tick(t)

    def test_try40_once(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(main, "GAMES_FILE", os.path.join(tmp, "g.json")):
            p = self.plugin(now, tmp)
            self.run_ticks(p, now, steady(480), gpu=50.0, n=3)
            self.assertEqual(len(p.notes), 1)
            self.assertIn("40 + MAKO", p.notes[0][0])
            self.assertIn("try40", p.games["7"]["fg_advice"])
            q = self.plugin(now, tmp)
            q.games = p.games                      # наступна сесія — не частіше ніж раз на 3 дні
            self.run_ticks(q, now, steady(480), gpu=50.0)
            self.assertEqual(q.notes, [])

    def test_no_try40_when_gpu_busy(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(main, "GAMES_FILE", os.path.join(tmp, "g.json")):
            p = self.plugin(now, tmp)
            self.run_ticks(p, now, steady(480), gpu=85.0, n=2)
            self.assertEqual(p.notes, [])

    def test_rough_lowers_graphics(self):
        now = time.time()
        mods = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(main, "GAMES_FILE", os.path.join(tmp, "g.json")):
            p = self.plugin(now, tmp)
            p._tune_entry = lambda appid=None: {"steps": 12, "level": 2, "applied_level": 2, "converged": True}
            entry = {"level": 2, "converged": True}
            p._modify_tune = lambda appid, fn: (fn(entry), mods.append(1), True)[2]
            rough = [40.0 if i % 10 == 0 else 33.0 for i in range(480)]
            self.run_ticks(p, now, rough, gpu=95.0, n=2)
            self.assertEqual(mods, [])                     # два вікна — ще ні
            self.run_ticks(p, now + 60, rough, gpu=95.0)
            self.assertEqual(mods, [1])
            self.assertEqual(entry["rough"], [2])
            self.assertNotIn("converged", entry)
            self.assertIs(entry["last"]["smooth"], False)
            self.assertIn("знижу графіку", p.notes[-1][0])

    def test_rough_without_tuning_advises_off(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(main, "GAMES_FILE", os.path.join(tmp, "g.json")):
            p = self.plugin(now, tmp)
            p._tune_entry = lambda appid=None: None
            self.run_ticks(p, now, [40.0 if i % 10 == 0 else 33.0 for i in range(480)], gpu=95.0, n=3)
            self.assertIn("не допомагає", p.notes[-1][0])

    def test_rough_but_power_not_max_waits(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(main, "GAMES_FILE", os.path.join(tmp, "g.json")):
            p = self.plugin(now, tmp)
            p.tdp_state, p.tdp_cur = "settled", 0          # спершу підбір живлення поверне потужність
            p._tune_entry = lambda appid=None: None
            self.run_ticks(p, now, [40.0 if i % 10 == 0 else 33.0 for i in range(480)], gpu=95.0, n=3)
            self.assertEqual(p.notes, [])

    def test_auto_mode_low_base(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(main, "GAMES_FILE", os.path.join(tmp, "g.json")):
            p = self.plugin(now, tmp)
            p.settings["mode"], p.phase = "auto", "locked"
            self.run_ticks(p, now, steady(480), gpu=95.0)
            self.assertIn("замало для генерації", p.notes[0][0])

    def test_vrr_low_base(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(main, "GAMES_FILE", os.path.join(tmp, "g.json")):
            p = self.plugin(now, tmp)
            p.settings.update(mode="vrr", stable_mode=False)
            p.base = 60
            self.run_ticks(p, now, steady(480, 31.0), gpu=99.0, n=3)    # ~32 FPS гри у VRR
            self.assertEqual(len(p.notes), 1)
            self.assertIn("замало FPS гри", p.notes[0][0])

    def test_no_mako_no_advice(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(main, "GAMES_FILE", os.path.join(tmp, "g.json")):
            p = self.plugin(now, tmp)
            p.sfg, p.mult = 0, 1
            self.run_ticks(p, now, steady(480), gpu=40.0, n=3)
            self.assertEqual(p.notes, [])


class TuneRecord(unittest.TestCase):
    def test_smoothness_in_last(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            tf = os.path.join(tmp, "tune.json")
            p = bare(now)
            p.tuning = True
            main._save_json(tf, {p._tune_key(): {"applied_level": 3, "level": 3}})
            feed(p, now, [40.0 if i % 10 == 0 else 33.0 for i in range(480)])
            with mock.patch.object(main, "TUNE_FILE", tf):
                p._record_tune(31.0)
            last = main._load_json(tf, {})[p._tune_key()]["last"]
        self.assertIs(last["smooth"], False)
        self.assertLess(last["low1"], 26)

    def test_no_data_no_verdict(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            tf = os.path.join(tmp, "tune.json")
            p = bare(now)
            p.tuning = True
            main._save_json(tf, {p._tune_key(): {"applied_level": 3, "level": 3}})
            with mock.patch.object(main, "TUNE_FILE", tf):
                p._record_tune(31.0)
            last = main._load_json(tf, {})[p._tune_key()]["last"]
        self.assertNotIn("smooth", last)


class GpuStarvedAfterPerfWindow(unittest.TestCase):
    """Аудит: «процесор задушено» — лише в чистій грі, не в меню / після сну."""

    def test_menu_does_not_mark_starved(self):
        now = time.time()
        p = bare(now)
        p.gc = types.SimpleNamespace(available=True, min=800, max=2700)
        p.settings["auto_gpu_clock"] = True
        p.sfg, p.base = 0, 40
        p.tuning, p.calib, p.tdp_state, p.power_user = False, None, "settled", False
        p.gpu_state, p.gpu_cur, p.gpu_key, p.gpu_t, p.gpu_bad = "settled", 1200, None, 0.0, 0
        p._gpu_key = lambda: None
        p.gpu_samples = [(now - 11 + i * 0.25, 60.0) for i in range(44)]
        p._gpu_hw = lambda now: (1200, 400, 50)            # CPU 400 МГц, GPU 50 %
        p._perf_window = lambda now, span=12.0: (False, None, None)   # меню / завантаження
        p._gpu_set = lambda *a, **k: self.fail("не мав чіпати частоту")
        p._gpu_tick(now)
        self.assertNotIn("gpu_starved", p.games.get("7", {}))


if __name__ == "__main__":
    unittest.main()
