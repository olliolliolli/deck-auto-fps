"""0.66: лише MAKO (VRR/екран у його іграх — його), після гри повертаємо лише своє, LAVD A/B,
справжні вати сходинок, одна метрика FPS."""
import logging
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
d = types.ModuleType("decky")
d.logger = logging.getLogger("t")
d.DECKY_USER_HOME = os.path.expanduser("~")
d.DECKY_PLUGIN_DIR = ROOT


async def _emit(*a, **k):
    pass


d.emit = _emit
sys.modules.setdefault("decky", d)
import main  # noqa: E402
import autofps_common as C  # noqa: E402


def plugin():
    p = main.Plugin.__new__(main.Plugin)
    p.settings = {"quality_target": "auto", "bat_mode": "vrr", "mode": "vrr"}
    p.device = {"id": "legion_go_s", "vrr": True, "max_hz": 120, "tiers": [30, 40, 60, 120],
                "quality_target": 40, "refresh_control": False}
    p.ac = False
    p.phase, p.sfg, p.mult, p.base = "locked", 2, 2, 60
    p._vrr = lambda: True
    p._out_fps = lambda: 120
    p._mango_cap_value = lambda: 60
    return p


class Display(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.atoms = {"GAMESCOPE_FPS_LIMIT": 0, "GAMESCOPE_VRR_ENABLED": 0}
        self.orig = (main.write_mango_limit, main.apply_display, main.get_root_atoms, main.set_root_atom)
        main.write_mango_limit = lambda v: self.calls.append(("mango", v))
        main.apply_display = lambda dev, lim, ref, vrr=None: self.calls.append(("disp", lim, vrr))
        main.get_root_atoms = lambda *n: {k: self.atoms.get(k) for k in n}
        main.set_root_atom = lambda n, v: self.calls.append(("set", n, v)) or True

    def tearDown(self):
        main.write_mango_limit, main.apply_display, main.get_root_atoms, main.set_root_atom = self.orig

    def test_mako_owns_display(self):
        p = plugin()
        p.cur_info = {"ext_fg": 1}
        p._apply()
        self.assertEqual(self.calls, [("mango", 60)])            # лише ліміт справжніх кадрів
        p._restore_display()
        self.assertNotIn("set", [c[0] for c in self.calls])     # атомів не писали — нічого не повертаємо

    def test_restore_only_ours(self):
        p = plugin()
        p.cur_info = {}
        p._apply()
        self.assertIn(("disp", 120, True), self.calls)
        self.atoms["GAMESCOPE_FPS_LIMIT"] = 120                  # стоїть наше
        self.atoms["GAMESCOPE_VRR_ENABLED"] = 1
        p._restore_display()
        self.assertIn(("set", "GAMESCOPE_FPS_LIMIT", 0), self.calls)
        self.assertIn(("set", "GAMESCOPE_VRR_ENABLED", 0), self.calls)
        # Steam уже поставив своє — не чіпаємо
        self.calls.clear()
        p._apply()
        self.atoms["GAMESCOPE_FPS_LIMIT"] = 45
        self.atoms["GAMESCOPE_VRR_ENABLED"] = 1
        p._restore_display()
        self.assertNotIn(("set", "GAMESCOPE_FPS_LIMIT", 0), self.calls)


class PowerRestore(unittest.TestCase):
    def test_tdp_not_restored_if_changed(self):
        p = plugin()
        restored = []
        p.pw = types.SimpleNamespace(available=True, levels=[{"profile": "low-power"}, {"profile": "balanced"}],
                                     current_profile=lambda: "performance", restore=lambda s: restored.append(s))
        p.tdp_orig, p.tdp_cur = {"profile": "performance"}, 0
        p._forget_orig = lambda k: None
        p._tdp_restore()
        self.assertEqual(restored, [])
        p.pw.current_profile = lambda: "low-power"
        p.tdp_orig = {"profile": "performance"}
        p._tdp_restore()
        self.assertEqual(restored, [{"profile": "performance"}])


class Lavd(unittest.TestCase):
    def test_decide(self):
        D = main.Plugin._sched_decide
        self.assertIsNone(D({"lavd": [{"p5": 50}], "none": [{"p5": 40}, {"p5": 40}]}))
        self.assertEqual(D({"lavd": [{"p5": 50}, {"p5": 52}], "none": [{"p5": 45}, {"p5": 46}]}), "lavd")
        self.assertEqual(D({"lavd": [{"p5": 45, "w": 10}, {"p5": 45, "w": 10}],
                            "none": [{"p5": 45, "w": 12}, {"p5": 45, "w": 12}]}), "lavd")
        self.assertEqual(D({"lavd": [{"p5": 44, "w": 12}, {"p5": 44, "w": 12}],
                            "none": [{"p5": 45, "w": 12}, {"p5": 45, "w": 12}]}), "none")

    def test_alternates_and_restores(self):
        p = plugin()
        p.appid, p.games = "7", {}
        p.settings["lavd_ab"] = True
        p._remember_orig = p._forget_orig = lambda *a: None
        st = {"cur": "none"}
        p.sched = types.SimpleNamespace(available=True, get=lambda: st["cur"],
                                        set=lambda v: st.update(cur=v) or True)
        p._sched_begin()
        self.assertEqual(st["cur"], "lavd")                       # перша сесія — з LAVD
        p.sess_win = [(60.0, 50.0, 10.0)] * 40
        orig = main._save_json
        main._save_json = lambda *a: None
        try:
            p._sched_end()
        finally:
            main._save_json = orig
        self.assertEqual(st["cur"], "none")                       # повернули як було
        self.assertEqual(len(p.games["7"]["sched"]["lavd"]), 1)
        p._sched_begin()
        self.assertEqual(p.sched_variant, "none")                 # наступна — без LAVD


class FakeIO:
    """Черга, яку тест «прокручує» вручну — як справжній потік io, але детерміновано."""
    def __init__(self):
        self.q = []

    def submit(self, fn):
        self.q.append(fn)

    def run(self):
        while self.q:
            self.q.pop(0)()


class LavdReview(unittest.TestCase):
    def mk(self):
        p = plugin()
        p.appid, p.games, p.io = "7", {}, FakeIO()
        p.settings["lavd_ab"] = True
        p.mem = {}
        p._remember_orig = lambda k, v: p.mem.setdefault(k, v)
        p._forget_orig = lambda k: p.mem.pop(k, None)
        p.st = {"cur": "none"}
        p.sched = types.SimpleNamespace(available=True, get=lambda: p.st["cur"],
                                        set=lambda v: p.st.update(cur=v) or True)
        p.sess_win = []
        return p

    def test_end_before_begin_job_ran_still_restores(self):
        p = self.mk()
        p._sched_begin()
        p._sched_end()                           # гра закрилась, черга ще не відпрацювала
        self.assertEqual(p.st["cur"], "none")
        p.io.run()
        self.assertEqual(p.st["cur"], "none")    # FIFO: спершу lavd, потім повернення
        self.assertEqual(p.mem, {})              # запис забуто лише після повернення

    def test_record_kept_if_restore_fails(self):
        p = self.mk()
        p._sched_begin()
        p.io.run()
        self.assertEqual(p.mem, {"sched": "none"})   # на диску — до зміни
        p.sched.set = lambda v: False
        p._sched_end()
        p.io.run()
        self.assertEqual(p.mem, {"sched": "none"})   # не повернули — запис лишається для старту

    def test_unknown_state_keeps_record(self):
        p = self.mk()
        p._sched_begin()
        p.io.run()
        p.sched.get = lambda: None               # steamosctl не відповів
        p._sched_end()
        p.io.run()
        self.assertEqual(p.mem, {"sched": "none"})

    def test_safe_mode_no_lavd(self):
        p = self.mk()
        p._sched_begin("safe")
        p.io.run()
        self.assertEqual(p.st["cur"], "none")
        self.assertIsNone(p.sched_variant)

    def test_crash_with_lavd_picks_none(self):
        p = self.mk()
        p._save = []
        p._sched_begin()
        p.io.run()
        orig = main._save_json
        main._save_json = lambda *a: None
        try:
            p._sched_end(crashed=True)
        finally:
            main._save_json = orig
        self.assertEqual(p.games["7"]["sched"]["pick"], "none")

    def test_decide_same_conditions_only(self):
        D = main.Plugin._sched_decide
        ab = {"lavd": [{"p5": 60, "cond": "ac:60:1"}, {"p5": 60, "cond": "ac:60:1"}],
              "none": [{"p5": 40, "cond": "bat:60:1"}, {"p5": 40, "cond": "bat:60:1"}]}
        self.assertIsNone(D(ab))                 # різні умови (зарядка/батарея) — не порівнюємо


class RestartDisplay(unittest.TestCase):
    def test_disp_orig_survives_restart(self):
        import json
        import tempfile
        tmp = tempfile.mkdtemp()
        p = plugin()
        p.RESTORE_FILE = os.path.join(tmp, "r.json")
        with open(p.RESTORE_FILE, "w") as f:
            json.dump({"display": {"GAMESCOPE_FPS_LIMIT": 0}}, f)
        p.pw = types.SimpleNamespace(available=False)
        p.gc = types.SimpleNamespace(available=False)
        p._restore_after_restart()
        self.assertEqual(p.disp_orig, {"GAMESCOPE_FPS_LIMIT": 0})   # не наш ліміт як «оригінал»
        with open(p.RESTORE_FILE) as f:
            self.assertIn("display", json.load(f))


class Watts(unittest.TestCase):
    def test_lower_level_not_cheaper_settles(self):
        p = plugin()
        p.appid, p.tdp_state, p.tdp_cur, p.tdp_key, p.tdp_floor = "1", "descending", 2, "k", -1
        p.pw = types.SimpleNamespace(key=lambda i: f"L{i}", levels=[{}, {}, {}])
        p.games = {"1": {"tdp_w": {"k": {"L2": 9.0, "L1": 8.8}}}}
        self.assertTrue(p._not_cheaper(1))                       # 8.8 Вт проти 9.0 — не економія
        p.games["1"]["tdp_w"]["k"]["L1"] = 7.0
        self.assertFalse(p._not_cheaper(1))                      # 2 Вт різниці — знижуємо
        self.assertFalse(p._not_cheaper(0))                      # не заміряно — як раніше


class Metric(unittest.TestCase):
    def test_window_stats(self):
        w = C.window_stats([60, 60, 30, 60])
        self.assertEqual(w["n"], 4)
        self.assertAlmostEqual(w["avg"], 52.5)
        self.assertLessEqual(w["p5"], w["p10"])
        self.assertEqual(C.window_stats([])["n"], 0)


class NoDeckMode(unittest.TestCase):
    def test_flag_and_wrapper(self):
        import tempfile
        tmp = tempfile.mkdtemp()
        old = main.CFG_DIR
        main.CFG_DIR = tmp
        try:
            p = plugin()
            p.settings = {"no_deck_mode": True}
            p._write_flags()
            self.assertTrue(os.path.isfile(os.path.join(tmp, "no_deck_mode")))
            p.settings = {"no_deck_mode": False}
            p._write_flags()
            self.assertFalse(os.path.exists(os.path.join(tmp, "no_deck_mode")))
        finally:
            main.CFG_DIR = old
        with open(os.path.join(ROOT, "defaults", "bin", "autofps"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn('if [ "$MODE" != "safe" ] && [ -f "$CFG/no_deck_mode" ]; then\n  export SteamDeck=0', text)


class NoLossless(unittest.TestCase):
    def test_no_lsfg_left(self):
        for rel in ("main.py", "defaults/bin/autofps", "defaults/bin/autofps_common.py", "src/index.tsx"):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
                text = f.read()
            for bad in ("write_lsfg", "lsfg_status", "export LSFGVK_CONFIG", "lsfg-vk-cli", "fg_allow_3x"):
                self.assertNotIn(bad, text, f"{rel}: {bad}")

    def test_wrapper_detects_mako(self):
        with open(os.path.join(ROOT, "defaults", "bin", "autofps"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn('[ "$ENABLE_MAKO" = "1" ] && [ "$DISABLE_MAKO" != "1" ]', text)
        self.assertIn('"fg_tool":"%s"', text)


if __name__ == "__main__":
    unittest.main()
