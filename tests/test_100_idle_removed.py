"""1.0: функцію «30 FPS, коли не граєш» прибрано повністю. War in the North (20.12, Proton-CachyOS, без MAKO): детектор читав
лише віртуальний геймпад Steam, а ця гра отримує ввід іншим шляхом — AutoFPS вважав, що гравець не грає, і посеред гри
перемикав ліміт 60↔30. Тепер: ні налаштування idle_fps (старий ключ зникає з settings.json), ні idle.py, ні гілок
бездіяльності в ліміті, живленні, замірах і моніторі."""
import asyncio
import importlib.util
import os
import time
import unittest
from unittest import mock

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
import test_100_stable as ST  # noqa: E402  спільне оточення (decky, ізольована домашня тека, FakePw)

main = ST.main
ROOT = ST.ROOT
HOME = _home.isolate()                     # та сама тимчасова тека, що й у test_100_stable


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


class SettingGone(unittest.TestCase):
    def test_not_a_setting_anymore(self):
        self.assertNotIn("idle_fps", main.DEFAULT_SETTINGS)
        self.assertIn("idle_fps", main.REMOVED_SETTINGS)          # старий ключ прибирається з settings.json
        p = main.Plugin.__new__(main.Plugin)
        p.settings = dict(main.DEFAULT_SETTINGS)
        with mock.patch.object(main, "_save_json") as save:
            self.assertFalse(asyncio.run(p.set_setting("idle_fps", True)))
        save.assert_not_called()
        self.assertNotIn("idle_fps", p.settings)

    def test_no_code_left(self):
        self.assertFalse(os.path.exists(os.path.join(ROOT, "defaults", "bin", "idle.py")))
        self.assertIsNone(importlib.util.find_spec("idle"))
        self.assertFalse(hasattr(main, "IDLE"))
        for name in ("_idle_tick", "_idle_end", "IDLE_S", "IDLE_FPS"):
            self.assertFalse(hasattr(main.Plugin, name), name)
        src = _read("main.py")
        for bad in ("idle_in", "idle_back_t", "idle_tail", 'getattr(self, "idle"', "self.idle =", "першого руху"):
            self.assertNotIn(bad, src, bad)

    def test_menu_has_no_toggle(self):
        for f in (("src", "index.tsx"), ("src", "types.ts"), ("README.md",)):
            text = _read(*f)
            self.assertNotIn("idle_fps", text, f)
            self.assertNotIn("коли не граєш", text, f)


class NoPauseBranches(ST.Base):
    def test_stale_idle_flags_do_not_block_decisions(self):
        # старі атрибути (напр. після оновлення плагіна посеред сесії) більше ні на що не впливають
        p = self.plugin()
        now = time.time()
        p.idle, p.idle_back_t = True, now
        p.perf_typical = None
        ok, med, _gpu = p._perf_check([40.0] * 20, [85.0] * 20, now, learn=False)
        self.assertTrue(ok)
        self.assertAlmostEqual(med, 40.0)


if __name__ == "__main__":
    unittest.main()
