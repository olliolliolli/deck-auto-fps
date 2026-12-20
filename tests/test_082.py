"""0.82: Xbox / Game Pass через Nexus — розпізнавання ярликів і ігор."""
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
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


class Install(unittest.TestCase):
    def test_bad_checksum_cleans_up(self):
        import fsr_common as O
        tmp = tempfile.mkdtemp()
        orig = (NX.APP_DIR, NX.APP, NX.OWN, NX.latest, NX.running, O.http_get)
        NX.APP_DIR = tmp
        NX.APP = os.path.join(tmp, "Nexus-Launcher.AppImage")
        NX.OWN = os.path.join(tmp, "own.json")
        NX.running = lambda: False
        NX.latest = lambda: {"version": "0.5.1", "url": "u", "sha256": "0" * 64, "sha512_url": "", "size": 1, "page": ""}

        def fake_get(url, dest=None, timeout=60):
            with open(dest, "wb") as f:
                f.write(b"appimage")
        O.http_get = fake_get
        try:
            with self.assertRaises(RuntimeError):
                NX.install(log=lambda *a: None)
            self.assertEqual(os.listdir(tmp), [])                     # ні тимчасового, ні AppImage
            import hashlib
            NX.latest = lambda: {"version": "0.5.1", "url": "u", "sha256": hashlib.sha256(b"appimage").hexdigest(),
                                 "sha512_url": "", "size": 1, "page": ""}
            r = NX.install(log=lambda *a: None)
            self.assertEqual(r["version"], "0.5.1")
            self.assertTrue(os.path.isfile(NX.APP))
            self.assertTrue(NX.status()["ours"])
        finally:
            NX.APP_DIR, NX.APP, NX.OWN, NX.latest, NX.running, O.http_get = orig
            shutil.rmtree(tmp, ignore_errors=True)


class InstallRoot(unittest.TestCase):
    def test_set_root(self):
        tmp = tempfile.mkdtemp()
        orig = (NX.STATE, NX.running, NX.drives)
        NX.STATE = os.path.join(tmp, "state.json")
        NX.running = lambda: False
        sd = os.path.join(tmp, "sd")
        NX.drives = lambda: [{"id": "internal", "label": "Внутрішня", "root": os.path.join(tmp, "int"), "free_gb": 30, "ok": True},
                             {"id": "/run/media/deck/SDCard", "label": "SD-карта", "root": sd, "free_gb": 266, "ok": True},
                             {"id": "/run/media/deck/FAT", "label": "FAT", "root": "x", "free_gb": 1, "ok": False, "fs": "exfat"}]
        try:
            with self.assertRaises(RuntimeError):
                NX.set_install_root("internal")                       # Nexus ще не налаштований
            with open(NX.STATE, "w") as f:
                json.dump({"settings": {"market": "US", "installRoot": "/old"}, "games": []}, f)
            self.assertEqual(NX.set_install_root("/run/media/deck/SDCard"), sd)
            with open(NX.STATE) as f:
                st = json.load(f)
            self.assertEqual(st["settings"], {"market": "US", "installRoot": sd})   # решта налаштувань Nexus як була
            self.assertTrue(os.path.isdir(sd))
            with self.assertRaises(RuntimeError):
                NX.set_install_root("/run/media/deck/FAT")
            NX.running = lambda: True
            with self.assertRaises(RuntimeError):
                NX.set_install_root("internal")
        finally:
            NX.STATE, NX.running, NX.drives = orig
            shutil.rmtree(tmp, ignore_errors=True)


class VulkanGuard(unittest.TestCase):
    def test_vulkan_only(self):
        import hlx
        tmp = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(tmp, "amd_ffx"))
            open(os.path.join(tmp, "amd_ffx", "amd_fidelityfx_vk.dll"), "w").close()
            open(os.path.join(tmp, "NRC_Vulkan.dll"), "w").close()
            self.assertTrue(hlx.vulkan_only(tmp))
            open(os.path.join(tmp, "Game.exe"), "w").close()
            a = hlx.assess("0", tmp)
            self.assertEqual((a["route"], a.get("vk"), a["proxy"]), ("scaler", True, "dxgi.dll"))   # міст Vulkan→DX12
            open(os.path.join(tmp, "amd_fidelityfx_dx12.dll"), "w").close()      # є і DX12 — не Vulkan-only
            self.assertFalse(hlx.vulkan_only(tmp))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class VulkanFacts(unittest.TestCase):
    def test_pcgw_dx12_wins(self):
        import hlx
        tmp = tempfile.mkdtemp()
        orig = hlx.C.game_facts
        try:
            open(os.path.join(tmp, "Foo_Vulkan.dll"), "w").close()
            hlx.C.game_facts = lambda a: {"dx": ["11", "12"], "vk": True}
            self.assertFalse(hlx.vulkan_only(tmp, "77"))                # PCGW: є DX12
            hlx.C.game_facts = lambda a: {}
            self.assertTrue(hlx.vulkan_only(tmp, "77"))
        finally:
            hlx.C.game_facts = orig
            shutil.rmtree(tmp, ignore_errors=True)
