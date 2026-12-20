"""0.92: проактивні правила за рушіями (engine_rules.json) і уроки падінь (lessons.json) — тести аудитора,
адаптовані до репозиторію (C.game_facts і C.CFG_DIR підміняються, справжній autofps_common)."""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
import autofps_common as C  # noqa: E402
import engine_rules as ER  # noqa: E402

REG = "Software" + chr(92) + "Insomniac Games" + chr(92) + "R&C" + chr(92) + "Graphics" + chr(92)
FACTS = {"5008520": {}, "3489700": {"e": "Unreal Engine 4", "dx": ["12"]},
         "3287520": {"e": "Unreal Engine 5", "dx": ["12"], "ro": 1},
         "2694490": {"ac": "GGG", "dx": ["11", "12"], "vk": 1},
         "1895880": {"e": "Insomniac Engine", "dx": ["12"]},
         "379720": {"e": "id Tech 6", "vk": 1},
         "883710": {"e": "RE Engine", "dx": ["11", "12"]}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        for p in (mock.patch.object(C, "CFG_DIR", os.path.join(self.tmp, "cfg")),
                  mock.patch.object(C, "CACHE_DIR", os.path.join(self.tmp, "cache")),
                  mock.patch.object(C, "TUNE_FILE", os.path.join(self.tmp, "cfg", "tune.json")),
                  mock.patch.object(C, "game_facts", lambda a: dict(FACTS.get(str(a), {})))):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class T(Base):
    def test_exodus_never_above_user(self):
        orig = {k: "0" for k in ("sg.ViewDistanceQuality", "sg.ShadowQuality", "sg.TextureQuality", "sg.ShadingQuality")}
        orig["sg.ResolutionQuality"] = "50"
        lad = [{"sg.ResolutionQuality": "50", "sg.ViewDistanceQuality": "1", "sg.ShadowQuality": "1",
                "sg.TextureQuality": "1", "sg.ShadingQuality": "1"}]
        r = ER.for_game("5008520", adapter="unreal")
        out = r.clamp_ladder(lad, orig)
        self.assertEqual(out[0]["sg.ShadowQuality"], "0")
        self.assertEqual(out[0]["sg.ResolutionQuality"], "50")

    def test_sb_extra_not_raised_and_float_fmt(self):
        r = ER.for_game("3489700", adapter="unreal")
        out = r.clamp_ladder([{"x.CharacterObjectDetail": "2", "sg.ResolutionQuality": "100"}],
                             {"x.CharacterObjectDetail": "1", "sg.ResolutionQuality": "100.000000"})
        self.assertEqual(out[0]["x.CharacterObjectDetail"], "1")
        self.assertEqual(out[0]["sg.ResolutionQuality"], "100")

    def test_rc_rt_capped_even_if_user_had_on(self):
        r = ER.for_game("1895880", adapter="generic:winreg")
        lad = [{REG + "RTShadows": "1", REG + "HairQuality": "3"}, {REG + "RTShadows": "1", REG + "HairQuality": "2"}]
        out = r.clamp_ladder(lad, {REG + "RTShadows": "1", REG + "HairQuality": "2"})
        self.assertEqual(out[0][REG + "RTShadows"], "0")
        self.assertEqual(len(out), 1)            # дві сходинки стали однаковими — злились

    def test_words_scale(self):
        r = ER.for_game("1895880", adapter="generic:xmltext")
        out = r.clamp_ladder([{"ShadowQuality": "kSettingLevel_Ultra"}], {"ShadowQuality": "kSettingLevel_Medium"})
        self.assertEqual(out[0]["ShadowQuality"], "kSettingLevel_Medium")

    def test_lumen_denied_ue5_only(self):
        r5 = ER.for_game("3287520", adapter="unreal")
        self.assertFalse(r5.cvar_ok("r.Lumen.Reflections.Allow"))
        self.assertTrue(r5.cvar_ok("r.Lumen.TraceMeshSDFs"))
        self.assertFalse(r5.cvar_ok("r.Lumen.TraceMeshSDFs", force=True))
        self.assertTrue(r5.flag("force_ini") and r5.flag("lock"))
        r4 = ER.for_game("3489700", adapter="unreal")
        self.assertTrue(r4.cvar_ok("r.Lumen.Reflections.Allow"))

    def test_anticheat(self):
        r = ER.for_game("2694490")
        self.assertEqual(r.flag("hlx"), "risk_only")
        ok, why, _ = ER.allowed("2694490", "ue5_tweak", r.ctx, r)
        self.assertFalse(ok)

    def test_mako_vulkan_probation(self):
        r = ER.for_game("379720", mako=True)
        self.assertEqual(r.flag("mako"), "probation")
        self.assertIsNone(ER.for_game("379720", mako=False).flag("mako"))

    def test_unknown_condition_disables(self):
        self.assertFalse(ER.matches({"engin": "unreal"}, ER.context("1")))

    def test_learning_bisect_and_class(self):
        ctx = ER.context("5008520", adapter="unreal")
        ctx["engine"], ctx["ue"] = "unreal", "5.4"
        ER.record_session("5008520", ctx, {"hlx": "scaler", "mako": 1}, [])          # чистий запуск
        msg = ER.record_session("5008520", ctx, {"hlx": "scaler", "mako": 1, "ue5_tweak": 22, "ll": 40}, ["uecc"])
        self.assertIn("по одній", msg)
        self.assertEqual(ER.next_retest("5008520"), "ue5_tweak")
        # 0.92: перший у черзі повертається в цьому запуску (по одному), решта — вимкнені
        self.assertTrue(ER.allowed("5008520", "ue5_tweak", ctx)[0])
        self.assertFalse(ER.allowed("5008520", "ll", ctx)[0])
        msg = ER.record_session("5008520", ctx, {"hlx": "scaler", "mako": 1, "ue5_tweak": 22}, ["uecc"])
        self.assertIn("ue5_tweak", msg)
        self.assertFalse(ER.allowed("5008520", "ue5_tweak", ctx)[0])
        # інша гра UE 5.4: проба — спершу чистий запуск без твіку
        ctx2 = dict(ctx, appid="111")
        self.assertFalse(ER.allowed("111", "ue5_tweak", ctx2)[0])
        ER.record_session("111", ctx2, {"mako": 1}, [])
        ok, why, watch = ER.allowed("111", "ue5_tweak", ctx2)
        self.assertTrue(ok and watch)
        # UE 5.3 урок не зачіпає
        self.assertTrue(ER.allowed("222", "ue5_tweak", dict(ctx, appid="222", ue="5.3"))[0])

    def test_crash_identical_to_clean_not_ours(self):
        ctx = ER.context("1895880", adapter="generic:winreg")
        ER.record_session("1895880", ctx, {"hlx": "scaler"}, [])
        self.assertEqual(ER.record_session("1895880", ctx, {"hlx": "scaler"}, ["coredump"]), "")
        self.assertTrue(ER.allowed("1895880", "hlx", ctx)[0])

    def test_weak_signal_no_class(self):
        ctx = ER.context("1895880", adapter="generic:winreg")
        ER.record_session("1895880", ctx, {}, [])
        ER.record_session("1895880", ctx, {"graphics_up": 1}, ["abnormal_end"])
        self.assertTrue(ER.allowed("1895880", "graphics_up", ctx)[0])       # один слабкий сигнал — ще не вирок
        ER.record_session("1895880", ctx, {"graphics_up": 1}, ["abnormal_end"])
        # 0.95: повтор лише слабких сигналів — нагляд, а не вимкнення
        ok, _why, watch = ER.allowed("1895880", "graphics_up", ctx)
        self.assertTrue(ok and watch)
        self.assertTrue(ER.allowed("999", "graphics_up", dict(ctx, appid="999"))[0])

    def test_weak_signal_acts_on_retest(self):
        ctx = ER.context("5", adapter="generic:ini")
        ER.record_session("5", ctx, {}, [])
        ER.record_session("5", ctx, {"mako": 1, "hlx": "hlx-direct"}, ["coredump"])       # дві зміни — по одній
        self.assertEqual(ER.next_retest("5"), "mako")
        self.assertIn("mako", ER.record_session("5", ctx, {"mako": 1}, ["abnormal_end"]))   # повернений — слабкого досить
        self.assertEqual(ER._lessons()["games"]["5"]["off"]["mako"]["state"], "confirmed")

    def test_hang_alone_does_not_confirm_retest(self):
        # рев'ю 0.95: «зависла» / швидкий вихід з кодом 0 — не підтвердження винуватця
        ctx = ER.context("7", adapter="generic:ini")
        ER.record_session("7", ctx, {}, [])
        ER.record_session("7", ctx, {"mako": 1, "hlx": "hlx-direct"}, ["coredump"])
        self.assertEqual(ER.next_retest("7"), "mako")
        ER.record_session("7", ctx, {"mako": 1}, ["hang"])
        self.assertNotEqual((ER._lessons()["games"]["7"]["off"].get("mako") or {}).get("state"), "confirmed")
        ER.record_session("7", ctx, {"mako": 1}, ["fast_exit0"])
        self.assertNotEqual((ER._lessons()["games"]["7"]["off"].get("mako") or {}).get("state"), "confirmed")

    def test_watch_does_not_override_class_lesson(self):
        ctx = ER.context("8", adapter="generic:ini")
        d = ER._lessons()
        d["games"]["8"] = {"watch": {"mako": {"t": 1, "why": "на пробі"}}}
        C.save_json(ER.lessons_file(), d)
        self.assertTrue(ER.allowed("8", "mako", ctx)[0])           # лише нагляд — дозволено
        for a in ("101", "102"):                                    # дві інші ігри класу сильно падали з MAKO
            ER.record_session(a, ER.context(a, adapter="generic:ini"), {}, [])
            ER.record_session(a, ER.context(a, adapter="generic:ini"), {"mako": 1}, ["coredump"])
        if ER.scope_key(ER.context("101", adapter="generic:ini")) == ER.scope_key(ctx):
            ok = ER.allowed("8", "mako", ctx)[0]
            cl = ER._lessons()["classes"].get(ER.scope_key(ctx), {}).get("mako", {})
            if len(cl.get("games") or {}) >= ER.CLASS_CONFIRM_GAMES:
                self.assertFalse(ok)

    def test_retest_queue_not_stuck(self):
        ctx = ER.context("6", adapter="generic:ini")
        ER.record_session("6", ctx, {}, [])
        ER.record_session("6", ctx, {"graphics_up": 1, "mako": 1, "hlx": "hlx-scaler"}, ["coredump"])
        self.assertEqual(ER._lessons()["games"]["6"]["retest"], ["graphics_up", "mako", "hlx"])
        ER.record_session("6", ctx, {}, [])                  # графіку цього разу не підвищували — знято з черги
        g = ER._lessons()["games"]["6"]
        self.assertEqual(g["retest"], ["mako", "hlx"])
        self.assertNotIn("graphics_up", g["off"])
        ER.record_session("6", ctx, {}, [])                  # MAKO гравець вимкнув — у кінець, далі FSR 4
        self.assertEqual(ER._lessons()["games"]["6"]["retest"], ["hlx", "mako"])
        self.assertTrue(ER.allowed("6", "hlx", ctx)[0])
        ER.record_session("6", ctx, {"hlx": "hlx-scaler"}, [])
        self.assertEqual(ER._lessons()["games"]["6"]["retest"], ["mako"])
        self.assertNotIn("hlx", ER._lessons()["games"]["6"]["off"])

    def test_higher(self):
        self.assertTrue(ER.higher("3", "2"))
        self.assertFalse(ER.higher("2.000000", "2"))
        self.assertTrue(ER.higher("Ultra", "Medium"))
        self.assertIsNone(ER.higher("abc", "2"))

    def test_weak_signal_without_baseline_not_attributed(self):
        # R&C 19.12: перезавантаження посеред гри, чистого запуску для порівняння немає — MAKO / FSR 4 не винні
        ctx = ER.context("1895880", adapter="generic:winreg")
        self.assertEqual(ER.record_session("1895880", ctx, {"mako": 1, "hlx": "hlx-scaler"}, ["abnormal_end"]), "")
        self.assertTrue(ER.allowed("1895880", "mako", ctx)[0] and ER.allowed("1895880", "hlx", ctx)[0])
        self.assertEqual(len(ER._lessons()["games"]["1895880"]["crash"]), 1)      # але записано

    def test_ue_ok(self):
        self.assertTrue(ER._ue_ok("5", "5.4"))
        self.assertTrue(ER._ue_ok("5.3+", "5.4"))
        self.assertFalse(ER._ue_ok("5.4", "5"))
        self.assertFalse(ER._ue_ok("5", "4.27"))

    def test_user_allow_and_crash_again(self):
        ctx = ER.context("1895880", adapter="generic:winreg")
        ER.record_session("1895880", ctx, {}, [])
        ER.record_session("1895880", ctx, {"mako": 1}, ["fast_exit"])
        self.assertFalse(ER.allowed("1895880", "mako", ctx)[0])
        self.assertEqual([x["var"] for x in ER.lessons_for("1895880")], ["mako"])
        ER.user_allow("1895880", "mako")                   # «Увімкнути для цієї гри»
        self.assertTrue(ER.allowed("1895880", "mako", ctx)[0])
        self.assertEqual(ER.lessons_for("1895880"), [])
        ER.record_session("1895880", ctx, {"mako": 1}, ["fast_exit"])     # знову впала — урок знову діє
        self.assertFalse(ER.allowed("1895880", "mako", ctx)[0])

    def test_session_marks(self):
        with mock.patch.dict(os.environ, {"AUTOFPS_SESSION": "77-1"}):
            ER.mark("5", "ue5_tweak", 20)
            ER.mark("5", "intro_skip")
            ER.mark("5", "nonsense")
        self.assertEqual(ER.session_vars("77-1"), {"ue5_tweak": 20, "intro_skip": 1})
        self.assertEqual(ER.session_vars("other"), {})


if __name__ == "__main__":
    unittest.main(verbosity=1)
