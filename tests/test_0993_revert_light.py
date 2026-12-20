"""0.99.3: скасовано «стабільність легких ігор» і авто-вимкнення генерації — збережені рівні й прапорці прибираються."""
import json
import logging
import os
import sys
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


class RevertLight(unittest.TestCase):
    def test_cleanup(self):
        import tempfile
        tmp = tempfile.mkdtemp()
        gf = os.path.join(tmp, "games.json")
        with open(gf, "w") as f:
            json.dump({"2523770": {"base": 60, "stable": {"pw": "p:performance:b", "gpu": 1500},
                                   "fg_auto": {"state": "off"}, "marks": {"stable": {"n": 1}, "tdp:x": {"n": 1}}},
                       "5": {"base": 40}}, f)
        open(os.path.join(tmp, "fg_off_2523770"), "w").close()
        with mock.patch.object(main, "GAMES_FILE", gf), mock.patch.object(main, "CFG_DIR", tmp):
            p = main.Plugin.__new__(main.Plugin)
            p._migrate_light_revert()
            p._migrate_light_revert()                       # ідемпотентно
        g = json.load(open(gf))
        self.assertNotIn("stable", g["2523770"])
        self.assertNotIn("fg_auto", g["2523770"])
        self.assertEqual(g["2523770"]["marks"], {"tdp:x": {"n": 1}})
        self.assertEqual(g["5"], {"base": 40})
        self.assertFalse(os.path.exists(os.path.join(tmp, "fg_off_2523770")))

    def test_features_gone(self):
        for name in ("_stab_tick", "_fg_auto_tick", "_fg_off_flag"):
            self.assertFalse(hasattr(main.Plugin, name), name)
        with open(os.path.join(ROOT, "defaults", "bin", "autofps"), encoding="utf-8") as f:
            self.assertNotIn("fg_off_", f.read())


if __name__ == "__main__":
    unittest.main()
