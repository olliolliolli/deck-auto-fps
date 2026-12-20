"""0.94: захист відеопам'яті (GTT). R&C 19.12: GTT 8058 з 8192 МБ → гра застрягла в ядрі (ttm_global_swapout),
лише перезавантаження. Знижку текстур пишемо ПІД ЧАС гри, бо кінець гри не настає."""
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
import autofps_common as C  # noqa: E402

GB = 2 ** 30
KEY = "1895880:legion_go_s"


class Gtt(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.object(main, "TUNE_FILE", os.path.join(self.tmp, "tune.json"))
        p.start()
        self.addCleanup(p.stop)
        C.save_json(main.TUNE_FILE, {KEY: {"engine": "generic:winreg", "mem_drop": 0}})
        pl = main.Plugin()
        pl.settings = dict(main.DEFAULT_SETTINGS)
        pl.events, pl.loop, pl.io = [], None, None
        pl.device = {"id": "legion_go_s"}
        pl._reset_game_state()
        pl.appid = "1895880"
        self.p = pl

    def tick(self, used_gb, now):
        with mock.patch.object(main.Plugin, "_gtt", classmethod(lambda cls: (int(used_gb * GB), 8 * GB))):
            self.p._gtt_tick(now)

    def entry(self):
        return C.load_json(main.TUNE_FILE, {})[KEY]

    def test_below_limit_nothing(self):
        self.tick(6.0, 100)
        self.assertEqual(self.entry()["mem_drop"], 0)
        self.assertAlmostEqual(self.p.gtt_peak, 0.75)
        self.assertEqual(self.p.events, [])

    def test_near_limit_drops_now_once_per_session(self):
        self.tick(7.5, 100)
        self.assertEqual(self.entry()["mem_drop"], 1)
        self.assertIn("gtt_hit", self.entry())
        self.assertEqual(len(self.p.events), 1)
        self.assertIn("Збережись", self.p.events[0]["body"])
        self.tick(7.9, 103)                     # та сама сесія — не знижуємо вдруге
        self.assertEqual(self.entry()["mem_drop"], 1)
        self.assertEqual(len(self.p.events), 1)

    def test_next_session_second_level_then_cap(self):
        self.tick(7.5, 100)
        for n in (2, 2):
            self.p._reset_game_state()
            self.p.appid = "1895880"
            self.tick(7.6, 200)
            self.assertEqual(self.entry()["mem_drop"], n)

    def test_throttled_every_2s(self):
        self.tick(5.0, 100)
        self.tick(7.9, 101)                     # раніше ніж через 2 с — не читаємо
        self.assertEqual(self.entry()["mem_drop"], 0)
        self.tick(7.9, 102.5)
        self.assertEqual(self.entry()["mem_drop"], 1)

    def test_unknown_engine_only_warns(self):
        C.save_json(main.TUNE_FILE, {KEY: {"engine": "re", "mem_drop": 0}})
        self.tick(7.6, 100)
        self.assertEqual(self.entry()["mem_drop"], 0)
        self.assertIn("Знизь у грі", self.p.events[0]["body"])

    def test_memory_check_does_not_double_drop_nor_count_ok(self):
        self.tick(7.5, 100)
        r = types.SimpleNamespace(swap_min=0.5, swap_peak=5.0, swap_vals=[0.5, 5.0], spikes=0, spikes_mem=0)
        self.p.reader, self.p.game_started, self.p.psi0 = r, 0.0, 0.0
        with mock.patch.object(main.Plugin, "_psi_full_s", staticmethod(lambda: 100.0)):
            self.p._memory_check()
        self.assertEqual(self.entry()["mem_drop"], 1)
        # довга спокійна сесія, але GTT був біля ліміту — текстури назад не повертаємо
        self.p.gtt_hit, self.p.gtt_peak = False, 0.85
        r.swap_peak, r.swap_vals = 0.5, [0.5]
        with mock.patch.object(main.Plugin, "_psi_full_s", staticmethod(lambda: 0.0)), \
                mock.patch.object(main.time, "time", lambda: 10_000.0):
            self.p.psi0 = 0.0
            self.p._memory_check()
        self.assertEqual(int(self.entry().get("mem_ok", 0)), 0)

    def test_real_sysfs_shape(self):
        root = os.path.join(self.tmp, "card1", "device")
        os.makedirs(root)
        for n, v in (("mem_info_gtt_total", 8 * GB), ("mem_info_gtt_used", 8058 * 2 ** 20)):
            with open(os.path.join(root, n), "w") as f:
                f.write(f"{v}\n")
        with mock.patch.object(main.Plugin, "_gtt_paths", [os.path.join(root, "mem_info_gtt_total")]):
            used, total = main.Plugin._gtt()
        self.assertEqual(total, 8 * GB)
        self.assertGreater(used / total, 0.98)


class GenericDrop(unittest.TestCase):
    def test_rc_keys(self):
        import generic_settings as G
        import autotune as AT
        b2 = chr(92) * 2
        nl = chr(10)
        reg = ("WINE REGISTRY Version 2" + nl + nl + "[Software" + b2 + "Insomniac Games" + b2
               + "Ratchet & Clank - Rift Apart" + b2 + "Graphics] 1" + nl
               + "".join(f'"{k}"=dword:0000000{v}' + nl for k, v in (
                   ("TextureQuality", 2), ("TextureFiltering", 3), ("HairQuality", 3), ("ShadowQuality", 3))) + nl)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        p = os.path.join(tmp, "user.reg")
        with open(p, "w", encoding="utf-8") as f:
            f.write(reg)
        a = G.GenericAdapter("", "", {}, G.FORMATS["winreg"], p)
        a.engine = "generic:winreg"
        v = a.read(p)
        leaf = lambda out: {k.split(chr(92))[-1]: str(out[k]) for k in out}  # noqa: E731
        one, two = leaf(AT.mem_limited(v, 1, a)), leaf(AT.mem_limited(v, 2, a))
        self.assertEqual((one["TextureQuality"], one["HairQuality"], one.get("TextureFiltering", "3"), one["ShadowQuality"]),
                         ("1", "2", "3", "3"))
        self.assertEqual((two["TextureQuality"], two["HairQuality"], two["ShadowQuality"]), ("1", "1", "2"))


if __name__ == "__main__":
    unittest.main()
