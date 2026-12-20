"""0.71: гра після HelixSR → наш HLX (оригінали повертаються); прибирання залишків HelixSR / Lossless."""
import os
import shutil
import sys
import tempfile
import unittest

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
import hlx  # noqa: E402
import fsr_common as O  # noqa: E402

FFX = b"MZ" + b"".join(hlx.FFX_EXPORTS) + b"orig"
HLX = b"H" * 40 + hlx.MAGIC + b"\0" * 16


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.orig = (hlx.C.HOME, hlx.C.CFG_DIR, hlx.C.game_facts, O.find_target)
        hlx.C.HOME = self.home
        hlx.C.CFG_DIR = os.path.join(self.home, "cfg")
        hlx.C.game_facts = lambda a: {}
        pkg = hlx.package("9.9.9")
        for rel, data in ((hlx.HLX_REL, HLX), ("helixsr-scaler/OptiScaler.dll", b"OptiScaler dll"),
                          ("helixsr-scaler/OptiScaler.ini", b"[Upscalers]\nDx12Upscaler=auto\n"),
                          ("helixsr-scaler/OptiScaler/" + hlx.DLL, HLX)):
            os.makedirs(os.path.dirname(os.path.join(pkg, rel)), exist_ok=True)
            with open(os.path.join(pkg, rel), "wb") as f:
                f.write(data)
        O.find_target = lambda appid, inst, name="", args=None: inst

    def tearDown(self):
        hlx.C.HOME, hlx.C.CFG_DIR, hlx.C.game_facts, O.find_target = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def put(self, root, files):
        for rel, data in files.items():
            p = os.path.join(root, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            if data is None:
                os.makedirs(p, exist_ok=True)
            else:
                with open(p, "wb") as f:
                    f.write(data)


class Takeover(Base):
    def test_direct_from_helixsr(self):
        g = os.path.join(self.tmp, "lib", "common", "G")
        # HelixSR direct без свого маркера: HLX на місці, оригінал поруч, журнал
        self.put(g, {"game.exe": b"MZ", hlx.DLL: HLX, hlx.AMD_COPY: FFX, "helixsr.log": b"x", "HelixSR/": None})
        self.assertTrue(hlx.assess("1", g)["helixsr"])
        st = hlx.install("1", g)
        self.assertEqual(st["route"], "direct")
        with open(os.path.join(g, hlx.AMD_COPY), "rb") as f:
            self.assertEqual(f.read(), FFX)                     # оригінал AMD — справжній
        self.assertFalse(os.path.exists(os.path.join(g, "helixsr.log")))
        self.assertFalse(os.path.exists(os.path.join(g, "HelixSR")))
        hlx.remove("1")
        with open(os.path.join(g, hlx.DLL), "rb") as f:
            self.assertEqual(f.read(), FFX)                     # після відкату — оригінал гри

    def test_scaler_from_helixsr(self):
        g = os.path.join(self.tmp, "lib", "common", "S")
        self.put(g, {"game.exe": b"MZ", "nvngx_dlss.dll": b"d", "dxgi.dll": b"..OptiScaler..",
                     "OptiScaler.ini": b"x", "OptiScaler/libxess.dll": b"x", "helixsr-install.json": b"{}"})
        st = hlx.install("2", g)
        self.assertEqual(st["route"], "scaler")
        with open(os.path.join(g, "dxgi.dll"), "rb") as f:
            self.assertEqual(f.read(), b"OptiScaler dll")       # уже наш (зі збірки HelixSR у пакеті AutoFPS)


class OursUntouched(Base):
    def test_our_direct_kept(self):
        g = os.path.join(self.tmp, "lib", "common", "C")
        self.put(g, {"game.exe": b"MZ", hlx.DLL: FFX})
        hlx.install("3", g)
        self.put(g, {"helixsr.log": b"x", "HelixSR/": None})       # старі залишки HelixSR поруч
        hlx.takeover_helixsr(g, lambda m: None)
        self.assertTrue(hlx.has_magic(os.path.join(g, hlx.DLL)))   # наш HLX на місці
        self.assertTrue(os.path.exists(os.path.join(g, hlx.AMD_COPY)))
        self.assertFalse(os.path.exists(os.path.join(g, "helixsr.log")))
        self.assertEqual(hlx.ensure("3"), (None, "hlx-direct"))


class ReviewSafety(Base):
    def test_no_download_when_no_leftovers(self):
        shutil.rmtree(hlx.package("9.9.9"))                     # HLX ще не завантажено
        os.makedirs(os.path.join(self.home, "homebrew", "plugins", "AutoFPS"))
        orig = O.http_get
        O.http_get = lambda *a, **k: self.fail("не мав іти в мережу")
        try:
            self.assertEqual(hlx.cleanup_leftovers(lambda m: None), [])
        finally:
            O.http_get = orig

    def test_lsfg_launcher_kept_if_used(self):
        h = self.home
        os.makedirs(os.path.join(h, "homebrew", "plugins", "AutoFPS"))
        os.makedirs(os.path.join(h, "homebrew", "settings", "decky-lsfg-vk"))   # слід саме плагіна Decky
        self.put(h, {"lsfg": b"#!/bin/sh", ".config/lsfg-vk/conf.toml": b"x",
                     ".local/share/Steam/userdata/1/config/localconfig.vdf":
                         b'"apps" { "10" { "LaunchOptions" "~/lsfg %command%" } }'})
        hlx.cleanup_leftovers(lambda m: None)
        self.assertTrue(os.path.exists(os.path.join(h, "lsfg")))   # гра ще його кличе
        self.assertFalse(os.path.exists(os.path.join(h, ".config", "lsfg-vk")))

    def test_standalone_lsfg_vk_kept(self):
        # 0.90: окремий lsfg-vk (без слідів плагіна decky-lsfg-vk) — не чіпаємо
        h = self.home
        os.makedirs(os.path.join(h, "homebrew", "plugins", "AutoFPS"))
        self.put(h, {".config/lsfg-vk/conf.toml": b"x", ".local/lib/liblsfg-vk.so": b"x", "HelixSR/x": b"x"})
        hlx.cleanup_leftovers(lambda m: None)
        for rel in (".config/lsfg-vk/conf.toml", ".local/lib/liblsfg-vk.so", "HelixSR/x"):
            self.assertTrue(os.path.exists(os.path.join(h, rel)), rel)

    def test_foreign_optiscaler_kept(self):
        g = os.path.join(self.tmp, "lib", "common", "F")
        self.put(g, {"game.exe": b"MZ", "dxgi.dll": b"..OptiScaler..", "OptiScaler.ini": b"mine",
                     "OptiScaler/libxess.dll": b"x", "helixsr.log": b"x"})   # без helixsr-install.json
        hlx.takeover_helixsr(g, lambda m: None)
        for rel in ("dxgi.dll", "OptiScaler.ini", "OptiScaler/libxess.dll"):
            self.assertTrue(os.path.exists(os.path.join(g, rel)), rel)
        self.assertFalse(os.path.exists(os.path.join(g, "helixsr.log")))

    def test_hlx_amd_copy_not_restored(self):
        g = os.path.join(self.tmp, "lib", "common", "D")
        self.put(g, {"game.exe": b"MZ", hlx.DLL: HLX, hlx.AMD_COPY: HLX, "helixsr.log": b"x"})
        hlx.takeover_helixsr(g, lambda m: None)
        with open(os.path.join(g, hlx.DLL), "rb") as f:
            self.assertEqual(f.read(), HLX)                     # «оригінал» теж HLX — не підставляємо


class Cleanup(Base):
    def test_leftovers_removed(self):
        h = self.home
        plugins = os.path.join(h, "homebrew", "plugins")
        os.makedirs(os.path.join(plugins, "AutoFPS"))
        steam = os.path.join(h, ".local", "share", "Steam", "steamapps")
        self.put(h, {"homebrew/settings/HelixSR-Decky/settings.json": b"{}",
                     "homebrew/data/decky-lsfg-vk/x": b"x", ".config/lsfg-vk/conf.toml": b"x",
                     "HelixSR/x": b"x", ".local/bin/lsfg-vk-cli": b"x",
                     ".local/share/vulkan/implicit_layer.d/VkLayer_LS_frame_generation.json": b"x",
                     ".local/share/vulkan/implicit_layer.d/VkLayer_MAKO_render.json": b"x"})
        self.put(steam, {"common/G Mod Files/HelixSR-Decky/packages/x": b"x",  # пакет HLX уже є (setUp)
                         "common/G/game.exe": b"MZ", "common/G/helixsr.log": b"x", "common/G/HelixSR/": None})
        gone = hlx.cleanup_leftovers(lambda m: None)
        self.assertTrue(gone)
        self.assertFalse(os.path.exists(os.path.join(h, "homebrew", "settings", "HelixSR-Decky")))
        self.assertFalse(os.path.exists(os.path.join(h, ".config", "lsfg-vk")))
        self.assertFalse(os.path.exists(os.path.join(steam, "common", "G Mod Files")))
        self.assertFalse(os.path.exists(os.path.join(steam, "common", "G", "helixsr.log")))
        self.assertTrue(os.path.exists(os.path.join(
            h, ".local/share/vulkan/implicit_layer.d/VkLayer_MAKO_render.json")))   # MAKO не чіпаємо
        self.assertTrue(os.path.exists(os.path.join(steam, "common", "G", "game.exe")))

    def test_keeps_when_plugins_present(self):
        h = self.home
        self.put(h, {"homebrew/plugins/HelixSR-Decky/plugin.json": b"{}",
                     "homebrew/plugins/decky-lsfg-vk/plugin.json": b"{}",
                     "homebrew/settings/HelixSR-Decky/settings.json": b"{}", ".config/lsfg-vk/conf.toml": b"x"})
        self.assertEqual(hlx.cleanup_leftovers(lambda m: None), [])


if __name__ == "__main__":
    unittest.main()
