"""0.90: знахідки аудиту — «гра-привид», атомарний запис res_fix."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import logging
import types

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
import res_fix  # noqa: E402


class GhostGame(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cur = os.path.join(self.tmp, "current.json")
        with open(self.cur, "w") as f:
            json.dump({"appid": "2694490", "pid": os.getpid()}, f)
        self.p = main.Plugin.__new__(main.Plugin)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _detect(self, cmdline):
        real_open = open

        def fake_open(path, *a, **k):
            if str(path).startswith("/proc/") and str(path).endswith("/cmdline"):
                if cmdline is None:
                    raise FileNotFoundError(path)
                import io
                return io.BytesIO(cmdline)
            return real_open(path, *a, **k)
        with mock.patch.object(main, "CURRENT_FILE", self.cur), mock.patch("builtins.open", fake_open):
            return self.p._detect_game()

    def test_our_wrapper_alive(self):
        self.assertEqual(self._detect(b"/bin/bash\0/home/deck/homebrew/plugins/AutoFPS/bin/autofps\0%command%\0")["appid"],
                         "2694490")

    def test_pid_reused_by_other_process(self):
        self.assertIsNone(self._detect(b"/usr/lib/systemd/systemd-journald\0"))   # після перезавантаження

    def test_pid_gone(self):
        self.assertIsNone(self._detect(None))


class AtomicWrite(unittest.TestCase):
    def test_failure_keeps_original(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "user.reg")
            with open(path, "w") as f:
                f.write("WINE REGISTRY\n[Software\\X]\n")
            with mock.patch.object(res_fix.os, "replace", side_effect=OSError("timeout")):
                with self.assertRaises(OSError):
                    res_fix._write_atomic(path, ["broken"])
            with open(path) as f:
                self.assertTrue(f.read().startswith("WINE REGISTRY"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
