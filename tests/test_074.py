"""0.74: радник енергії, gpu_metrics / fdinfo, економ (проба й відкат), гучніші динаміки."""
import logging
import os
import shutil
import sys
import tempfile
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
import advisor as ADV  # noqa: E402
import energy as EN  # noqa: E402
import audio as AU  # noqa: E402

BLOB = bytes.fromhex(
    "78000201261d391caf1b521c7d1bee1bc81b391ce11b2c1cbc1bffff301e000079f28770b60a0000c461ffffd108015b17"
    "023b05b0018c03f5024e042505910268072003a903a90320032003ffffffffffffffffffffffff040b040b2e09040b040b"
    "040b040b040b040bffff05000000ffffffffffffffff")

LEVELS = ["p:low-power:n", "p:balanced:n", "p:balanced:b", "p:performance:n", "p:performance:b"]


def rec(prof="p:performance:n", sys_w=36.2, soc=25.0, fps=40.0, gpu=75, bat_s=1800, br=35, **kw):
    r = {"bat_s": bat_s, "ac_s": 0, "ac_dis_s": 0, "base": 40, "mult": 2, "tv": False,
         "prof": {prof: {"s": bat_s, "sys": sys_w, "soc": soc, "gfx": 18.0, "cpu": 6.0, "misc": 2.0,
                         "rest": sys_w - soc, "fps": fps, "gpu": gpu, "br": br}},
         "mem": {}, "hlx": {}, "mako": {}, "mako_share": None}
    r.update(kw)
    return r


def tune(**kw):
    t = {"level": 0, "steps": 12, "bound": "gpu", "converged": True, "engine": "unreal5",
         "history": [{"level": 0, "p10": 38.0}, {"level": 3, "p10": 47.0}]}
    t.update(kw)
    return t


class Energy(unittest.TestCase):
    def test_gpu_metrics_blob(self):
        g = EN.parse_gpu_metrics(BLOB)
        self.assertAlmostEqual(g["socket_w"], 25.028)
        self.assertAlmostEqual(g["soc_w"], 2.257)
        self.assertAlmostEqual(g["cpu_w"], 7.05, places=2)
        self.assertAlmostEqual(g["gfx_busy"], 77.28)
        self.assertEqual(g["throttle"], 5)
        self.assertEqual(EN.throttle_kind(5), "power")
        self.assertEqual(EN.throttle_kind(0x10), "hot")

    def test_gpu_metrics_other_format(self):
        b = bytearray(BLOB)
        b[2] = 1                                  # формат v1 (дискретна) — не наш
        self.assertIsNone(EN.parse_gpu_metrics(bytes(b)))
        self.assertIsNone(EN.parse_gpu_metrics(BLOB[:60]))

    def test_fdinfo_dedup(self):
        t = "drm-client-id:\t7\ndrm-engine-gfx:\t1000 ns\ndrm-engine-compute:\t500 ns\n"
        u = "drm-client-id:\t8\ndrm-engine-gfx:\t10 ns\n"
        self.assertEqual(EN.parse_fdinfo([t, t, u]), 1510)        # той самий клієнт — один раз


class Advise(unittest.TestCase):
    def ctx(self, **kw):
        c = {"levels": LEVELS, "spl": {"performance": 23}, "wh_full": 54.0, "tune": tune(),
             "tdp_fps": {"p:balanced:b": 35.0}}
        c.update(kw)
        return c

    def test_eco_graphics(self):
        items = ADV.advise(rec(), self.ctx())
        eco = next(i for i in items if i["id"] == "eco_graphics")
        self.assertEqual(eco["action"]["kind"], "eco_trial")
        self.assertEqual(eco["action"]["to"], "p:balanced:b")
        self.assertGreaterEqual(eco["action"]["steps"], 1)
        self.assertLessEqual(eco["action"]["steps"], 4)
        self.assertGreater(eco["gain_w"], 3)
        self.assertGreater(eco["gain_min"], 20)

    def test_no_eco_when_cheapest_or_unmanaged_or_ac(self):
        self.assertFalse([i for i in ADV.advise(rec(prof="p:low-power:n"), self.ctx()) if i["id"] == "eco_graphics"])
        self.assertFalse([i for i in ADV.advise(rec(), self.ctx(levels=[])) if i["id"] == "eco_graphics"])
        r0 = rec(bat_s=0)
        r0["prof"] = {}
        self.assertFalse(ADV.advise(r0, self.ctx()))
        self.assertFalse([i for i in ADV.advise(rec(), self.ctx(tune=tune(bound="cpu"))) if i["id"] == "eco_graphics"])
        self.assertFalse([i for i in ADV.advise(rec(), self.ctx(eco={"state": "trial"})) if i["id"] == "eco_graphics"])

    def test_textures(self):
        r = rec(mem={"swap_min": 1.0, "swap_med": 3.9, "spikes": 20, "spikes_mem": 7})
        t = next(i for i in ADV.advise(r, self.ctx()) if i["id"] == "textures")
        self.assertEqual(t["action"]["kind"], "mem_drop")
        self.assertFalse([i for i in ADV.advise(r, self.ctx(tune=tune(mem_drop=1))) if i["id"] == "textures"])
        # 0.95.1: загальний адаптер (R&C, реєстр) — теж кнопка дії; гра без адаптера — лише порада
        g = next(i for i in ADV.advise(r, self.ctx(tune=tune(engine="generic:winreg"))) if i["id"] == "textures")
        self.assertEqual(g["action"]["kind"], "mem_drop")
        n = next(i for i in ADV.advise(r, self.ctx(tune=tune(engine="re"))) if i["id"] == "textures")
        self.assertIsNone(n["action"])

    def test_mako_and_render50(self):
        r = rec(gpu=95, hlx={"route": "scaler", "ratio": 0}, mako={"mult": 2, "perf": False}, mako_share=0.2)
        ids = [i["id"] for i in ADV.advise(r, self.ctx())]
        self.assertIn("render50", ids)
        self.assertIn("mako_cost", ids)

    def test_brightness_learned(self):
        m = ADV.learn_backlight({}, [[20, 1.0], [-15, -0.8], [30, 1.6]])
        self.assertAlmostEqual(m["b"], 0.05, places=2)
        b = next(i for i in ADV.advise(rec(br=80), self.ctx(model=m)) if i["id"] == "brightness")
        self.assertGreaterEqual(b["gain_w"], 1.0)

    def test_charger_needs_pd_fact(self):
        r = rec(ac_s=900, ac_dis_s=300)
        self.assertFalse([i for i in ADV.advise(r, self.ctx(pd_w=65)) if i["id"] == "charger"])
        self.assertTrue([i for i in ADV.advise(r, self.ctx(pd_w=45)) if i["id"] == "charger"])

    def test_visible_and_toast(self):
        it = {"id": "x", "sig": "a", "toast": True}
        self.assertFalse(ADV.visible([it], {"x": {"never": True, "sig": "a"}}))
        self.assertTrue(ADV.visible([dict(it, sig="b")], {"x": {"never": True, "sig": "a"}}))
        self.assertIsNone(ADV.pick_toast([it], {"_toast_t": 1e12}))
        self.assertEqual(ADV.pick_toast([it], {})["id"], "x")

    def test_sessagg(self):
        a = ADV.SessAgg("1", t0=0)
        for i in range(30):
            a.add({"prof": "p:performance:n", "sys": 36.0, "soc": 25.0, "rest": 11.0, "fps": 40, "gpu": 75,
                   "br": 35 if i < 15 else 55}, now=i * 5.0)
        r = a.finalize({"base": 40}, now=200)
        self.assertEqual(r["prof"]["p:performance:n"]["s"], 150)
        self.assertEqual(len(r["bl_pairs"]), 1)                     # гравець змінив яскравість — пара


class EcoTrial(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.orig = (main.TUNE_FILE, main.GAMES_FILE)
        main.TUNE_FILE = os.path.join(self.tmp, "tune.json")
        main.GAMES_FILE = os.path.join(self.tmp, "games.json")
        p = main.Plugin.__new__(main.Plugin)
        p.device = {"id": "legion_go_s"}
        p.games = {"7": {"tdp": {"legion_go_s:bat:80": "p:performance:n", "legion_go_s:ac:80": "p:performance:b"}}}
        main._save_json(main.TUNE_FILE, {"7:legion_go_s": {"level": 2, "steps": 12}})
        self.p = p

    def tearDown(self):
        main.TUNE_FILE, main.GAMES_FILE = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_trial_and_revert(self):
        p = self.p
        p._eco_trial("7", {"steps": 2, "base_w": 36.2})
        self.assertEqual(p._tune_entry("7")["level"], 4)
        self.assertNotIn("legion_go_s:bat:80", p.games["7"]["tdp"])       # живлення — підбір заново
        self.assertIn("legion_go_s:ac:80", p.games["7"]["tdp"])           # зарядку не чіпаємо
        self.assertEqual(p.games["7"]["eco"]["state"], "trial")
        p._eco_revert("7")
        self.assertEqual(p._tune_entry("7")["level"], 2)
        self.assertEqual(p.games["7"]["tdp"]["legion_go_s:bat:80"], "p:performance:n")
        self.assertNotIn("eco", p.games["7"])

    def test_eco_result(self):
        r = ADV.eco_result(rec(prof="p:balanced:b", sys_w=27.0, soc=15.5), {"base_w": 36.2}, 54.0)
        self.assertTrue(r["worth"])
        self.assertGreater(r["dm"], 25)
        r = ADV.eco_result(rec(sys_w=35.8), {"base_w": 36.2}, 54.0)
        self.assertFalse(r["worth"])


class ReviewFixes(unittest.TestCase):
    def test_remember_keeps_eco(self):
        tmp = tempfile.mkdtemp()
        orig = main.GAMES_FILE
        main.GAMES_FILE = os.path.join(tmp, "g.json")
        try:
            p = main.Plugin.__new__(main.Plugin)
            p.appid, p.base, p.mult, p.native_p10 = "7", 40, 2, 41.0
            p.device = {"id": "legion_go_s"}
            p.games = {"7": {"eco": {"state": "trial"}, "tdp_w": {"k": {}}, "tdp_fps": {"k": {}}, "tdp": {}}}
            p._remember()
            for k in ("eco", "tdp_w", "tdp_fps"):
                self.assertIn(k, p.games["7"])
        finally:
            main.GAMES_FILE = orig
            shutil.rmtree(tmp, ignore_errors=True)

    def test_bat_key(self):
        B = main.Plugin._bat_key
        self.assertTrue(B("legion_go_s:bat:80"))
        self.assertFalse(B("legion_go_s:ac:80"))
        self.assertFalse(B("legion_go_s:tv120:bat:60"))

    def test_tdp_save_skips_trial_started_mid_game(self):
        p = main.Plugin.__new__(main.Plugin)
        p.appid, p.tdp_cur, p.tdp_key, p.game_started = "7", 3, "legion_go_s:bat:80", 100.0
        p.games = {"7": {"eco": {"state": "trial", "t": 200}, "tdp": {}}}
        p._tdp_save()
        self.assertEqual(p.games["7"]["tdp"], {})

    def test_mako_share_tree(self):
        orig = (EN.comm, EN.drm_engine_ns, EN.drm_fds)
        names = {10: "SB.exe", 11: "mako-fg-host", 12: "wineserver"}
        ns = {10: [1000], 11: [100]}
        EN.comm = lambda p: names.get(p, "")
        EN.drm_fds = lambda p: ["3"]
        EN.drm_engine_ns = lambda p, fds: (ns[p].pop(0) if ns.get(p) else None)
        try:
            m = EN.MakoShare()
            self.assertIsNone(m.sample(1, now=1, tree=[10, 11, 12]))
            ns.update({10: [1900], 11: [200]})
            self.assertAlmostEqual(m.sample(1, now=2, tree=[10, 11, 12]), 0.1)
        finally:
            (EN.comm, EN.drm_engine_ns, EN.drm_fds) = orig

    def test_eco_result_uses_apu(self):
        eco = {"base_w": 36.2, "base_soc": 25.0, "base": 40}
        r = ADV.eco_result(rec(sys_w=33.0, soc=25.0, br=20), eco, 54.0)     # лише яскравість
        self.assertFalse(r["worth"])
        r = ADV.eco_result(rec(sys_w=27.0, soc=16.0, base=30), eco, 54.0)   # нижчий ліміт FPS
        self.assertFalse(r["worth"])
        r = ADV.eco_result(rec(sys_w=27.0, soc=16.0), eco, 54.0)
        self.assertTrue(r["worth"])


class Boost(unittest.TestCase):
    def test_speaker_sink_and_config(self):
        sinks = [{"name": "alsa_output.pci-0000_c3_00.6.HiFi__Headphones__sink",
                  "properties": {"alsa.components": "HDA:10ec0257,17aa3e14,00100001"}},
                 {"name": "alsa_output.pci-0000_c3_00.6.HiFi__Speaker__sink",
                  "properties": {"alsa.components": "HDA:10ec0257,17aa3e14,00100001"}},
                 {"name": "alsa_output.pci-0000_c3_00.1.hdmi", "properties": {"alsa.components": "HDA:1002aa01"}}]
        s = AU.speaker_sink(sinks)
        self.assertTrue(s.endswith("Speaker__sink"))
        self.assertIsNone(AU.speaker_sink(sinks[2:]))
        cfg = AU.boost_config(s, 9)
        self.assertIn('"gain (dB)" = 9.0', cfg)
        self.assertIn(f'filter.smart.target = {{ node.name = "{s}" }}', cfg)
        self.assertIn("nofail", cfg)

    def test_boost_rollback_when_not_live(self):
        tmp = tempfile.mkdtemp()
        orig = (AU.boost_path, AU._pactl_json, AU._restart, AU._boost_live, AU._foreign_filters, AU.CAPS)
        calls = []
        AU.boost_path = lambda: os.path.join(tmp, "b.conf")
        AU._pactl_json = lambda *a: [{"name": "x.Speaker__sink", "properties": {"alsa.components": "HDA:10ec0257,1"}}]
        AU._restart = lambda u: calls.append(u)
        AU._boost_live = lambda: False
        AU._foreign_filters = lambda: []
        AU.CAPS = __file__
        try:
            with self.assertRaises(RuntimeError):
                AU.set_speaker_boost(9, sleep=lambda s: None, wait_s=1.0)
            self.assertFalse(os.path.exists(os.path.join(tmp, "b.conf")))   # відкат
            self.assertEqual(len(calls), 2)
            AU._boost_live = lambda: True
            self.assertEqual(AU.set_speaker_boost(12, sleep=lambda s: None), 12)
            self.assertEqual(AU.boost_db(), 12)
            self.assertEqual(AU.set_speaker_boost(0), 0)
            self.assertEqual(AU.boost_db(), 0)
            AU.set_speaker_boost(6, sleep=lambda s: None)
            AU._restart = lambda u: (_ for _ in ()).throw(RuntimeError("timeout")) if AU.boost_db() == 9 else None
            with self.assertRaises(RuntimeError):
                AU.set_speaker_boost(9, sleep=lambda s: None)
            self.assertEqual(AU.boost_db(), 6)                              # повернуто попередні +6
            AU._restart = lambda u: calls.append(u)
            AU._foreign_filters = lambda: ["valve-eq.conf"]
            with self.assertRaises(RuntimeError):
                AU.set_speaker_boost(9)
        finally:
            (AU.boost_path, AU._pactl_json, AU._restart, AU._boost_live, AU._foreign_filters, AU.CAPS) = orig
            shutil.rmtree(tmp, ignore_errors=True)


class Flags(unittest.TestCase):
    def test_no_deck_flag_written(self):
        tmp = tempfile.mkdtemp()
        orig = main.CFG_DIR
        main.CFG_DIR = tmp
        try:
            p = main.Plugin.__new__(main.Plugin)
            p.settings = {"no_deck_mode": True}
            p._write_flags()
            self.assertTrue(os.path.isfile(os.path.join(tmp, "no_deck_mode")))
        finally:
            main.CFG_DIR = orig
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
