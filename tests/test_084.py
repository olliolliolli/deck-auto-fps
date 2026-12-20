"""0.84: міст Vulkan→DX12 без LatencyFlex."""
import os
import sys
import unittest

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
import hlx  # noqa: E402

CFG = 'r_xessQuality "7"\nr_renderHeight "900"\nr_renderWidth "1440"\nr_windowHeight "1200"\nr_windowWidth "1920"\nr_mode "21"\n'


class VkBridge(unittest.TestCase):
    def test_vk_ini_disables_lfx(self):
        self.assertEqual(hlx.VK_INI["fakenvapi.ForceReflex"], "1")
        self.assertEqual(hlx.VK_INI["Upscalers.VulkanUpscaler"], "ffx_12")


if __name__ == "__main__":
    unittest.main()
