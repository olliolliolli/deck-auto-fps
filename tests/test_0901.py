"""0.90.1: трасування променів у загальній драбині (Ratchet & Clank: RTShadows / RTReflections /
RTAmbientOcclusion) ніколи не вмикається — на 780M воно з'їдало пам'ять і гра провалювалась крізь світ."""
import os
import shutil
import sys
import tempfile
import unittest

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "defaults", "bin"))
import generic_settings as G  # noqa: E402

B2 = chr(92) * 2   # у файлі user.reg — два зворотні слеші
REG = (
    "WINE REGISTRY Version 2\n"
    ";; All keys relative to User\n\n"
    "[Software" + B2 + "Insomniac Games" + B2 + "Ratchet & Clank - Rift Apart" + B2 + "Graphics] 1797637734\n"
    "#time=1dc6b2b5e6f0a00\n"
    "\"RTAmbientOcclusion\"=dword:00000000\n"
    "\"RTReflections\"=dword:00000000\n"
    "\"RTShadows\"=dword:00000000\n"
    "\"ShadowQuality\"=dword:00000003\n"
    "\"HairQuality\"=dword:00000003\n"
    "\"LevelOfDetail\"=dword:00000003\n"
    "\"TextureQuality\"=dword:00000002\n"
    "\"AmbientOcclusionQuality\"=dword:00000001\n\n"
)


class RayTracing(unittest.TestCase):
    def test_detector(self):
        for k in ("RTShadows", "RTReflections", "RTAmbientOcclusion", "RayTracing", "bRayTracing", "rt_gi"):
            self.assertTrue(G.is_rt(k), k)
        for k in ("ShadowQuality", "ArtQuality", "ShortRangeFX", "PortalQuality", "TextureQuality"):
            self.assertFalse(G.is_rt(k), k)
        self.assertTrue(G.is_rt("Software\\Insomniac Games\\Ratchet & Clank - Rift Apart\\Graphics\\RTShadows"))

    def test_ladder_never_enables_rt(self):
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, "user.reg")
            with open(p, "w", encoding="utf-8") as f:
                f.write(REG)
            a = G.GenericAdapter("", "", {}, G.FORMATS["winreg"], p)
            orig = a.read(p)
            rt = [k for k in orig if G.is_rt(k)]
            self.assertEqual(len(rt), 3, orig)
            for st in a.ladder(orig):
                for k in rt:
                    self.assertIn(str(st.get(k, orig[k])).lower(), ("0", "00000000", "dword:00000000"), (k, st.get(k)))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
