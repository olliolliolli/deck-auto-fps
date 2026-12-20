"""0.81: бездіяльність гравця — 30 FPS до першого руху."""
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
import idle as IDLE  # noqa: E402


class Events(unittest.TestCase):
    def test_active(self):
        A = IDLE.active_event
        self.assertTrue(A(IDLE.EV_KEY, 304, 1))
        self.assertTrue(A(IDLE.EV_ABS, 0, -20000))
        self.assertFalse(A(IDLE.EV_ABS, 0, 3000))                 # шум стіка
        self.assertTrue(A(IDLE.EV_ABS, 5, 200))
        self.assertFalse(A(IDLE.EV_ABS, 5, 10))
        self.assertTrue(A(IDLE.EV_ABS, 16, -1))
        self.assertFalse(A(0, 0, 0))                                # SYN


class FakeIdle:
    def __init__(self):
        self.quiet, self.available = 0.0, True

    def poll(self, now=None):
        return self.quiet

    def touch(self, now=None):
        pass


class IdleTick(unittest.TestCase):
    def setUp(self):
        self.writes = []
        self.atom = {"GAMESCOPE_FPS_LIMIT": 45}
        self.orig = (main.write_mango_limit, main.get_root_atoms, main.set_root_atom)
        main.write_mango_limit = lambda v, force=False: self.writes.append(v)
        main.get_root_atoms = lambda *n: dict(self.atom)
        main.set_root_atom = lambda n, v: (self.atom.__setitem__(n, v), self.writes.append(v))
        p = main.Plugin.__new__(main.Plugin)
        p.settings = {"idle_fps": True}
        p.phase, p.base, p.mult, p.game_started = "locked", 45, 2, 0.0
        p.tuning = False
        p.reader = types.SimpleNamespace(read=lambda s: [(45.0, 90.0)], hw=[])
        p.samples, p.tdp_samples, p.gpu_samples = [1], [1], [1]
        p.mango_cap = True
        p.device = {"max_hz": 120, "vrr": True}
        p.cur_info = {}
        p.settings_mode = None
        p._vrr = lambda: False
        p.applied = []
        p._apply = lambda: p.applied.append(1)
        p.idle_in = FakeIdle()
        self.p = p

    def tearDown(self):
        main.write_mango_limit, main.get_root_atoms, main.set_root_atom = self.orig

    def test_idle_and_back(self):
        p = self.p
        p.idle_in.quiet = 5
        self.assertFalse(p._idle_tick(1000))                      # ще мало тиші
        p.idle_in.quiet = 11
        self.assertTrue(p._idle_tick(1000))
        self.assertEqual(self.writes, [30])
        self.assertEqual(p.samples, [])                           # заміри паузи — геть
        p.idle_in.quiet = 0.5                                     # гравець ворухнувся
        self.assertFalse(p._idle_tick(1010))
        self.assertEqual(self.writes[-1], 45)                     # ліміт як був
        self.assertEqual(p.applied, [])                           # атоми gamescope не чіпаємо (ліміт гравця лишається)
        self.assertEqual(p.idle_back_t, 1010)

    def test_not_with_mako(self):
        p = self.p
        p.cur_info = {"ext_fg": 1}                                 # MAKO: лише MangoHud — посеред гри не чіпаємо
        p.idle_in.quiet = 60
        self.assertFalse(p._idle_tick(1000))
        self.assertEqual(self.writes, [])

    def test_not_while_tuning(self):
        p = self.p
        p.idle_in.quiet = 60
        p.tuning = True
        self.assertFalse(p._idle_tick(1000))
        self.assertEqual(self.writes, [])

    def test_not_when_low_base_or_start_or_off(self):
        p = self.p
        p.idle_in.quiet = 60
        p.base = 30
        self.assertFalse(p._idle_tick(1000))                      # уже 30 — нічого знижувати
        p.base = 45
        self.assertFalse(p._idle_tick(60))                        # перші 2 хв гри — ні
        p.settings["idle_fps"] = False
        self.assertFalse(p._idle_tick(1000))
        p.idle_in.available = False
        p.settings["idle_fps"] = True
        self.assertFalse(p._idle_tick(1000))                      # нема доступу до геймпада
        self.assertEqual(self.writes, [])


if __name__ == "__main__":
    unittest.main()


class Held(unittest.TestCase):
    def test_held_trigger_and_silent_pad(self):
        i = IDLE.InputIdle()
        i.scan_t = 1e18                                         # без сканування пристроїв
        self.assertEqual(i.poll(100.0), 0.0)                    # геймпад ще мовчить — не судимо
        i.seen = True
        i.abs[("e", 5)] = (5, 255)                              # курок затиснуто, подій більше немає
        i.last = 0.0
        self.assertEqual(i.poll(100.0), 0.0)
        i.abs[("e", 5)] = (5, 0)
        self.assertEqual(i.poll(150.0), 50.0)                   # відпустив — рахуємо тишу
        i.keys.add(("e", 304))
        self.assertEqual(i.poll(200.0), 0.0)                    # кнопку тримають
