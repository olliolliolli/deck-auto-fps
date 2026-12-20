"""1.0: запобіжник ізоляції тестів — прогін не створює й не змінює файлів у справжній домашній теці
(~/.config/autofps, ~/.cache/autofps, ~/.local/share/autofps). Файл — останній за абеткою: discover запускає його
після решти. Знімок «до» робить tests/_home.py при першому імпорті (до модулів плагіна)."""
import os
import unittest

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()


class HomeGuard(unittest.TestCase):
    def test_home_is_temporary(self):
        self.assertNotEqual(os.path.realpath(_home.HOME), os.path.realpath(_home.REAL_HOME))
        self.assertEqual(os.path.realpath(os.path.expanduser("~")), os.path.realpath(_home.HOME))
        import autofps_common as C
        real_cfg = os.path.realpath(os.path.join(_home.REAL_HOME, ".config", "autofps"))
        self.assertNotEqual(os.path.realpath(C.CFG_DIR), real_cfg)

    def test_real_home_untouched(self):
        after = _home.snapshot()
        new = sorted(set(after) - set(_home.BEFORE))
        changed = sorted(k for k in set(after) & set(_home.BEFORE) if after[k] != _home.BEFORE[k])
        self.assertEqual((new, changed), ([], []),
                         f"тести писали в справжню домашню теку {_home.REAL_HOME}: нові {new[:10]}, змінені {changed[:10]}")


if __name__ == "__main__":
    unittest.main()
