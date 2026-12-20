"""1.0 (агент C): оновлювач — стабільні релізи vX.Y.Z за замовчуванням, тестові збірки vX.Y.Z-bN
лише на каналі «Тестові збірки»; порядок версій; версія плагіна для «Сервіс»."""
import asyncio
import json
import logging
import os
import shutil
import sys
import tempfile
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


def rel(tag, pre, url=None, digest="sha256:aa", draft=False, name="AutoFPS.zip"):
    return {"tag_name": tag, "prerelease": pre, "draft": draft,
            "assets": [{"name": name, "browser_download_url": url or f"https://x/{tag}.zip", "digest": digest}]}


RELS = [
    rel("latest", False),                     # ковзний реліз CI — не версія
    rel("v1.0.1-b215", True),                 # тестова збірка після стабільного
    rel("v1.0.0", False, digest="sha256:st"),
    rel("v1.0.0-b210", True),
    rel("v0.97.0-b202", True),
    rel("v2.0.0", False, draft=True),         # чернетка — не видно
    rel("v1.5.0", False, name="Other.zip"),   # без AutoFPS.zip
]


class Latest(unittest.TestCase):
    def run_latest(self, version, build=None, channel=None, settings=None, rels=RELS):
        tmp = tempfile.mkdtemp()
        try:
            meta = {"version": version}
            if build is not None:
                meta["build"] = build
            with open(os.path.join(tmp, "package.json"), "w") as f:
                json.dump(meta, f)
            p = main.Plugin.__new__(main.Plugin)
            if settings is not None:
                p.settings = settings
            with mock.patch.object(main, "_PLUGIN_DIR", tmp), \
                    mock.patch.object(main.F, "http_get", lambda *a, **k: json.dumps(rels)):
                return p._autofps_latest(channel) if channel else p._autofps_latest()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_default_channel_stable_only(self):
        r = self.run_latest("0.97.0", 202)
        self.assertEqual(r["channel"], "stable")
        self.assertEqual((r["latest"], r["latest_build"], r["sha256"], r["prerelease"]), ("1.0.0", None, "st", False))
        self.assertTrue(r["update"])                         # 1.0.0 > 0.97.0-b202

    def test_setting_test_channel(self):
        r = self.run_latest("1.0.0", settings={"update_channel": "test"})
        self.assertEqual((r["channel"], r["latest"], r["latest_build"], r["prerelease"]), ("test", "1.0.1", 215, True))
        self.assertTrue(r["update"])

    def test_bad_channel_falls_back(self):
        r = self.run_latest("1.0.0", settings={"update_channel": "nightly"})
        self.assertEqual(r["channel"], "stable")

    def test_stable_installed_no_update(self):
        r = self.run_latest("1.0.0")                         # стабільний 1.0.0 (без номера збірки)
        self.assertFalse(r["update"])

    def test_test_build_to_stable_same_version(self):
        # стояла тестова 1.0.0-b210, канал стабільний: стабільна 1.0.0 — той самий код (тестові збірки 1.0.0 —
        # шлях до тегу), повторно не пропонуємо (рев'ю 1.0, п. 8а)
        r = self.run_latest("1.0.0", 210)
        self.assertEqual(r["latest"], "1.0.0")
        self.assertFalse(r["update"])

    def test_newer_test_build_not_downgraded(self):
        # стоїть тестова 1.0.1-b215, канал стабільний: 1.0.0 старіша — не пропонуємо
        r = self.run_latest("1.0.1", 215)
        self.assertFalse(r["update"])

    def test_stable_ignores_prerelease_plain_tag(self):
        rels = [rel("v1.1.0", True), rel("v1.0.0", False)]   # vX.Y.Z, позначений pre-release, — не стабільний
        self.assertEqual(self.run_latest("0.97.0", 202, rels=rels)["latest"], "1.0.0")

    def test_no_stable_release_yet(self):
        rels = [rel("v0.97.0-b202", True)]
        r = self.run_latest("0.97.0", 202, rels=rels)
        self.assertIsNone(r["latest"])
        self.assertFalse(r["update"])
        self.assertEqual(r["error"], "")

    def test_garbage_response(self):
        r = self.run_latest("1.0.0", rels={"message": "API rate limit exceeded"})
        self.assertFalse(r["update"])
        self.assertTrue(r["error"])


class Order(unittest.TestCase):
    def test_rel_key(self):
        K = main.Plugin._rel_key
        self.assertGreater(K("1.0.0", None), K("0.97.0", None))
        self.assertGreater(K("1.0.0", None), K("1.0.0", 210))      # стабільна новіша за свої тестові
        self.assertGreater(K("1.0.1", 1), K("1.0.0", None))
        self.assertGreater(K("1.0.0", 211), K("1.0.0", 210))
        self.assertGreater(K("1.10.0", None), K("1.9.9", None))    # числа, не рядки


class Settings(unittest.TestCase):
    def test_default(self):
        self.assertEqual(main.DEFAULT_SETTINGS["update_channel"], "stable")

    def test_plugin_version(self):
        tmp = tempfile.mkdtemp()
        try:
            with open(os.path.join(tmp, "package.json"), "w") as f:
                json.dump({"version": "1.0.0", "build": 7}, f)
            p = main.Plugin.__new__(main.Plugin)
            p.settings = {"update_channel": "test"}

            async def blocking(fn, *a):
                return fn(*a)
            p._blocking = blocking
            with mock.patch.object(main, "_PLUGIN_DIR", tmp):
                r = asyncio.run(p.plugin_version())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(r, {"version": "1.0.0", "build": 7, "channel": "test"})


if __name__ == "__main__":
    unittest.main()
