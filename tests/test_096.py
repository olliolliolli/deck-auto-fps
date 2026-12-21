"""0.96: навчання й передбачення. Позначки з терміном і повторні перевірки (живлення, частота GPU, «не тягне» з
одного заміру, безпечний режим, підозри уроків), арбітр одного просідання, зсув після підбору графіки, передбачення
для нових ігор (приріст по рушію, старт з класу, пам'ять класу, прогноз GTT), перевірка дії mem_drop, телеметрія."""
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
import autofps_common as C  # noqa: E402
import autotune as AT  # noqa: E402
import engine_rules as ER  # noqa: E402
import ue_tweaks as UE  # noqa: E402

APP = "1895880"
KEY = APP + ":legion_go_s"
DAY = 86400
DEV = {"id": "legion_go_s", "start_level": 0, "res": [1920, 1200], "max_hz": 120, "vrr": True,
       "quality_target": 40, "tiers": [30, 40, 60, 120]}


class Base(unittest.TestCase):
    facts = {}

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = os.path.join(self.tmp, "cfg")
        self.cache = os.path.join(self.tmp, "cache")
        self.logs = os.path.join(self.cache, "logs")
        for x in (self.cfg, self.cache, self.logs):
            os.makedirs(x)
        facts = self.facts
        tf, gf, sf = (os.path.join(self.cfg, n) for n in ("tune.json", "games.json", "settings.json"))
        for p in (mock.patch.object(C, "HOME", os.path.join(self.tmp, "home")),
                  mock.patch.object(C, "CFG_DIR", self.cfg),
                  mock.patch.object(C, "CACHE_DIR", self.cache),
                  mock.patch.object(C, "TUNE_FILE", tf),
                  mock.patch.object(C, "GAMES_FILE", gf),
                  mock.patch.object(C, "SETTINGS_FILE", sf),
                  mock.patch.object(C, "GAME_SETTINGS_FILE", os.path.join(self.cfg, "game_settings.json")),
                  mock.patch.object(C, "game_facts", lambda a: dict(facts.get(str(a), {}))),
                  mock.patch.object(UE, "STATE_FILE", os.path.join(self.cfg, "ue_tweaks.json")),
                  mock.patch.object(main, "CFG_DIR", self.cfg),
                  mock.patch.object(main, "CACHE_DIR", self.cache),
                  mock.patch.object(main, "LOG_DIR", self.logs),
                  mock.patch.object(main, "TUNE_FILE", tf),
                  mock.patch.object(main, "GAMES_FILE", gf),
                  mock.patch.object(main, "SETTINGS_FILE", sf)):
            p.start()
            self.addCleanup(p.stop)

    def plugin(self, quiet="off"):
        p = main.Plugin()
        p.settings = dict(main.DEFAULT_SETTINGS, quiet=quiet, quality_target="40")
        p.events, p.loop, p.io = [], None, None
        p.device = {"id": "legion_go_s", "res": [1920, 1200], "quality_target": 40, "vrr": True, "max_hz": 120,
                    "tiers": [30, 40, 60, 120]}
        p.games = {}
        p.reader = main.LogReader()
        p._reset_game_state()
        p._game_name = lambda a: "Гра"
        p.appid, p.game_started, p.ac = APP, time.time() - 1800, False
        return p

    def tune(self):
        return C.load_json(C.TUNE_FILE, {})

    def put(self, entry, key=KEY):
        t = self.tune()
        t[key] = entry
        C.save_json(C.TUNE_FILE, t)

    def titles(self, p):
        return [e["title"] for e in p.events]

    def write(self, path, text, mode="w"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8"})) as f:
            f.write(text)
        return path


# ------------------------------------------------------------------ 1. позначки з терміном

class Marks(unittest.TestCase):
    def test_legacy_dated_now_and_due_by_sessions_or_days(self):
        now = 1_800_000_000
        g = {"gpu_starved": True}
        m = C.mark_get(g, "gpu_fail", now, sess=3)              # стара позначка без часу — «датована зараз»
        self.assertEqual((m["t"], m["n"], m["s"]), (now, 1, 3))
        self.assertFalse(C.mark_due(m, 12, now + DAY, 10, 14))
        self.assertTrue(C.mark_due(m, 13, now + DAY, 10, 14))  # 10 сесій
        self.assertTrue(C.mark_due(m, 4, now + 14 * DAY, 10, 14))  # або 14 днів

    def test_confirmations_stretch_interval(self):
        now = 1_800_000_000
        g = {}
        C.mark_hit(g, "x", now, 0)
        C.mark_hit(g, "x", now, 0)                             # друге підтвердження — інтервал ×2
        m = C.mark_get(g, "x", create=False)
        self.assertEqual(m["n"], 2)
        self.assertFalse(C.mark_due(m, 15, now, 10, 14))
        self.assertTrue(C.mark_due(m, 20, now, 10, 14))
        C.mark_clear(g, "x")
        self.assertNotIn("marks", g)


class FailedSuspicion(unittest.TestCase):
    def test_one_measurement_is_suspicion_two_confirm(self):
        e = {"level": 2, "history": [], "last": {"level": 2, "p10": 30.0}, "runs": 1}
        lvl, _ = AT.decide(e, 40, 12)
        self.assertEqual(e["failed"], [2])
        self.assertIn("2", e["failed_sus"])                      # один замір — підозра з терміном
        self.assertGreater(lvl, 2)
        e2 = {"level": 2, "history": [{"level": 2, "p10": 30.0}], "last": {"level": 2, "p10": 31.0}, "runs": 2}
        AT.decide(e2, 40, 12)
        self.assertEqual(e2["failed"], [2])
        self.assertNotIn("failed_sus", e2)                       # два заміри — підтверджено

    def test_suspicion_expires_after_runs_and_converged_rechecks(self):
        e = {"level": 3, "converged": True, "failed": [2], "ok": [3], "runs": 1,
             "history": [{"level": 2, "p10": 37.0}, {"level": 3, "p10": 41.0}]}
        AT.sus_update(e, e["history"])
        self.assertIn("2", e["failed_sus"])
        e["runs"] = 5
        self.assertEqual(AT.decide(dict(e), 40, 12)[0], 3)       # ще рано — лишаємось
        e["runs"] = 1 + AT.SUS_RUNS
        lvl, note = AT.decide(e, 40, 12)
        self.assertEqual(lvl, 2)                                 # перевіряємо сходинку вище знову (через замір)
        self.assertNotIn("converged", e)
        self.assertEqual(e["failed"], [])
        self.assertIn("Перевіряю знову", note)

    def test_recheck_never_above_player(self):
        e = {"level": 3, "converged": True, "failed": [2], "runs": 30,
             "failed_sus": {"2": {"t": 0, "n": 1, "s": 0}}}
        self.assertEqual(AT.decide(e, 40, 12, floor=3)[0], 3)    # 2 — вище за налаштування гравця

    def test_sus_remapped_with_ladder(self):
        old = [{"a": "3"}, {"a": "2"}, {"a": "1"}, {"a": "0"}]
        new = [{"a": "3"}, {"a": "1"}, {"a": "0"}]
        e = {"failed": [2], "failed_sus": {"2": {"t": 1, "n": 1, "s": 0}}, "history": [{"level": 2, "p10": 30}]}
        AT.ladder_remap(e, old, new)
        self.assertEqual(e["failed"], [1])
        self.assertEqual(list(e["failed_sus"]), ["1"])


class LessonSuspects(unittest.TestCase):
    def test_suspect_returns_to_retest_after_30_days(self):
        now = 1_800_000_000
        g = {"off": {"mako": {"t": now - 31 * DAY, "state": "suspect"},
                     "hlx": {"t": now - 31 * DAY, "state": "confirmed"},
                     "ll": {"state": "suspect"}},
             "watch": {"ue5_tweak": {"t": now - 40 * DAY}}}
        back = ER.expire_suspects(g, now)
        self.assertEqual(back, ["mako"])
        self.assertEqual(g["retest"], ["mako"])                  # по одному за запуск — як після падіння
        self.assertEqual(g["off"]["ll"]["t"], now)               # старий запис без часу — «датований зараз»
        self.assertNotIn("ue5_tweak", g["watch"])
        self.assertNotIn("hlx", g["retest"])                     # підтверджене — до зміни збірки

    def test_allowed_after_expiry(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(C, "CFG_DIR", tmp):
            C.save_json(ER.lessons_file(), {"games": {"7": {"off": {"mako": {"t": int(time.time()) - 40 * DAY,
                                                                             "state": "suspect", "why": "x"}}}},
                                            "classes": {}})
            self.assertFalse(ER.allowed("7", "mako")[0])
            ER.record_session("7", None, {}, [])                 # чистий запуск без MAKO — термін перевірено
            self.assertTrue(ER.allowed("7", "mako")[0])          # повернуто на перевірку


class GpuRetest(Base):
    def test_starved_returns_after_sessions(self):
        p = self.plugin()
        p.games[APP] = {"gpu_starved": True, "gpu": {"k": "auto"}, "sess_n": 4}
        self.assertFalse(p._gpu_fail_retest(p.games[APP], "auto"))      # перше читання — датовано зараз
        self.assertEqual(p.games[APP]["marks"]["gpu_fail"]["s"], 4)
        p.games[APP]["sess_n"] = 13
        self.assertFalse(p._gpu_fail_retest(p.games[APP], "auto"))
        p.games[APP]["sess_n"] = 14
        self.assertTrue(p._gpu_fail_retest(p.games[APP], "auto"))       # через 10 сесій — перевіряємо знову
        self.assertNotIn("gpu_starved", p.games[APP])
        self.assertNotIn("k", p.games[APP]["gpu"])

    def test_fail_returns_after_days(self):
        p = self.plugin()
        p.games[APP] = {"gpu_fail": 2, "marks": {"gpu_fail": {"t": int(time.time()) - 15 * DAY, "n": 1, "s": 0}}}
        self.assertTrue(p._gpu_fail_retest(p.games[APP], None))
        self.assertNotIn("gpu_fail", p.games[APP])


class _Pw:
    available = True
    levels = [{"profile": "a"}, {"profile": "b"}, {"profile": "c"}, {"profile": "d"}]

    def key(self, i):
        return f"k{i}"

    def label(self, i):
        return f"L{i}"

    def index_of(self, k):
        return int(str(k)[1:])


class PowerProbe(Base):
    def setup_power(self, p):
        p.pw = _Pw()
        p.ac, p.base, p.mult = False, 40, 1
        p.settings.update(auto_tdp="always", stable_mode=False, mode="40")
        p._vrr = lambda: False
        p._tdp_set = lambda i, why="": setattr(p, "tdp_cur", i)
        p._perf_window = lambda now, span=12.0: (True, 41.0, 95.0)

    def long_session(self, p, held=True):
        p.sess_win = [(41.0 if held else 35.0, 38.0, None)] * 70
        p.sess_gpu = [70.0] * 70
        p.session_drops = 0
        p._learn_session_end()
        p.tdp_rescued = False

    def test_probe_after_five_held_sessions_and_back_on_fail(self):
        p = self.plugin()
        self.setup_power(p)
        p.tdp_key = p._tdp_saved_key()
        p.games[APP] = {"tdp": {p.tdp_key: "k2"}}
        p.tdp_state, p.tdp_cur = "settled", 2
        for _ in range(4):
            self.long_session(p)
        self.assertFalse(p._probe_due(f"tdp:{p.tdp_key}"))
        self.long_session(p)
        self.assertTrue(p._probe_due(f"tdp:{p.tdp_key}"))
        p.tdp_state, p.tdp_cur = "off", None
        p._tdp_begin()
        self.assertEqual((p.tdp_state, p.tdp_cur, p.tdp_floor), ("descending", 2, 0))   # не нижче однієї сходинки
        self.assertTrue(p.tdp_probe)
        p.tdp_cur = 1                                            # спустились — і просідання
        self.assertTrue(p._tdp_rescue())
        self.assertEqual((p.tdp_state, p.tdp_cur), ("settled", 2))
        self.assertEqual(p.games[APP]["tdp"][p.tdp_key], "k2")
        m = p.games[APP]["marks"][f"tdp:{p.tdp_key}"]
        self.assertEqual((m["n"], m["ok"]), (2, 0))              # наступна проба рідше

    def test_no_probe_when_last_session_not_held(self):
        p = self.plugin()
        self.setup_power(p)
        p.tdp_key = p._tdp_saved_key()
        p.games[APP] = {"tdp": {p.tdp_key: "k2"}}
        p.tdp_state, p.tdp_cur = "settled", 2
        for _ in range(5):
            self.long_session(p)
        self.long_session(p, held=False)
        self.assertFalse(p._probe_due(f"tdp:{p.tdp_key}"))


class SafeModeProbe(Base):
    def test_probe_after_seven_days(self):
        p = self.plugin()
        old = self.write(os.path.join(self.cfg, "mode_111"), "safe\n")
        os.utime(old, (time.time() - 8 * DAY, time.time() - 8 * DAY))
        self.write(os.path.join(self.cfg, "mode_222"), "safe\n")              # 2 хв тому — ще ні
        p._safe_probe_tick(time.time())
        with open(old) as f:
            self.assertEqual(f.read().strip(), "full")
        self.assertTrue(os.path.isfile(os.path.join(self.cfg, "safeprobe_111")))
        with open(os.path.join(self.cfg, "mode_222")) as f:
            self.assertEqual(f.read().strip(), "safe")
        self.assertIn("AutoFPS: пробую звичайний режим", self.titles(p))
        p._safe_probe_tick(time.time())                          # раз на годину
        self.assertEqual(self.titles(p).count("AutoFPS: пробую звичайний режим"), 1)

    def test_wrapper_returns_to_safe_on_first_fast_exit(self):
        with open(os.path.join(ROOT, "defaults", "bin", "autofps"), encoding="utf-8") as f:
            s = f.read()
        self.assertIn('SAFE_PROBE="$CFG/safeprobe_$APPID"', s)
        self.assertIn("FAST_N=3", s)


# ------------------------------------------------------------------ 2. арбітр одного просідання

class Arbiter(Base):
    def setup(self, p, tuning=False, changed=False, gfx_can=True):
        p.tuning, p.tune_changed, p.quiet_gfx_can = tuning, changed, gfx_can
        p.base, p.mult, p.sfg, p.phase = 40, 1, 0, "locked"
        self.locks = []
        p._lock = lambda base, mult, now, why, detail="", save=True: self.locks.append((base, save))
        self.put({"applied_level": 3, "level": 3, "steps": 12, "converged": True, "engine": "unreal",
                  "history": [{"level": 3, "p10": 41.0}], "ok": [3], "failed": [2]})

    def test_tuning_drop_is_session_only(self):
        p = self.plugin()
        self.setup(p, tuning=True)
        p._step_down(time.time(), 33.0)
        self.assertEqual(self.locks, [(30, False)])
        self.assertNotIn("drop_pending", p.games.get(APP, {}))
        self.assertIn("лише на цю сесію", p._arb_text())

    def test_unverified_graphics_no_limit_saved(self):
        p = self.plugin()
        self.setup(p, changed=True)
        p.games[APP] = {"drop_pending": {"base": 30, "session": 1, "seq": 0}, "drop_seq": 0, "base": 40}
        p._step_down(time.time(), 33.0)
        self.assertEqual(self.locks, [(30, False)])              # графіку щойно змінено — ліміт не зберігаємо
        self.assertIsNone(p.arb)

    def test_one_drop_one_next_launch_change_graphics(self):
        p = self.plugin()
        self.setup(p)
        p.games[APP] = {"drop_pending": {"base": 30, "session": 1, "seq": 0, "p10": 34.0}, "drop_seq": 0, "base": 40}
        p._step_down(time.time(), 33.0)
        self.assertEqual(self.locks, [(30, False)])              # ліміт — лише на сесію
        self.assertEqual(p.arb["kind"], "gfx")                   # з наступного запуску — графіка
        e = self.tune()[KEY]
        self.assertNotIn("converged", e)
        self.assertEqual(e["last"]["level"], 3)
        self.assertEqual(e["last"]["p10"], 33.0)
        self.assertEqual([(h["level"], h["p10"]) for h in e["history"]], [(3, 34.0)])   # обидві сесії, без старого 41
        self.assertNotIn("drop_pending", p.games[APP])
        # та сама сесія: тихий режим уже нічого «з наступного запуску» не додасть
        self.assertFalse(p._arb_claim("limit", "x"))
        lvl, _ = AT.decide(e, 40, 12)
        self.assertGreater(lvl, 3)

    def test_graphics_at_minimum_limit_saved(self):
        p = self.plugin()
        self.setup(p, gfx_can=False)
        p.games[APP] = {"drop_pending": {"base": 30, "session": 1, "seq": 0}, "drop_seq": 0, "base": 40}
        p._step_down(time.time(), 33.0)
        self.assertEqual(self.locks, [(30, True)])
        self.assertEqual(p.arb["kind"], "limit")
        p.settings["quiet"] = "max_quiet"
        p.hung, p.live_tm_s = False, 600.0
        self.assertFalse(p._quiet_next_ok())                     # 1440×900 / графіка — уже ні: одна зміна

    def test_tuning_probe_lower_level_not_saved(self):
        p = self.plugin()
        p.tuning = True
        p.games[APP] = {"base": 60, "mult": 1, "device": "legion_go_s"}
        self.assertFalse(p._arb_save_probe(40))
        self.assertTrue(p._arb_save_probe(60))
        p.tuning = False
        self.assertTrue(p._arb_save_probe(40))

    def test_decision_in_session_record(self):
        p = self.plugin()
        p._arb_note("ліміт 30 FPS лише на цю сесію — графіку ще підбирають")
        h = p._session_health()
        self.assertIn("лише на цю сесію", h["decision"])
        self.assertIn("gpu_mhz", h)


# ------------------------------------------------------------------ 3. зсув після підбору

class Drift(Base):
    def entry(self, **kw):
        e = {"applied_level": 3, "level": 3, "steps": 12, "converged": True, "engine": "unreal", "user_level": 0,
             "history": [{"level": 2, "p10": 37.0}, {"level": 3, "p10": 42.0}], "ok": [3], "failed": [2],
             "target": 40}
        e.update(kw)
        self.put(e)

    def session(self, p, fps):
        p.sess_est = [fps] * 60                                  # 10 хв чистої гри
        p.sess_win = [(fps, fps, None)] * 60
        p._learn_session_end()

    def test_two_weak_sessions_reopen(self):
        p = self.plugin()
        self.entry()
        self.session(p, 33.0)
        e = self.tune()[KEY]
        self.assertTrue(e["converged"])                          # одна — ні
        self.assertEqual(e["drift"]["lo"], 1)
        self.session(p, 34.0)
        e = self.tune()[KEY]
        self.assertNotIn("converged", e)
        self.assertEqual(e["last"]["level"], 3)
        self.assertEqual([h["level"] for h in e["history"]], [3])  # заміри цієї й кращих сходинок застаріли
        lvl, _ = AT.decide(e, 40, 12)
        self.assertGreater(lvl, 3)
        self.assertIn("AutoFPS: графіку підберу знову", self.titles(p))

    def test_weak_then_normal_resets(self):
        p = self.plugin()
        self.entry()
        self.session(p, 33.0)
        self.session(p, 40.0)
        self.session(p, 33.0)
        e = self.tune()[KEY]
        self.assertTrue(e["converged"])
        self.assertEqual(e["drift"]["lo"], 1)

    def test_hung_session_not_counted(self):
        p = self.plugin()
        self.entry(drift={"lo": 1, "pts": [33.0], "t": 1})
        p.hang_seen = True
        p.freeze_severe = True       # 1.0.4: не рахується лише серйозне зависання (стартове / тимчасове — test_104_freeze)
        self.session(p, 33.0)
        self.assertTrue(self.tune()[KEY]["converged"])

    def test_two_strong_sessions_probe_up_not_above_player(self):
        p = self.plugin()
        self.entry()
        self.session(p, 52.0)
        self.session(p, 51.0)
        e = self.tune()[KEY]
        self.assertEqual(e["level"], 2)
        self.assertNotIn(2, e["failed"])
        self.assertNotIn("converged", e)
        self.assertEqual(AT.decide(e, 40, 12)[0], 2)             # вимірюю сходинку вище
        p2 = self.plugin()
        self.entry(user_level=3)                                 # уже на налаштуваннях гравця — вище ні
        self.session(p2, 52.0)
        self.session(p2, 52.0)
        self.assertEqual(self.tune()[KEY]["level"], 3)

    def test_at_minimum_no_reopen(self):
        p = self.plugin()
        self.entry(applied_level=11, level=11)
        self.session(p, 30.0)
        self.session(p, 30.0)
        self.assertTrue(self.tune()[KEY]["converged"])


# ------------------------------------------------------------------ 4. передбачення для нових ігор

def hist(gain, levels=(0, 3, 6), base=30.0):
    return [{"level": lv, "p10": round(base * gain ** lv, 2)} for lv in levels]


class EngineGain(unittest.TestCase):
    def test_median_of_engine_games(self):
        tune = {"1:legion_go_s": {"engine": "unreal", "history": hist(1.10)},
                "2:legion_go_s": {"engine": "unreal", "history": hist(1.14)},
                "3:legion_go_s": {"engine": "unreal", "history": hist(1.12)},
                "4:legion_go_s": {"engine": "unity", "history": hist(1.30)},
                "5:steam_deck": {"engine": "unreal", "history": hist(1.30)}}
        self.assertAlmostEqual(AT.engine_gain(tune, "unreal", "legion_go_s"), 0.12, places=2)

    def test_fallback_and_bounds(self):
        one = {"1:legion_go_s": {"engine": "unreal", "history": hist(1.10)}}
        self.assertIsNone(AT.engine_gain(one, "unreal", "legion_go_s"))
        steep = {"1:legion_go_s": {"engine": "unreal", "history": hist(1.5)},
                 "2:legion_go_s": {"engine": "unreal", "history": hist(1.6)}}
        self.assertEqual(AT.engine_gain(steep, "unreal", "legion_go_s"), AT.ENGINE_GAIN_MAX)
        self.assertAlmostEqual(AT._gain([], None), 1 + AT.STEP_GAIN)
        self.assertAlmostEqual(AT._gain([{"level": 2, "p10": 30}], 0.15), 1.15)

    def test_incompatible_conditions_ignored(self):
        h = hist(1.10)
        for x in h:
            x["c"] = {"res": "900p", "mult": 1, "quiet": "max_quiet"}
        tune = {"1:legion_go_s": {"engine": "unreal", "history": h},
                "2:legion_go_s": {"engine": "unreal", "history": [dict(x) for x in h]}}
        self.assertIsNone(AT.engine_gain(tune, "unreal", "legion_go_s", cond={"res": "native"}))
        self.assertIsNotNone(AT.engine_gain(tune, "unreal", "legion_go_s", cond={"res": "900p"}))

    def test_prediction_uses_engine_gain(self):
        one = [{"level": 0, "p10": 30.0}]
        self.assertLess(AT.predict_level(one, 40, 12, 0, 0.20), AT.predict_level(one, 40, 12, 0))


class ClassStart(unittest.TestCase):
    def test_class_median_with_target_correction(self):
        tune = {"1:legion_go_s": {"converged": True, "steps": 12, "level": 6, "target": 40, "scope": "unreal:5.4"},
                "2:legion_go_s": {"converged": True, "steps": 12, "level": 4, "target": 40, "scope": "unreal:5.4"},
                "3:legion_go_s": {"converged": True, "steps": 12, "level": 11, "target": 40, "scope": "unreal:4.27"},
                "4:legion_go_s": {"level": 9, "steps": 12, "scope": "unreal:5.4"}}             # не підібрано
        self.assertEqual(AT.class_start(tune, "unreal:5.4", "unreal", "legion_go_s", 40, 12), 5)
        self.assertEqual(AT.class_start(tune, "unreal:5.4", "unreal", "legion_go_s", 30, 12), 2)  # ціль нижча
        self.assertEqual(AT.class_start(tune, "unreal:5.4", "unreal", "legion_go_s", 60, 12), 5)  # не нижче половини
        self.assertIsNone(AT.class_start(tune, "unreal:4.27", "unreal", "legion_go_s", 40, 12))   # одна гра — мало

    def test_old_entries_by_engine(self):
        tune = {"1:legion_go_s": {"converged": True, "steps": 8, "level": 2, "target": 40, "engine": "re_engine"},
                "2:legion_go_s": {"converged": True, "steps": 8, "level": 4, "target": 40, "engine": "re_engine"}}
        self.assertEqual(AT.class_start(tune, "re_engine", "re_engine", "legion_go_s", 40, 8), 3)


class NewGameRun(Base):
    facts = {"5008520": {"e": "Unreal Engine 5", "dx": ["12"]}}

    def ue_game(self, name="Exodus", sg=None):
        install = os.path.join(self.tmp, "lib", "steamapps", "common", name)
        self.write(os.path.join(install, name, "Binaries", "Win64", f"{name}-Win64-Shipping.exe"),
                   b"MZ++UE5+Release-5.4", "wb")
        compat = os.path.join(self.tmp, "compat")
        gus = os.path.join(AT.user_root(compat), "AppData", "Local", name, "Saved", "Config", "Windows",
                           "GameUserSettings.ini")
        self.write(gus, "[ScalabilityGroups]\n" + "".join(f"{k}={v}\n" for k, v in (sg or {}).items()))
        return install, compat

    def run_at(self, install, compat, appid="5008520"):
        with mock.patch.object(AT, "find_install", lambda a: install), \
                mock.patch.object(AT, "find_compat", lambda a: compat), \
                mock.patch.object(C, "external_display", lambda *a: False):
            AT.run(appid, [], device=dict(DEV), log=lambda *a: None)
        return self.tune()[f"{appid}:legion_go_s"]

    def others(self, gtt=False):
        t = {"11:legion_go_s": {"converged": True, "steps": 12, "level": 7, "target": 40, "scope": "unreal:5.4",
                                "engine": "unreal"},
             "12:legion_go_s": {"converged": True, "steps": 12, "level": 9, "target": 40, "scope": "unreal:5.4",
                                "engine": "unreal"}}
        C.save_json(C.TUNE_FILE, t)
        if gtt:
            C.save_json(os.path.join(self.cfg, "gtt_hits.json"), {"12": [int(time.time())]})

    def test_new_game_starts_from_class_and_memory(self):
        self.others(gtt=True)
        install, compat = self.ue_game(sg={k: "3" for k in AT.UE_KEYS})
        e = self.run_at(install, compat)
        self.assertEqual(e["scope"], "unreal:5.4")
        self.assertEqual(e["level"], 5)                          # медіана 8 → не нижче половини драбини
        self.assertGreaterEqual(e["level"], e["user_level"])     # не вище налаштувань гравця
        self.assertIn("так підібрано іграм класу", e["decision_note"])
        self.assertEqual(e["mem_drop"], 1)
        self.assertIn("Стартую з текстурами на рівень нижче: ігри рушія unreal:5.4 вичерпували відеопам'ять",
                      e["decision_note"])
        self.assertNotIn("mem_noop", e)

    def test_no_class_data_starts_from_player(self):
        install, compat = self.ue_game(sg={k: "3" for k in AT.UE_KEYS})
        e = self.run_at(install, compat)
        self.assertEqual(e["level"], e["user_level"])
        self.assertFalse(e.get("mem_drop"))

    def test_mem_noop_honest(self):
        install, compat = self.ue_game(sg={k: "0" for k in AT.UE_KEYS})      # текстури вже мінімальні
        self.run_at(install, compat)
        t = self.tune()
        t["5008520:legion_go_s"]["mem_drop"] = 1
        C.save_json(C.TUNE_FILE, t)
        e = self.run_at(install, compat)
        self.assertTrue(e["mem_noop"])
        p = self.plugin()
        p._gtt_mark("5008520", int(7.5 * 2**30), 8 * 2**30)
        body = p.events[-1]["body"]
        self.assertNotIn("текстури нижче", body)
        self.assertIn("немає", body)


class MemRender(unittest.TestCase):
    def test_one_step_lower_and_quiet_floor(self):
        v, note = AT.mem_render({"sg.ResolutionQuality": "100", "sg.TextureQuality": "2"}, 1)
        self.assertEqual(v["sg.ResolutionQuality"], "85")
        self.assertIn("масштаб рендеру", note)
        v, note = AT.mem_render({"sg.ResolutionQuality": "85"}, 1, {"quiet_res": True, "res": [1440, 900]})
        self.assertEqual((v["sg.ResolutionQuality"], note), ("85", ""))     # 720p — нижче не можна
        self.assertEqual(AT.mem_render({"x": "1"}, 1), ({"x": "1"}, ""))


class GttForecast(Base):
    def test_eta(self):
        h = [(t, 0.80 + 0.001 * t) for t in range(0, 60, 2)]
        self.assertAlmostEqual(main.Plugin._gtt_eta(h), (0.98 - h[-1][1]) / 0.001, delta=1)
        self.assertIsNone(main.Plugin._gtt_eta([(t, 0.85) for t in range(0, 60, 2)]))

    def play(self, p, fracs, t0, phase=lambda i: "locked"):
        """GTT по тіках раз на 2 с; чиста гра — справжній _gtt_clean (фаза, ≥ 10 кадрів у вікні 12 с)."""
        total = 8 * 2**30
        p.base = 40
        for i, f in enumerate(fracs):
            now = t0 + 2 * i
            p.phase = phase(i)
            p.samples = [(now - k * 0.5, 40.0 + (k % 3), 95.0) for k in range(20)]
            p._gtt = lambda f=f: (int(f * total), total)
            p._gtt_tick(now)

    def test_early_warning_once_only_toast(self):
        p = self.plugin()
        self.put({"applied_level": 0, "level": 0, "steps": 12, "engine": "unreal"})
        self.play(p, [0.70 + 0.0025 * i for i in range(70)], time.time())   # +0,25 %/2 с ≈ 7,5 %/хв
        self.assertEqual(self.titles(p).count("AutoFPS: відеопам'ять заповнюється — збережись"), 1)
        self.assertFalse(p.gtt_hit)                              # прогноз лише попереджає
        self.assertEqual(C.load_json(os.path.join(self.cfg, "gtt_hits.json"), {}), {})
        self.assertFalse(self.tune()[KEY].get("mem_drop"))

    def test_loading_jump_then_plateau_no_mark(self):
        p = self.plugin()
        self.put({"applied_level": 0, "level": 0, "steps": 12, "engine": "unreal"})
        fr = [0.80 + 0.006 * i for i in range(11)] + [0.86] * 60          # 0.80 → 0.86 за 20 с, далі плато
        self.play(p, fr, time.time(), phase=lambda i: "warmup" if i < 11 else "locked")
        self.assertEqual(p.events, [])
        self.assertFalse(p.gtt_hit)
        self.assertEqual(C.load_json(os.path.join(self.cfg, "gtt_hits.json"), {}), {})
        self.assertFalse(self.tune()[KEY].get("mem_drop"))

    def test_short_clean_window_no_warning(self):
        p = self.plugin()
        self.play(p, [0.80 + 0.006 * i for i in range(15)], time.time())   # < 45 с чистої гри
        self.assertEqual(p.events, [])

    def test_real_90_still_marks(self):
        p = self.plugin()
        self.put({"applied_level": 0, "level": 0, "steps": 12, "engine": "unreal"})
        self.play(p, [0.91], time.time())
        self.assertTrue(p.gtt_hit)
        self.assertEqual(self.tune()[KEY]["mem_drop"], 1)

    def test_slow_growth_no_warning(self):
        p = self.plugin()
        self.play(p, [0.82 + 0.00005 * i for i in range(40)], time.time())
        self.assertEqual(p.events, [])


# ------------------------------------------------------------------ 5. перевірка дії mem_drop

class MemEffect(Base):
    def entry(self, **kw):
        e = {"applied_level": 0, "level": 0, "steps": 12, "engine": "unreal", "mem_drop": 1,
             "mem_check": {"drop": 1, "peak": 0.93, "t": int(time.time()) - 3 * DAY},
             "ladder_vals": {"k": ["sg.ResolutionQuality", "sg.TextureQuality"], "v": [["100", "2"], ["85", "1"]]}}
        e.update(kw)
        self.put(e)

    def test_ineffective_then_900p_in_quiet(self):
        p = self.plugin("max_quiet")
        p.quiet_steam = set()
        self.entry(mem_noop=True)
        p.gtt_peak = 0.92
        p._mem_effect_end()
        e = self.tune()[KEY]
        self.assertTrue(e["mem_ineffective"]["noop"])
        self.assertEqual(e["mem_ineffective"]["step"], "res")
        self.assertEqual(p.games[APP]["quiet_res"], "1440x900")
        self.assertEqual(p.arb["kind"], "res")
        body = [x["body"] for x in p.events if x["title"] == "AutoFPS: відеопам'ять"][0]
        self.assertIn("немає налаштувань текстур", body)
        self.assertIn("1440×900", body)

    def test_ineffective_render_scale_without_quiet(self):
        p = self.plugin("off")
        self.entry()
        p.gtt_peak = 0.95
        p._mem_effect_end()
        e = self.tune()[KEY]
        self.assertEqual((e["mem_ineffective"]["step"], e["mem_render"]), ("render", 1))
        self.assertIn("Текстури нижче не зменшили", p.events[-1]["body"])

    def test_render_at_900p_floor_is_advice(self):
        p = self.plugin("quiet")
        p.quiet_res_on = True
        p.games[APP] = {"quiet_res": "1440x900"}                 # 900p уже стоїть — 1440×900 не крок
        self.entry(ladder_vals={"k": ["sg.ResolutionQuality"], "v": [["80"]]})   # 720p — нижче нікуди
        p.gtt_peak = 0.95
        p._mem_effect_end()
        e = self.tune()[KEY]
        self.assertEqual(e["mem_ineffective"]["step"], "advice")
        self.assertNotIn("mem_render", e)
        self.assertNotIn("З наступного запуску масштаб", p.events[-1]["body"])

    def test_res_step_single_toast(self):
        p = self.plugin("max_quiet")
        p.quiet_steam = set()
        self.entry()
        p.gtt_peak = 0.93
        p._mem_effect_end()
        self.assertEqual(len(p.events), 1)

    def test_effective_drop(self):
        p = self.plugin("off")
        self.entry()
        p.gtt_peak = 0.80
        p._mem_effect_end()
        e = self.tune()[KEY]
        self.assertNotIn("mem_ineffective", e)
        self.assertNotIn("mem_check", e)

    def test_new_drop_remembers_peak(self):
        p = self.plugin("off")
        self.entry(mem_check=None)
        p.gtt_peak, p.gtt_hit = 0.91, True
        p.mem_next = True              # 1.0.6: перевірка дії — лише коли знижку справді записано
        p._mem_effect_end()
        self.assertEqual(self.tune()[KEY]["mem_check"]["peak"], 0.91)


# ------------------------------------------------------------------ 6. телеметрія

class GpuTelemetry(Base):
    def test_clock_drop_60s(self):
        p = self.plugin()
        now = time.time()
        p.gpu_clk_hist = [(now - 50, 2700), (now - 30, 2650), (now - 5, 2100), (now - 2, 2000)]
        t = p._gpu_clk_telemetry(now)
        self.assertEqual((t["gpu_mhz"], t["gpu_drop60"]), (2050, 650))
        self.assertEqual(p._session_health()["gpu_drop60_max"], 650)


# ------------------------------------------------------------------ рев'ю 0.96

BASH_OK = shutil.which("bash") and (sys.platform != "win32" or os.environ.get("AUTOFPS_BASH_TESTS"))


class ReviewProbe(PowerProbe):
    def ready(self, p, key_base=40):
        """Проба живлення «на часі» для рівня key_base FPS."""
        self.setup_power(p)
        p.base = key_base
        k = p._tdp_saved_key()
        p.games[APP] = {"tdp": {k: "k2"}, "marks": {f"tdp:{k}": {"t": 1, "n": 1, "s": 0, "ok": 5, "last_ok": True}}}
        return k

    def test_key_change_mid_session_no_probe(self):
        p = self.plugin()
        k30 = self.ready(p, 30)
        p.games[APP]["tdp"][k30.replace(":30", ":40")] = "k3"
        p.base = 40
        p._tdp_begin()                                           # перший ключ сесії — 40 FPS (проба не на часі)
        self.assertEqual(p.tdp_state, "settled")
        p.base, p.session_drops = 30, 1                          # _step_down → _lock → _tdp_begin з ключем 30
        p.tdp_state = "off"
        p._tdp_begin()
        self.assertEqual(p.tdp_state, "settled")
        self.assertFalse(p.sess_probe)
        p.session_drops = 0                                      # і без зниження: ключ змінився — ні
        p.tdp_state = "off"
        p._tdp_begin()
        self.assertEqual(p.tdp_state, "settled")

    def test_one_probe_per_session(self):
        p = self.plugin()
        self.ready(p)
        p._tdp_begin()
        self.assertEqual(p.tdp_state, "descending")
        p.tdp_state, p.tdp_probe = "off", None
        p.games[APP]["marks"][f"tdp:{p.tdp_key}"].update(ok=5, last_ok=True)
        p._tdp_begin()
        self.assertEqual(p.tdp_state, "settled")

    def test_probe_fail_low_gpu_returns_power_no_drop_pending(self):
        p = self.plugin()
        self.ready(p)
        p._tdp_begin()
        p.tdp_cur = 1
        p._perf_window = lambda now, span=12.0: (True, 30.0, 60.0)      # GPU 60 % — раніше rescue відмовляв
        self.assertTrue(p._tdp_rescue())
        self.assertEqual((p.tdp_cur, p.tdp_state, p.tdp_probe), (2, "settled", None))
        p.tdp_state, p.tdp_probe = "descending", "tdp:x"         # просідання посеред активної проби
        locks = []
        p._lock = lambda base, mult, now, why, detail="", save=True: locks.append((base, save))
        p.sfg, p.phase = 0, "locked"
        p._step_down(time.time(), 30.0)
        self.assertEqual(locks, [(30, False)])
        self.assertNotIn("drop_pending", p.games[APP])
        self.assertIn("пробний спуск", p._arb_text())

    def test_probe_cancelled_when_hot(self):
        p = self.plugin()
        self.ready(p)
        p._tdp_begin()
        p.tdp_cur, p.hot = 1, True
        self.assertFalse(p._tdp_rescue())
        self.assertIsNone(p.tdp_probe)
        self.assertEqual(p.games[APP]["marks"][f"tdp:{p.tdp_key}"]["n"], 2)


class ReviewDrift(Drift):
    def test_session_with_arbiter_change_not_counted(self):
        p = self.plugin()
        self.entry(drift={"lo": 1, "pts": [33.0], "t": 1})
        p.arb = {"kind": "res", "why": "x"}
        self.session(p, 33.0)
        e = self.tune()[KEY]
        self.assertTrue(e["converged"])
        self.assertEqual(e["drift"]["lo"], 1)

    def test_session_with_drop_not_counted(self):
        p = self.plugin()
        self.entry(drift={"lo": 1, "pts": [33.0], "t": 1})
        p.session_drops = 1
        self.session(p, 33.0)
        self.assertTrue(self.tune()[KEY]["converged"])

    def test_max_quiet_margin_goes_to_power_first(self):
        p = self.plugin("max_quiet")
        p.tdp_cur = 2
        p._tdp_down = lambda i: 1                                # живлення ще можна тихіше
        self.entry()
        self.session(p, 52.0)
        self.session(p, 52.0)
        self.assertEqual(self.tune()[KEY]["level"], 3)
        p._tdp_down = lambda i: None                             # уже найнижча сходинка — графіка вгору
        self.session(p, 52.0)
        self.session(p, 52.0)
        self.assertEqual(self.tune()[KEY]["level"], 2)


class ReviewGpuRetest(Base):
    def test_retest_failure_stretches_interval(self):
        p = self.plugin()
        g = p.games[APP] = {"gpu_fail": 2, "sess_n": 0}
        p._gpu_fail_retest(g, None)                              # датовано зараз, s=0
        g["sess_n"] = 10
        self.assertTrue(p._gpu_fail_retest(g, None))             # перша перевірка — через 10 сесій
        g["gpu_fail"] = 2
        C.mark_hit(g, "gpu_fail", sess=10)                       # перевірка не вдалась — n=2
        g["sess_n"] = 29
        self.assertFalse(p._gpu_fail_retest(g, None))
        g["sess_n"] = 30
        self.assertTrue(p._gpu_fail_retest(g, None))             # ×2 — 20 сесій
        g["gpu_fail"] = 2
        C.mark_hit(g, "gpu_fail", sess=30)                       # n=3
        g["sess_n"] = 59
        self.assertFalse(p._gpu_fail_retest(g, None))
        g["sess_n"] = 60
        self.assertTrue(p._gpu_fail_retest(g, None))             # ×3 — 30 сесій
        self.assertEqual(g["marks"]["gpu_fail"]["n"], 3)

    def test_retest_success_clears_mark(self):
        p = self.plugin()
        g = p.games[APP] = {"marks": {"gpu_fail": {"t": 1, "n": 2, "s": 0}}}
        C.mark_clear(g, "gpu_fail")                              # як у _gpu_tick, коли фіксована частота тримає
        self.assertFalse(p._gpu_fail_retest(g, 2000))


class ReviewClass(NewGameRun):
    def test_first_run_without_settings_not_above_first_guess(self):
        t = {"11:legion_go_s": {"converged": True, "steps": 12, "level": 1, "target": 40, "scope": "unreal:5.4"},
             "12:legion_go_s": {"converged": True, "steps": 12, "level": 0, "target": 40, "scope": "unreal:5.4"}}
        C.save_json(C.TUNE_FILE, t)
        install, compat = self.ue_game(sg={})                    # налаштувань гравця ще немає
        e = self.run_at(install, compat)
        self.assertIsNone(AT.nearest_level({}, [{"a": 1}]))
        self.assertGreaterEqual(e["level"], AT.first_guess(40, DEV, e["steps"]))

    def test_class_mem_needs_scope_match(self):
        tune = {"1:legion_go_s": {"engine": "unreal", "gtt_hit": 1},                       # старий запис без scope
                "2:legion_go_s": {"engine": "unreal", "scope": "unreal:5.4", "gtt_hit": 1}}
        self.assertEqual(AT.class_mem(tune, "9", "unreal:4.27", "unreal", "legion_go_s"), "")
        self.assertEqual(AT.class_mem(tune, "9", "unreal:5.4", "unreal", "legion_go_s"), "2")


class ReviewMisc(Base):
    def test_quiet_fail_level_not_rechecked(self):
        e = {"level": 3, "converged": True, "failed": [2], "quiet_fail": [2], "runs": 30,
             "failed_sus": {"2": {"t": 0, "n": 1, "s": 0}}}
        self.assertEqual(AT.decide(e, 40, 12, quiet=True)[0], 3)

    def test_keep_preserves_drop_pending(self):
        p = self.plugin("max_quiet")
        p.tuning, p.tune_changed, p.base, p.mult, p.sfg = False, False, 40, 1, 0
        p.pw, p.tdp_cur = _Pw(), 2
        p._lock = lambda *a, **k: None
        p._quiet_can_lower = lambda: True
        p.games[APP + "@max_quiet"] = {"drop_pending": {"base": 30, "session": 1, "seq": 2}, "drop_seq": 2}
        p._step_down(time.time(), 33.0)                          # замало чистої гри — зміну відкладено
        g = p.games[APP + "@max_quiet"]
        self.assertEqual(g["drop_pending"]["seq"], 3)
        g["drop_seq"] = 3                                        # _level_session_end у кінці сесії
        p.session_drops, p.game_started = 0, time.time()
        p.hung, p.live_tm_s = False, 600.0
        p._quiet_res_ok = lambda: False
        p.quiet_gfx_can = False
        p._tune_entry = lambda appid=None: {"steps": 12, "level": 3, "applied_level": 3}
        p._modify_tune = lambda appid, fn: True
        p._step_down(time.time(), 33.0)                          # наступна сесія — підтвердження діє
        self.assertNotIn("drop_pending", g)

    def test_retest_queue_merged(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(C, "CFG_DIR", tmp):
            old = int(time.time()) - 40 * DAY
            C.save_json(ER.lessons_file(), {"games": {"7": {"off": {"intro_skip": {"t": old, "state": "suspect"}},
                                                            "clean": [{"t": 1, "vars": {}}]}}, "classes": {}})
            ER.record_session("7", None, {"mako": 1, "hlx": 1}, ["fast_exit"])
            g = ER._lessons()["games"]["7"]
            self.assertIn("intro_skip", g["retest"])             # прострочена підозра не загубилась
            self.assertIn("mako", g["retest"])


class ReviewSafeMode(Base):
    def old_mode(self, appid, days):
        fn = self.write(os.path.join(self.cfg, f"mode_{appid}"), "safe\n")
        os.utime(fn, (time.time() - days * DAY, time.time() - days * DAY))
        return fn

    def test_skip_while_game_running(self):
        p = self.plugin()
        self.old_mode("111", 8)
        cur = self.write(os.path.join(self.cache, "current.json"), "{}")
        with mock.patch.object(main, "CURRENT_FILE", cur):
            p._safe_probe_tick(time.time())
        self.assertFalse(os.path.isfile(os.path.join(self.cfg, "safeprobe_111")))

    def test_one_game_at_a_time_one_toast(self):
        p = self.plugin()
        self.old_mode("111", 9)
        self.old_mode("222", 20)
        with mock.patch.object(main, "CURRENT_FILE", os.path.join(self.cache, "none.json")):
            p._safe_probe_tick(time.time())
            self.assertTrue(os.path.isfile(os.path.join(self.cfg, "safeprobe_222")))   # найдавніша
            self.assertFalse(os.path.isfile(os.path.join(self.cfg, "safeprobe_111")))
            self.assertEqual(len(p.events), 1)
            p.safe_probe_t = 0
            p._safe_probe_tick(time.time())                      # проба 222 ще не завершена — 111 чекає
            self.assertFalse(os.path.isfile(os.path.join(self.cfg, "safeprobe_111")))

    def test_failed_probes_back_off(self):
        p = self.plugin()
        self.old_mode("111", 10)
        self.write(os.path.join(self.cfg, "safeprobe_fail_111"), "1\n")       # одна невдача — 14 днів
        with mock.patch.object(main, "CURRENT_FILE", os.path.join(self.cache, "none.json")):
            p._safe_probe_tick(time.time())
            self.assertFalse(os.path.isfile(os.path.join(self.cfg, "safeprobe_111")))
            self.old_mode("111", 15)
            p.safe_probe_t = 0
            p._safe_probe_tick(time.time())
        self.assertTrue(os.path.isfile(os.path.join(self.cfg, "safeprobe_111")))


@unittest.skipUnless(BASH_OK, "bash (на Windows — AUTOFPS_BASH_TESTS=1)")
class WrapperTail(unittest.TestCase):
    """Хвіст обгортки (після гри): проба звичайного режиму."""

    def run_tail(self, mode, dur, probe=True, fails=None):
        with open(os.path.join(ROOT, "defaults", "bin", "autofps"), encoding="utf-8") as f:
            src = f.read()
        tail = src[src.index('FAST_FILE="$CFG/fast_$APPID"'):src.index('if grep -q "\\"pid\\":$$,"')]
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg = tmp.replace("\\", "/")
        if probe:
            open(os.path.join(tmp, "safeprobe_5"), "w").close()
        if fails is not None:
            with open(os.path.join(tmp, "safeprobe_fail_5"), "w") as f:
                f.write(f"{fails}\n")
        with open(os.path.join(tmp, "mode_5"), "w") as f:
            f.write(mode + "\n")
        head = (f'CFG="{cfg}"; CACHE="{cfg}"; APPID=5; MODE={mode}; MODE_FILE="$CFG/mode_5"; DUR={dur}; '
                'FAST_EXIT=20; IS_LAUNCHER=0; STEAM_SIG=0; RC=1; log() { :; }\n')
        import subprocess
        subprocess.run(["bash", "-s"], input=(head + tail).encode(), check=True, timeout=20)

        def rd(n):
            try:
                with open(os.path.join(tmp, n)) as f:
                    return f.read().strip()
            except OSError:
                return None
        return rd("mode_5"), rd("safeprobe_5") is not None, rd("safeprobe_fail_5")

    def test_probe_fast_exit_back_to_safe(self):
        self.assertEqual(self.run_tail("full", 5), ("safe", False, "1"))
        self.assertEqual(self.run_tail("full", 5, fails=2)[2], "3")

    def test_probe_long_run_success(self):
        self.assertEqual(self.run_tail("full", 600, fails=1), ("full", False, None))

    def test_probe_set_after_wrapper_read_safe(self):
        mode, probe, _f = self.run_tail("safe", 600)
        self.assertTrue(probe)                                   # гра йшла в safe — проба ще попереду
        mode, probe, fails = self.run_tail("safe", 5)
        self.assertTrue(probe)
        self.assertIsNone(fails)


if __name__ == "__main__":
    unittest.main()
