"""0.76: ігри через Battle.net / не-Steam ярлики."""
import json
import logging
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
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
import shortcuts as SC  # noqa: E402
import mako as M  # noqa: E402


def vdf_entry(idx, fields):
    out = b"\x00" + str(idx).encode() + b"\x00"
    for k, v in fields.items():
        if isinstance(v, int):
            out += b"\x02" + k.encode() + b"\x00" + struct.pack("<i", v)
        else:
            out += b"\x01" + k.encode() + b"\x00" + v.encode() + b"\x00"
    return out + b"\x08"


def vdf(entries):
    body = b"".join(vdf_entry(i, e) for i, e in enumerate(entries))
    return b"\x00shortcuts\x00" + body + b"\x08\x08"


class Shortcuts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        p = os.path.join(self.tmp, "userdata", "123", "config")
        os.makedirs(p)
        with open(os.path.join(p, "shortcuts.vdf"), "wb") as f:
            f.write(vdf([
                {"appid": -1234567890, "AppName": "Battle.net",
                 "Exe": '"/home/deck/Games/Battle.net/Battle.net Launcher.exe"', "StartDir": '"/home/deck/Games"',
                 "LaunchOptions": "~/.local/bin/mako-run ~/.local/bin/autofps-launch %command%"},
                {"appname": "Emu", "exe": "/usr/bin/emu"},                     # без appid → crc32
            ]))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_parse(self):
        sc = SC.shortcuts(self.tmp)
        bn = sc[(-1234567890) & 0xFFFFFFFF]
        self.assertEqual(bn["name"], "Battle.net")
        self.assertEqual(bn["launcher"], "battlenet")
        self.assertTrue(bn["exe"].endswith("Battle.net Launcher.exe"))
        self.assertIn("mako-run", bn["opts"])
        emu = next(s for s in sc.values() if s["name"] == "Emu")
        self.assertGreaterEqual(emu["appid"], SC.SHORTCUT_MIN)
        self.assertEqual(emu["launcher"], "")
        self.assertTrue(SC.is_shortcut(bn["appid"]) and not SC.is_shortcut(3489700))

    def test_broken_file(self):
        with open(os.path.join(self.tmp, "userdata", "123", "config", "shortcuts.vdf"), "wb") as f:
            f.write(b"\x00shortcuts\x00\x00\x30\x00\x05bad")
        self.assertEqual(SC.shortcuts(self.tmp), {})


class LauncherCsv(unittest.TestCase):
    def test_filter(self):
        for n in ("Battle.net_2026-12-10_17-00-00.csv", "BlizzardBrowser_x.csv", "Agent_x.csv"):
            self.assertTrue(main.LAUNCHER_CSV.match(n), n)
        for n in ("WowClassic_2026.csv", "SB-Win64-Shipping_x.csv", "Wow_x.csv", "AgentsOfMayhem_x.csv"):
            self.assertFalse(main.LAUNCHER_CSV.match(n), n)


class MakoOwnProfile(unittest.TestCase):
    def test_own_profile(self):
        tmp = tempfile.mkdtemp()
        orig = (M.CONF, M.META)
        M.CONF, M.META = os.path.join(tmp, "conf.toml"), os.path.join(tmp, "meta.json")
        try:
            with open(M.CONF, "w") as f:
                f.write('current_profile = "mako"\n[[profile]]\nname = "wow"\nframe_generation_enabled = false\n')
            with open(M.META, "w") as f:
                json.dump({"profiles": {"wow": {"steam_app_id": 3060399406}}}, f)
            r = M.own_profile("3060399406")
            self.assertEqual((r["own"], r["fg"], r["name"]), (True, False, "wow"))
            self.assertFalse(M.own_profile("1")["own"])
            self.assertIsNone(M.own_profile("1")["default_fg"])            # профілю «mako» у файлі немає
        finally:
            M.CONF, M.META = orig
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(shutil.which("bash") and sys.platform != "win32", "потрібен bash")
class WrapperAppid(unittest.TestCase):
    def appid(self, env):
        src = open(os.path.join(ROOT, "defaults", "bin", "autofps"), encoding="utf8").read()
        m = re.search(r'(APPID=""\n.*?\nfi\n)FAST_EXIT', src, re.S)
        script = "log(){ :; }\nset -- '/x/Battle.net Launcher.exe'\n" + m.group(1) + 'echo "$APPID $IS_LAUNCHER"'
        e = {k: v for k, v in os.environ.items() if not k.startswith(("SteamAppId", "SteamGameId", "STEAM_COMPAT_APP_ID"))}
        e.update(env)
        return subprocess.run(["bash", "-c", script], env=e, capture_output=True, text=True).stdout.split()

    def test_shortcut_gameid(self):
        self.assertEqual(self.appid({"SteamAppId": "0", "SteamGameId": "13835058055282163712"}), ["3221225472", "1"])

    def test_steam_game(self):
        self.assertEqual(self.appid({"SteamAppId": "3489700"}), ["3489700", "0"])


if __name__ == "__main__":
    unittest.main()
