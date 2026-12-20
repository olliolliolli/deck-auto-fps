"""0.92: правила рушіїв у модулях (autotune, Engine.ini, UE5 твік, FSR 4, обгортка), уроки падінь після гри й
обірвані сесії, точність за аудитом (never-above-user, історія замірів, гармонійне середнє, UECC за сесію,
пам'ять для generic, Nexus, рівень ≥3, безпечний режим, Unity, залишки видалених ігор)."""
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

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
import autofps_common as C  # noqa: E402
import autotune as AT  # noqa: E402
import engine_rules as ER  # noqa: E402
import generic_settings as G  # noqa: E402
import hlx as H  # noqa: E402
import ue_tweaks as UE  # noqa: E402

WRAPPER = os.path.join(ROOT, "defaults", "bin", "autofps")
DEV = {"id": "legion_go_s", "start_level": 0, "res": [1920, 1200], "max_hz": 120, "vrr": True,
       "quality_target": 40, "tiers": [30, 40, 60, 120]}
REG = "Software" + chr(92) + "Insomniac Games" + chr(92) + "R&C" + chr(92) + "Graphics" + chr(92)
BASH_OK = shutil.which("bash") and (sys.platform != "win32" or os.environ.get("AUTOFPS_BASH_TESTS"))


class Tmp(unittest.TestCase):
    facts = {}

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = os.path.join(self.tmp, "cfg")
        self.cache = os.path.join(self.tmp, "cache")
        os.makedirs(self.cfg)
        os.makedirs(self.cache)
        facts = self.facts
        pts = [mock.patch.object(C, "HOME", os.path.join(self.tmp, "home")),
               mock.patch.object(C, "CFG_DIR", self.cfg),
               mock.patch.object(C, "CACHE_DIR", self.cache),
               mock.patch.object(C, "TUNE_FILE", os.path.join(self.cfg, "tune.json")),
               mock.patch.object(C, "SETTINGS_FILE", os.path.join(self.cfg, "settings.json")),
               mock.patch.object(C, "GAME_SETTINGS_FILE", os.path.join(self.cfg, "game_settings.json")),
               mock.patch.object(C, "game_facts", lambda a: dict(facts.get(str(a), {}))),
               mock.patch.object(UE, "STATE_FILE", os.path.join(self.cfg, "ue_tweaks.json")),
               mock.patch.object(UE, "UNITY_STATE", os.path.join(self.cfg, "unity_tweaks.json"))]
        for p in pts:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        for r, _d, files in os.walk(self.tmp):
            for f in files:
                try:
                    os.chmod(os.path.join(r, f), 0o644)
                except OSError:
                    pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, path, text, mode="w"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8"})) as f:
            f.write(text)
        return path

    def ue_game(self, name="Exodus", ue=b"++UE5+Release-5.4", sg=None, extra=""):
        install = os.path.join(self.tmp, "lib", "steamapps", "common", name)
        self.write(os.path.join(install, name, "Binaries", "Win64", f"{name}-Win64-Shipping.exe"), b"MZ" + ue, "wb")
        compat = os.path.join(self.tmp, "compat")
        gus = os.path.join(AT.user_root(compat), "AppData", "Local", name, "Saved", "Config", "Windows",
                           "GameUserSettings.ini")
        sg = sg or {}
        self.write(gus, "[ScalabilityGroups]\n" + "".join(f"{k}={v}\n" for k, v in sg.items()) + extra)
        return install, compat, gus


# ------------------------------------------------------------------ правила на фікстурах інцидентів

class RulesOnIncidents(Tmp):
    facts = {"1091500": {"e": "REDengine", "dx": ["12"]}, "2694490": {"ac": "GGG", "dx": ["11", "12"], "vk": 1},
             "2183900": {"ac": "Easy Anti-Cheat", "dx": ["12"], "e": "Swarm Engine"},
             "883710": {"e": "RE Engine", "dx": ["11", "12"]}, "3287520": {"e": "Unreal Engine 5", "dx": ["12"], "ro": 1},
             "1895880": {"e": "Insomniac Engine", "dx": ["12"]}, "777": {"e": "Some Engine", "ro": 1, "dx": ["11"]}}

    def test_rules_file_valid(self):
        rules = ER.load_rules()
        self.assertEqual(len(rules), 12)
        ids = [r["id"] for r in rules]
        self.assertEqual(len(ids), len(set(ids)))
        for r in rules:                                    # опечатка в умові вимкнула б правило мовчки
            self.assertTrue(set(r.get("when") or {}) <= set(ER.KNOWN_WHEN), r["id"])
            self.assertIn(r["status"], ("verified", "inferred"))
            self.assertTrue(r.get("src") and r.get("why"), r["id"])

    def test_ue_save_overrides_ng2b(self):
        r = ER.for_game("3287520", adapter="unreal")
        self.assertIn("ng2b-save-overrides", r.ids)
        self.assertTrue(r.flag("force_ini") and r.flag("lock") and r.flag("keep_engine_ini_lock"))

    def test_pcgw_ro_does_not_lock(self):
        # PCGW «ro» точне ~4/231 (рев'ю 0.61.1), блокування ламало збереження звуку й керування —
        # лише підказка в самоперевірці, правило нічого не блокує і не вмикає force_ini
        r = ER.for_game("777", adapter="generic:ini")
        self.assertFalse(r.flag("lock"))
        self.assertFalse(r.flag("force_ini"))

    def test_anticheat_sm2(self):
        r = ER.for_game("2183900")
        for v in ("ue5_tweak", "clean_picture", "unity_tweak", "intro_skip"):
            self.assertEqual(r.flag(v), "off")
        self.assertEqual(r.flag("hlx"), "risk_only")

    def test_ggg_online(self):
        r = ER.for_game("2694490")
        self.assertIn("ggg-online", r.ids)
        self.assertEqual(r.flag("hlx_route"), "direct_only")

    def test_re_engine_reframework(self):
        inst = os.path.join(self.tmp, "re2")
        self.write(os.path.join(inst, "re_chunk_000.pak"), "x")
        self.assertTrue(ER.for_game("883710", inst, route="direct").flag("hlx_ref"))
        self.assertFalse(bool(ER.for_game("883710", inst, route="scaler").flag("hlx_ref")))
        self.assertTrue(H.needs_ref("883710", inst))

    def test_pso_cache_denied_ue5(self):
        inst, _c, _g = self.ue_game()
        r = ER.for_game("5008520", inst, adapter="unreal")
        self.assertEqual(r.ctx["ue"], "5.4")
        self.assertFalse(r.cvar_ok("D3D12.PSO.DiskCache"))
        self.assertTrue(all(r.cvar_ok(k) for k, _v in r.filter_tweaks(UE.TWEAKS)))

    def test_rc_generic_mem_rt_first(self):
        r = ER.for_game("1895880", adapter="generic:winreg")
        self.assertEqual(r.flag("mem"), "rt_first")

        class FakeGeneric:
            engine = "generic:winreg"
            cfg = "x"
            fmt_cls = staticmethod(lambda p: None)

            @staticmethod
            def _settings_of(_fmt):
                return {REG + "TextureQuality": (["0", "1", "2", "3"], "C", False),
                        REG + "HairQuality": (["0", "1", "2", "3"], "B", False),
                        REG + "ShadowQuality": (["0", "1", "2", "3"], "A", False)}
        vals = {REG + "TextureQuality": "3", REG + "HairQuality": "2", REG + "ShadowQuality": "3"}
        out = AT.mem_limited(vals, 1, FakeGeneric())
        self.assertEqual(out[REG + "TextureQuality"], "2")
        self.assertEqual(out[REG + "HairQuality"], "1")
        self.assertEqual(out[REG + "ShadowQuality"], "3")
        self.assertIn("generic", main.MEM_ENGINES)                    # захист пам'яті в main — і для generic:

    def launch(self, appid, mako, args=(), env=None):
        out = []
        with mock.patch.dict(os.environ, env or {}), mock.patch("builtins.print", lambda *a, **k: out.append(" ".join(map(str, a)))):
            ER._launch(appid, mako, list(args))
        return out

    def test_redlauncher_skip_arg(self):
        self.assertIn("ARG=--launcher-skip", self.launch("1091500", False))
        self.assertEqual(self.launch("1091500", False, ["x", "--launcher-skip"]), [])
        with open(WRAPPER, encoding="utf-8") as f:
            s = f.read()
        self.assertNotIn("Cyberpunk: --launcher-skip\"", s)                          # старий блок прибрано
        self.assertIn('[ -z "${ER_OUT:-}" ] && [ "$APPID" = "1091500" ]', s)        # лише запас без правил

    def test_own_dynres_note(self):
        compat = os.path.join(self.tmp, "c")
        self.write(os.path.join(compat, "pfx", "drive_c", "users", "steamuser", "Documents", "My Games",
                                "Resonance", "ENGINESETTINGS"), "DynamicSettings 1")
        out = self.launch("3762296189", False, env={"AUTOFPS_COMPAT": compat})
        self.assertTrue(any(x.startswith("NOTE=") for x in out))

    def test_mako_lesson_launch(self):
        ctx = ER.context("379720")
        ER.record_session("379720", ctx, {}, [])
        self.assertEqual(self.launch("379720", True), [])
        ER.record_session("379720", ctx, {"mako": 1}, ["fast_exit"])
        out = self.launch("379720", True)
        self.assertTrue(out and out[0].startswith("MAKO=off"))
        self.assertEqual(self.launch("379720", False), [])          # MAKO і так вимкнено — нічого


# ------------------------------------------------------------------ autotune: never-above-user, історія, extra_max

class AutotuneRules(Tmp):
    def run_at(self, appid, install, compat):
        with mock.patch.object(AT, "find_install", lambda a: install), \
                mock.patch.object(AT, "find_compat", lambda a: compat):
            AT.run(appid, [], device=dict(DEV), log=lambda *a: None)
        return C.load_json(C.TUNE_FILE, {})[f"{appid}:legion_go_s"]

    def test_exodus_written_not_above_original(self):
        orig = {k: "0" for k in AT.UE_KEYS}
        orig["sg.ResolutionQuality"] = "50"
        install, compat, gus = self.ue_game(sg=orig, extra="[/Script/Exodus.Settings]\nCharacterDetailQuality=0\n")
        for _ in range(3):                                   # кілька запусків підбору — і жоден не вище
            e = self.run_at("5008520", install, compat)
            cur = AT.read_ini_section(gus, "ScalabilityGroups")
            for k in AT.UE_KEYS:
                self.assertLessEqual(float(cur[k]), float(orig[k]), k)
            for k, v in e["applied_values"].items():
                if k in orig:
                    self.assertLessEqual(float(v), float(orig[k]), k)
            self.assertEqual(AT.read_ini_section(gus, "/Script/Exodus.Settings")["CharacterDetailQuality"], "0")
            self.assertIn("never-above-user", e["rules"])
            self.assertIn("ladder_vals", e)
            e["last"] = {"level": e["level"], "p10": 20.0}
            tune = C.load_json(C.TUNE_FILE, {})
            tune["5008520:legion_go_s"] = e
            C.save_json(C.TUNE_FILE, tune)

    def test_extra_max_not_from_our_writes(self):
        sg = {k: "3" for k in AT.UE_KEYS}
        install, compat, gus = self.ue_game(sg=sg, extra="[/Script/Exodus.Settings]\nCharacterDetailQuality=1\n")
        e = self.run_at("5008520", install, compat)
        self.assertEqual(e["extra_max"].get("x.CharacterDetailQuality"), 1)
        # наш запис значення 2 (уявно) — не стеля: файл = applied_values → extra_max не росте
        tune = C.load_json(C.TUNE_FILE, {})
        tune["5008520:legion_go_s"]["applied_values"]["x.CharacterDetailQuality"] = "2"
        C.save_json(C.TUNE_FILE, tune)
        with open(gus, encoding="utf-8") as f:
            text = f.read().replace("CharacterDetailQuality=1", "CharacterDetailQuality=2")
        os.chmod(gus, 0o644)
        with open(gus, "w", encoding="utf-8") as f:
            f.write(text)
        e = self.run_at("5008520", install, compat)
        self.assertEqual(e["extra_max"].get("x.CharacterDetailQuality"), 1)

    def test_generic_toggle_not_enabled_above_user(self):
        ini = self.write(os.path.join(self.tmp, "g", "settings.ini"),
                         "[Graphics]\nAmbientOcclusion=false\nScreenSpaceReflections=true\n")
        a = G.GenericAdapter("", "", dict(DEV), G.IniFmt, ini)
        orig = a.read(ini)
        self.assertEqual(orig.get("Graphics/AmbientOcclusion"), "false")
        for st in a.ladder(orig):
            self.assertEqual(st.get("Graphics/AmbientOcclusion"), "false")       # не вмикаємо вимкнене гравцем
        xm = {}
        a.update_max(xm, ours={"Graphics/ScreenSpaceReflections": "true"})
        self.assertNotIn("Graphics/ScreenSpaceReflections", xm)                  # наш запис — не стеля

    def test_history_kept_when_ladder_shrinks(self):
        old = [{"a": "3", "b": "3"}, {"a": "2", "b": "3"}, {"a": "1", "b": "3"}, {"a": "0", "b": "3"}]
        new = [{"a": "1", "b": "3"}, {"a": "0", "b": "3"}]                     # правило злило 0–2 в одну
        e = {"history": [{"level": 1, "p10": 30.0}, {"level": 3, "p10": 41.0}], "failed": [1], "ok": [3],
             "level": 3, "applied_level": 3, "converged": True}
        self.assertTrue(AT.ladder_remap(e, old, new))
        self.assertEqual([h["level"] for h in e["history"]], [0, 1])
        # «не тягнула» важча сходинка 2 → злита з легшою 1 рівня гравця: легша від цього не «не тягне»
        self.assertEqual((e["failed"], e["ok"], e["level"]), ([], [1], 1))
        self.assertNotIn("converged", e)

    def test_remap_ok_not_moved_to_heavier(self):
        old = [{"a": "2"}, {"a": "1"}, {"a": "0"}]
        new = [{"a": "2"}, {"a": "1"}]                     # низ обрізано: 0 → найближча 1 (важча)
        e = {"history": [], "ok": [2], "failed": [0], "rough": [0]}
        AT.ladder_remap(e, old, new)
        self.assertEqual(e["ok"], [])                       # «тягне» на легшій ≠ «тягне» на важчій
        self.assertEqual((e["failed"], e["rough"]), ([0], [0]))

    def test_legacy_sig_with_len_not_reset(self):
        e = {"ladder_sig": "12:False:hh2:[1920, 1200]:gpu", "history": [{"level": 2, "p10": 33}]}
        AT.ladder_reset(e, AT.ladder_sig([{"x": 1}], {"res": [1920, 1200]}, {}))
        self.assertEqual(e["history"], [{"level": 2, "p10": 33}])
        self.assertEqual(e["legacy_len"], 12)

    def test_quiet_res_archive(self):
        e = {"ladder_sig": "False:hh2:[1920, 1200]:gpu", "history": [{"level": 4, "p10": 31}], "ok": [4], "level": 4}
        AT.ladder_reset(e, "False:hh2:[1440, 900]:gpu")                          # тихий режим 1440×900
        self.assertNotIn("history", e)
        e.update(history=[{"level": 1, "p10": 44}], level=1)
        AT.ladder_reset(e, "False:hh2:[1920, 1200]:gpu")                         # назад — заміри повернулись
        self.assertEqual(e["history"], [{"level": 4, "p10": 31}])
        self.assertEqual((e["ok"], e["level"]), ([4], 4))
        AT.ladder_reset(e, "False:hh2:[1440, 900]:gpu")
        self.assertEqual(e["history"], [{"level": 1, "p10": 44}])

    def test_graphics_up_blocked_by_lesson(self):
        sg = {k: "3" for k in AT.UE_KEYS}
        install, compat, gus = self.ue_game(sg=sg)
        e = self.run_at("5008520", install, compat)
        ctx = ER.context("5008520", install, compat, adapter="unreal")
        ER.record_session("5008520", ctx, {}, [])
        ER.record_session("5008520", ctx, {"graphics_up": 1}, ["coredump"])
        tune = C.load_json(C.TUNE_FILE, {})
        tune["5008520:legion_go_s"].update(level=5, applied_level=5, history=[{"level": 5, "p10": 80.0}],
                                           ok=[5], converged=False, last={"level": 5, "p10": 80.0})
        C.save_json(C.TUNE_FILE, tune)
        e = self.run_at("5008520", install, compat)
        self.assertEqual(e["applied_level"], 5)
        self.assertIn("не підвищую", e["note"])

    def test_nexus_first_launch_not_native(self):
        compat = os.path.join(self.tmp, "nx")
        self.assertFalse(AT._windows_game(compat, ["/x/launch-game"]))
        with mock.patch.dict(os.environ, {"AUTOFPS_COMPAT": compat}):
            self.assertTrue(AT._windows_game(compat, ["/x/launch-game"]))

    def test_user_raise_in_menu_is_new_ceiling(self):
        sg = {k: "1" for k in AT.UE_KEYS}
        sg["sg.ResolutionQuality"] = "100"
        install, compat, gus = self.ue_game(sg=sg)
        e = self.run_at("5008520", install, compat)
        self.assertEqual(e["original"]["sg.ShadowQuality"], "1")
        os.chmod(gus, 0o644)                                       # гравець у меню гри: тіні 1 → 3
        with open(gus, encoding="utf-8") as f:
            text = f.read()
        with open(gus, "w", encoding="utf-8") as f:
            f.write(re.sub(r"sg\.ShadowQuality=\d", "sg.ShadowQuality=3", text))
        e = self.run_at("5008520", install, compat)
        self.assertEqual(e["original"]["sg.ShadowQuality"], "3")
        self.assertIn("нова стеля", e["note"])
        self.assertEqual(AT.read_ini_section(gus, "ScalabilityGroups")["sg.ShadowQuality"], "3")

    def test_harmonic_mean_ignores_loading_frame(self):
        # R&C 01:01: медіана 39,9, а один кадр завантаження обвалював гармонійне до 0,2
        self.assertGreaterEqual(C.hmean([40.0] * 40 + [0.05]), 38.0)
        self.assertGreaterEqual(C.window_stats([40.0] * 40 + [0.05])["avg"], 38.0)

    def test_harmonic_mean(self):
        self.assertAlmostEqual(C.hmean([60, 30]), 40.0)
        self.assertAlmostEqual(C.window_stats([60, 30])["avg"], 40.0)
        self.assertEqual(C.hmean([]), 0.0)


# ------------------------------------------------------------------ Engine.ini: force_ini, P0-3, UECC

class EngineIni(Tmp):
    facts = {"3287520": {"e": "Unreal Engine 5", "dx": ["12"], "ro": 1}}

    def test_force_ini_rule_and_lumen_denied(self):
        sg = {k: "3" for k in AT.UE_KEYS}
        install, compat, gus = self.ue_game("NINJAGAIDEN2BLACK", sg=sg)
        with mock.patch.object(AT, "find_install", lambda a: install), mock.patch.object(AT, "find_compat", lambda a: compat):
            AT.run("3287520", [], device=dict(DEV), log=lambda *a: None)
        e = C.load_json(C.TUNE_FILE, {})["3287520:legion_go_s"]
        self.assertTrue(e["force_ini"])                       # з першого запуску, без «гра перезаписала»
        self.assertFalse(os.access(gus, os.W_OK))             # lock з правила
        eng = os.path.join(os.path.dirname(gus), "Engine.ini")
        with open(eng, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("sg.ShadowQuality=3", text)             # графіка через Engine.ini
        self.assertNotIn("r.Lumen", text)
        self.assertNotIn("r.Shadow.CSM.MaxCascades", text)   # рівень 3 — без наших r.* (важчі за Epic)

    def test_tweak_off_keeps_engine_ini_locked(self):
        sg = {k: "1" for k in AT.UE_KEYS}
        install, compat, gus = self.ue_game("NINJAGAIDEN2BLACK", sg=sg)
        eng = self.write(os.path.join(os.path.dirname(gus), "Engine.ini"),
                         "[SystemSettings]\n" + UE.BEGIN + "\nr.OneFrameThreadLag=1\n" + UE.END + "\n")
        os.chmod(eng, 0o444)
        C.save_json(C.TUNE_FILE, {"3287520:legion_go_s": {"force_ini": True, "engine": "unreal"}})
        C.save_json(C.SETTINGS_FILE, {"ue5_tweak": False})
        with mock.patch.object(UE.T, "find_install", lambda a: install), mock.patch.object(UE.T, "find_compat", lambda a: compat):
            UE.run_ue("apply", "3287520", [], log=lambda *a: None)
        with open(eng, encoding="utf-8") as f:
            self.assertNotIn(UE.BEGIN, f.read())             # твік прибрано…
        self.assertEqual(stat.S_IMODE(os.stat(eng).st_mode) & 0o222, 0)    # …а «лише читання» лишилось

    def test_uecc_whole_session_but_not_exit_crash(self):
        _i, _c, gus = self.ue_game()
        crashes = os.path.join(gus.split("/Saved/")[0] if "/Saved/" in gus else gus.split(os.sep + "Saved" + os.sep)[0],
                               "Saved", "Crashes")
        started = 1_000_000.0
        mid = os.path.join(crashes, "UECC-mid")
        os.makedirs(mid)
        os.utime(mid, (started + 1200, started + 1200))
        path = gus.replace(os.sep, "/")
        self.assertIsNone(UE.find_crash(path, started))                     # як до 0.92: лише перші 5 хв
        self.assertTrue(UE.find_crash(path, started, ended=started + 1210))  # 0.92: уся сесія
        self.write(os.path.join(mid, "CrashContext.runtime-xml"), "<IsRequestingExit>true</IsRequestingExit>")
        os.utime(mid, (started + 1200, started + 1200))
        self.assertIsNone(UE.find_crash(path, started, ended=started + 1210))  # звіт з виходу — не падіння


# ------------------------------------------------------------------ обгортка

def _rules_block():
    with open(WRAPPER, encoding="utf-8") as f:
        s = f.read()
    return re.search(r"(ER_ARGS=\(\)\nif \[ -f \"\$DIR/engine_rules.py\" \].*?\nfi\n[^\n]*\nif \[ -z [^\n]*\n)",
                     s, re.S).group(1)


class Wrapper(unittest.TestCase):
    def test_static(self):
        with open(WRAPPER, encoding="utf-8") as f:
            s = f.read()
        self.assertIn('"${FAST_N:-0}" -ge 3', s)                        # безпечний режим — після 3 швидких закриттів
        self.assertIn('engine_rules.py" launch', s)
        self.assertIn("last_exit.json", s)
        self.assertIn("# PoE2 на власному Vulkan-рендерері", s)          # блок PoE2 з renderer_type лишився
        self.assertIn('"session":"%s"', s)
        self.assertIn('[ "$STEAM_SIG" = 1 ]; then', s)                    # вихід через Steam скидає лічильник
        self.assertIn("on_signal() { STEAM_SIG=1; write_exit -1;", s)    # попередній last_exit при сигналі
        self.assertLess(s.index("last_exit.json\" 2>/dev/null"), s.index('mv -f "$CACHE/current.json"'))
        if shutil.which("bash"):
            self.assertEqual(subprocess.run(["bash", "-n", WRAPPER]).returncode, 0)

    @unittest.skipUnless(BASH_OK, "потрібен bash")
    def test_mako_off_from_rules(self):
        script = ('log() { echo "LOG $*"; }\ntimeout() { shift; "$@"; }\nbudget() { echo "$1"; }\n'
                  'python3() { printf "MAKO=off гра закривалась з MAKO\\nARG=--launcher-skip\\nNOTE=n1\\n"; }\n'
                  'DIR=.\nMODE=full\nAPPID=379720\nLOG=/dev/null\ntouch ./engine_rules.py\n' + _rules_block() +
                  'echo "E=${ENABLE_MAKO:-} D=${DISABLE_MAKO:-} L=${VK_INSTANCE_LAYERS-UNSET} A=${ER_ARGS[*]} W=${_MAKO_LESSON:-0}"\n')
        tmp = tempfile.mkdtemp()
        try:
            env = dict(os.environ, ENABLE_MAKO="1", VK_INSTANCE_LAYERS="VK_LAYER_MAKO_render:VK_LAYER_MANGOHUD_overlay_x86_64")
            env.pop("DISABLE_MAKO", None)
            out = subprocess.run(["bash", "-c", script], env=env, cwd=tmp, capture_output=True, text=True,
                                 encoding="utf-8").stdout
            self.assertIn("E= D=1 L=VK_LAYER_MANGOHUD_overlay_x86_64 A=--launcher-skip W=1", out)
            self.assertIn("LOG MAKO вимкнено для гри: гра закривалась з MAKO", out)
            self.assertIn("LOG правило: n1", out)
            # без уроку — MAKO лишається
            script2 = script.replace("MAKO=off гра закривалась з MAKO\\n", "")
            out = subprocess.run(["bash", "-c", script2], env=env, cwd=tmp, capture_output=True, text=True,
                                 encoding="utf-8").stdout
            self.assertIn("E=1 D= ", out)
            # безпечний режим: MAKO=off діє, аргументи — ні
            out = subprocess.run(["bash", "-c", script.replace("MODE=full", "MODE=safe")], env=env, cwd=tmp,
                                 capture_output=True, text=True, encoding="utf-8").stdout
            self.assertIn("E= D=1 L=VK_LAYER_MANGOHUD_overlay_x86_64 A= W=1", out)
            # MAKO-шари spatial scaling і їхні змінні теж прибираються
            env2 = dict(env, VK_INSTANCE_LAYERS="VK_LAYER_MAKO_spatial_scaling:VK_LAYER_MAKO_render",
                        ENABLE_MAKO_SPATIAL_SCALING="1", MAKO_SPLIT_LAYER_CHAIN="1")
            out = subprocess.run(["bash", "-c", script + 'echo "S=${ENABLE_MAKO_SPATIAL_SCALING:-}${MAKO_SPLIT_LAYER_CHAIN:-}."\n'],
                                 env=env2, cwd=tmp, capture_output=True, text=True, encoding="utf-8").stdout
            self.assertIn("L=UNSET", out)
            self.assertIn("S=.", out)
            # правила не відповіли (python зламано) — Cyberpunk однаково без REDlauncher
            script3 = re.sub(r"python3\(\) \{[^\n]*\}", "python3() { :; }", script).replace("APPID=379720", "APPID=1091500")
            out = subprocess.run(["bash", "-c", script3], env=env, cwd=tmp, capture_output=True, text=True,
                                 encoding="utf-8").stdout
            self.assertIn("A=--launcher-skip W=0", out)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ main: кінець гри, обірвана сесія

class Sessions(Tmp):
    def plugin(self):
        p = main.Plugin()
        p.settings = dict(main.DEFAULT_SETTINGS)
        p.events, p.loop, p.io = [], None, None
        p.appid = None
        p._game_name = lambda a: "Ratchet & Clank"
        return p

    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(main, "CURRENT_FILE", os.path.join(self.cache, "current.json")),
                  mock.patch.object(main, "LAST_GAME_FILE", os.path.join(self.cache, "last_game.json")),
                  mock.patch.object(main, "LAST_EXIT_FILE", os.path.join(self.cache, "last_exit.json")),
                  mock.patch.object(main, "TUNE_FILE", os.path.join(self.cfg, "tune.json")),
                  mock.patch.object(main, "CFG_DIR", self.cfg)):
            p.start()
            self.addCleanup(p.stop)

    def test_stale_current_json_is_abnormal_end(self):
        C.save_json(main.CURRENT_FILE, {"appid": "1895880", "pid": 4276, "started": 1797638509, "ext_fg": 1,
                                        "opti_method": "hlx-scaler", "session": "4276-1797638509"})
        C.save_json(os.path.join(self.cache, "session_vars.json"),
                    {"session": "4276-1797638509", "appid": "1895880", "vars": {"graphics_up": 1}})
        p = self.plugin()
        p._detect_game = lambda: None                   # обгортки вже немає (перезавантаження)
        self.assertEqual(p._stale_session_check(), "abnormal_end")
        self.assertFalse(os.path.exists(main.CURRENT_FILE))
        self.assertTrue(os.path.exists(main.LAST_GAME_FILE))
        g = ER._lessons()["games"]["1895880"]
        self.assertEqual(g["crash"][-1]["sig"], ["abnormal_end"])
        self.assertEqual(set(g["crash"][-1]["vars"]), {"graphics_up", "mako", "hlx"})
        self.assertTrue(any("не завершилась нормально" in e["title"] for e in p.events))
        self.assertIsNone(p._stale_session_check())    # уже оброблено

    def test_stale_after_gtt_full_no_lesson(self):
        # 0.94.1: цієї сесії GTT доходив до ліміту — причина відома, уроків проти FSR 4 Lite / MAKO не пишемо
        C.save_json(main.CURRENT_FILE, {"appid": "1895880", "pid": 4276, "started": 1797638509, "ext_fg": 1,
                                        "opti_method": "hlx-scaler", "session": "4276-1797638509"})
        C.save_json(main.TUNE_FILE, {"1895880:legion_go_s": {"engine": "generic:winreg", "mem_drop": 1,
                                                             "gtt_hit": 1797638700}})
        p = self.plugin()
        p._detect_game = lambda: None
        self.assertEqual(p._stale_session_check(), "gtt_full")
        self.assertFalse(os.path.exists(main.CURRENT_FILE))
        self.assertEqual(ER._lessons()["games"].get("1895880", {}).get("crash", []), [])
        self.assertTrue(any("відеопам" in e["title"] for e in p.events))

    def test_stale_old_gtt_mark_still_lesson(self):
        # позначка GTT від давньої сесії — ця сесія обірвалась з іншої причини
        C.save_json(main.CURRENT_FILE, {"appid": "1895880", "pid": 4276, "started": 1797638509, "ext_fg": 1,
                                        "session": "4276-1797638509"})
        C.save_json(main.TUNE_FILE, {"1895880:legion_go_s": {"engine": "generic:winreg", "gtt_hit": 1797000000}})
        p = self.plugin()
        p._detect_game = lambda: None
        self.assertEqual(p._stale_session_check(), "abnormal_end")

    def test_stale_legacy_session_only_toast(self):
        # current.json від обгортки до 0.92 (без session): невідомо, що було ввімкнено — лише тост
        C.save_json(main.CURRENT_FILE, {"appid": "1895880", "pid": 4276, "started": 1797638509, "ext_fg": 1})
        p = self.plugin()
        p._detect_game = lambda: None
        self.assertEqual(p._stale_session_check(), "abnormal_end")
        self.assertEqual(ER._lessons()["games"], {})
        self.assertTrue(p.events)

    def test_stale_but_wrapper_finished(self):
        C.save_json(main.CURRENT_FILE, {"appid": "5", "pid": 1, "started": 100, "session": "1-100"})
        C.save_json(main.LAST_EXIT_FILE, {"appid": "5", "session": "1-100", "started": 101, "t": 200, "dur": 99})
        p = self.plugin()
        p._detect_game = lambda: None
        self.assertIsNone(p._stale_session_check())
        self.assertEqual(ER._lessons()["games"], {})

    def test_running_game_not_stale(self):
        C.save_json(main.CURRENT_FILE, {"appid": "5", "pid": 1, "started": 100})
        p = self.plugin()
        p._detect_game = lambda: {"appid": "5"}
        self.assertIsNone(p._stale_session_check())
        self.assertTrue(os.path.exists(main.CURRENT_FILE))

    def test_lessons_end_fast_exit_disables_mako(self):
        p = self.plugin()
        p.appid, p.game_started = "379720", 1000.0
        p.cur_info = {"appid": "379720", "ext_fg": 1, "session": "9-1000"}
        ctx = ER.context("379720")
        ER.record_session("379720", ctx, {}, [])                       # був чистий запуск без MAKO
        C.save_json(main.LAST_EXIT_FILE, {"appid": "379720", "session": "9-1000", "started": 1001, "t": 1006,
                                          "dur": 5, "rc": 1, "steam_sig": 0, "fast": 1, "mako": 1, "hlx": "", "ll": 0})   # 0.95: код ≠ 0
        p._lessons_end()
        self.assertFalse(ER.allowed("379720", "mako", ctx)[0])
        self.assertTrue(any("урок" in e["title"] for e in p.events))
        st = p._lessons_status("379720")
        self.assertEqual([x["var"] for x in st["items"]], ["mako"])
        import asyncio
        p._blocking = lambda fn, *a: _done(fn(*a))
        self.assertTrue(asyncio.run(p.lessons_allow("379720", "mako"))["ok"])
        self.assertTrue(ER.allowed("379720", "mako", ctx)[0])

    def test_lessons_end_without_last_exit_clears_current(self):
        # обгортку вбили: main бачить кінець гри без last_exit — урок пишеться один раз, current.json прибрано,
        # тож на старті плагіна та сама сесія не запишеться вдруге з хибним «перезавантаженням»
        cur = {"appid": "5", "pid": 77, "started": 1000, "session": "77-1000"}
        C.save_json(main.CURRENT_FILE, cur)
        p = self.plugin()
        p.appid, p.game_started, p.cur_info = "5", 1000.0, dict(cur)
        p._detect_game = lambda: None
        p._lessons_end()
        self.assertFalse(os.path.exists(main.CURRENT_FILE))
        self.assertEqual(ER._lessons()["games"]["5"]["crash"][-1]["sig"], ["abnormal_end"])
        self.assertIsNone(p._stale_session_check())

    def test_stale_race_new_game_started(self):
        C.save_json(main.CURRENT_FILE, {"appid": "5", "pid": 1, "started": 100, "session": "1-100"})
        p = self.plugin()
        calls = []

        def detect():                                      # поки перевіряли — стартувала нова гра
            calls.append(1)
            if len(calls) > 1:
                C.save_json(main.CURRENT_FILE, {"appid": "6", "pid": 2, "started": 200, "session": "2-200"})
            return None
        p._detect_game = detect
        orig = main._load_json

        def load(path, default):
            if path == main.LAST_EXIT_FILE:
                detect()
            return orig(path, default)
        with mock.patch.object(main, "_load_json", load):
            self.assertIsNone(p._stale_session_check())
        self.assertEqual(C.load_json(main.CURRENT_FILE, {})["appid"], "6")   # чужий current.json не чіпали

    def test_lessons_status_shows_class_lessons(self):
        ctx = ER.context("1", adapter="generic:winreg")
        for a in ("1", "2"):
            ER.record_session(a, dict(ctx, appid=a), {}, [])
            ER.record_session(a, dict(ctx, appid=a), {"hlx": "hlx-scaler"}, ["coredump"])
        C.save_json(main.TUNE_FILE, {"3:legion_go_s": {"engine": "generic:winreg"}})
        p = self.plugin()
        p.device = {"id": "legion_go_s"}
        p._profile_app = lambda a=None: "3"
        st = p._lessons_status()
        self.assertEqual([(x["var"], x["state"]) for x in st["items"]], [("hlx", "class")])

    def test_uecc_on_steam_exit_not_strong(self):
        p = self.plugin()
        p.appid, p.game_started = "8", 1000.0
        p.cur_info = {"appid": "8", "ext_fg": 1, "session": "9-1000"}
        ER.record_session("8", ER.context("8"), {}, [])
        p._end_flag("8", 1000, "uecc")                    # звіт UE на закритті через меню Steam
        C.save_json(main.LAST_EXIT_FILE, {"appid": "8", "session": "9-1000", "started": 1001, "t": 5000,
                                          "dur": 4000, "rc": 0, "steam_sig": 1, "fast": 0, "mako": 1})
        p._lessons_end()
        self.assertTrue(ER.allowed("8", "mako", ER.context("8"))[0])
        self.assertEqual(ER._lessons()["games"]["8"]["clean"][-1]["vars"], {"mako": 1})

    def test_steam_exit_is_not_a_crash(self):
        p = self.plugin()
        p.appid, p.game_started = "379720", 1000.0
        p.cur_info = {"appid": "379720", "ext_fg": 1, "session": "9-1000"}
        C.save_json(main.LAST_EXIT_FILE, {"appid": "379720", "session": "9-1000", "started": 1001, "t": 1006,
                                          "dur": 5, "rc": 130, "steam_sig": 1, "fast": 1, "mako": 1})
        p._lessons_end()
        self.assertTrue(ER.allowed("379720", "mako", ER.context("379720"))[0])


async def _done(v):
    return v


# ------------------------------------------------------------------ Unity, видалені ігри, прибрані модулі

class Misc(Tmp):
    def test_run_unity_ignores_stale_game_settings(self):
        # 1.0: застарілий game_settings.json (редактора немає з 0.87) більше не діє — гра йде за загальними
        inst = os.path.join(self.tmp, "u")
        boot = self.write(os.path.join(inst, "G_Data", "boot.config"), "gfx-enable-gfx-jobs=0\n")
        self.write(os.path.join(inst, "UnityPlayer.dll"), "x")
        C.save_json(C.GAME_SETTINGS_FILE, {"42": {"enabled": True, "unity_tweak": False}})
        with mock.patch.object(UE.T, "find_install", lambda a: inst), \
                mock.patch.object(C, "PER_GAME_KEYS", set(C.PER_GAME_KEYS) | {"unity_tweak"}):
            UE.run_unity("apply", "42", [], log=lambda *a: None)
            with open(boot, encoding="utf-8") as f:
                self.assertIn("gfx-enable-gfx-jobs=1", f.read())       # окреме «вимкнено» з файлу не діє
            os.chmod(boot, 0o644)
            self.write(boot, "gfx-enable-gfx-jobs=0\n")
            UE.run_unity("apply", "43", [], log=lambda *a: None)
            with open(boot, encoding="utf-8") as f:
                self.assertIn("gfx-enable-gfx-jobs=1", f.read())

    def removed_game(self, appid, extra=None, manifest=False):
        lib = os.path.join(C.HOME, ".local", "share", "Steam", "steamapps")
        inst = os.path.join(lib, "common", f"G{appid}")
        dll = self.write(os.path.join(inst, "bin", "dxgi.dll"), "opti")
        self.write(os.path.join(inst, "bin", "vkd3d-proton.cache"), "c")
        for rel in extra or []:
            self.write(os.path.join(inst, rel), "foreign")
        if manifest:
            self.write(os.path.join(lib, f"appmanifest_{appid}.acf"), '"AppState"{}')
        H.save_game(appid, {"enabled": True, "install": inst, "dir": os.path.join(inst, "bin"), "route": "scaler",
                            "files": [{"rel": "bin/dxgi.dll", "orig": None, "new": H.F.sha256(dll)
                                       , "own": True}]})
        return inst

    def test_removed_games_cleanup(self):
        a = self.removed_game("2183900")                               # SM2: лише наше + кеш vkd3d
        b = self.removed_game("100", extra=["saves/slot1.sav"])        # чужі файли — теку не чіпаємо
        c = self.removed_game("200", manifest=True)                    # гра встановлена
        gone = H.forget_removed(log=lambda *x: None)
        self.assertEqual(sorted(gone), ["100", "2183900"])
        self.assertFalse(os.path.exists(a))
        self.assertTrue(os.path.exists(os.path.join(b, "saves", "slot1.sav")))
        self.assertFalse(os.path.exists(os.path.join(b, "bin", "dxgi.dll")))
        self.assertTrue(os.path.exists(os.path.join(c, "bin", "dxgi.dll")))
        self.assertFalse(H.load_game("2183900")["enabled"])
        self.assertTrue(H.load_game("200")["enabled"])

    def test_removed_game_without_folder_only_disabled(self):
        lib = os.path.join(C.HOME, ".local", "share", "Steam", "steamapps")
        os.makedirs(os.path.join(lib, "common"))
        bak = H._backup_dir("400")
        self.write(os.path.join(bak, "x.dll"), "orig")
        H.save_game("400", {"enabled": True, "install": os.path.join(lib, "common", "Gone"), "files": [{"rel": "x.dll"}]})
        self.assertEqual(H.forget_removed(log=lambda *x: None), ["400"])
        self.assertFalse(H.load_game("400")["enabled"])
        self.assertTrue(os.path.exists(os.path.join(bak, "x.dll")))        # бекап не чіпаємо
        self.assertEqual(H.forget_removed(log=lambda *x: None), [])        # повторно — нічого

    def test_needs_ref_does_not_read_exe(self):
        inst = os.path.join(self.tmp, "re")
        self.write(os.path.join(inst, "re_chunk_000.pak"), "x")
        with mock.patch.object(ER, "ue_version", side_effect=AssertionError("exe читати не можна")):
            self.assertTrue(H.needs_ref("883710", inst))

    def test_ue_marks_are_flags(self):
        install, compat, gus = self.ue_game(ue=b"++UE5+Release-5.4")
        self.write(os.path.join(os.path.dirname(gus), "Engine.ini"), "[SystemSettings]\n")
        with mock.patch.dict(os.environ, {"AUTOFPS_SESSION": "s1"}), \
                mock.patch.object(UE.T, "find_install", lambda a: install), \
                mock.patch.object(UE.T, "find_compat", lambda a: compat):
            UE.run_ue("apply", "5008520", [], log=lambda *a: None)
        self.assertEqual(ER.session_vars("s1"), {"ue5_tweak": 1})   # прапорець, не кількість рядків

    def test_removed_game_on_unmounted_sd_untouched(self):
        H.save_game("300", {"enabled": True, "install": "/run/media/deck/SDCard/steamapps/common/X", "files": []})
        self.assertEqual(H.forget_removed(log=lambda *x: None), [])
        self.assertTrue(H.load_game("300")["enabled"])

    def test_legacy_optiscaler_gone(self):
        self.assertFalse(os.path.exists(os.path.join(ROOT, "defaults", "bin", "opti_legacy.py")))
        self.assertFalse(hasattr(main, "LEG"))
        self.assertFalse(hasattr(H, "LEG"))


if __name__ == "__main__":
    unittest.main()
