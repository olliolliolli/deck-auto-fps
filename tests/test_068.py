"""0.68: нестача пам'яті (підкачка) → текстури нижче; обгортка переживає SIGTERM від Steam."""
import logging
import os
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
        p.game_started = __import__("time").time() - 1800
        p.psi0 = 100.0
        p.psi_now = 130.0                                     # 30 с простою за сесію
        p._psi_full_s = lambda: p.psi_now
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
        self.assertEqual(len(p.notes), 2)                        # тост лише коли рівень змінився

    def test_swap_without_stall_ignored(self):
        p = self.plugin(0.0, 6.1)
        p.psi_now = 101.0                                        # 1 с простою — підкачка не шкодила
        p._memory_check()
        self.assertNotIn("mem_drop", p.entry)

    def test_drop_recovers_after_good_sessions(self):
        p = self.plugin(0.0, 0.5)
        p.entry["mem_drop"] = 1
        for _ in range(3):
            p._memory_check()
        self.assertEqual(p.entry["mem_drop"], 0)

    def test_small_swap_ignored(self):
        p = self.plugin(0.9, 2.0)
        p._memory_check()
        self.assertNotIn("mem_drop", p.entry)
        self.assertEqual(p.notes, [])


class SteamUiWatch(unittest.TestCase):
    def test_warn_once_and_rearm(self):
        import tempfile
        p = main.Plugin.__new__(main.Plugin)
        p.appid, p.phase = None, "idle"
        p.notes = []
        p._notify = lambda t, b: p.notes.append(t)
        vals = iter([800, 3500, 3600, 300, 3400])
        p._steamui_mb = lambda: next(vals)
        old = main.CACHE_DIR
        main.CACHE_DIR = tempfile.mkdtemp()
        try:
            for k in range(5):
                p._steamui_watch(1000.0 + k * 61)
        finally:
            main.CACHE_DIR = old
        self.assertEqual(len(p.notes), 2)               # 3500 — попередження; 3600 — ні; після перезапуску — знову


class WrapperText(unittest.TestCase):
    def test_trap_and_logs(self):
        with open(os.path.join(ROOT, "defaults", "bin", "autofps"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("trap on_signal TERM INT HUP", text)
        self.assertIn('kill -0 "$GAME_PID"', text)
        self.assertIn('<&0 &', text)                            # грі лишається stdin
        self.assertIn("env --default-signal=INT,QUIT", text)    # гра не «глуха» до SIGINT
        self.assertIn("setsid -f bash -c", text)                # хвіст після гри — поза сесією Steam


if __name__ == "__main__":
    unittest.main()
