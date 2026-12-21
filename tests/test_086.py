"""0.86: ліміт через обмежувач MAKO (base_fps_cap) посеред гри; UE5 твік вимикається після падіння гри."""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
import autofps_common as C  # noqa: E402
import mako as M  # noqa: E402
import ue_tweaks as UE  # noqa: E402

CONF_CAP = '''[profiles.mako]
multiplier = 2
base_fps_cap = 0
adaptive = false
'''


class MakoCap(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.conf = os.path.join(self.tmp, "conf.toml")
        self.rt = os.path.join(self.tmp, "runtime-state")
        os.makedirs(self.rt)
        alive = mock.patch.object(M, "_alive", lambda pid: pid == os.getpid())
        alive.start()
        self.addCleanup(alive.stop)
        for name, val in (("CONF", self.conf), ("RUNTIME_DIR", self.rt)):
            p = mock.patch.object(M, name, val)
            p.start()
            self.addCleanup(p.stop)

    def write_conf(self, text):
        with open(self.conf, "w") as f:
            f.write(text)

    def state(self, **kw):
        d = {"pid": os.getpid(), "role": "frame-generation", "updated_unix_ms": int(time.time() * 1000),
             "requested": {"base_fps_cap": 40}, "applied": {"base_fps_cap": 40}, "pending": {}}
        d.update(kw)
        with open(os.path.join(self.rt, f"{os.getpid()}-x-frame-generation-1.json"), "w") as f:
            json.dump(d, f)

    def test_has_base_cap(self):
        self.write_conf(CONF_CAP)
        self.assertTrue(M.has_base_cap())
        self.write_conf("[profiles.mako]\nmultiplier = 2\n")
        self.assertFalse(M.has_base_cap())

    def test_cap_states(self):
        self.assertEqual(M.cap_state(40), "unknown")
        self.state()
        self.assertEqual(M.cap_state(40), "live")
        self.state(applied={"base_fps_cap": 0}, pending={"process_restart": True})
        self.assertEqual(M.cap_state(40), "restart")
        self.state(applied={"base_fps_cap": 0})
        self.assertEqual(M.cap_state(40), "pending")
        self.state(requested={"base_fps_cap": 40, "adaptive": True})
        self.assertEqual(M.cap_state(40), "adaptive")
        self.state(requested={}, applied={})
        self.assertEqual(M.cap_state(40), "unsupported")

    def test_dead_pid_ignored(self):
        self.state(pid=999999)
        self.assertEqual(M.cap_state(40), "unknown")

    def test_start_cap_kept_with_mako_cap(self):
        # 1.0: страховка — MangoHud на старті тримає ліміт і тоді, коли його веде MAKO base_fps_cap
        self.write_conf(CONF_CAP)
        with mock.patch.object(C, "settings_for", return_value={"enabled": True, "mode": "40", "power_profiles": False}), \
                mock.patch.object(C, "detect_device", return_value={"max_hz": 120}), \
                mock.patch.object(C, "load_json", return_value={}):
            self.assertEqual(C.start_cap("1", 1), 40)
        with mock.patch.object(C, "settings_for", return_value={"enabled": True, "mode": "40", "power_profiles": False}), \
                mock.patch.object(C, "detect_device", return_value={"max_hz": 120}), \
                mock.patch.object(C, "load_json", return_value={"1": {"mako_cap_off": True}}):
            self.assertEqual(C.start_cap("1", 1), 40)

    def test_adaptive_not_usable(self):
        self.write_conf(CONF_CAP.replace("adaptive = false", "adaptive = true"))
        with mock.patch.object(M, "profile", return_value={"adaptive": True}):
            self.assertFalse(M.cap_usable(False, "1"))


class UeCrash(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = os.path.join(self.tmp, "Game", "Saved")
        os.makedirs(os.path.join(self.saved, "Config", "Windows"))
        self.ini = os.path.join(self.saved, "Config", "Windows", "Engine.ini")
        with open(self.ini, "w") as f:
            f.write("[SystemSettings]\n")
        self.started = time.time() - 30
        UE.apply_to(self.ini)
        self.state_file = os.path.join(self.tmp, "ue.json")
        p = mock.patch.object(UE, "STATE_FILE", self.state_file)
        p.start()
        self.addCleanup(p.stop)
        C.save_json(self.state_file, {"5": {"path": self.ini, "applied": True, "t": int(self.started) - 1}})

    def test_crash_disables_tweak(self):
        self.assertFalse(UE.crash_check("5", self.started, log=lambda *a: None))     # звітів немає
        os.makedirs(os.path.join(self.saved, "Crashes", "UECC-Windows-ABC_0000"))
        self.assertTrue(UE.crash_check("5", self.started, log=lambda *a: None))
        e = C.load_json(self.state_file, {})["5"]
        self.assertTrue(e["crashed"])
        self.assertFalse(e["applied"])
        with open(self.ini) as f:
            self.assertNotIn("AutoFPS UE5 tweak", f.read())

    def test_old_crash_ignored(self):
        d = os.path.join(self.saved, "Crashes", "UECC-old")
        os.makedirs(d)
        os.utime(d, (self.started - 3600, self.started - 3600))
        self.assertFalse(UE.crash_check("5", self.started, log=lambda *a: None))

    def test_crashed_entry_not_reapplied(self):
        C.save_json(self.state_file, {"5": {"path": self.ini, "applied": False, "crashed": 1, "install": self.tmp}})
        with mock.patch.object(UE.T, "find_install", return_value=self.tmp), \
                mock.patch.object(UE.T, "find_compat", return_value=self.tmp), \
                mock.patch.object(UE, "engine_ini", return_value=self.ini), \
                mock.patch.object(C, "settings_for", return_value={"ue5_tweak": True}):
            UE.run_ue("apply", "5", [], log=lambda *a: None)
        with open(self.ini) as f:
            self.assertNotIn("AutoFPS UE5 tweak", f.read())

    def test_per_game_key(self):
        self.assertIn("ue5_tweak", C.PER_GAME_KEYS)


class MainCapLogic(unittest.TestCase):
    """Логіка _mako_cap_check у main.py: очікування рендерера, повтор події, м'який / жорсткий провал."""
    def setUp(self):
        import logging
        import types
        d = types.ModuleType("decky")
        d.logger = logging.getLogger("t")
        d.DECKY_USER_HOME = _home.isolate()
        d.DECKY_PLUGIN_DIR = ROOT

        async def _emit(*a, **k):
            pass
        d.emit = _emit
        sys.modules.setdefault("decky", d)
        sys.path.insert(0, ROOT)
        import main
        self.main = main
        self.tmp = tempfile.mkdtemp()
        for name, val in (("MAKO_CAP_FILE", os.path.join(self.tmp, "cap.json")),
                          ("GAMES_FILE", os.path.join(self.tmp, "games.json"))):
            pt = mock.patch.object(main, name, val)
            pt.start()
            self.addCleanup(pt.stop)
        p = main.Plugin.__new__(main.Plugin)
        p.appid, p.games, p.ac = "7", {}, False
        p.events_out = []
        p._emit = lambda n, *a: p.events_out.append(n)
        p._notify = lambda *a: p.events_out.append("toast")
        self.p = p

    def test_waits_for_renderer_then_live(self):
        p, t0 = self.p, 1000.0
        with mock.patch("time.time", return_value=t0):
            p._mako_cap_request(40)
        self.assertEqual(p.events_out, ["autofps_mako_cap"])
        p.mako_cap_ack = True
        with mock.patch.object(M, "cap_state", return_value="unknown"):
            for dt in (5, 30, 60):
                p._mako_cap_check(t0 + dt)
        self.assertIsNone(p.limit_live)
        self.assertNotIn("mako_cap_off", p.games.get("7", {}))
        with mock.patch.object(M, "cap_state", return_value="live"):
            p._mako_cap_check(t0 + 65)
        self.assertTrue(p.limit_live)

    def test_resend_without_ack(self):
        p, t0 = self.p, 1000.0
        with mock.patch("time.time", return_value=t0):
            p._mako_cap_request(40)
        for dt in (6, 11, 16, 21, 25):
            p._mako_cap_check(t0 + dt)
        self.assertEqual(p.events_out.count("autofps_mako_cap"), 4)
        self.assertIsNone(p.limit_live)
        p._mako_cap_check(t0 + 40)                 # меню так і не відповіло — пояснюємо, без mako_cap_off
        self.assertFalse(p.limit_live)
        self.assertNotIn("mako_cap_off", p.games.get("7", {}))

    def test_pending_soft_fail_restores_without_off(self):
        p, t0 = self.p, 1000.0
        with mock.patch("time.time", return_value=t0):
            p._mako_cap_request(40)
        p.mako_cap_ack = True
        with mock.patch.object(M, "cap_state", return_value="pending"):
            p._mako_cap_check(t0 + 5)
            p._mako_cap_check(t0 + 40)
        self.assertFalse(p.limit_live)
        self.assertIn("autofps_mako_cap_restore", p.events_out)
        self.assertNotIn("mako_cap_off", p.games.get("7", {}))

    def test_restart_hard_fail(self):
        p, t0 = self.p, 1000.0
        with mock.patch("time.time", return_value=t0):
            p._mako_cap_request(40)
        p.mako_cap_ack = True
        with mock.patch.object(M, "cap_state", return_value="restart"):
            p._mako_cap_check(t0 + 5)
        self.assertTrue(p.games["7"]["mako_cap_off"])
        self.assertIn("autofps_mako_cap_restore", p.events_out)

    def test_ac_change_resends(self):
        p = self.p
        p._mako_cap_request(40)
        p._mako_cap_request(40)
        self.assertEqual(p.events_out.count("autofps_mako_cap"), 1)
        p.ac = True
        p._mako_cap_request(40)
        self.assertEqual(p.events_out.count("autofps_mako_cap"), 2)


if __name__ == "__main__":
    unittest.main()
