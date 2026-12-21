"""0.96.1: виправлення за журналом пристрою 20.12 (R&C 1895880 — 3 сесії, PoE2 2694490 — 2 сесії).
A — 1440x904 це 1440×900; B — «рендер 50 %» не радимо, коли гра вже рендерить ≤ 55 %; C — «знизь текстури» не радимо,
коли їх уже знижено; D — тост-прогноз графіки один за сесію; E — нерівні кадри через пам'ять / підвантаження не знижують
сходинку, rough — підозра з терміном; F — прогноз не обіцяє того, що 1440×900 скасує; G — дебаунс тихого режиму;
H — «Повернути оригінал» / «Підібрати заново» для вибраної гри; I — людські слова замість кодів сигналів у уроках."""
import asyncio
import logging
import os
import shutil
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
import advisor as ADV  # noqa: E402
import autofps_common as C  # noqa: E402
import autotune as AT  # noqa: E402
import engine_rules as ER  # noqa: E402

RC = "1895880"
POE = "2694490"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = os.path.join(self.tmp, "cfg")
        self.cache = os.path.join(self.tmp, "cache")
        for x in (self.cfg, self.cache, os.path.join(self.cache, "logs")):
            os.makedirs(x)
        tf, gf, sf = (os.path.join(self.cfg, n) for n in ("tune.json", "games.json", "settings.json"))
        self.tf = tf
        for p in (mock.patch.object(C, "CFG_DIR", self.cfg),
                  mock.patch.object(C, "CACHE_DIR", self.cache),
                  mock.patch.object(C, "TUNE_FILE", tf),
                  mock.patch.object(C, "GAMES_FILE", gf),
                  mock.patch.object(C, "SETTINGS_FILE", sf),
                  mock.patch.object(main, "CFG_DIR", self.cfg),
                  mock.patch.object(main, "CACHE_DIR", self.cache),
                  mock.patch.object(main, "LOG_DIR", os.path.join(self.cache, "logs")),
                  mock.patch.object(main, "TUNE_FILE", tf),
                  mock.patch.object(main, "GAMES_FILE", gf),
                  mock.patch.object(main, "SETTINGS_FILE", sf),
                  mock.patch.object(main.Plugin, "ADVICE_FILE", os.path.join(self.cfg, "advice_state.json"))):
            p.start()
            self.addCleanup(p.stop)

    def plugin(self, quiet="off", appid=RC):
        p = main.Plugin()
        p.settings = dict(main.DEFAULT_SETTINGS, quiet=quiet, quality_target="40")
        p.events, p.loop, p.io = [], None, None
        p.device = {"id": "legion_go_s", "res": [1920, 1200], "quality_target": 40, "vrr": True, "max_hz": 120,
                    "tiers": [30, 40, 60, 120], "start_level": 0}
        p.games = {}
        p.reader = main.LogReader()
        p._reset_game_state()
        p._game_name = lambda a: "Гра"
        p.appid, p.game_started, p.ac = appid, time.time() - 1800, False
        return p

    def put(self, appid, entry):
        t = C.load_json(self.tf, {})
        t[f"{appid}:legion_go_s"] = entry
        C.save_json(self.tf, t)

    def entry(self, appid):
        return C.load_json(self.tf, {}).get(f"{appid}:legion_go_s")

    def titles(self, p):
        return [e["title"] for e in p.events]


# ------------------------------------------------------------------ A. 1440x904 — це 1440×900

class A_ResTolerance(Base):
    def test_res_close(self):
        self.assertTrue(C.res_close("1440x904", "1440x900"))
        self.assertTrue(C.res_close("1440x896", (1440, 900)))
        self.assertTrue(C.res_close([1440, 908], "1440×900"))
        self.assertFalse(C.res_close("1920x1200", "1440x900"))
        self.assertFalse(C.res_close("1440x920", "1440x900"))           # 20 px — уже інша роздільність
        self.assertFalse(C.res_close("", "1440x900"))

    def test_render_frac_rc(self):
        self.assertAlmostEqual(C.render_frac("720x456", "1440x904"), 0.504, places=3)
        self.assertIsNone(C.render_frac(None, "1440x900"))

    def test_qres_done_1440x904_verified(self):
        p = self.plugin("max_quiet")
        p.games[RC] = {"quiet_res": "1440x900"}
        p.quiet_steam, p.quiet_res_on = {RC}, False
        p._qres_done(RC, p.game_started, {"render": "720x456", "display": "1440x904"})
        self.assertIs(p.quiet_res_verified, True)
        self.assertTrue(p.quiet_res_on)
        self.assertIs(p.games[RC]["quiet_res_check"]["ok"], True)
        self.assertIsNone(p._qres_note())
        self.assertEqual(p._render_frac(RC), 0.504)                   # масштаб рендеру 50 %

    def test_native_still_not_verified(self):
        p = self.plugin("max_quiet")
        p.games[RC] = {"quiet_res": "1440x900"}
        p.quiet_steam = {RC}
        p._qres_done(RC, p.game_started, {"render": "960x600", "display": "1920x1200"})
        self.assertIs(p.quiet_res_verified, False)


# ------------------------------------------------------------------ B. «FSR 4: рендер 50 %» — лише якщо гра не рендерить уже ≤ 55 %

class B_Render50(unittest.TestCase):
    def rec(self, rf):
        return {"bat_s": 1800, "base": 40, "mem": {},
                "prof": {"p:balanced:n": {"s": 1800, "sys": 22, "soc": 15, "fps": 40, "gpu": 94, "br": 30}},
                "hlx": {"route": "scaler", "ratio": 0, "render_frac": rf}}

    def ids(self, rf):
        return [i["id"] for i in ADV.advise(self.rec(rf), {"tune": {"engine": "generic:winreg", "bound": "gpu"}})]

    def test_rc_already_half(self):
        self.assertNotIn("render50", self.ids(0.504))                  # R&C: 720x456 з 1440x904

    def test_unknown_or_full_render_still_advised(self):
        self.assertIn("render50", self.ids(None))
        self.assertIn("render50", self.ids(0.8))

    def test_plugin_passes_render_frac_from_games(self):
        p = main.Plugin.__new__(main.Plugin)
        p.appid, p.qres = RC, None
        p.games = {RC: {"quiet_res_check": {"ok": True, "display": "1440x904", "render": "720x456"}}}
        self.assertEqual(p._render_frac(RC), 0.504)
        p.games = {}
        self.assertIsNone(p._render_frac(RC))


# ------------------------------------------------------------------ C. ривки через пам'ять, а текстури вже знижено

class C_MemToast(Base):
    def run_check(self, mem_drop, noop=False):
        e = {"engine": "generic:winreg", "mem_drop": mem_drop, "applied_level": 5}
        if noop:
            e["mem_noop"] = True
        self.put(RC, e)
        p = self.plugin("max_quiet")
        p.reader = types.SimpleNamespace(swap_min=0.2, swap_peak=2.3, swap_vals=[1.9], spikes=20, spikes_mem=18)
        p.psi0, p.gtt_peak, p.sess = 0.0, 0.5, None
        with mock.patch.object(main.Plugin, "_psi_full_s", staticmethod(lambda: 0.0)):
            p._memory_check()
        return [e for e in p.events if "ривки через нестачу" in e["title"]]

    def test_not_lowered_advises_textures(self):
        ev = self.run_check(0)
        self.assertEqual(len(ev), 1)
        self.assertIn("Знизь у грі текстури", ev[0]["body"])

    def test_lowered_once_silent(self):
        self.assertEqual(self.run_check(1), [])

    def test_at_limit_honest_text(self):
        ev = self.run_check(2)                                         # R&C 20.12: mem_drop=2 (через GTT)
        self.assertEqual(len(ev), 1)
        self.assertNotIn("Знизь", ev[0]["body"])
        self.assertIn("вже знижено до межі", ev[0]["body"])
        self.assertIn("графіка тут не допоможе", ev[0]["body"])

    def test_at_limit_not_more_often_than_7_days(self):
        self.assertEqual(len(self.run_check(2)), 1)
        self.assertEqual(self.run_check(2), [])

    def test_noop_silent(self):
        self.assertEqual(self.run_check(2, noop=True), [])


# ------------------------------------------------------------------ D. тост-прогноз — один за сесію

class D_ForecastOnce(Base):
    def setup_entry(self, p10, level=0):
        self.put(RC, {"level": level, "applied_level": level, "steps": 8, "target": 40, "history": [],
                      "last": {"level": level, "p10": p10, "target": 40}})

    def fc(self, p, p10):
        self.setup_entry(p10)
        p._tm_forecast(p10)
        p._tm_forecast(p10)                                            # прогноз має повторитись

    def test_one_restart_toast_then_journal(self):
        p = self.plugin("off")
        p.tm_saved_n = 10
        self.fc(p, 33.0)
        self.fc(p, 25.0)                                               # рішення змінилось — лише журнал
        self.fc(p, 36.0)
        t = [x for x in self.titles(p) if "перезапусти" in x]
        self.assertEqual(len(t), 1)
        body = [e["body"] for e in p.events if "перезапусти" in e["title"]][0]
        self.assertNotIn("знижую до сходинки", body)                   # без обіцянки точної сходинки
        self.assertIn("Точну сходинку виберу на старті", body)
        self.assertIn("за цим заміром — сходинка", body)

    def test_fc_text(self):
        s = main.Plugin._fc_text("≈36 FPS на сходинці 4 при цілі 40: знижую до сходинки 8/8", 7, 8)
        self.assertIn("з наступного запуску графіка нижча (за цим заміром — сходинка 8/8)", s)
        self.assertTrue(s.endswith("за всіма замірами цієї гри"))


# ------------------------------------------------------------------ E. нерівні кадри через пам'ять / підвантаження

class E_RoughExcuse(Base):
    def st(self, avg, low, events=0, events_mem=0):
        return {"avg": avg, "low1": low, "events": events, "events_mem": events_mem, "stutters_min": 0.0,
                "secs": 300, "n": 1200}

    def rc(self):
        p = self.plugin("max_quiet")
        p.sfg, p.base = 2, 40
        p._fg_strict = lambda base=None: False                          # база 40 — не суворий поріг
        return p

    def test_rc_held_with_reserve(self):
        p = self.rc()
        self.assertIsNotNone(p._rough_excuse(self.st(39, 31), 40, 49))  # «≈49 FPS на сходинці 6, 1% low 31»

    def test_rc_mako_low_ok(self):
        p = self.rc()
        self.assertIn("MAKO", p._rough_excuse(self.st(39, 31), 40, 44))

    def test_memory_spikes(self):
        p = self.rc()
        p.sfg = 0
        p.reader = types.SimpleNamespace(spikes=20, spikes_mem=18)
        # 1.0.6: причина — за класами недавніх ривків (у момент ривка), а не за лічильником усієї сесії
        p.spike_log = [(time.time() - 30, "mem")] * 18 + [(time.time() - 30, "unknown")] * 2
        self.assertIn("пам'ять", p._rough_excuse(self.st(35, 27), 40, 37))

    def test_gtt_full(self):
        p = self.rc()
        p.sfg, p.gtt_peak, p.gtt_frac = 0, 0.91, 0.91      # 1.0.6: GTT зараз (кільцевий буфер), не лише пік сесії
        self.assertIn("GTT 91%", p._rough_excuse(self.st(35, 27), 40, 37))

    def test_stellar_blade_still_rough(self):
        p = self.plugin("off")
        p.sfg, p.base = 2, 30
        p._fg_strict = lambda base=None: True                           # 30 + MAKO — суворий поріг
        self.assertIsNone(p._rough_excuse(self.st(29, 24), 30, 29))

    def test_real_drop_without_memory_still_rough(self):
        p = self.plugin("off")
        p.sfg = 0
        self.assertIsNone(p._rough_excuse(self.st(39, 28), 40, 42))

    def test_record_tune_marks_smooth(self):
        self.put(RC, {"level": 5, "applied_level": 5, "steps": 8, "target": 40})
        p = self.rc()
        p.tuning = True
        p._smooth = lambda since=0.0, span=None, now=None: self.st(39, 28)       # 28 < 0,75·40 — «нерівно»
        p._record_tune(49.0)
        last = self.entry(RC)["last"]
        self.assertIs(last["smooth"], True)
        self.assertIn("rough_excused", last)
        e = self.entry(RC)
        e["rough"], e["failed"] = [5], [5]
        n, _note = AT.decide(e, 40, 8, 0)
        self.assertNotIn(5, e.get("rough", []))                         # замір зняв «нерівно» з цієї сходинки

    def test_record_tune_real_rough(self):
        self.put(RC, {"level": 5, "applied_level": 5, "steps": 8, "target": 40})
        p = self.plugin("off")
        p.tuning, p.sfg = True, 0
        p._smooth = lambda since=0.0, span=None, now=None: self.st(39, 28)
        p._record_tune(42.0)
        self.assertIs(self.entry(RC)["last"]["smooth"], False)

    def test_rough_levels_expire_even_when_measured_twice(self):
        e = {"failed": [3], "rough": [3], "runs": 0}
        hist = [{"level": 3, "p10": 41.0}, {"level": 3, "p10": 42.0}]
        AT.sus_update(e, hist)
        self.assertIn("3", e["failed_sus"])                             # 2 заміри, але rough — підозра з терміном
        e["runs"] = AT.SUS_RUNS
        self.assertEqual(AT.sus_expire(e), {3})
        self.assertNotIn("rough", e)
        self.assertEqual(e["failed"], [])

    def test_fps_failed_confirmed_not_expiring(self):
        e = {"failed": [3], "runs": 0}
        AT.sus_update(e, [{"level": 3, "p10": 30.0}, {"level": 3, "p10": 31.0}])
        self.assertNotIn("failed_sus", e)                               # FPS не тягне з 2 замірів — підтверджено

    def test_retest_not_above_user(self):
        e = {"level": 2, "converged": True, "failed": [1], "rough": [1], "failed_sus": {"1": {"t": 1, "n": 1, "s": 0}},
             "runs": AT.SUS_RUNS, "history": [{"level": 2, "p10": 45.0}]}
        lvl, _n = AT.decide(e, 40, 8, floor=2)                          # гравець сам на сходинці 3 — вище ні
        self.assertEqual(lvl, 2)


# ------------------------------------------------------------------ E2. метрика плавності (відгук: «пише про нерівні, коли йде плавно»)

class E2_SmoothMetric(unittest.TestCase):
    def test_mako_limiter_jitter_is_smooth(self):
        # R&C 20.12 (40 + MAKO): обмежувач дає кадри 20 / 30 мс по черзі, зрідка 35 мс — одиночні кадри, не ривки
        fr = [(35.0 if i % 37 == 0 else 30.0 if i % 2 else 20.0) for i in range(2400)]
        st = C.smooth_stats(fr, 40, mako=True)
        self.assertLess(st["low1_raw"], 34)                              # раніше: «1% low 28» — «нерівні»
        self.assertGreater(st["low1"], 34)
        self.assertEqual(C.smooth_verdict(st, 40, mako=True, min_secs=60), "good")

    def test_one_heavy_stretch_is_mid(self):
        fr = [25.0] * 960
        fr[300:330] = [36.0] * 30                                        # 7,5 с підвантаження в одному відрізку
        st = C.smooth_stats(fr, 40, mako=True)
        self.assertLess(st["low1"], 30)
        self.assertEqual(C.smooth_verdict(st, 40, mako=True, min_secs=60), "mid")

    def test_sustained_drop_still_bad(self):
        fr = [36.0 if (i // 4) % 5 == 0 else 25.0 for i in range(960)]  # щоп'ять секунд — секунда по 28 FPS
        st = C.smooth_stats(fr, 40, mako=True)
        self.assertEqual(C.smooth_verdict(st, 40, mako=True, min_secs=60), "bad")

    def test_hitch_floor(self):
        fr = [25.0] * 480
        for k in (40, 160, 300, 420):
            fr[k] = 55.0                                                 # > 50 мс, але < 60 мс
        self.assertEqual(C.smooth_stats(fr, 40)["events"], 4)
        self.assertEqual(C.smooth_stats(fr, 40, mako=True)["events"], 0)  # з генерацією ×2 — від 60 мс
        fr2 = [25.0] * 480
        fr2[100] = 45.0                                                  # 45 мс при цілі 40 — не видимий ривок
        self.assertEqual(C.smooth_stats(fr2, 40)["events"], 0)

    def test_strict_keeps_raw_frames(self):
        fr = [40.0 if i % 10 == 0 else 33.0 for i in range(480)]
        st = C.smooth_stats(fr, 30, mako=True)
        self.assertEqual(C.smooth_verdict(st, 30, strict=True, mako=True), "bad")   # 0.90: Stellar Blade
        self.assertEqual(C.smooth_low(st, strict=True), st["low1_raw"])

    def test_note_no_rough_text_when_fps_fails(self):
        e = {"level": 0, "steps": 8, "rough": [0], "history": [],
             "last": {"level": 0, "p10": 33.0, "low1": 22.0, "smooth": False}}
        _lvl, note = AT.decide(e, 40, 8)
        self.assertNotIn("нерівні", note)                                # не тягне за FPS — про FPS
        e = {"level": 0, "steps": 8, "history": [],
             "last": {"level": 0, "p10": 40.0, "low1": 28.0, "smooth": False}}
        _lvl, note = AT.decide(e, 40, 8)
        self.assertIn("кадри нерівні", note)


# ------------------------------------------------------------------ F. PoE2: прогноз vs 1440×900

class F_PoE2(Base):
    def setup_entry(self):
        self.put(POE, {"level": 0, "applied_level": 0, "steps": 3, "target": 40, "history": [],
                       "last": {"level": 0, "p10": 34.0, "target": 40}})

    def test_forecast_waits_for_quiet_res_decision(self):
        self.setup_entry()
        p = self.plugin("quiet", POE)
        p.tm_saved_n = 6
        p.live_tm_s = 60.0                                              # < 2 хв чистої гри
        p._tm_forecast(34.0)
        p._tm_forecast(34.0)
        self.assertEqual([x for x in self.titles(p) if "перезапусти" in x], [])
        # тихий режим вирішив 1440×900 — прогноз для рідної драбини вже не потрібен
        p.quiet_next = "res"
        p.live_tm_s = 200.0
        p._tm_forecast(34.0)
        p._tm_forecast(34.0)
        self.assertEqual([x for x in self.titles(p) if "перезапусти" in x], [])

    def test_forecast_claims_next_launch_change(self):
        self.setup_entry()
        p = self.plugin("quiet", POE)
        p.tm_saved_n, p.live_tm_s = 6, 200.0
        p._tm_forecast(34.0)
        p._tm_forecast(34.0)
        self.assertEqual(len([x for x in self.titles(p) if "перезапусти" in x]), 1)
        self.assertEqual(p.quiet_next, "gfx")
        self.assertEqual(p.arb["kind"], "gfx")
        self.assertFalse(p._quiet_next_ok())                            # 1440×900 у цій сесії вже ні

    def test_without_quiet_no_wait(self):
        self.setup_entry()
        p = self.plugin("off", POE)
        p.tm_saved_n, p.live_tm_s = 6, 0.0
        p._tm_forecast(34.0)
        p._tm_forecast(34.0)
        self.assertEqual(len([x for x in self.titles(p) if "перезапусти" in x]), 1)

    def test_ladder_reset_archives_pending_last(self):
        e = {"ladder_sig": "False:hh2:[1920, 1200]:gpu", "level": 0, "history": [],
             "last": {"level": 0, "p10": 34.0, "target": 40, "smooth": False}}
        AT.ladder_reset(e, "False:hh2:[1440, 900]:gpu")
        self.assertNotIn("last", e)                                     # інша драбина — замір не для неї
        self.assertIn("False:hh2:[1920, 1200]:gpu", e["sig_hist"])
        AT.ladder_reset(e, "False:hh2:[1920, 1200]:gpu")                # рідна роздільність повернулась
        self.assertEqual(e["last"]["p10"], 34.0)

    def test_update_note_once(self):
        p = self.plugin("off", POE)
        C.save_json(os.path.join(self.cache, "game_updated.json"),
                    {"appid": POE, "t": int(p.game_started) + 1, "retune": True})
        self.assertTrue(p._start_notes(time.time()))
        p.game_started += 198                                           # наступний запуск за 3 хв
        self.assertEqual(p._start_notes(time.time()), [])


# ------------------------------------------------------------------ G. дебаунс тихого режиму

class FakeLoop:
    def __init__(self):
        self.later = []

    def call_later(self, delay, fn):
        self.later.append((delay, fn))

    def call_soon_threadsafe(self, fn):
        pass

    def create_task(self, coro):
        coro.close()

    def fire(self):
        cbs, self.later = self.later, []
        for _d, fn in cbs:
            fn()


class G_Debounce(Base):
    def setUp(self):
        super().setUp()
        self.p = self.plugin("quiet")
        self.p.phase = "locked"
        self.p.loop = FakeLoop()
        self.resets, self.begins = [], []
        self.p._quiet_reset_tune = lambda: self.resets.append(1)
        self.p._tdp_begin = lambda: self.begins.append(1)

    def toggle(self, *vals):
        for v in vals:
            asyncio.run(self.p.set_setting("quiet", v))

    def test_eight_clicks_one_apply(self):
        self.toggle("off", "quiet", "max_quiet", "off", "quiet", "off", "max_quiet", "max_quiet")
        self.assertEqual(self.resets, [])                               # ще в дебаунсі
        self.assertEqual(self.p._quiet(), "quiet")                      # гра — на попередньому режимі
        self.assertTrue(all(d == main.Plugin.QUIET_DEBOUNCE_S for d, _f in self.p.loop.later))
        self.p.loop.fire()
        self.assertEqual(self.resets, [1])                              # «перевірю заново» — один раз
        self.assertEqual(self.begins, [1])                              # живлення — один раз
        self.assertEqual(self.p._quiet(), "max_quiet")

    def test_toggled_back_nothing(self):
        self.toggle("off", "max_quiet", "quiet")
        self.p.loop.fire()
        self.assertEqual(self.resets, [])
        self.assertEqual(self.begins, [])

    def test_without_loop_immediate(self):
        self.p.loop = None
        self.toggle("off")
        self.assertEqual(self.resets, [1])


# ------------------------------------------------------------------ H. кнопки — для вибраної гри

class H_SelectedGame(Base):
    def test_restore_original_uses_appid(self):
        self.put(RC, {"level": 3})
        self.put(POE, {"level": 1})
        p = self.plugin("off", RC)
        p._last_app = lambda: RC
        self.assertTrue(asyncio.run(p.restore_original(POE)))
        self.assertTrue(self.entry(POE).get("restore_pending"))
        self.assertFalse(self.entry(RC).get("restore_pending"))

    def test_restore_original_default_last_app(self):
        self.put(RC, {"level": 3})
        p = self.plugin("off", RC)
        p._last_app = lambda: RC
        self.assertTrue(asyncio.run(p.restore_original()))
        self.assertTrue(self.entry(RC).get("restore_pending"))

    def test_retune_uses_appid(self):
        self.put(RC, {"level": 3, "converged": True})
        self.put(POE, {"level": 2, "converged": True, "history": [{"level": 2, "p10": 40}]})
        p = self.plugin("off", RC)
        p._last_app = lambda: RC
        r = asyncio.run(p.retune(POE))
        self.assertTrue(r["ok"])
        self.assertNotIn("converged", self.entry(POE))
        self.assertTrue(self.entry(RC).get("converged"))


# ------------------------------------------------------------------ I. уроки: людські слова замість кодів

class I_LessonWords(unittest.TestCase):
    def test_sig_words(self):
        self.assertEqual(ER.sig_words(["uecc", "coredump"]), "звіт про падіння Unreal, гра впала")
        self.assertEqual(ER.sig_words(["abnormal_end", "hang"]), "сесія обірвалась, зависла")
        self.assertEqual(ER.sig_words(["fast_exit", "fast_exit0"]), "закрилась одразу після запуску")
        self.assertEqual(ER.sig_words(["rc"]), "завершилась з помилкою")

    def test_human_why_old_records(self):
        self.assertEqual(ER.human_why("гра впала після повернення (uecc, coredump)"),
                         "гра впала після повернення (звіт про падіння Unreal, гра впала)")
        self.assertEqual(ER.human_why("на пробі: падало в 1, 2 (unreal)"), "на пробі: падало в 1, 2 (unreal)")

    def test_record_keeps_sig_and_words(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(ER, "lessons_file", lambda: os.path.join(tmp, "lessons.json")):
            ER.record_session("77", None, {"mako": 1}, ["coredump"])
            o = ER._lessons()["games"]["77"]["off"]["mako"]
            self.assertEqual(o["sig"], ["coredump"])
            self.assertNotIn("coredump", o["why"])
            self.assertIn("гра впала", o["why"])
            self.assertNotIn("coredump", ER.lessons_for("77")[0]["why"])


if __name__ == "__main__":
    unittest.main()
