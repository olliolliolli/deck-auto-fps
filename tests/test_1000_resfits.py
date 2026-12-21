"""1.0: «1440×900 не діє» — хибно, коли гра виводить 16:9 у 1440×900 зі смугами (Romeo: 1440x810)."""
import os
import sys
import unittest

import _home  # noqa: E402  тимчасова домашня тека — до імпорту модулів плагіна
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
_home.isolate()
import autofps_common as C  # noqa: E402


class ResFits(unittest.TestCase):
    def test_letterbox_counts(self):
        self.assertTrue(C.res_fits("1440x810", "1440x900"))     # 16:9 у 16:10 — діє
        self.assertTrue(C.res_fits("1440x904", "1440x900"))     # вирівнювання
        self.assertTrue(C.res_fits("1350x900", "1440x900"))     # вужча гра — смуги збоку

    def test_native_does_not_count(self):
        self.assertFalse(C.res_fits("1920x1200", "1440x900"))
        self.assertFalse(C.res_fits("1920x1080", "1440x900"))
        self.assertFalse(C.res_fits("", "1440x900"))


if __name__ == "__main__":
    unittest.main()
