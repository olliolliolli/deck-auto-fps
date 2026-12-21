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

import _home  # noqa: E402,F401  тимчасова домашня тека — до імпорту модулів плагіна
import test_096 as T  # noqa: E402  заглушка decky, main, тимчасові файли (Base)

main, C, AT = T.main, T.C, T.AT
KEY, ROOT = T.KEY, T.ROOT
ADV = main.ADV


def quiet(*_a, **_k):
    return None


# ------------------------------------------------------------------ №1 виміряне ≠ прогноз

class MeasuredVerdict(unittest.TestCase):
    def entry(self, **last):
        return {"level": 1, "history": [{"level": 0, "p10": 49.5, "capped": True}],
                "last": dict({"level": 1, "p10": 45.0, "capped": True}, **last)}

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
        AT.decide(e, 40, 4)
        self.assertNotIn(1, e["ok"])                                 # «тримає» — лише з достатнім геймплеєм

    def test_legacy_entries_as_before(self):
        e = self.entry()                                             # запис до 1.0.4: без виміряного
        AT.decide(e, 40, 4)
        self.assertIn(1, e["ok"])
        self.assertNotIn("measured", e)

    def test_plugin_measured_from_clean_windows(self):
        p = main.Plugin.__new__(main.Plugin)
        p.tm_windows = [(40.0, 52.0, True, 40.0), (40.0, 51.0, True, 39.8), (33.0, 33.0, False, 33.0),
                        (36.0, 47.0, True, 36.5)]
        p.tm_good = list(p.tm_windows)
        m = p._tm_measured(40)
        self.assertEqual(m, {"m": 37.3, "m_med": 38.1, "held": 0.5, "cs": 40})
        p.tm_windows = []                                            # вікна скинуто (нова сходинка)
        self.assertIsNone(p._tm_measured(40))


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
        s = a.perf_summary(40, {"low1": 28.04, "stutters_min": 2.84})
        self.assertEqual(s["clean_s"], 50)                           # і від мережі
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
        a.add({"ac": True, "fps": 36.8, "temp": 80}, now=5)
        x = p._session_extra("7", a)
        self.assertRegex(x["plugin_version"], r"^\d+\.\d+\.\d+")
        self.assertEqual((x["res"], x["render"], x["power_top"], x["target"]), ("1440x900", "720x450", True, 40))
        self.assertEqual((x["fps_avg"], x["fps_low1"], x["clean_s"]), (36.8, 26.4, 5))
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
        self.assertIn("EPOCHREALTIME", body)

    @unittest.skipUnless(T.BASH_OK, "bash")
    def test_line_format(self):
        s = _wrapper()
        defs = s[s.index("_now_ms() {"):s.index("\n", s.index("_lms_line() {"))]
        script = defs + '\n_now_ms; LMS_T0=$_MS; LMS_MARK=$_MS; LMS=""; LMS_SUM=0\n' \
            '_lms_mark; sleep 0.05; _lms rules\nsleep 0.02\n_lms_mark; sleep 0.05; _lms tune\n_lms_line\n'
        out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=20).stdout.strip()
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
        p.mem_dropped_now, p.gtt_hit = False, False
        p._gtt = lambda: (7 * 2 ** 30, 8 * 2 ** 30)
        return p

    def test_not_held_on_max_power_and_next_run(self):
        p = self.plugin()
        p.mem_dropped_now = True
        rec = {"dur": 420, "fps_avg": 36.8, "target": 40, "fps_low1": 26.4, "held_pct": 62, "soc_w": 24.7,
               "gtt_peak": 0.925, "res": "1440x900", "render": "720x450", "power_top": True}
        sm = p._last_game_sum(rec, {"sys": 35.49})
        self.assertEqual(sm["why"], ["Гра не тримає ціль 40 навіть на максимальному живленні",
                                     "Наступний запуск — текстури нижче (відеопам'ять)"])
        self.assertEqual((sm["fps"], sm["target"], sm["sys_w"], sm["gtt_total_gb"]), (36.8, 40, 35.49, 8.0))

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


if __name__ == "__main__":
    unittest.main()
