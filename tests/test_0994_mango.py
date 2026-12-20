"""0.99.4: MangoHud, що захлинається в грі (War in the North), — гра з наступного запуску без нього; перемикач MAKO."""
import logging
import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

import _home  # noqa: E402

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


def reader_with(rows):
    r = main.LogReader()
    r.cols = {"frametime": 0, "cpu_load": 1, "gpu_load": 2, "elapsed": 3}
    out = {}
    with mock.patch.object(main.LogReader, "_row", lambda self, p, o: None):
        for i, row in enumerate(rows):
            r._freeze_gate([str(row[0]), str(row[1]), str(row[2]), str(int(i * 0.25e9))], out)
    return r


class Choke(unittest.TestCase):
    def plugin(self, r, tmp):
        p = main.Plugin.__new__(main.Plugin)
        p.reader, p.appid, p.events, p.loop = r, "2523770", [], None
        p.mango_choke_done = False
        return p

    def test_choking_sets_flag(self):
        rows = []
        for k in range(80):                       # оновлення раз на 2 с: 8 однакових рядків
            rows += [(16.6 + (k % 3) * 0.1, 10 + k % 5, 1)] * 8
        r = reader_with(rows)
        self.assertGreater(r.rows_same, 0.8 * r.rows_n)
        tmp = tempfile.mkdtemp()
        with mock.patch.object(main, "CFG_DIR", tmp):
            p = self.plugin(r, tmp)
            p._mango_choke_tick(1000.0)
            self.assertTrue(os.path.exists(os.path.join(tmp, "no_mangohud_2523770")))
            self.assertEqual(len(p.events), 1)
            p._mango_choke_tick(1001.0)
            self.assertEqual(len(p.events), 1)

    def test_live_game_no_flag(self):
        rows = [(16.6 + (i % 7) * 0.13, 10 + i % 11, 30 + i % 9) for i in range(700)]
        r = reader_with(rows)
        tmp = tempfile.mkdtemp()
        with mock.patch.object(main, "CFG_DIR", tmp):
            p = self.plugin(r, tmp)
            p._mango_choke_tick(1000.0)
            self.assertFalse(os.path.exists(os.path.join(tmp, "no_mangohud_2523770")))

    def test_wrapper_respects_flag(self):
        with open(os.path.join(ROOT, "defaults", "bin", "autofps"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn('no_mangohud_$APPID', src)
        self.assertIn("DISABLE_MANGOHUD=1", src)
        if os.name != "nt":
            self.assertEqual(subprocess.run(["bash", "-n", os.path.join(ROOT, "defaults", "bin", "autofps")]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
