"""0.77: Space Marine 2 (Saber Swarm) — SSF1 і підбір графіки через меню гри."""
import json
import os
import shutil
import sys
import tempfile
import unittest

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
import autotune as AT  # noqa: E402
import ssf  # noqa: E402

DATA = os.path.join(ROOT, "tests", "data", "sm2")


class Ssf(unittest.TestCase):
    def test_roundtrip_real_file(self):
        with open(os.path.join(DATA, "video_quality.cfg"), "rb") as f:
            blob = f.read()
        text = ssf.decode(blob)
        self.assertIn('"ShadowsQuality": "low"', text)
        self.assertEqual(ssf.encode(text), blob)                       # побайтово як у гри

    def test_bad_md5(self):
        with open(os.path.join(DATA, "video_quality.cfg"), "rb") as f:
            blob = bytearray(f.read())
        blob[-1] ^= 1
        with self.assertRaises(ssf.SSFError):
            ssf.decode(bytes(blob))


class Swarm(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.install = os.path.join(self.tmp, "Space Marine 2")
        os.makedirs(os.path.join(self.install, "client_pc", "root"))
        open(os.path.join(self.install, "Warhammer 40000 Space Marine 2.exe"), "w").close()
        self.compat = os.path.join(self.tmp, "compat")
        st = os.path.join(AT.user_root(self.compat), "AppData", "Local", "Saber", "Space Marine 2", "storage")
        self.menu = os.path.join(st, "user", "765", "MainLocal", "config", "platform_usr_settings.cfg")
        self.vq = os.path.join(st, "platform", "config", "video_quality.cfg")
        os.makedirs(os.path.dirname(self.menu))
        os.makedirs(os.path.dirname(self.vq))
        shutil.copy(os.path.join(DATA, "platform_usr_settings.cfg"), self.menu)
        shutil.copy(os.path.join(DATA, "video_quality.cfg"), self.vq)
        self.a = AT.SwarmAdapter(self.install, self.compat, {"res": [1920, 1200]})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_detect_and_read(self):
        self.assertTrue(AT.SwarmAdapter.detect(self.install))
        self.assertEqual(self.a.locate(), self.menu)
        v = self.a.read(self.menu)
        self.assertEqual((v["render"], v["shadows"], v["ssr"], v["textures"]), ("1", "0", "0", "1"))
        self.assertEqual(v["cpu.swarmQualityRef"], "LOW")

    def test_ladder_order(self):
        orig = {"render": "4", "shadows": "2", "ssr": "2", "fog": "2", "effects": "2", "ssao": "2",
                "details": "3", "textures": "3"}
        lad = self.a.ladder(orig)
        self.assertEqual(lad[0], orig)
        self.assertEqual((lad[1]["ssr"], lad[1]["shadows"]), ("1", "1"))      # спершу SSR і тіні
        self.assertEqual(lad[-1]["render"], "0")                             # ULTRA_PERFORMANCE — в кінці
        self.assertEqual(lad[-2]["render"], "1")
        self.assertTrue(all(s["textures"] == "3" for s in lad))               # текстури — лише через пам'ять
        self.a.bound = "cpu"
        cpu = self.a.ladder(dict(orig, **{"cpu.swarmQualityRef": "HIGH"}))
        self.assertEqual(cpu[1]["cpu.swarmQualityRef"], "LOW")

    def test_write_menu_only(self):
        with open(self.vq, "rb") as f:
            vq0 = f.read()
        vals = dict(self.a.read(self.menu), render="3", shadows="2", ssr="2")
        self.a.write(self.menu, vals)
        self.assertEqual(self.a.read(self.menu)["render"], "3")
        with open(self.menu, encoding="utf-8") as f:
            video = json.load(f)["PlatformUserSettings"]["Video"]
        self.assertEqual(video["shadowsQualityRef"], {"json_version": 1, "uid": "HIGH"})
        self.assertIsNone(video["upscalingSharpnessRef"])                     # чуже не чіпаємо
        with open(self.vq, "rb") as f:
            self.assertEqual(f.read(), vq0)                                   # робочий файл перебудує гра
        self.assertTrue(os.path.isfile(self.menu + ".autofps.bak"))

    def test_format_identical(self):
        with open(self.menu, encoding="utf-8") as f:
            raw = f.read()
        self.a.write(self.menu, self.a.read(self.menu) | {})                  # ті самі значення
        with open(self.menu, encoding="utf-8") as f:
            self.assertEqual(json.loads(f.read()), json.loads(raw))

    def test_hlx_ratio_freezes_render(self):
        import hlx
        orig = hlx.load_game
        hlx.load_game = lambda a: {"ratio": 2.0}
        try:
            lad = self.a.ladder({"render": "4", "shadows": "2"})
        finally:
            hlx.load_game = orig
        self.assertTrue(all("render" not in s for s in lad))

    def test_level_num(self):
        self.assertEqual([AT._level_num(x) for x in ("3", "-1", "LOW", "high", "x")], [3, -1, 0, 2, None])

    def test_restore_roundtrip(self):
        with open(self.vq, "rb") as f:
            orig_blob = f.read()
        orig = self.a.read(self.menu)
        self.a.write(self.menu, dict(orig, shadows="2"))
        self.a.restore(self.menu, orig)
        with open(self.vq, "rb") as f:
            self.assertEqual(ssf.decode(f.read()), ssf.decode(orig_blob))
        self.assertEqual(self.a.read(self.menu), orig)

    def test_mem_limited_textures(self):
        v = AT.mem_limited({"textures": "2", "shadows": "1"}, 1)
        self.assertEqual(v, {"textures": "1", "shadows": "1"})

    def test_null_ref_falls_back_to_working_file(self):
        with open(self.menu, encoding="utf-8") as f:
            data = json.load(f)
        data["PlatformUserSettings"]["Video"]["shadowsQualityRef"] = None
        with open(self.menu, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=3)
        self.assertEqual(self.a.read(self.menu)["shadows"], "0")              # з video_quality.cfg: low


if __name__ == "__main__":
    unittest.main()
