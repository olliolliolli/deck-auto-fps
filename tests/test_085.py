"""0.85: PoE2 — без хибного «нативна Linux-версія», MAKO лише на DX12, FSR 4 Lite лише з явної згоди."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
import autofps_common as C  # noqa: E402
import autotune as A  # noqa: E402

WRAPPER = os.path.join(ROOT, "defaults", "bin", "autofps")
PROTON_ARGS = ["/x/steam-launch-wrapper", "--", "/home/deck/.local/share/Steam/compatibilitytools.d/P/proton",
               "waitforexitandrun", "/home/deck/.local/share/Steam/steamapps/common/Path of Exile 2/PathOfExileSteam.exe"]


class WhyNotFound(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_first_run_proton_is_not_native(self):
        compat = os.path.join(self.tmp, "compatdata", "2694490")      # pfx ще немає
        r = A._why_not_found("2694490", compat, None, PROTON_ARGS)
        self.assertEqual(r[0], "settings_not_created")

    def test_first_run_proton_unknown_game(self):
        compat = os.path.join(self.tmp, "compatdata", "123")
        self.assertEqual(A._why_not_found("123", compat, None, PROTON_ARGS)[0], "unsupported")

    def test_real_native_game(self):
        compat = os.path.join(self.tmp, "compatdata", "5")
        r = A._why_not_found("5", compat, None, ["/home/deck/.local/share/Steam/steamapps/common/G/game.x86_64"])
        self.assertEqual(r[0], "native_unsupported")


    def test_upper_exe_and_unreadable(self):
        args = ["/x/proton", "waitforexitandrun", "C:/G/POE.EXE"]
        compat = os.path.join(self.tmp, "compatdata", "2694490")
        self.assertEqual(A._why_not_found("2694490", compat, None, args)[0], "settings_not_created")
        d = os.path.join(compat, "pfx", "drive_c", "users", "steamuser", "Documents", "My Games", "Path of Exile 2")
        os.makedirs(d)
        with open(os.path.join(d, "poe2_production_Config.ini"), "w") as f:
            f.write("garbage")
        self.assertEqual(A._why_not_found("2694490", compat, None, args)[0], "settings_unreadable")


class GggRisk(unittest.TestCase):
    def test_poe_marked_as_online_risk(self):
        for a in ("2694490", "238960"):
            self.assertIn("GGG", C.game_facts(a).get("ac", ""))
            self.assertIn("онлайн", C.game_facts(a).get("ac", ""))

    def test_ensure_turns_off_without_consent(self):
        import hlx as H
        tmp = tempfile.mkdtemp()
        old = C.HOME
        C.set_home(tmp)
        self.addCleanup(C.set_home, old)
        inst = os.path.join(tmp, "Path of Exile 2")
        os.makedirs(inst)
        H.save_game("2694490", {"enabled": True, "route": "direct", "install": inst, "files": [], "ac_risk": ""})
        self.assertEqual(H.ensure("2694490", log=lambda *a: None), (None, ""))
        g = H.load_game("2694490")
        self.assertFalse(g["enabled"])
        self.assertTrue(g.get("ac_off_t"))
        self.assertIn("на свій ризик", g["error"])


class WrapperOrder(unittest.TestCase):
    def test_guard_before_ext_fg_and_warn_after_rm(self):
        with open(WRAPPER, encoding="utf-8") as f:
            s = f.read()
        self.assertLess(s.index("# PoE2 на власному Vulkan"), s.index('AUTOFPS_EXT_FG=1; AUTOFPS_FG_TOOL=mako'))
        self.assertLess(s.index('rm -f "$CACHE/launcher_warn.json"'), s.index('"launcher":"poe2_vulkan"'))


def _guard_script():
    with open(WRAPPER, encoding="utf-8") as f:
        s = f.read()
    m = re.search(r"(# PoE2 на власному Vulkan-рендерері.*?\nfi\n)", s, re.S)
    return m.group(1)


@unittest.skipUnless(shutil.which("bash") and sys.platform != "win32", "потрібен bash")
class MakoGuard(unittest.TestCase):
    def run_guard(self, renderer, line=None, appid="2694490",
                  layers="VK_LAYER_MAKO_render:VK_LAYER_MANGOHUD_overlay_x86_64", disable=None):
        tmp = tempfile.mkdtemp()
        if renderer is not None or line is not None:
            d = os.path.join(tmp, "pfx", "drive_c", "users", "steamuser", "Documents", "My Games", "Path of Exile 2")
            os.makedirs(d)
            with open(os.path.join(d, "poe2_production_Config.ini"), "w", newline="", encoding="utf-8") as f:
                f.write("﻿[DISPLAY]\r\n" + (line or f"renderer_type={renderer}") + "\r\n")
        script = ("log() { echo \"LOG $*\"; }\nAPPID=" + appid + "\n" + _guard_script() +
                  'echo "E=${ENABLE_MAKO:-} D=${DISABLE_MAKO:-} L=${VK_INSTANCE_LAYERS-UNSET}"\n')
        env = dict(os.environ, ENABLE_MAKO="1", STEAM_COMPAT_DATA_PATH=tmp, VK_INSTANCE_LAYERS=layers)
        env.pop("DISABLE_MAKO", None)
        if disable:
            env["DISABLE_MAKO"] = disable
        return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, encoding="utf-8").stdout

    def test_dx11_and_spaces_keep_mako(self):
        self.assertIn("E=1 D=", self.run_guard("DirectX11"))
        self.assertIn("E=1 D=", self.run_guard(None, line="renderer_type = DirectX12 "))

    def test_duplicates_removed_and_empty_unset(self):
        self.assertIn("L=X", self.run_guard("Vulkan", layers="VK_LAYER_MAKO_render:VK_LAYER_MAKO_render:X"))
        self.assertIn("L=UNSET", self.run_guard("Vulkan", layers="VK_LAYER_MAKO_render"))

    def test_other_game_or_disabled_untouched(self):
        self.assertIn("E=1 D=", self.run_guard("Vulkan", appid="123"))
        self.assertNotIn("LOG", self.run_guard("Vulkan", disable="1"))

    def test_vulkan_disables_mako(self):
        out = self.run_guard("Vulkan")
        self.assertIn("E= D=1 L=VK_LAYER_MANGOHUD_overlay_x86_64", out)
        self.assertIn("LOG MAKO вимкнено", out)

    def test_no_config_disables_mako(self):
        self.assertIn("D=1", self.run_guard(None))

    def test_dx12_keeps_mako(self):
        out = self.run_guard("DirectX12")
        self.assertIn("E=1 D= L=VK_LAYER_MAKO_render", out)


if __name__ == "__main__":
    unittest.main()
