"""0.88: сон і пробудження, зарядка (AC), Long_Life — живлення на Legion Go S."""
import asyncio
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
import power  # noqa: E402

LEVELS = [{"profile": "low-power", "boost": False}, {"profile": "balanced", "boost": False},
          {"profile": "balanced", "boost": True}, {"profile": "performance", "boost": True}]


def ctl(snap):
    """PowerCtl без steamosctl: знімок підставляє тест."""
    c = power.PowerCtl.__new__(power.PowerCtl)
    c.kind, c.levels, c.boost_ok = "profiles", list(LEVELS), True
    c.snapshot = lambda: dict(snap)
    return c


class Matches(unittest.TestCase):
    def test_profile_and_boost(self):
        self.assertTrue(ctl({"profile": "balanced", "boost": "enabled"}).matches(2))
        self.assertFalse(ctl({"profile": "balanced", "boost": "disabled"}).matches(2))
        self.assertFalse(ctl({"profile": "performance", "boost": "enabled"}).matches(2))
        self.assertTrue(ctl({"profile": "balanced", "boost": None}).matches(2))     # турбо не прочитано
        self.assertIsNone(ctl({"profile": None, "boost": None}).matches(2))         # steamos-manager мовчить
        self.assertIsNone(ctl({"profile": "balanced"}).matches(9))

    def test_watts(self):
        c = power.PowerCtl.__new__(power.PowerCtl)
        c.kind, c.levels = "watts", [{"watts": 5}, {"watts": 15}]
        c.snapshot = lambda: {"watts": 14}
        self.assertTrue(c.matches(1))
        self.assertFalse(c.matches(0))
        c.snapshot = lambda: {"watts": None}
        self.assertIsNone(c.matches(1))


class OnAc(unittest.TestCase):
    """Адаптер Mains (ACAD) — джерело правди; ucsi-джерела — лише без нього."""

    def supplies(self, spec):
        tmp = tempfile.mkdtemp()
        for name, files in spec.items():
            os.makedirs(os.path.join(tmp, name))
            for k, v in files.items():
                with open(os.path.join(tmp, name, k), "w", encoding="utf-8") as f:
                    f.write(v + "\n")
        real = power.glob.glob
        return mock.patch.object(power.glob, "glob",
                                 side_effect=lambda pat: real(pat.replace("/sys/class/power_supply", tmp)))

    GO_S = {"BAT0": {"type": "Battery", "status": "Discharging"},
            "ucsi-source-psy-USBC000-001": {"type": "USB", "online": "0"}}

    def test_acad_online_long_life(self):
        spec = dict(self.GO_S, ACAD={"type": "Mains", "online": "1"})   # Long_Life: Discharging, але адаптер є
        with self.supplies(spec):
            self.assertTrue(power.on_ac())

    def test_stale_ucsi_after_sleep_ignored(self):
        spec = dict(self.GO_S, ACAD={"type": "Mains", "online": "0"})
        spec["ucsi-source-psy-USBC000-001"] = {"type": "USB", "online": "1"}    # UCSI не оновився після сну
        with self.supplies(spec):
            self.assertFalse(power.on_ac())

    def test_usb_only_device(self):
        spec = {"BAT0": {"type": "Battery", "status": "Discharging"}, "usb": {"type": "USB", "online": "1"}}
        with self.supplies(spec):
            self.assertTrue(power.on_ac())

    def test_charging_status_without_adapter_info(self):
        spec = {"BAT1": {"type": "Battery", "status": "Charging"}}
        with self.supplies(spec):
            self.assertTrue(power.on_ac())

    def test_battery_only(self):
        with self.supplies({"BAT0": {"type": "Battery", "status": "Discharging"}}):
            self.assertFalse(power.on_ac())


def bare():
    p = main.Plugin.__new__(main.Plugin)
    p.settings = dict(main.DEFAULT_SETTINGS, auto_tdp="battery")
    p.device = {"id": "legion_go_s", "vrr": True, "max_hz": 120, "tiers": [30, 40, 60], "quality_target": 40}
    p.ac, p.appid, p.games, p.events = False, None, {}, []
    p.phase = "idle"
    return p


class AcDebounce(unittest.TestCase):
    def test_change_needs_two_reads(self):
        p = bare()
        p.ac_checked = time.time()
        p._ac_result(True)
        self.assertFalse(p.ac)                              # перше читання — лише запам'ятали
        self.assertLess(p.ac_checked, time.time() - 2)      # наступне читання — за ~2 с, не за 5
        p._ac_result(True)
        self.assertTrue(p.ac)

    def test_glitch_ignored(self):
        p = bare()
        p.ac_checked = 0
        p._ac_result(True)
        p._ac_result(False)                                 # USB-C «тремтів» — повернулось як було
        p._ac_result(True)
        self.assertFalse(p.ac)
        p._ac_result(True)
        self.assertTrue(p.ac)

    def test_unreadable_keeps_state(self):
        p = bare()
        p._ac_result(None)
        self.assertFalse(p.ac)


class LongLife(unittest.TestCase):
    def info(self, ac, bat):
        p = bare()
        p.ac = ac
        with mock.patch.object(main.P, "battery_power", return_value=bat):
            return p._battery_info()

    def test_charger_discharging_no_forecast(self):
        b = self.info(True, (6.0, 40.0, True))              # Long_Life: статус Discharging на зарядці
        self.assertFalse(b["discharging"])
        self.assertIsNone(b["minutes"])
        self.assertNotIn("charge_w", b)                     # 6 Вт — не «іде в батарею»

    def test_charging(self):
        b = self.info(True, (12.6, 40.0, False))
        self.assertEqual(b["charge_w"], 12.6)

    def test_battery(self):
        b = self.info(False, (10.0, 40.0, True))
        self.assertTrue(b["discharging"])
        self.assertEqual(b["minutes"], 240)


class Sleep(unittest.TestCase):
    def test_one_sleep_handled_once(self):
        p = bare()
        p.phase, p.phase_t = "locked", 0.0
        with mock.patch.object(main.asyncio, "get_event_loop", side_effect=RuntimeError):
            p._on_resume(600)
            t1 = p.resume_t
            p.samples = [1]
            p._on_resume(600, "Steam")                      # та сама подія з іншого джерела
        self.assertEqual(p.resume_t, t1)
        self.assertEqual(p.samples, [1])

    def test_suspend_request_quiets_decisions(self):
        p = bare()
        p.samples, p.tdp_samples = [(1, 60, 90)], [(1, 60)]
        asyncio.run(p.on_suspend())
        self.assertEqual((p.samples, p.tdp_samples), ([], []))
        now = time.time()
        self.assertTrue(p._just_resumed(now))
        self.assertFalse(p._just_resumed(now + 61))         # сон скасовано — не довше хвилини

    def test_steam_resume_needs_suspend(self):
        p = bare()
        self.assertFalse(asyncio.run(p.on_resume()))        # без on_suspend подію ігноруємо
        self.assertFalse(hasattr(p, "resume_t"))
        asyncio.run(p.on_suspend())
        p.suspend_t -= 300
        with mock.patch.object(main.asyncio, "get_event_loop", side_effect=RuntimeError):
            self.assertTrue(asyncio.run(p.on_resume()))
        self.assertIsNone(p.suspend_t)
        self.assertTrue(p.resume_reapply)
        self.assertFalse(asyncio.run(p.on_resume()))        # уже оброблено

    def reapply_plugin(self, matches_seq):
        p = bare()
        p.appid, p.tdp_cur, p.tdp_state, p.gpu_cur, p._tdp_gen = "7", 2, "settled", None, 1
        seq = iter(matches_seq)
        calls = []
        p.pw = types.SimpleNamespace(available=True, apply=lambda i: (calls.append(("apply", i)), True)[1],
                                     matches=lambda i: next(seq))
        p.gc = types.SimpleNamespace(available=False)
        later = []
        p._later = lambda delay, fn: later.append((delay, fn))
        return p, calls, later

    def test_reapply_skips_when_already_ours(self):
        p, calls, later = self.reapply_plugin([True])
        p._reapply_after_resume()
        self.assertEqual((calls, later), ([], []))

    def test_reapply_retries_until_accepted(self):
        p, calls, later = self.reapply_plugin([None, None, False, True])
        p._reapply_after_resume()                           # steamos-manager ще спить
        self.assertEqual(calls, [("apply", 2)])
        self.assertEqual([x[0] for x in later], [4.0])
        later.pop()[1]()                                    # через 4 с (io без потоку — одразу)
        self.assertEqual(calls, [("apply", 2), ("apply", 2)])
        self.assertEqual(later, [])

    def test_reapply_gives_up_after_three(self):
        p, calls, later = self.reapply_plugin([False] * 6)
        p._reapply_after_resume()
        later.pop()[1]()
        later.pop()[1]()
        self.assertEqual(len(calls), 3)
        self.assertEqual(later, [])

    def test_reapply_stops_if_session_changed(self):
        p, calls, later = self.reapply_plugin([False, False])
        p._reapply_after_resume()
        p._tdp_gen = 2                                      # гра змінилась / керування скинуто
        later.pop()[1]()
        self.assertEqual(len(calls), 1)


class ProfileAfterSleep(unittest.TestCase):
    """Профіль змінився одразу після сну — це система, не гравець: повертаємо наш, керування не кидаємо."""

    def plugin(self, resumed_ago):
        p = bare()
        now = time.time()
        p.appid, p.phase, p.tdp_state, p.tdp_cur, p.tdp_check_t = "7", "locked", "settled", 1, 0.0
        p.tdp_last, p.tdp_samples, p._tdp_gen, p.gpu_state, p.gpu_cur = now, [], 1, "off", None
        p.resume_t = now - resumed_ago
        p.hot, p.thermal_owned = False, False
        log = []
        p.pw = types.SimpleNamespace(levels=list(LEVELS), current_profile=lambda: "performance",
                                     apply=lambda i: (log.append(("apply", i)), True)[1])
        p._thermal_tick = lambda now: None
        p._tdp_drop = lambda: log.append("drop")
        return p, log, now

    def test_after_sleep_restores_ours(self):
        p, log, now = self.plugin(resumed_ago=25)
        p._tdp_tick(now)
        self.assertEqual(log, [("apply", 1)])
        self.assertEqual(p.tdp_state, "settled")
        self.assertFalse(getattr(p, "power_user", False))

    def test_later_is_players_choice(self):
        p, log, now = self.plugin(resumed_ago=600)
        p._tdp_tick(now)
        self.assertEqual(log, ["drop"])
        self.assertEqual(p.tdp_state, "off")
        self.assertTrue(p.power_user)


if __name__ == "__main__":
    unittest.main()
