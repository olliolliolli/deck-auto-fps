"""0.68: нестача пам'яті (підкачка) → текстури нижче; обгортка переживає SIGTERM від Steam."""
import logging
import os
import shutil
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
d = types.ModuleType("decky")
d.logger = logging.getLogger("t")
d.DECKY_USER_HOME = os.path.expanduser("~")
d.DECKY_PLUGIN_DIR = ROOT


async def _emit(*a, **k):
    pass


d.emit = _emit
sys.modules.setdefault("decky", d)
import main  # noqa: E402
import autotune as A  # noqa: E402


class MemLimited(unittest.TestCase):
    def test_textures_down(self):
        v = {"sg.TextureQuality": "2", "sg.StreamingQuality": "2", "x.EnviromentTextures": "2",
             "x.CharacterTextures": "0", "sg.ShadowQuality": "3", "x.Lighting": "1"}
        out = A.mem_limited(v, 1)
        self.assertEqual(out["sg.TextureQuality"], "1")
        self.assertEqual(out["sg.StreamingQuality"], "1")
        self.assertEqual(out["x.EnviromentTextures"], "1")
        self.assertEqual(out["x.CharacterTextures"], "0")       # не нижче 0
        self.assertEqual(out["sg.ShadowQuality"], "3")          # решту не чіпаємо
        self.assertIs(A.mem_limited(v, 0), v)


class MemoryCheck(unittest.TestCase):
    def plugin(self, smin, speak, engine="unreal"):
        p = main.Plugin.__new__(main.Plugin)
        p.appid = "3489700"
        p.settings = {"autotune": True}
        p.reader = types.SimpleNamespace(swap_min=smin, swap_peak=speak)
        p.entry = {"engine": engine}
        p._modify_tune = lambda a, fn: fn(p.entry)
        p.notes = []
        p._notify = lambda t, b: p.notes.append(t)
        return p

    def test_swap_grew_lowers_textures(self):
        p = self.plugin(0.0, 6.1)
        p._memory_check()
        self.assertEqual(p.entry["mem_drop"], 1)
        self.assertEqual(len(p.notes), 1)
        p._memory_check()
        p._memory_check()
        self.assertEqual(p.entry["mem_drop"], 2)                 # максимум на 2 рівні

    def test_small_swap_ignored(self):
        p = self.plugin(0.9, 2.0)
        p._memory_check()
        self.assertNotIn("mem_drop", p.entry)
        self.assertEqual(p.notes, [])


@unittest.skipIf(sys.platform == "win32" or not shutil.which("bash"), "bash")
class WrapperSignal(unittest.TestCase):
    def test_trap_present(self):
        with open(os.path.join(ROOT, "defaults", "bin", "autofps"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("trap on_signal TERM INT HUP", text)
        self.assertIn('wait "$GAME_PID"', text)


class WrapperText(unittest.TestCase):
    def test_trap_and_logs(self):
        with open(os.path.join(ROOT, "defaults", "bin", "autofps"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("trap on_signal TERM INT HUP", text)
        self.assertIn('kill -0 "$GAME_PID"', text)
        self.assertIn('<&0 &', text)                            # грі лишається stdin


if __name__ == "__main__":
    unittest.main()
