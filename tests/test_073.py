"""0.73: «Перевірити оновлення» — останній версійний реліз AutoFPS."""
import json
import logging
import os
import sys
import types
import unittest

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


class AutofpsLatest(unittest.TestCase):
    def test_parse(self):
        rels = [{"tag_name": "latest", "assets": [{"name": "AutoFPS.zip", "browser_download_url": "x"}]},
                {"tag_name": "v9.9.0-b200", "prerelease": True, "assets": [{"name": "AutoFPS.zip", "browser_download_url": "u",
                                                         "digest": "sha256:abc"}]}]
        orig = main.F.http_get
        main.F.http_get = lambda *a, **k: json.dumps(rels)
        try:
            p = main.Plugin.__new__(main.Plugin)
            r = p._autofps_latest("test")      # 1.0: збірки v*-b* — лише на каналі «Тестові збірки»
        finally:
            main.F.http_get = orig
        self.assertEqual((r["latest"], r["url"], r["sha256"]), ("9.9.0", "u", "abc"))
        self.assertTrue(r["update"])                       # 9.9.0 новіша за поточну з package.json

    def test_network_error(self):
        orig = main.F.http_get
        main.F.http_get = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline"))
        try:
            r = main.Plugin.__new__(main.Plugin)._autofps_latest()
        finally:
            main.F.http_get = orig
        self.assertFalse(r["update"])
        self.assertIn("offline", r["error"])


if __name__ == "__main__":
    unittest.main()
