"""1.0.4 «точність рішень»: по тесту на кожен пункт.
№1 виміряне ≠ прогноз: вердикт «сходинка тримає ціль» — лише за виміряним FPS (≥ 97 % цілі, ≥ 85 % вікон ≥ 95 %,
   ≥ 120 с чистої гри); прогноз запасу — для вибору наступної проби; старі записи tune.json — як раніше.
№2 класи завмирань: стартове / тимчасове / серйозне; позитивне навчання блокує лише серйозне (і тимчасове до 120 с).
№3 телеметрія сесії: версія, агрегати продуктивності (і від мережі), класи завмирань, роздільність.
№4 перегрів: «температура» в throttle_status без гарячого APU — лише прапорець, заміри графіки не стоять.
№5 час етапів запуску в обгортці (мс).
№6 дані картки «Остання гра»."""
import os
import re
import subprocess
import unittest
from unittest import mock

import _home  # noqa: E402  тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
import test_096 as T  # noqa: E402  заглушка decky, main, тимчасові файли (Base)

main, C, AT = T.main, T.C, T.AT
KEY, ROOT = T.KEY, T.ROOT
ADV = main.ADV


def quiet(*_a, **_k):
    return None


# ------------------------------------------------------------------ №1 виміряне ≠ прогноз

class MeasuredVerdict(unittest.TestCase):
    def entry(self, **last):
        base = {"level": 1, "p10": 45.0, "capped": True, "target": 40}
        if last:
            base["src"] = "m1"                                      # замір формату 1.0.4
        return {"level": 1, "history": [{"level": 0, "p10": 49.5, "capped": True}], "last": dict(base, **last)}

    def test_romeo_estimate_45_measured_368_not_held(self):
        """Прогноз 45 при цілі 40, а виміряно 36,8 — сходинка НЕ тримає ціль (раніше — «ok»)."""
        e = self.entry(m=36.8, held=0.4, cs=300)
        lvl, note = AT.decide(e, 40, 4)
        self.assertIn(1, e["failed"])
        self.assertNotIn(1, e["ok"])
        self.assertGreaterEqual(lvl, 2)                              # далі — легша сходинка
        self.assertEqual(e["measured"], {"level": 1, "fps": 36.8, "est": 45.0, "verdict": "fail"})
        self.assertIn("37 FPS", note)                                # у поясненні — виміряне, не прогноз
        h = e["history"][-1]
        self.assertEqual((h["m"], h["held"], h["cs"]), (36.8, 0.4, 300))

    def test_measured_held(self):
        e = self.entry(m=39.7, held=0.9, cs=200)
        AT.decide(e, 40, 4)
        self.assertIn(1, e["ok"])

    def test_avg_ok_but_few_windows_held_is_not_ok(self):
        e = self.entry(m=39.2, held=0.6, cs=300)                    # середнє тримає, а 40 % вікон — ні
        AT.decide(e, 40, 4)
        self.assertNotIn(1, e["ok"])
        self.assertNotIn(1, e["failed"])

    def test_too_little_clean_play(self):
        e = self.entry(m=40.0, held=1.0, cs=60)
        lvl, note = AT.decide(e, 40, 4)
        self.assertNotIn(1, e["ok"])                                 # «тримає» — лише з достатнім геймплеєм
        self.assertNotIn("converged", e)                             # рев'ю №1: few → не «Готово»
        self.assertEqual(lvl, 1)
        self.assertIn("замало", note)

    def test_edge_rechecked_then_final_without_lowering(self):
        e = self.entry(m=39.2, held=0.6, cs=300)
        lvl, note = AT.decide(e, 40, 4)
        self.assertNotIn("converged", e)                             # на межі — перевіряю ще раз
        self.assertEqual(lvl, 1)
        for _ in range(AT.EDGE_MAX - 1):
            e["last"] = {"level": 1, "p10": 45.0, "capped": True, "target": 40, "src": "m1", "m": 39.2, "held": 0.6,
                         "cs": 300}
            lvl, note = AT.decide(e, 40, 4)
        self.assertTrue(e.get("converged"))                          # явне рішення після EDGE_MAX
        self.assertEqual(lvl, 1)
        self.assertNotIn(1, e["failed"])                             # на межі графіку не знижуємо

    def test_three_short_sessions_add_up(self):
        e = self.entry(m=40.0, held=1.0, cs=40)
        AT.decide(e, 40, 4)
        for _ in range(2):
            e["last"] = {"level": 1, "p10": 45.0, "capped": True, "target": 40, "src": "m1", "m": 39.9, "held": 1.0,
                         "cs": 40}
            AT.decide(e, 40, 4)
        self.assertIn(1, e["ok"])                                    # 3 × 40 с = 120 с чистої гри

    def test_target_change_keeps_held_apart(self):
        """Заміри при цілі 60 (45 FPS, held 0) після зміни цілі на 40 — не «не тягне» для 40."""
        e = self.entry(m=45.0, held=0.0, cs=300, target=60)
        AT.decide(e, 60, 4)
        self.assertIn(1, e["failed"])
        e.pop("failed")
        e.pop("converged", None)
        lvl, note = AT.decide(e, 40, 4)
        self.assertNotIn(1, e.get("failed", []))
        self.assertNotIn("converged", e)
        self.assertEqual(e["history"][-1]["tg"], 60)

    def test_short_unlimited_probe_is_not_confirmation(self):
        """«Авто»: коротка проба без ліміту (новий формат, 20 с) — не підтверджує сходинку за p10, як старий запис."""
        e = self.entry(m=48.0, held=1.0, cs=20, src="probe")
        AT.decide(e, 40, 4)
        self.assertNotIn(1, e["ok"])
        self.assertNotIn("converged", e)
        e2 = self.entry(src="m1")                                    # новий формат, але виміряного немає
        AT.decide(e2, 40, 4)
        self.assertNotIn(1, e2["ok"])

    def test_own_limit_below_target_is_limited(self):
        """MAKO ×2, база 30, ціль 40, GPU 65 %: гра впирається у ВЛАСНИЙ ліміт — не «не тягне», графіку не знижуємо."""
        e = self.entry(lim=True, lim_s=180, cap=30.0, cs=0, p10=42.0)
        lvl, note = AT.decide(e, 40, 4)
        self.assertEqual(lvl, 1)
        self.assertNotIn(1, e["failed"])
        self.assertNotIn("converged", e)
        self.assertIn("ліміт FPS нижчий", note)

    def test_last_level_measured_in_note(self):
        e = {"level": 3, "history": [], "last": {"level": 3, "p10": 45.0, "capped": True, "target": 40, "src": "m1",
                                                 "m": 36.8, "held": 0.3, "cs": 300}}
        lvl, note = AT.decide(e, 40, 4)
        self.assertEqual(lvl, 3)
        self.assertIn("≈37 FPS", note)                               # виміряне, не прогноз 45
        self.assertNotIn("45", note)

    def test_legacy_entries_as_before(self):
        e = self.entry()                                             # запис до 1.0.4: без виміряного
        AT.decide(e, 40, 4)
        self.assertIn(1, e["ok"])
        self.assertNotIn("measured", e)

    def test_plugin_measured_from_clean_windows(self):
        p = main.Plugin.__new__(main.Plugin)
        p.tm_windows = [(40.0, 52.0, True, 40.0, 40.0), (40.0, 51.0, True, 39.8, 40.0), (33.0, 33.0, False, 33.0, 40.0),
                        (36.0, 47.0, True, 36.5, 40.0)]
        p.tm_good = list(p.tm_windows)
        m = p._tm_measured(40)
        self.assertEqual(m, {"m": 37.3, "m_med": 38.1, "held": 0.5, "cs": 40})
        p.tm_windows = []                                            # вікна скинуто (нова сходинка)
        self.assertIsNone(p._tm_measured(40))

    def test_windows_at_own_lower_limit(self):
        """Ліміт 30 при цілі 40, гра в нього впирається — вікна «обмежено», не виміряне «не тягне»."""
        p = main.Plugin.__new__(main.Plugin)
        p.tm_windows = [(30.0, 42.0, True, 30.0, 30.0)] * 3 + [(29.0, 29.0, False, 28.5, 30.0)]
        p.tm_good = list(p.tm_windows)
        m = p._tm_measured(40)
        self.assertEqual((m["cs"], m["lim_s"], m["cap"], m["m"]), (10, 30, 30.0, 28.5))   # не дотягнула й до 30 — рахуємо
        p.tm_windows = p.tm_good = [(30.0, 42.0, True, 30.0, 30.0)] * 4
        self.assertTrue(p._tm_measured(40)["lim"])

    def test_exit_saves_windows_after_last_record(self):
        p = main.Plugin.__new__(main.Plugin)
        p.tuning, p.tm_over = True, []
        p.tm_pending, p.tm_saved_n = (39.0, 12), 10                  # 120 с гри, у tune.json — 100 с
        self.assertTrue(p._tm_exit_due())
        p.tm_saved_n = 12
        self.assertFalse(p._tm_exit_due())
        p.tm_saved_n, p.tm_over, p.tm_saved_src = 12, [50.0] * 12, "over"   # останній запис — «вище ліміту»
        p.tm_pending = (39.0, 14)
        self.assertFalse(p._tm_exit_due())


class MeasuredDrift(T.Base):
    """№1: «гра стала важчою» після підбору — за виміряним FPS, а не за прогнозом запасу."""
    def test_drift_lo_by_measured(self):
        p = self.plugin()
        e = {"applied_level": 3, "level": 3, "steps": 12, "converged": True, "engine": "unreal", "user_level": 0,
             "history": [{"level": 3, "p10": 45.0}], "ok": [3], "target": 40}
        self.put(e)
        p.sess_est = [45.0] * 60                                     # прогноз: запас є
        p.sess_meas = [35.0] * 60                                    # виміряно: 35 при цілі 40
        p.sess_win = [(35.0, 35.0, None)] * 60
        p._learn_session_end()
        self.assertEqual(self.tune()[KEY]["drift"]["lo"], 1)

    def test_drift_not_lowered_by_own_limit(self):
        """Сесія впритул у власний ліміт 30 (None у sess_meas) при цілі 40 — підбір не відкривається «нижче»."""
        p = self.plugin()
        e = {"applied_level": 3, "level": 3, "steps": 12, "converged": True, "engine": "unreal", "user_level": 0,
             "history": [{"level": 3, "p10": 45.0}], "ok": [3], "target": 40, "drift": {"lo": 1, "pts": [30.0], "t": 1}}
        self.put(e)
        p.sess_est = [30.0] * 60
        p.sess_meas = [None] * 60
        p.sess_win = [(30.0, 30.0, None)] * 60
        p._learn_session_end()
        e = self.tune()[KEY]
        self.assertTrue(e.get("converged"))
        self.assertNotIn("drift_reopen", e)

    def test_forecast_toast_uses_measured(self):
        """Остання сходинка: прогноз 45, виміряно 36,8 — тост «недосяжна» з виміряним FPS."""
        p = self.plugin()
        self.put({"applied_level": 3, "level": 3, "steps": 4, "engine": "unreal", "target": 40,
                  "history": [], "last": {"level": 3, "p10": 45.0, "capped": True, "target": 40, "src": "m1",
                                          "m": 36.8, "held": 0.3, "cs": 300}})
        p.appid, p.tm_saved_n = T.APP, 10
        p._quiet_capped = lambda: False
        p._tm_forecast(45.0)
        bodies = " ".join(e.get("body", "") for e in p.events)
        self.assertIn("≈37 FPS при цілі 40", bodies)
        self.assertNotIn("≈45", bodies)


# ------------------------------------------------------------------ №2 класи завмирань

class Freeze(unittest.TestCase):
    def plugin(self):
        p = main.Plugin.__new__(main.Plugin)
        p.appid, p.game_started, p.phase, p.phase_t = "7", 1000.0, "locked", 0.0
        p.reader = mock.Mock(frozen_s=0.0)
        p.samples = p.tdp_samples = p.gpu_samples = p.tm_raw = p.mon_avgs = []
        p.bad_windows = 0
        p._reset_game_state()
        p.appid, p.game_started = "7", 1000.0
        p._ttm_check = quiet
        return p

    def freeze(self, p, start, secs, gtt=0.3):
        p.gtt_frac = gtt
        p.reader.frozen_s = main.LogReader.HANG_S
        p._hang_tick(start + main.LogReader.HANG_S)
        p.reader.frozen_s = main.LogReader.HANG_S + secs - main.LogReader.HANG_S
        p._hang_tick(start + secs)
        p.reader.frozen_s = 0.0
        p._hang_tick(start + secs + 1)

    def test_startup_freeze_does_not_block(self):
        p = self.plugin()
        self.freeze(p, 1020.0, 20)                                   # 20 с на 20-й секунді гри, кадри ожили
        self.assertEqual(p.freeze_kind, "start")
        self.assertFalse(p._hang_blocks())
        self.assertEqual(p._freeze_stats(), {"freeze_count": 1, "freeze_max_s": 21, "freeze_recovered": True,
                                             "hang_severe": False})

    def test_temporary_blocks_until_120s_clean(self):
        p = self.plugin()
        p.live_sm_s = 300.0
        self.freeze(p, 1400.0, 18)
        self.assertEqual(p.freeze_kind, "temp")
        self.assertTrue(p._hang_blocks())
        p.live_sm_s = 400.0
        self.assertTrue(p._hang_blocks())
        p.live_sm_s = 421.0                                          # ≥ 120 с чистої гри після завмирання
        self.assertFalse(p._hang_blocks())

    def test_long_or_gtt_is_severe(self):
        p = self.plugin()
        self.freeze(p, 1400.0, 70)
        self.assertTrue(p.freeze_severe)
        self.assertTrue(p._hang_blocks())
        p2 = self.plugin()
        self.freeze(p2, 1020.0, 20, gtt=0.95)                        # навіть на старті — GTT біля межі
        self.assertTrue(p2._freeze_stats()["hang_severe"])

    def test_ended_frozen_is_severe_not_recovered(self):
        p = self.plugin()
        p.reader.frozen_s = main.LogReader.HANG_S
        p._hang_tick(1500.0)
        st = p._freeze_stats()
        self.assertFalse(st["freeze_recovered"])
        self.assertTrue(st["hang_severe"])
        self.assertTrue(p._hang_blocks())                            # пауза рішень під час завмирання — лишається

    def test_sess_held_ignores_startup_freeze(self):
        p = self.plugin()
        p.base, p.session_drops, p.tdp_rescued = 40, 0, False
        p.sess_win, p.sess_gpu = [(40.0, 39.0, None)] * 30, [70.0] * 30
        p._vrr = lambda: False
        self.freeze(p, 1020.0, 20)
        self.assertTrue(p.hang_seen)
        self.assertTrue(p._sess_held())                              # раніше — будь-яке завмирання знецінювало сесію
        p.freeze_severe = True
        self.assertFalse(p._sess_held())


# ------------------------------------------------------------------ №3 телеметрія сесії

class SessionTelemetry(unittest.TestCase):
    def test_perf_from_ac_and_battery(self):
        a = ADV.SessAgg("7", 0)
        for i in range(10):
            a.add({"ac": i < 6, "prof": "p", "fps": 40.0 if i % 2 else 36.0, "temp": 70 + i, "soc": 20.0,
                   "throttle": "power" if i < 4 else None}, now=i * 5)
        # FPS — з тих самих чистих 10-с вікон, що й підбір (рев'ю №7); None — вікно впритул у власний ліміт
        s = a.perf_summary(40, {"low1": 28.04, "stutters_min": 2.84, "secs": 600},
                           [40.0, 36.0, 40.0, 36.0, None])
        self.assertEqual((s["clean_s"], s["limited_s"], s["smooth_s"]), (50, 10, 600))
        self.assertEqual(s["fps_avg"], 38.0)
        self.assertEqual(s["fps_p10"], 36.0)
        self.assertEqual(s["held_pct"], 50)
        self.assertEqual((s["fps_low1"], s["stutters_min"]), (28.0, 2.8))
        self.assertEqual((s["temp_avg"], s["temp_max"]), (74, 79))
        self.assertEqual(s["power_limited_s"], 20)
        self.assertEqual(s["soc_w"], 20.0)
        self.assertEqual(a.n_ac, 6)                                  # енергетика від батареї — як і раніше

    def test_session_record_fields(self):
        p = main.Plugin.__new__(main.Plugin)
        p.settings = dict(main.DEFAULT_SETTINGS, quality_target="40")
        p.device = {"id": "legion_go_s", "res": [1920, 1200], "quality_target": 40, "tiers": [30, 40, 60]}
        p.games, p.appid, p.qres = {}, "7", {"display": "1440x900", "render": "720x450"}
        p._qgame = lambda: None
        p._smooth = lambda since, span=None: {"low1": 26.4, "stutters_min": 2.8}
        p.pw = mock.Mock(available=True)
        p.tdp_cur = 4
        p._tdp_top = lambda: 4
        p.thr_evt = None
        a = ADV.SessAgg("7", 0)
        a.add({"ac": True, "fps": 36.8, "temp": 80, "top": True}, now=5)
        p.sess_meas = [36.8]
        x = p._session_extra("7", a)
        self.assertRegex(x["plugin_version"], r"^\d+\.\d+\.\d+")
        self.assertEqual((x["res"], x["render"], x["target"], x["top_s"]), ("1440x900", "720x450", 40, 5))
        self.assertEqual((x["fps_avg"], x["fps_low1"], x["clean_s"]), (36.8, 26.4, 10))
        p.qres = {"display": "1440xabc"}                             # зіпсований рядок — без ValueError
        p._render_frac = lambda a: 0.5
        self.assertIsNone(p._session_extra("7", a)["res"])
        p2 = main.Plugin.__new__(main.Plugin)
        p2._reset_game_state()
        self.assertEqual(set(p2._freeze_stats()), {"freeze_count", "freeze_max_s", "freeze_recovered", "hang_severe"})


# ------------------------------------------------------------------ №4 перегрів

class Thermal(unittest.TestCase):
    def plugin(self, temp):
        p = main.Plugin.__new__(main.Plugin)
        p.telemetry = {"temp": temp}
        p.thr_evt, p.game_started = None, 100.0
        p.gpu_clk_hist = [(140.0, 1963), (141.0, 1960)]
        return p

    def test_unknown_temperature_flag(self):
        p = self.plugin(None)
        s = {"throttle": "hot", "thr_raw": 0x10}
        with self.assertLogs(main.decky.logger.name, "INFO") as lg:
            p._thermal_classify(s, 145.0)
        self.assertEqual(s["throttle"], "hot_flag")
        self.assertIn("температура APU невідома", " ".join(lg.output))

    def test_flag_without_hot_apu_is_not_overheat(self):
        p = self.plugin(70)
        s = {"throttle": "hot", "thr_raw": 0x10, "soc": 24.7}
        p._thermal_classify(s, 145.0)
        self.assertEqual(s["throttle"], "hot_flag")
        self.assertEqual(p.thr_evt, {"kind": "hot_flag", "raw": "0x10", "temp": 70, "gpu_mhz": 1962, "soc_w": 24.7,
                                     "t": 45})
        p.energy_last = dict(s, t=145.0)
        p.tdp_change_t = 0.0
        self.assertFalse(p._tm_paused(150.0))                        # заміри графіки не стоять

    def test_confirmed_overheat_pauses(self):
        p = self.plugin(89)
        s = {"throttle": "hot", "thr_raw": 0x20}
        p._thermal_classify(s, 145.0)
        self.assertEqual(s["throttle"], "hot")
        p.energy_last = dict(s, t=145.0)
        p.tdp_change_t = 0.0
        self.assertTrue(p._tm_paused(150.0))

    def test_power_limit_counted_apart(self):
        a = ADV.SessAgg("7", 0)
        a.add({"ac": False, "prof": "p", "fps": 40, "throttle": "hot_flag"}, now=5)
        a.add({"ac": False, "prof": "p", "fps": 40, "throttle": "power"}, now=10)
        self.assertEqual(a.thr, {"power": 1, "hot": 0, "hot_flag": 1})

    def test_raw_throttle_in_snapshot(self):
        import energy as EN
        with mock.patch.object(EN, "gpu_metrics", lambda: {"throttle": 0x41, "socket_w": 20.0}), \
                mock.patch.object(EN, "soc_power", lambda: None), mock.patch.object(EN, "backlight_pct", lambda: None):
            s = EN.snapshot()
        self.assertEqual(s["thr_raw"], 0x41)


# ------------------------------------------------------------------ №5 час етапів запуску

def _wrapper():
    with open(os.path.join(ROOT, "defaults", "bin", "autofps"), encoding="utf-8") as f:
        return f.read()


class LaunchMs(unittest.TestCase):
    def test_stages_marked_without_python(self):
        s = _wrapper()
        for st in ("rules", "cap", "tune", "res", "ue", "intro", "hlx", "check"):
            self.assertRegex(s, rf"\n_lms {st}\n")
        self.assertIn('log "$(_lms_line)"', s)
        body = s[s.index("_now_ms() {"):s.index("_lms_line() {")]
        self.assertNotIn("python", body)
        self.assertNotIn("date", body)                               # запас — секунди bash, без зовнішніх команд
        self.assertIn("EPOCHREALTIME", body)
        self.assertIn("^[0-9]{1,18}$", body)                         # арифметика — лише над цифрами

    @unittest.skipUnless(T.BASH_OK, "bash")
    def test_line_format(self):
        s = _wrapper()
        defs = s[s.index("_now_ms() {"):s.index("\n", s.index("_lms_line() {"))]
        script = defs + '\n_now_ms; LMS_T0=$_MS; LMS_MARK=$_MS; LMS=""; LMS_SUM=0\n' \
            '_lms_mark; sleep 0.05; _lms rules\nsleep 0.02\n_lms_mark; sleep 0.05; _lms tune\n_lms_line\n'
        out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=20).stdout.strip()
        bad = subprocess.run(["bash", "-c", defs + '\nEPOCHREALTIME=abc; _now_ms; echo "ok $_MS"\n'],
                             capture_output=True, text=True, timeout=20).stdout.strip()
        self.assertRegex(bad, r"^ok \d+$")                            # нецифровий час — без арифметичної помилки
        m = re.fullmatch(r"launch_ms total=(\d+) rules=(\d+) tune=(\d+) other=(-?\d+)", out)
        self.assertIsNotNone(m, out)
        tot, r, t, o = (int(x) for x in m.groups())
        self.assertGreaterEqual(r, 40)
        self.assertGreaterEqual(t, 40)
        self.assertEqual(tot, r + t + o)


# ------------------------------------------------------------------ №6 картка «Остання гра»

class LastGameCard(unittest.TestCase):
    def plugin(self):
        p = main.Plugin.__new__(main.Plugin)
        p.mem_dropped_now, p.gtt_hit, p.mem_next, p.arb = False, False, False, None
        p._gtt = lambda: (7 * 2 ** 30, 8 * 2 ** 30)
        return p

    def test_not_held_on_max_power_and_next_run(self):
        p = self.plugin()
        p.mem_next = True                                            # зниження текстур справді записано
        rec = {"dur": 420, "fps_avg": 36.8, "target": 40, "fps_low1": 26.4, "held_pct": 62, "soc_w": 24.7,
               "gtt_peak": 0.925, "res": "1440x900", "render": "720x450", "top_s": 400, "top_fps": 36.5,
               "clean_s": 400}
        sm = p._last_game_sum(rec, {"sys": 35.49})
        self.assertEqual(sm["why"], ["Гра не тримає ціль 40 навіть на максимальному живленні",
                                     "Наступний запуск — текстури нижче (відеопам'ять)"])
        self.assertEqual((sm["fps"], sm["target"], sm["sys_w"], sm["gtt_total_gb"]), (36.8, 40, 35.49, 8.0))

    def test_power_raised_just_before_exit(self):
        """15 хв на тихому живленні з 33 FPS, остання хвилина на максимумі — не «навіть на максимальному»."""
        p = self.plugin()
        sm = p._last_game_sum({"fps_avg": 33.0, "target": 40, "top_s": 60, "top_fps": 40.0, "clean_s": 900})
        self.assertEqual(sm["why"], ["Гра не тримала ціль 40 FPS"])

    def test_next_run_only_planned(self):
        """Журнал рішень сесії (дії, вже зроблені в цій сесії) — не «наступний запуск»; GTT без запису — теж ні."""
        p = self.plugin()
        p.gtt_hit = True
        sm = p._last_game_sum({"fps_avg": 40.0, "target": 40, "held_pct": 96,
                               "decision": "частота GPU 1500 МГц — після гри знову авто"})
        self.assertEqual(sm["why"], ["Ціль 40 FPS трималась 96% часу"])
        p.arb = {"kind": "gfx", "why": "x"}
        self.assertIn("Наступний запуск — графіка нижче", p._last_game_sum({"fps_avg": 35.0, "target": 40})["why"])

    def test_own_limit_explained(self):
        sm = self.plugin()._last_game_sum({"fps_avg": None, "target": 40, "clean_s": 300, "limited_s": 280,
                                           "lim_cap": 30.0})
        self.assertEqual(sm["why"], ["Ліміт FPS (30) нижчий за ціль графіки 40 — гра впиралась у ліміт"])

    def test_held(self):
        sm = self.plugin()._last_game_sum({"fps_avg": 40.0, "target": 40, "held_pct": 96})
        self.assertEqual(sm["why"], ["Ціль 40 FPS трималась 96% часу"])

    def test_status_reads_saved_summary(self):
        p = self.plugin()
        with mock.patch.object(main, "_load_json_cached",
                               lambda path, d: {"games": {"7": {"sum": {"fps": 36.8, "why": []}}}}):
            self.assertEqual(p._last_game_card("7"), {"fps": 36.8, "why": []})
            self.assertIsNone(p._last_game_card("8"))
            self.assertIsNone(p._last_game_card(None))


# ------------------------------------------------------------------ рев'ю-2: власний ліміт нижче цілі (limited)

def _lim_last(lvl=1, p10=42.0, **kw):
    return dict({"level": lvl, "p10": p10, "capped": True, "target": 40, "src": "m1", "lim": True, "lim_s": 180,
                 "cap": 30.0, "cs": 0}, **kw)


class LimitedNoChange(unittest.TestCase):
    def test_low_gpu_estimate_does_not_lower(self):
        """MAKO ×2, база 30, GPU 80 %: прогноз 30 × 97 / 80 = 36,4 — графіка не знижується, без «недосяжна»."""
        for lvl, n in ((1, 4), (3, 4)):                             # і на останній сходинці
            e = {"level": lvl, "history": [{"level": 0, "p10": 49.5}], "last": _lim_last(lvl, p10=36.4)}
            new, note = AT.decide(e, 40, n)
            self.assertEqual(new, lvl)
            self.assertNotIn(lvl, e.get("failed", []))
            self.assertNotIn("converged", e)
            self.assertNotIn("недосяжна", note)

    def test_estimate_exactly_38_no_move(self):
        e = {"level": 1, "history": [], "last": _lim_last(p10=38.0)}     # раніше прогноз переводив 2/4 → 4/4
        self.assertEqual(AT.decide(e, 40, 4)[0], 1)
        self.assertNotIn(1, e.get("failed", []))

    def test_few_with_low_estimate_is_not_unreachable(self):
        """40 с чистої гри, прогноз 36 на останній сходинці — замало для «ціль недосяжна»."""
        e = {"level": 3, "history": [], "last": {"level": 3, "p10": 36.0, "capped": False, "target": 40, "src": "m1",
                                                 "m": 36.0, "held": 0.0, "cs": 40}}
        lvl, note = AT.decide(e, 40, 4)
        self.assertNotIn(3, e.get("failed", []))
        self.assertNotIn("converged", e)
        self.assertNotIn("недосяжна", note)

    def test_parked_after_repeats_not_endless(self):
        """30 запусків поспіль з власним лімітом 30 при цілі 40: після LIMITED_PARK — пауза, не нескінченний підбір;
        «тримає 40» не підтверджено (без converged / ok)."""
        e = {"level": 1, "history": [], "runs": 0}
        notes, active = [], 0
        for i in range(30):
            e["runs"] = i
            if "parked" not in e:                                    # на паузі плагін не міряє (підбір не активний)
                active += 1
                e["last"] = _lim_last()
            lvl, note = AT.decide(e, 40, 4)
            notes.append(note)
            self.assertEqual(lvl, 1)
            self.assertNotIn("converged", e)
            self.assertNotIn(1, e.get("ok", []))
        self.assertIn("на паузі", notes[AT.LIMITED_PARK - 1])
        self.assertLessEqual(active, 9)                              # 3 заміри, далі пауза на PARK_RUNS запусків
        self.assertNotIn(1, e.get("failed", []))
        e["parked"] = {"target": 40, "cap": 30.0, "t": 10 ** 10, "s": 29, "n": 1}
        tune = {"7:legion_go_s": dict(e, applied_level=1)}
        with mock.patch.object(C, "load_json", lambda path, d=None: tune):
            self.assertFalse(AT.tuning_now("7", {"id": "legion_go_s"}))   # обгортка: не крок підбору
        p = main.Plugin.__new__(main.Plugin)
        p.settings = dict(main.DEFAULT_SETTINGS)
        self.assertFalse(p._tuning_active(tune["7:legion_go_s"]))        # плагін: підбір не активний

    def test_park_ends_on_target_change_or_due(self):
        e = {"level": 1, "history": [], "runs": 0, "parked": {"target": 40, "cap": 30.0, "note": "пауза",
                                                               "t": 10 ** 10, "s": 0, "n": 1}}
        AT.decide(e, 30, 4)                                          # ціль змінилась — підбір знову
        self.assertNotIn("parked", e)
        e["parked"] = {"target": 40, "cap": 30.0, "note": "пауза", "t": 10 ** 10, "s": 0, "n": 1}
        e["runs"] = AT.PARK_RUNS
        AT.decide(e, 40, 4)                                          # контрольна перевірка за терміном
        self.assertNotIn("parked", e)

    def test_plugin_unparks_when_limit_no_longer_below(self):
        p = main.Plugin.__new__(main.Plugin)
        p.appid, p.settings = "7", dict(main.DEFAULT_SETTINGS)
        p.device = {"id": "legion_go_s"}
        p.sess_meas = [40.0] * 8 + [None] * 2
        p._tune_entry = lambda a=None: {"parked": {"target": 40}}
        got = {}

        def modify(appid, fn):
            e = {"parked": {"target": 40}, "limited_n": {"n": 3}}
            fn(e)
            got.update(e)
            return True
        p._modify_tune = modify
        p._run_io = lambda fn: fn()
        p._parked_session_end()
        self.assertNotIn("parked", got)
        self.assertNotIn("limited_n", got)


class ReviewTwoMedium(unittest.TestCase):
    def test_early_104_history_without_src_ignored_for_held(self):
        e = {"level": 1, "history": [{"level": 1, "p10": 45.0, "m": 45.0, "held": 0.0, "cs": 300}],
             "last": {"level": 1, "p10": 45.0, "capped": True, "target": 40, "src": "m1", "m": 40.0, "held": 1.0,
                      "cs": 120}}
        AT.decide(e, 40, 4)
        self.assertIn(1, e["ok"])

    def test_edge_count_reset_on_target_change(self):
        e = {"level": 1, "history": [], "edge_n": {"1": 2, "tg": 60}}
        e["last"] = {"level": 1, "p10": 45.0, "capped": True, "target": 40, "src": "m1", "m": 39.2, "held": 0.6,
                     "cs": 300}
        AT.decide(e, 40, 4)
        self.assertEqual(e["edge_n"], {"1": 1, "tg": 40})
        self.assertNotIn("converged", e)

    def test_exit_after_over_limit_then_windows(self):
        p = main.Plugin.__new__(main.Plugin)
        p.tuning, p.tm_over = True, [50.0] * 3                       # давнє вікно «вище ліміту»
        p.tm_pending, p.tm_saved_n, p.tm_saved_src = (39.0, 12), 10, "win"
        self.assertTrue(p._tm_exit_due())
        p.tm_saved_src = "over"
        self.assertFalse(p._tm_exit_due())

    def test_manual_mode_collects_session_fps(self):
        p = main.Plugin.__new__(main.Plugin)
        p.settings = dict(main.DEFAULT_SETTINGS, quality_target="40")
        p.device = {"id": "legion_go_s", "quality_target": 40, "tiers": [30, 40, 60], "max_hz": 120}
        p.base, p.phase, p.sess_meas = 40, "manual", []
        p._just_resumed = lambda now: False
        p._vrr = lambda: False
        p._qgame = lambda: None
        p.samples = [(100.0 + i, 40.0, 90.0) for i in range(11)]
        p._manual_meas(110.5)
        self.assertEqual(p.sess_meas, [40.0])


if __name__ == "__main__":
    unittest.main()


# ------------------------------------------------------------------ рев'ю-3: плавність відносно фактичного ліміту

class SmoothVsCap(unittest.TestCase):
    """MAKO ×2 з базою 30 при цілі графіки 40: рівний кадр 33,34 мс (≈29,99 FPS) — не «кадри нерівні»."""
    def plug(self, phase="locked", base=30, mult=2, vrr=False):
        p = object.__new__(main.Plugin)
        p.phase, p.base, p.mult = phase, base, mult
        p.device = {"max_hz": 120, "vrr": vrr}
        p._vrr = lambda: vrr
        return p

    def test_target_is_cap_when_limited(self):
        self.assertEqual(self.plug()._smooth_target(40), 30.0)

    def test_target_unchanged_without_lower_cap(self):
        self.assertEqual(self.plug(base=40)._smooth_target(40), 40)
        self.assertEqual(self.plug(phase="probe")._smooth_target(40), 40)

    def test_even_frames_on_cap_not_bad(self):
        st = {"secs": 300, "low1": 29.99, "low1_raw": 29.99, "stutters_min": 0.0, "events": 0, "avg": 30.0,
              "chunks": []}
        t = self.plug()._smooth_target(40)
        for strict in (False, True):
            self.assertNotEqual(C.smooth_verdict(st, t, strict=strict, min_secs=60, mako=True), "bad")
        # а відносно цілі 40 той самий кадр був би «нерівним» (саме це й ламало підбір)
        self.assertEqual(C.smooth_verdict(st, 40, strict=True, min_secs=60, mako=True), "bad")
