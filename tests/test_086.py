"""0.86: ліміт через обмежувач MAKO (base_fps_cap) посеред гри; UE5 твік вимикається після падіння гри."""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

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

    def test_start_cap_zero_with_mako_cap(self):
        self.write_conf(CONF_CAP)
        with mock.patch.object(C, "settings_for", return_value={"enabled": True, "mode": "40", "power_profiles": False}), \
                mock.patch.object(C, "detect_device", return_value={"max_hz": 120}), \
                mock.patch.object(C, "load_json", return_value={}):
            self.assertEqual(C.start_cap("1", 1), 0)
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


if __name__ == "__main__":
    unittest.main()
