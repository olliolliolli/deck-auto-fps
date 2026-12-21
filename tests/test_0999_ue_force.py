"""0.99.11: графіка Unreal командами рушія в Engine.ini [SystemSettings].
- Гра без GameUserSettings.ini (Romeo is a Dead Man, SevGame, UE 5.6: графіка в зашифрованому сейві RSV2) —
  UnrealForceAdapter: лише блок у AppData/Local/<Проєкт>/Saved/Config/Windows/Engine.ini, стеля «Високо».
- Гра з GameUserSettings.ini — як і раніше пишемо в нього, і ЗАВЖДИ ще блок у Engine.ini поруч.
Сейви не чіпаємо; повернення прибирає блок і «лише читання»; урок після падіння вимикає блок для гри."""
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

import _home  # noqa: E402  тимчасова домашня тека — до імпорту модулів плагіна
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
_home.isolate()
import autofps_common as C  # noqa: E402
import autotune as AT  # noqa: E402
import engine_rules as ER  # noqa: E402
import hlx  # noqa: E402
import ue_tweaks as UE  # noqa: E402

APP = "3050900"
KEY = APP + ":legion_go_s"
DEV = {"id": "legion_go_s", "start_level": 0, "res": [1920, 1200], "max_hz": 120, "vrr": True,
       "quality_target": 40, "tiers": [30, 40, 60, 120]}
SAV = b"RSV2\x00\x01obfuscated-settings"


class Base(unittest.TestCase):
    facts = {}

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(self._rm)
        self.cfg = os.path.join(self.tmp, "cfg")
        self.cache = os.path.join(self.tmp, "cache")
        os.makedirs(self.cfg)
        os.makedirs(self.cache)
        facts = self.facts
        for p in (mock.patch.object(C, "HOME", os.path.join(self.tmp, "home")),
                  mock.patch.object(C, "CFG_DIR", self.cfg),
                  mock.patch.object(C, "CACHE_DIR", self.cache),
                  mock.patch.object(C, "TUNE_FILE", os.path.join(self.cfg, "tune.json")),
                  mock.patch.object(C, "GAMES_FILE", os.path.join(self.cfg, "games.json")),
                  mock.patch.object(C, "SETTINGS_FILE", os.path.join(self.cfg, "settings.json")),
                  mock.patch.object(C, "GAME_SETTINGS_FILE", os.path.join(self.cfg, "game_settings.json")),
                  mock.patch.object(C, "game_facts", lambda a: dict(facts.get(str(a), {}))),
                  mock.patch.object(C, "external_display", lambda *a: False),
                  mock.patch.object(UE, "STATE_FILE", os.path.join(self.cfg, "ue_tweaks.json"))):
            p.start()
            self.addCleanup(p.stop)
        self.install = os.path.join(self.tmp, "lib", "steamapps", "common", "ROMEO IS A DEAD MAN")
        self.compat = os.path.join(self.tmp, "compat", APP)
        self.write(os.path.join(self.install, "SevGame", "Binaries", "Win64", "SevGame-Win64-Shipping.exe"),
                   b"MZ++UE5+Release-5.6", "wb")
        self.write(os.path.join(self.install, "SevGame.exe"), b"MZ", "wb")
        os.makedirs(os.path.join(self.install, "Engine", "Binaries", "ThirdParty"))
        self.root = AT.user_root(self.compat)
        self.saved = os.path.join(self.root, "AppData", "Local", "SevGame", "Saved")
        # як на пристрої: у Saved/Config лише CrashReportClient, графіка — у зашифрованому сейві Saved Games
        os.makedirs(os.path.join(self.saved, "Config", "CrashReportClient", "UECC-Windows-95B6"))
        self.write(os.path.join(self.saved, "Logs", "cef3.log"), "log\n")
        self.sav = os.path.join(self.root, "Saved Games", "Grasshopper Manufacture", "ROMEO IS A DEAD MAN",
                                "SavedGames", "76561198000000000", "SevSaveSetting.sav")
        self.write(self.sav, SAV, "wb")
        self.eng = os.path.join(self.saved, "Config", "Windows", "Engine.ini")

    def _rm(self):
        for r, _d, files in os.walk(self.tmp):
            for f in files:
                try:
                    os.chmod(os.path.join(r, f), 0o644)
                except OSError:
                    pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, path, data, mode="w"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8", "newline": ""})) as f:
            f.write(data)

    def text(self, path):
        with open(path, encoding="utf-8") as f:
            return f.read()

    def run_at(self, appid=APP):
        with mock.patch.object(AT, "find_install", lambda a: self.install), \
                mock.patch.object(AT, "find_compat", lambda a: self.compat):
            AT.run(appid, [], device=dict(DEV), log=lambda *a: None)
        return C.load_json(C.TUNE_FILE, {})[f"{appid}:legion_go_s"]

    def add_gus(self, sg):
        gus = os.path.join(self.saved, "Config", "Windows", "GameUserSettings.ini")
        self.write(gus, "[ScalabilityGroups]\n" + "".join(f"{k}={v}\n" for k, v in sg.items()))
        return gus

    def crash_with_force(self, appid=APP):
        """Гра впала (сильний сигнал) з одним втручанням — блоком графіки в Engine.ini."""
        ctx = ER.context(appid, self.install, self.compat, adapter="unreal")
        ER.record_session(appid, ctx, {"force_ini": 1}, ["coredump"])
        self.assertFalse(ER.allowed(appid, "force_ini", ctx)[0])


class NoGameUserSettings(Base):
    def test_adapter_found_and_block_written(self):
        sav_mtime = os.path.getmtime(self.sav)
        a = AT.pick_adapter(APP, {}, self.install, self.compat, DEV, log=lambda *x: None)
        self.assertIsInstance(a, AT.UnrealForceAdapter)
        self.assertEqual(a.locate(), self.eng)
        e = self.run_at()
        self.assertEqual(e["engine"], "unreal_force")
        self.assertEqual(e["config"], self.eng)
        t = self.text(self.eng)
        self.assertIn("[SystemSettings]", t)
        self.assertIn(AT.FORCE_BEGIN, t)
        self.assertIn("r.Shadow.", t)
        self.assertNotIn("r.Lumen", t)                       # ue5-lumen-deny
        self.assertNotIn("sg.ResolutionQuality", t)          # роздільність — гра й режим апскейлера
        self.assertNotIn("PSO", t)
        self.assertFalse(os.access(self.eng, os.W_OK))       # «лише для читання»
        # портативна (Legion Go S): стеля «Середньо» (sg 1) — меню гри невідоме, не піднімаємо графіку вище
        self.assertTrue(all(v == "1" for v in e["original"].values()))
        for st in AT.unpack_ladder(e["ladder_vals"]):
            self.assertTrue(all(int(v) <= 1 for v in st.values()))
            self.assertGreaterEqual(int(st["sg.ShadowQuality"]), 1)
        self.assertIn("налаштування гри невідомі — AutoFPS стартує із «Середньо» і задає графіку командами рушія "
                      "в Engine.ini", e["note"])
        self.assertNotIn("зіграйте раз", e["note"])
        # сейв гри (Steam Cloud) не чіпали
        with open(self.sav, "rb") as f:
            self.assertEqual(f.read(), SAV)
        self.assertEqual(os.path.getmtime(self.sav), sav_mtime)
        # перевірка запису — наш блок прочитано назад
        self.assertNotIn("write_failures", e)
        e = self.run_at()                                    # другий запуск: файл «лише читання» — запис проходить
        self.assertNotIn("write_failures", e)
        self.assertEqual(self.text(self.eng).count(AT.FORCE_BEGIN), 1)

    def test_ceiling_and_block_values(self):
        a = AT.UnrealForceAdapter(self.install, self.compat, DEV)
        ladder = a.ladder({})
        self.assertGreaterEqual(len(ladder), 3)
        self.assertEqual(ladder[0], a.ceiling())
        self.assertTrue(all(int(v) <= 1 for v in ladder[0].values()))
        desk = AT.UnrealForceAdapter(self.install, self.compat, {"id": "pc", "res": [1920, 1080]})
        self.assertIn("2", desk.ladder({})[0].values())                               # не портативна — «Високо»
        a.locate()
        a.write(self.eng, ladder[-1])
        vals = a.read(self.eng)
        self.assertEqual(vals, ladder[-1])
        self.assertEqual(AT.read_force_block(self.eng)["r.Shadow.MaxResolution"], "1024")   # тіні не нижче 1

    def test_restore_removes_block_and_lock(self):
        e = self.run_at()
        self.assertTrue(os.path.isfile(self.eng))
        t = C.load_json(C.TUNE_FILE, {})
        ok, why = AT.restore_now(APP, t[KEY], DEV, log=lambda *x: None)
        self.assertTrue(ok, why)
        self.assertFalse(os.path.exists(self.eng))           # файл створили ми — після прибирання його немає
        self.assertTrue(t[KEY]["disabled"])
        self.assertNotIn("applied_values", t[KEY])
        # Engine.ini, що вже був у гравця: блок геть, свої рядки й право запису лишаються
        self.write(self.eng, "[SystemSettings]\nr.Mine=1\n")
        a = AT.UnrealForceAdapter(self.install, self.compat, DEV)
        a.write(self.eng, e["applied_values"])
        self.assertFalse(os.access(self.eng, os.W_OK))
        a.restore(self.eng, {})
        self.assertEqual(self.text(self.eng), "[SystemSettings]\nr.Mine=1\n")
        self.assertTrue(os.access(self.eng, os.W_OK))

    def test_restore_pending_on_launch(self):
        self.run_at()
        t = C.load_json(C.TUNE_FILE, {})
        t[KEY]["restore_pending"] = True
        C.save_json(C.TUNE_FILE, t)
        e = self.run_at()
        self.assertTrue(e["disabled"])
        self.assertFalse(os.path.exists(self.eng))

    def test_coexists_with_ue5_tweak(self):
        self.assertEqual(UE.engine_ini(self.install, self.compat), self.eng)    # той самий файл
        self.run_at()
        UE.apply_to(self.eng, [("r.OneFrameThreadLag", "1"), ("r.VolumetricFog.GridPixelSize", "16")])
        t = self.text(self.eng)
        self.assertIn(UE.BEGIN, t)
        self.assertIn(AT.FORCE_BEGIN, t)
        self.assertFalse(os.access(self.eng, os.W_OK))
        self.run_at()                                        # наш повторний запис не стирає блок твіку
        t = self.text(self.eng)
        self.assertIn(UE.BEGIN, t)
        self.assertEqual(t.count(AT.FORCE_BEGIN), 1)
        self.assertEqual(t.count("[SystemSettings]"), 1)
        # твік вимкнули — блок графіки лишається, файл і далі «лише читання»
        UE.remove_from(self.eng, keep_lock=UE._keep_lock(APP, path=self.eng))
        self.assertIn(AT.FORCE_BEGIN, self.text(self.eng))
        self.assertFalse(os.access(self.eng, os.W_OK))
        UE.apply_to(self.eng, [("r.OneFrameThreadLag", "1")])
        # повернення графіки: наш блок геть, блок твіку — живе
        t = C.load_json(C.TUNE_FILE, {})
        self.assertTrue(AT.restore_now(APP, t[KEY], DEV, log=lambda *x: None)[0])
        txt = self.text(self.eng)
        self.assertNotIn(AT.FORCE_BEGIN, txt)
        self.assertIn(UE.BEGIN, txt)

    def test_preferred_over_opti_ratio(self):
        g = os.path.join(self.install, "SevGame", "Binaries", "Win64")
        self.write(os.path.join(g, "OptiScaler.ini"), "[UpscaleRatio]\nUpscaleRatioOverrideEnabled=auto\n")
        hlx.save_game(APP, {"enabled": True, "route": "scaler", "install": self.install, "dir": g,
                            "files": [{"rel": "OptiScaler.ini", "orig": None, "new": "x", "own": True}]})
        e = self.run_at()
        self.assertEqual(e["engine"], "unreal_force")
        # урок після падіння з блоком — блок геть, запасний шлях — роздільність рендеру FSR 4
        self.crash_with_force()
        e = self.run_at()
        self.assertEqual(e["engine"], "opti_ratio")
        self.assertFalse(os.path.exists(self.eng) and AT.FORCE_BEGIN in self.text(self.eng))
        self.assertNotIn("force_ini", e)

    def test_crash_lesson_without_fsr(self):
        self.run_at()
        self.crash_with_force()
        e = self.run_at()
        self.assertEqual(e["engine"], "unknown")
        self.assertEqual(e["reason"], "ue_force_off")
        self.assertIn("Гра тримає графіку у власному сейві", e["note"])
        self.assertNotIn("зіграйте раз", e["note"])
        self.assertFalse(os.path.exists(self.eng))

    def test_mark_binds_lesson_signal(self):
        with mock.patch.dict(os.environ, {"AUTOFPS_SESSION": "s1"}):
            self.run_at()
        self.assertEqual((C.load_json(ER._session_file(), {}).get("vars") or {}).get("force_ini"), 1)

    def test_first_launch_without_saved(self):
        shutil.rmtree(self.saved)
        e = self.run_at()
        self.assertEqual(e["engine"], "unreal")              # гра ще не запускалась — справді «зіграй раз»
        self.assertFalse(os.path.exists(self.eng))


class AntiCheat(Base):
    facts = {APP: {"e": "Unreal Engine 5", "ac": "EasyAntiCheat"}}

    def test_no_engine_ini_for_anticheat(self):
        e = self.run_at()
        self.assertEqual(e["engine"], "unknown")
        self.assertEqual(e["reason"], "ue_force_off")
        self.assertFalse(os.path.exists(self.eng))
        gus = self.add_gus({k: "3" for k in AT.UE_KEYS if k != "sg.ResolutionQuality"})
        e = self.run_at()
        self.assertEqual(e["engine"], "unreal")
        self.assertNotIn("force_ini", e)                     # "off" правила — не «увімкнено»
        self.assertTrue(os.access(gus, os.W_OK))
        self.assertFalse(os.path.exists(self.eng))           # як і раніше: лише GameUserSettings.ini


class WithGameUserSettings(Base):
    SG = {**{k: "2" for k in AT.UE_KEYS}, "sg.ResolutionQuality": "100"}

    def seed(self):
        """Підбір уже йде: сходинка 7 (нижче налаштувань гравця) — блок має що задавати."""
        t = C.load_json(C.TUNE_FILE, {})
        t[KEY] = {"level": 6, "start_scaled": True, "history": [{"level": 6, "p10": 41, "t": int(time.time())}]}
        C.save_json(C.TUNE_FILE, t)

    def block_matches(self, e):
        """Блок у Engine.ini = записана сходинка (без роздільності); на рівні гравця блоку немає."""
        blk = {k: v for k, v in AT.read_force_block(self.eng).items() if k.startswith("sg.")}
        want = {k: v for k, v in e["applied_values"].items() if k.startswith("sg.") and k != "sg.ResolutionQuality"}
        if e["applied_values"] == e["original"]:
            self.assertEqual(blk, {})
        else:
            self.assertEqual(blk, want)

    def test_gus_and_block(self):
        gus = self.add_gus(self.SG)
        a = AT.pick_adapter(APP, {}, self.install, self.compat, DEV, log=lambda *x: None)
        self.assertIsInstance(a, AT.UnrealAdapter)
        self.seed()
        e = self.run_at()
        self.assertEqual(e["engine"], "unreal")
        self.assertNotEqual(e["applied_values"], e["original"])
        cur = AT.read_ini_section(gus, "ScalabilityGroups")
        for k, v in e["applied_values"].items():
            self.assertEqual(cur[k], v)                      # GameUserSettings.ini — як і раніше
        self.block_matches(e)                                # і блок у Engine.ini поруч
        self.assertIn("r.Shadow.MaxResolution", self.text(self.eng))
        self.assertFalse(os.access(self.eng, os.W_OK))
        self.assertTrue(os.access(gus, os.W_OK))             # GameUserSettings — не «лише читання» (меню гри)
        self.assertNotIn("force_ini", e)

    def test_player_raised_in_menu(self):
        gus = self.add_gus(self.SG)
        self.seed()
        e = self.run_at()
        self.block_matches(e)
        os.chmod(gus, 0o644)
        self.write(gus, "[ScalabilityGroups]\n" + "".join(f"{k}={'3' if k != 'sg.ResolutionQuality' else '100'}\n"
                                                            for k in AT.UE_KEYS))
        e = self.run_at()
        self.assertEqual(e["original"]["sg.ShadowQuality"], "3")    # нова стеля — з меню гри
        self.block_matches(e)

    def test_migration_keeps_tuning(self):
        self.add_gus(self.SG)
        self.seed()
        self.run_at()
        t = C.load_json(C.TUNE_FILE, {})
        e0 = t[KEY]
        os.chmod(self.eng, 0o644)
        os.remove(self.eng)                                  # «до 0.99.11» блоку не було
        e = self.run_at()
        self.assertEqual(e["original"], e0["original"])      # підбір не скинуто
        self.assertEqual(e.get("history"), e0.get("history"))
        self.block_matches(e)

    def test_crash_disables_block_keeps_gus(self):
        gus = self.add_gus(self.SG)
        self.seed()
        e = self.run_at()
        self.assertIn(AT.FORCE_BEGIN, self.text(self.eng))
        self.crash_with_force()
        e = self.run_at()
        self.assertFalse(os.path.exists(self.eng))           # блок прибрано (файл створили ми)
        cur = AT.read_ini_section(gus, "ScalabilityGroups")
        for k, v in e["applied_values"].items():
            self.assertEqual(cur[k], v)                      # звичайний запис у GameUserSettings.ini

    def test_switch_from_force_when_gus_appears(self):
        self.run_at()
        self.assertIn(AT.FORCE_BEGIN, self.text(self.eng))
        self.add_gus({k: "1" for k in AT.UE_KEYS})
        e = self.run_at()
        self.assertEqual(e["engine"], "unreal")
        self.assertNotIn("force_ini", e)
        self.assertEqual(e["original"]["sg.ShadowQuality"], "1")    # оригінал — з файлу гри, не стеля
        self.block_matches(e)


if __name__ == "__main__":
    unittest.main()
