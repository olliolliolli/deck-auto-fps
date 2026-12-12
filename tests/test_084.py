"""0.84: id Tech — вихід апскейлера = вікно (без подвійного масштабування); міст Vulkan без LatencyFlex."""
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
import res_fix as R  # noqa: E402
import hlx  # noqa: E402

CFG = 'r_xessQuality "7"\nr_renderHeight "900"\nr_renderWidth "1440"\nr_windowHeight "1200"\nr_windowWidth "1920"\nr_mode "21"\n'


class IdTech(unittest.TestCase):
    def test_align(self):
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, "TheGreatCircleConfig.local")
            with open(p, "w", newline="\n") as f:
                f.write(CFG)
            self.assertEqual(R.fix_idtech(p, log=lambda *a: None), 1)
            with open(p) as f:
                t = f.read()
            self.assertIn('r_renderWidth "1920"', t)
            self.assertIn('r_renderHeight "1200"', t)
            self.assertIn('r_mode "21"', t)                       # решту не чіпаємо
            self.assertEqual(R.fix_idtech(p, log=lambda *a: None), 0)   # уже вирівняно
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_vk_ini_disables_lfx(self):
        self.assertEqual(hlx.VK_INI["fakenvapi.ForceReflex"], "1")
        self.assertEqual(hlx.VK_INI["Upscalers.VulkanUpscaler"], "ffx_12")


if __name__ == "__main__":
    unittest.main()
