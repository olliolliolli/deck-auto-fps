"""0.99.5: усі налаштування — для гри, вибраної в меню. get_status(appid) — дані вибраної гри (і коли запущена інша,
і коли вона не запущена), живі поля — запущеної; свій ліміт FPS гри (games.json limit_bat / limit_ac) з успадкуванням
«як для всіх ігор» — у main (_mode), обгортці (start_cap), цілі графіки й обмежувачі OptiScaler; профіль MAKO для гри
посеред гри — ліміт AutoFPS у копії теж повертається (mako_cap_clone)."""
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
import autofps_common as C  # noqa: E402
import hlx as H  # noqa: E402
import power as P  # noqa: E402

RUN, SEL = "1111", "2222"
DEV = {"id": "legion_go_s", "res": [1920, 1200], "quality_target": 40, "vrr": True, "max_hz": 120,
       "tiers": [30, 40, 60, 120], "start_level": 0}


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(self.cfg)
        self.tf, self.gf, self.sf = (os.path.join(self.cfg, n) for n in ("tune.json", "games.json", "settings.json"))
        for p in (mock.patch.object(C, "CFG_DIR", self.cfg),
                  mock.patch.object(C, "TUNE_FILE", self.tf),
                  mock.patch.object(C, "GAMES_FILE", self.gf),
                  mock.patch.object(C, "SETTINGS_FILE", self.sf),
                  mock.patch.object(main, "CFG_DIR", self.cfg),
                  mock.patch.object(main, "TUNE_FILE", self.tf),
                  mock.patch.object(main, "GAMES_FILE", self.gf),
                  mock.patch.object(main, "SETTINGS_FILE", self.sf),
                  mock.patch.object(main, "MAKO_CAP_FILE", os.path.join(self.cfg, "mako_cap.json")),
                  mock.patch.object(C, "uninstall_flag", lambda: os.path.join(self.cfg, "uninstall_prepared"))):
            p.start()
            self.addCleanup(p.stop)

    def plugin(self, running=RUN, games=None, **settings):
        p = main.Plugin()
        p.settings = dict(main.DEFAULT_SETTINGS, bat_mode="40", ac_mode="vrr", **settings)
        p.events, p.loop, p.io = [], None, None
        p.device = dict(DEV)
        p.games = games if games is not None else {}
        p.reader = main.LogReader()
        p._reset_game_state()
        p.appid, p.game_started, p.ac = running, time.time() - 600, False
        return p


# ------------------------------------------------------------------ свій ліміт гри: спільна функція

class LimitMode(Base):
    def test_inherit_own_invalid_and_power_source(self):
        s = {"mode": "auto", "bat_mode": "40", "ac_mode": "same"}
        self.assertEqual(C.limit_mode(s, None, False), ("40", "all"))
        self.assertEqual(C.limit_mode(s, {}, True), ("auto", "all"))          # same → mode
        self.assertEqual(C.limit_mode(s, {"limit_bat": "30"}, False), ("30", "game"))
        self.assertEqual(C.limit_mode(s, {"limit_bat": "30"}, True), ("auto", "all"))   # від зарядки — свого немає
        self.assertEqual(C.limit_mode(s, {"limit_ac": "vrr"}, True), ("vrr", "game"))
        self.assertEqual(C.limit_mode(s, {"limit_bat": "abc"}, False), ("40", "all"))   # зіпсоване — як для всіх
        self.assertEqual(C.limit_mode(s, {"limit_bat": "500"}, False), ("40", "all"))
        self.assertTrue(C.limit_valid("15") and C.limit_valid("auto") and not C.limit_valid("14"))

    def test_quality_target_uses_game_battery_limit(self):
        s = dict(main.DEFAULT_SETTINGS, bat_mode="40")
        self.assertEqual(C.quality_target(s, DEV, {}), 40)
        self.assertEqual(C.quality_target(s, DEV, {"limit_bat": "30"}), 30)
        self.assertIn("Ліміт 30 FPS", C.quality_target_why(s, DEV, {"limit_bat": "30"}))
        self.assertIn("Ліміт 40 FPS", C.quality_target_why(s, DEV))

    def test_main_mode_prefers_game_limit(self):
        p = self.plugin(games={RUN: {"limit_bat": "30"}})
        self.assertEqual(p._mode(), "30")
        p.ac = True
        self.assertEqual(p._mode(), "vrr")                                     # від зарядки — загальний
        p.games[RUN]["limit_ac"] = "60"
        self.assertEqual(p._mode(), "60")
        p.appid = "9999"                                                       # інша гра — загальний
        self.assertEqual(p._mode(), "vrr")

    def test_main_mode_stable_vrr_still_auto(self):
        p = self.plugin(games={RUN: {"limit_bat": "vrr"}}, stable_mode=True)
        self.assertEqual(p._mode(), "auto")


class StartCap(Base):
    def cap(self, games, bat="40"):
        C.save_json(self.sf, dict(main.DEFAULT_SETTINGS, bat_mode=bat))
        C.save_json(self.gf, games)
        with mock.patch.object(C, "detect_device", lambda: dict(DEV)), mock.patch.object(P, "on_ac", lambda: False):
            return C.start_cap(RUN, False)

    def test_own_limit_in_wrapper(self):
        self.assertEqual(self.cap({RUN: {"mango_cap": True}}), 40)                       # як для всіх
        self.assertEqual(self.cap({RUN: {"mango_cap": True, "limit_bat": "30"}}), 30)    # своє для гри
        self.assertEqual(self.cap({RUN: {"mango_cap": True, "limit_ac": "60"}}), 40)     # від зарядки — не зараз
        self.assertEqual(self.cap({"9": {"limit_bat": "30"}, RUN: {"mango_cap": True}}), 40)   # чужа гра

    def test_ll_base_uses_own_limit(self):
        C.save_json(self.sf, dict(main.DEFAULT_SETTINGS, bat_mode="40", ac_mode="vrr"))
        C.save_json(self.gf, {RUN: {"limit_bat": "30"}})
        self.assertEqual(H.ll_base(RUN, ac=False), 30)
        self.assertIsNone(H.ll_base(RUN, ac=True))                                       # VRR — без числа
        self.assertEqual(H.ll_base("9", ac=False), 40)


class SetGameLimit(Base):
    def test_save_inherit_invalid(self):
        p = self.plugin()
        p.limit_user = "30"
        self.assertTrue(run(p.set_game_limit(RUN, False, "30")))
        self.assertEqual(C.load_json(self.gf, {})[RUN], {"limit_bat": "30"})
        self.assertIsNone(p.limit_user)                                          # запущена гра — ліміт веде AutoFPS
        self.assertTrue(run(p.set_game_limit(SEL, True, "vrr")))
        self.assertEqual(C.load_json(self.gf, {})[SEL], {"limit_ac": "vrr"})
        self.assertFalse(run(p.set_game_limit(RUN, False, "abc")))
        self.assertFalse(run(p.set_game_limit("0", False, "30")))
        self.assertEqual(p.games[RUN], {"limit_bat": "30"})
        self.assertTrue(run(p.set_game_limit(RUN, False, None)))                 # «як для всіх ігор»
        self.assertNotIn(RUN, C.load_json(self.gf, {}))                          # порожній запис — геть
        p.games[SEL]["base"] = 40
        self.assertTrue(run(p.set_game_limit(SEL, True, "")))
        self.assertEqual(p.games[SEL], {"base": 40})                             # решту запису не чіпаємо

    def test_relearn_keeps_own_limit(self):
        p = self.plugin(games={RUN: {"limit_bat": "30", "base": 40, "tdp": 2}})
        p._forget_level(RUN, p.RES_FIELDS)
        self.assertEqual(p.games[RUN], {"limit_bat": "30"})


# ------------------------------------------------------------------ get_status для вибраної гри

class StatusForSelected(Base):
    def status(self, p, appid):
        p.pw = types.SimpleNamespace(available=True, kind="profiles", levels=[], error="", label=lambda i: f"L{i}")
        p.gc = types.SimpleNamespace(available=False, min=None, max=None, error="")
        p.tdp_cur, p.tdp_state, p.telemetry, p.gpu_state, p.gpu_cur = None, "", {}, "", None
        p.samples, p.phase, p.base, p.mult, p.native_p10, p.message = [(0, 40.0)], "locked", 40, 1, 0.0, ""
        for name, val in (("_battery_now", (None, 0, False, None)), ("_battery_info", None), ("_energy_now", None),
                          ("_lessons_status", None), ("_ue5_crashed", False), ("_smooth_status", None),
                          ("_forecast", None), ("_mango_cap_value", 0), ("_use_mako_cap", False),
                          ("_mako_active", False), ("_quiet", "max_quiet"), ("_quiet_capped", False),
                          ("_qres_note", "Steam ще не застосував"), ("_out_fps", 40)):
            setattr(p, name, (lambda v: (lambda *a, **k: v))(val))
        p.quiet_res_on = True
        return run(p.get_status(appid))

    def setUp(self):
        super().setUp()
        C.save_json(self.tf, {f"{RUN}:legion_go_s": {"level": 3, "converged": True, "summary": "запущена"},
                              f"{SEL}:legion_go_s": {"level": 1, "applied_level": 1, "summary": "вибрана"}})

    def test_selected_not_running(self):
        p = self.plugin(games={SEL: {"quiet": "off", "limit_bat": "30"}, RUN: {}})
        st = self.status(p, int(SEL))
        self.assertNotIn("error", st)
        self.assertEqual((st["appid"], st["running_appid"], st["selected_appid"]), (RUN, RUN, SEL))
        self.assertFalse(st["selected_running"])
        self.assertEqual((st["tune"]["appid"], st["tune"]["summary"], st["tune"]["state"]), (SEL, "вибрана", "tuning"))
        q = st["quiet"]
        self.assertEqual((q["appid"], q["game_off"], q["active"], q["res"], q["res_note"]), (SEL, True, None, None, None))
        lim = st["limit"]
        self.assertEqual((lim["now"], lim["src"], lim["all_bat"], lim["ac"], lim["ac_src"]), ("30", "game", "40", "vrr", "all"))
        self.assertEqual(st["graphics_target"], 30)                       # ціль графіки — з ліміту вибраної гри
        self.assertEqual(st["power"]["mode"], "40")                       # живе — запущеної гри (у неї ліміт загальний)
        self.assertEqual(st["fps_now"], 40.0)

    def test_selected_is_running_and_default(self):
        p = self.plugin(games={RUN: {}})
        for appid in (int(RUN), None):                                     # без appid — запущена гра
            st = self.status(p, appid)
            self.assertTrue(st["selected_running"])
            self.assertEqual(st["selected_appid"], RUN)
            self.assertEqual(st["tune"]["summary"], "запущена")
            self.assertEqual(st["quiet"]["active"], "max_quiet")
            self.assertEqual(st["quiet"]["res"], "1440×900")
            self.assertEqual(st["limit"]["src"], "all")

    def test_nothing_running(self):
        p = self.plugin(running=None, games={SEL: {"limit_ac": "60"}})
        st = self.status(p, SEL)
        self.assertIsNone(st["running_appid"])
        self.assertFalse(st["selected_running"])
        self.assertEqual(st["selected_appid"], SEL)
        self.assertEqual((st["limit"]["ac"], st["limit"]["ac_src"], st["limit"]["now"]), ("60", "game", "40"))

    def test_profile_app_prefers_selected(self):
        p = self.plugin()
        self.assertEqual(p._profile_app(SEL), SEL)
        self.assertEqual(p._profile_app(None), RUN)
        self.assertEqual(p._profile_app("0"), RUN)


class MakoCapClone(Base):
    def test_clone_rec_to_new_profile(self):
        p = self.plugin()
        f = os.path.join(self.cfg, "mako_cap.json")
        C.save_json(f, {"recs": {"mako|shared": {"profile": "mako", "mode": "shared", "orig": 0, "ours": 40},
                                 "x|shared": {"profile": "x", "mode": "shared", "orig": 5, "ours": 30}}})
        self.assertTrue(run(p.mako_cap_clone("mako", "Beta")))
        recs = C.load_json(f, {})["recs"]
        self.assertEqual(recs["Beta|shared"], {"profile": "Beta", "mode": "shared", "orig": 0, "ours": 40})
        self.assertEqual(len(recs), 3)
        run(p.mako_cap_saved({"profile": "Beta", "mode": "shared", "orig": 40, "ours": 40}))   # наступний запис —
        self.assertEqual(C.load_json(f, {})["recs"]["Beta|shared"]["orig"], 0)                  # оригінал гравця лишається
        os.remove(f)
        self.assertTrue(run(p.mako_cap_clone("mako", "Beta")))                                  # нема файлу — нічого


if __name__ == "__main__":
    unittest.main()
