"""0.82: Xbox / Game Pass через Nexus — розпізнавання ярликів і ігор."""
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
import shortcuts as SC  # noqa: E402
import nexus as NX  # noqa: E402

GID = "0123456789abcdef"


def vdf(entries):
    def entry(i, fields):
        out = b"\x00" + str(i).encode() + b"\x00"
        for k, v in fields.items():
            if isinstance(v, int):
                out += b"\x02" + k.encode() + b"\x00" + struct.pack("<i", v)
            else:
                out += b"\x01" + k.encode() + b"\x00" + v.encode() + b"\x00"
        return out + b"\x08"
    return b"\x00shortcuts\x00" + b"".join(entry(i, e) for i, e in enumerate(entries)) + b"\x08\x08"


class Nexus(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.orig = (NX.STATE,)

    def tearDown(self):
        NX.STATE, = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_shortcut_detected(self):
        p = os.path.join(self.tmp, "userdata", "1", "config")
        os.makedirs(p)
        with open(os.path.join(p, "shortcuts.vdf"), "wb") as f:
            f.write(vdf([{"appid": -5, "AppName": "Forza Horizon 5", "Exe": "/bin/sh",
                          "LaunchOptions": f'"~/.config/xodus-nexus/shortcuts/launch-game" "{GID}"'},
                         {"appid": -6, "AppName": "Xbox (Nexus)", "Exe": "/home/deck/.local/opt/xodus-nexus/Nexus-Launcher.AppImage",
                          "LaunchOptions": ""}]))
        sc = SC.shortcuts(self.tmp)
        fh = next(s for s in sc.values() if s["name"] == "Forza Horizon 5")
        self.assertEqual((fh["launcher"], fh["nexus_id"]), ("nexus", GID))
        app = next(s for s in sc.values() if s["name"] == "Xbox (Nexus)")
        self.assertEqual(app["launcher"], "")                          # сам лаунчер — не гра

    def test_game_record(self):
        inst = os.path.join(self.tmp, "Games", "FH5")
        os.makedirs(inst)
        pfx = os.path.join(self.tmp, "share", "compatdata", GID, "pfx")
        os.makedirs(pfx)
        NX.STATE = os.path.join(self.tmp, "state.json")
        with open(NX.STATE, "w") as f:
            json.dump({"settings": {"runtimeRoot": os.path.join(self.tmp, "share", "runtimes")},
                       "games": [{"id": GID, "path": inst, "executable": "ForzaHorizon5.exe", "installState": "ready",
                                  "antiCheat": False},
                                 {"id": "ffffffffffffffff", "path": inst, "installState": "ready", "updateIncomplete": True}]}, f)
        g = NX.game(GID)
        self.assertEqual(g["install"], inst)
        self.assertTrue(g["compat"].endswith(GID))
        self.assertFalse(g["anticheat"])
        self.assertIsNone(NX.game("ffffffffffffffff"))                 # оновлення не завершене
        self.assertIsNone(NX.game("1111111111111111"))


if __name__ == "__main__":
    unittest.main()
