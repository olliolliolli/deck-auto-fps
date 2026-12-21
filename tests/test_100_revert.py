"""1.0 (A2): повернення й видалення — «Підготувати до видалення», «Повернути все» одразу, безпечний запис файлів ігор
(атомарно, те саме кодування), Unity boot.config без «лише читання», перевірка сейвів Unreal, *.autofps.bak,
прибирання записів, wineserver саме цього префікса, mako-run і base_fps_cap без плагіна MAKO."""
import asyncio
import logging
import os
import shutil
import stat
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
import audio as AU  # noqa: E402
import cleanup as CL  # noqa: E402
import generic_settings as G  # noqa: E402
import intro as IN  # noqa: E402
import mako as M  # noqa: E402
import res_fix as RF  # noqa: E402
import safe_io as S  # noqa: E402
import ue_tweaks as UE  # noqa: E402

DEV = {"id": "legion_go_s", "res": [1920, 1200], "start_level": 4}


def fwd(p):
    return p.replace("\\", "/")


def write_bytes(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = fwd(tempfile.mkdtemp())

    def tearDown(self):
        for root, _d, files in os.walk(self.tmp):
            for f in files:
                try:
                    os.chmod(os.path.join(root, f), stat.S_IREAD | stat.S_IWRITE)
                except OSError:
                    pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def p(self, *parts):
        return fwd(os.path.join(self.tmp, *parts))


# ------------------------------------------------------------------ 4. безпечний запис

class SafeIo(TmpCase):
    def test_roundtrip_keeps_bytes(self):
        cases = [b"\xef\xbb\xbf[A]\r\nk=1\r\n",                        # UTF-8 з BOM, CRLF
                 "[A]\nk=1\n".encode("utf-16-le"),                     # UTF-16 без BOM
                 b"\xff\xfe" + "[A]\r\nk=1\r\n".encode("utf-16-le"),   # UTF-16 з BOM
                 b"; \xcf\xf0\xe8\xe2\xb3\xf2\n[A]\nk=1\n"]            # Windows-1251 — не UTF-8
        for raw in cases:
            path = self.p("f.ini")
            write_bytes(path, raw)
            text, fmt = S.read_text(path)
            self.assertNotIn("\r", text)
            S.write_text(path, text, fmt)
            self.assertEqual(read_bytes(path), raw)
            S.write_text(path, text.replace("k=1", "k=2"), fmt)
            self.assertEqual(read_bytes(path), raw.replace(b"k=1", b"k=2").replace(
                "k=1".encode("utf-16-le"), "k=2".encode("utf-16-le")))

    def test_mode_kept_and_no_tmp_left(self):
        path = self.p("a.cfg")
        write_bytes(path, b"x")
        os.chmod(path, 0o640)
        S.atomic_write(path, b"y")
        self.assertEqual(read_bytes(path), b"y")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o640)
        self.assertFalse(os.path.exists(path + S.TMP_SUFFIX))

    def test_foreign_read_only_respected(self):
        path = self.p("ro.ini")
        write_bytes(path, b"x")
        os.chmod(path, stat.S_IREAD)
        with self.assertRaises(PermissionError):
            S.atomic_write(path, b"y")
        self.assertEqual(read_bytes(path), b"x")
        S.atomic_write(path, b"z", respect_ro=False)
        self.assertEqual(read_bytes(path), b"z")

    def test_failed_write_keeps_original(self):
        path = self.p("g.ini")
        write_bytes(path, b"orig")
        with mock.patch.object(S.os, "replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                S.atomic_write(path, b"new")
        self.assertEqual(read_bytes(path), b"orig")
        self.assertFalse(os.path.exists(path + S.TMP_SUFFIX))

    def test_prefix_busy_only_this_prefix(self):
        proc = self.p("proc")
        compat = self.p("compatdata", "7")
        os.makedirs(os.path.join(compat, "pfx"))
        write_bytes(os.path.join(proc, "100", "environ"), b"HOME=/x\0WINEPREFIX=" + self.p("other", "pfx").encode()
                    + b"/\0")
        write_bytes(os.path.join(proc, "self", "environ"), b"")
        self.assertFalse(S.prefix_busy(compat, proc))
        write_bytes(os.path.join(proc, "200", "environ"), b"WINEPREFIX=" + fwd(os.path.join(compat, "pfx")).encode()
                    + b"/\0")
        self.assertTrue(S.prefix_busy(compat, proc))
        self.assertTrue(S.prefix_busy(os.path.join(compat, "pfx", "user.reg"), proc))


class AdaptersAtomic(TmpCase):
    def test_unreal_keeps_crlf_and_foreign_bytes(self):
        cfg = self.p("GameUserSettings.ini")
        write_bytes(cfg, b"; \xcf\xf0\xe8\r\n[ScalabilityGroups]\r\nsg.ShadowQuality=3\r\n")
        a = AT.UnrealAdapter("", "", DEV)
        a.entry = {"original": {"sg.ShadowQuality": "3"}}
        a.write(cfg, {"sg.ShadowQuality": "1"})
        self.assertEqual(read_bytes(cfg), b"; \xcf\xf0\xe8\r\n[ScalabilityGroups]\r\nsg.ShadowQuality=1\r\n")
        # 0.99.11: блок графіки в Engine.ini — для всіх ігор Unreal; урок / правило (force_ok=False) — не створюємо
        self.assertIn(AT.FORCE_BEGIN.encode(), read_bytes(self.p("Engine.ini")))
        a.restore(cfg, {"sg.ShadowQuality": "3"})
        self.assertFalse(os.path.exists(self.p("Engine.ini")))      # створили ми — після повернення файлу немає

    def test_unity_registry_bytes_kept(self):
        reg = self.p("pfx", "user.reg")
        key = AT.unity_hash("UnityGraphicsQuality")
        raw = (b'WINE REGISTRY Version 2\n[Software\\\\Wine] 1\n"X"="\xe9\xe8"\n\n'
               b'[Software\\\\Studio\\\\Game] 1\n"' + key.encode() + b'"=dword:00000005\n')
        write_bytes(reg, raw)
        a = AT.UnityAdapter.__new__(AT.UnityAdapter)
        a.install, a.compat, a.device, a.windows = "", self.p(), DEV, True
        a.company, a.product = "Studio", "Game"
        a.write(reg, {"quality": 2})
        out = read_bytes(reg)
        self.assertIn(b'"X"="\xe9\xe8"', out)                    # байти не-UTF-8 не загублено
        self.assertIn(key.encode() + b'"=dword:00000002', out)

    def test_re_engine_and_drop_lines(self):
        cfg = self.p("local_config.ini")
        write_bytes(cfg, b"[AppRender]\r\nAppShadowQuality=3\r\nAppMeshQuality=2\r\n")
        a = AT.REEngineAdapter("", "", DEV)
        a.write(cfg, {"AppShadowQuality": "1"})
        self.assertEqual(read_bytes(cfg), b"[AppRender]\r\nAppShadowQuality=1\r\nAppMeshQuality=2\r\n")
        AT._drop_lines(cfg, lambda s: s.startswith("AppMesh"))
        self.assertEqual(read_bytes(cfg), b"[AppRender]\r\nAppShadowQuality=1\r\n")

    def test_backup_registry_and_drop(self):
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")):
            cfg = self.p("game.ini")
            write_bytes(cfg, b"a")
            AT.backup_once(cfg)
            self.assertEqual(C.load_json(AT.backups_file(), []), [cfg + AT.BAK])
            self.assertEqual(AT.drop_backups([cfg]), 1)
            self.assertFalse(os.path.exists(cfg + AT.BAK))
            self.assertEqual(C.load_json(AT.backups_file(), None), [])

    def test_ini_set_atomic(self):
        import fsr_common as F
        ini = self.p("OptiScaler.ini")
        write_bytes(ini, b"[Upscalers]\r\nDx12Upscaler=auto\r\n")
        F.ini_set(ini, {"Upscalers.Dx12Upscaler": "fsr31"})
        self.assertEqual(read_bytes(ini), b"[Upscalers]\r\nDx12Upscaler=fsr31\r\n")
        self.assertFalse(os.path.exists(ini + S.TMP_SUFFIX))

    def test_intro_keeps_bom(self):
        ini = self.p("Game.ini")
        write_bytes(ini, b"\xef\xbb\xbf[A]\r\nx=1\r\n")
        IN._write(ini, IN._read_lines(ini) + ["y=2\n"])
        self.assertEqual(read_bytes(ini), b"\xef\xbb\xbf[A]\r\nx=1\r\ny=2\r\n")


# ------------------------------------------------------------------ 3. Unity boot.config без «лише читання»

class UnityBootConfig(TmpCase):
    def test_apply_not_locked_restore_unlocks(self):
        bc = self.p("Game_Data", "boot.config")
        write_bytes(bc, b"gfx-enable-gfx-jobs=0\r\n")
        saved = {}
        self.assertTrue(UE.unity_apply(bc, saved))
        self.assertTrue(os.access(bc, os.W_OK))                    # 1.0: не 0444
        self.assertIn(b"gfx-enable-gfx-jobs=1\r\n", read_bytes(bc))
        os.chmod(bc, stat.S_IREAD)                                 # заблоковано версією до 1.0
        self.assertTrue(UE.unity_restore(bc, saved))
        self.assertTrue(os.access(bc, os.W_OK))
        self.assertEqual(read_bytes(bc), b"gfx-enable-gfx-jobs=0\r\n")

    def test_restore_without_saved_unlocks(self):
        bc = self.p("Game_Data", "boot.config")
        write_bytes(bc, b"x=1\n")
        os.chmod(bc, stat.S_IREAD)
        self.assertTrue(UE.unity_restore(bc, {}))                  # «Повернути все» до 1.0 стерло files
        self.assertTrue(os.access(bc, os.W_OK))

    def test_engine_ini_still_locked_by_ue5_tweak(self):
        ini = self.p("Engine.ini")
        write_bytes(ini, b"[SystemSettings]\r\n")
        UE.apply_to(ini)
        self.assertFalse(os.access(ini, os.W_OK))                  # Engine.ini — як і раніше
        self.assertIn(b"\r\n", read_bytes(ini))
        self.assertTrue(UE.remove_from(ini))
        self.assertTrue(os.access(ini, os.W_OK))

    def test_ue5_cache_pruned(self):
        exe = self.p("G", "Binaries", "Win64", "G-Shipping.exe")
        write_bytes(exe, b"++UE5+")
        cache = {f"{exe}:1:1": True, f"{self.p('gone.exe')}:2:2": False, "applied": False}
        self.assertEqual(UE.prune_ue5_cache(cache, keep=exe), 3)
        self.assertEqual(cache, {})
        cache = {f"{exe}:1:1": True}
        self.assertEqual(UE.prune_ue5_cache(cache), 0)


# ------------------------------------------------------------------ 5. сейви Unreal

class GvasSave(TmpCase):
    def fake(self, before, after_items, raise_parse=False):
        g = types.SimpleNamespace(items=lambda: list(before.items()), patched=lambda values: b"NEW")
        import gvas

        def parse(data):
            if raise_parse:
                raise ValueError("bad")
            return types.SimpleNamespace(items=lambda: list(after_items.items()))
        return g, mock.patch.object(gvas, "Gvas", parse)

    def test_verified_write(self):
        sav = self.p("GameSettings.sav")
        write_bytes(sav, b"OLD")
        g, pt = self.fake({"Shadow": "3", "Tex": "2"}, {"Shadow": "1.0", "Tex": "2"})
        fmt = G.GvasFmt(sav)
        with pt, mock.patch.object(G.GvasFmt, "_g", lambda self: g):
            fmt.write({"Shadow": "1"})
        self.assertEqual(read_bytes(sav), b"NEW")

    def test_mismatch_not_written(self):
        sav = self.p("GameSettings.sav")
        write_bytes(sav, b"OLD")
        for after, bad in (({"Shadow": "1", "Tex": "0"}, False), ({}, True)):
            g, pt = self.fake({"Shadow": "3", "Tex": "2"}, after, raise_parse=bad)
            with pt, mock.patch.object(G.GvasFmt, "_g", lambda self, g=g: g):
                with self.assertRaises(ValueError):
                    G.GvasFmt(sav).write({"Shadow": "1"})
            self.assertEqual(read_bytes(sav), b"OLD")

    def test_sav_names(self):
        self.assertTrue(G.sav_allowed("/x/GameUserSettings.sav"))
        self.assertTrue(G.sav_allowed("/x/VideoOptions.sav"))
        self.assertFalse(G.sav_allowed("/x/UserProfile.sav"))
        self.assertFalse(G.sav_allowed("/x/SaveSystem.sav"))
        with mock.patch.object(G, "known_game", lambda a: {"format": "gvas", "path": "AppData/Local/G/Profile.sav"}):
            self.assertTrue(G.sav_allowed("/pfx/drive_c/users/steamuser/AppData/Local/G/Profile.sav", "9"))
            self.assertFalse(G.sav_allowed("/pfx/AppData/Local/G/UserProfile.sav", "9"))

    def test_candidates_skip_progress_sav(self):
        user = self.p("compat", "pfx", "drive_c", "users", "steamuser", "AppData", "Local", "G")
        write_bytes(os.path.join(user, "UserProfile.sav"), b"x")
        write_bytes(os.path.join(user, "GraphicsSettings.sav"), b"x")
        names = {os.path.basename(p) for p, _e in G._candidates(self.p("compat"), None)}
        self.assertIn("GraphicsSettings.sav", names)
        self.assertNotIn("UserProfile.sav", names)


# ------------------------------------------------------------------ 1/2. графіка — одразу

class RestoreNow(TmpCase):
    def unreal_game(self):
        install = self.p("common", "Game")
        write_bytes(os.path.join(install, "Game", "Binaries", "Win64", "Game-Win64-Shipping.exe"), b"x")
        compat = self.p("compatdata", "7")
        cfg = fwd(os.path.join(compat, "pfx", "drive_c", "users", "steamuser", "AppData", "Local", "Game", "Saved",
                               "Config", "Windows", "GameUserSettings.ini"))
        write_bytes(cfg, b"; \xcf\xf0\xe8\r\n[ScalabilityGroups]\r\nsg.ShadowQuality=0\r\n")
        write_bytes(cfg + AT.BAK, b"[ScalabilityGroups]\r\nsg.ShadowQuality=3\r\n")
        eng = fwd(os.path.join(os.path.dirname(cfg), "Engine.ini"))
        write_bytes(eng, ("[SystemSettings]\r\n" + AT.UnrealAdapter.FORCE_BEGIN + "\r\nsg.ShadowQuality=0\r\n"
                          + AT.UnrealAdapter.FORCE_END + "\r\nr.Foo=1\r\n").encode())
        os.chmod(cfg, stat.S_IREAD)
        os.chmod(eng, stat.S_IREAD)
        entry = {"engine": "unreal", "install": install, "config": cfg, "force_ini": True, "locked": [cfg],
                 "original": {"sg.ShadowQuality": "3"}, "applied_values": {"sg.ShadowQuality": "0"}}
        return entry, cfg, eng

    def test_unreal_restored_at_once(self):
        entry, cfg, eng = self.unreal_game()
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")):
            ok, why = AT.restore_now("7", entry, DEV, log=lambda *a: None)
        self.assertTrue(ok, why)
        self.assertEqual(read_bytes(cfg), b"; \xcf\xf0\xe8\r\n[ScalabilityGroups]\r\nsg.ShadowQuality=3\r\n")
        self.assertTrue(os.access(cfg, os.W_OK))
        self.assertTrue(os.access(eng, os.W_OK))                   # «лише читання» знято
        self.assertNotIn(b"AutoFPS graphics", read_bytes(eng))      # примусова графіка — геть
        self.assertIn(b"r.Foo=1", read_bytes(eng))
        self.assertFalse(os.path.exists(cfg + AT.BAK))              # резервна копія вже ні до чого
        self.assertTrue(entry["disabled"])
        self.assertNotIn("applied_values", entry)
        self.assertNotIn("locked", entry)

    def test_pre_preset_wins(self):
        entry, cfg, _eng = self.unreal_game()
        entry["pre_preset"] = {"sg.ShadowQuality": "2"}
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")):
            ok, _why = AT.restore_now("7", entry, DEV, log=lambda *a: None)
        self.assertTrue(ok)
        self.assertIn(b"sg.ShadowQuality=2", read_bytes(cfg))

    def test_backup_fallback(self):
        entry, cfg, _eng = self.unreal_game()

        class Broken(AT.UnrealAdapter):
            def restore(self, cfg, original):
                raise ValueError("зламаний файл")
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), mock.patch.object(AT, "ADAPTERS", [Broken]):
            ok, why = AT.restore_now("7", entry, DEV, log=lambda *a: None)
        # 1.0.2 (рев'ю №1): основний файл — з резервної копії, але блок у Engine.ini лишився → не «успіх»
        self.assertFalse(ok)
        self.assertIn("Engine.ini", why)
        self.assertTrue(entry["restore_pending"])
        self.assertEqual(read_bytes(cfg), b"[ScalabilityGroups]\r\nsg.ShadowQuality=3\r\n")

    def test_registry_busy_prefix_waits(self):
        reg = self.p("compatdata", "8", "pfx", "user.reg")
        write_bytes(reg, b"WINE REGISTRY Version 2\n")
        install = self.p("common", "G8")
        os.makedirs(install)
        dummy = types.SimpleNamespace(engine="generic:winreg", locate=lambda: reg,
                                      restore=lambda c, o: self.fail("реєстр зайнятий — не пишемо"))
        entry = {"engine": "generic:winreg", "install": install, "config": reg, "original": {"a": "1"},
                 "applied_values": {"a": "0"}}
        with mock.patch.object(AT, "pick_adapter", lambda *a, **k: dummy), \
                mock.patch.object(AT.S, "prefix_busy", lambda c: True):
            ok, why = AT.restore_now("8", entry, DEV, log=lambda *a: None)
        self.assertFalse(ok)
        self.assertIn("Proton", why)
        self.assertIn("applied_values", entry)

    def test_opti_ratio_after_hlx_removed(self):
        import hlx as H
        entry = {"engine": "opti_ratio", "applied_values": {"ratio": "2.00"}, "original": {"ratio": "1.50"}}
        with mock.patch.object(H, "load_game", lambda a: {"files": [], "enabled": False}), \
                mock.patch.object(H, "set_ratio", lambda a, r: self.fail("OptiScaler уже прибрано")):
            ok, _why = AT.restore_now("5", entry, DEV)
        self.assertTrue(ok)
        self.assertNotIn("applied_values", entry)

    def test_no_install(self):
        ok, why = AT.restore_now("9", {"applied_values": {"a": 1}, "install": self.p("nope")}, DEV)
        self.assertFalse(ok)
        self.assertTrue(why)


# ------------------------------------------------------------------ 8. res_fix: wineserver саме цього префікса

class ResFixPrefix(TmpCase):
    def test_restore_skips_busy_registry(self):
        compat = self.p("compat")
        reg = os.path.join(compat, "pfx", "user.reg")
        raw = b'[Software\\\\Game\\\\Graphics] 1\n"FullscreenWidth"=dword:00000780\n"FullscreenHeight"=dword:00000438\n'
        write_bytes(reg, raw)
        with mock.patch.object(RF, "wait_prefix_free", lambda c: False):
            n = RF._run("7", [], (1920, 1200), compat, lambda *a: None, restore=True)
        self.assertEqual(n, 0)
        self.assertEqual(read_bytes(reg), raw)
        with mock.patch.object(RF, "wait_prefix_free", lambda c: True), mock.patch.object(RF, "QUIET", {}):
            n = RF._run("7", [], (1920, 1200), compat, lambda *a: None, restore=True)
        self.assertEqual(n, 1)

    def test_wait_prefix_free(self):
        seq = iter([True, True, False])
        with mock.patch.object(RF.S, "prefix_busy", lambda c: next(seq)):
            self.assertTrue(RF.wait_prefix_free("/c", wait_s=5, sleep=lambda s: None))
        with mock.patch.object(RF.S, "prefix_busy", lambda c: True):
            self.assertFalse(RF.wait_prefix_free("/c", wait_s=1, sleep=lambda s: None))


# ------------------------------------------------------------------ 7. прибирання записів

class CleanupRecords(TmpCase):
    def test_extra_state_listed_and_dropped(self):
        cfg = self.p("cfg")
        bc = self.p("game", "G_Data", "boot.config")
        write_bytes(bc, b"x=1\n")
        os.chmod(bc, stat.S_IREAD)
        C.save_json(os.path.join(cfg, "intro_state.json"), {"5": {"install": "/g"}, "6": {}})
        C.save_json(os.path.join(cfg, "unity_tweaks.json"), {"5": {"files": {bc: {}}}})
        C.save_json(os.path.join(cfg, "quiet_res_fix.json"), {"5": "1440x900"})
        C.save_json(os.path.join(cfg, "ue_tweaks.json"), {"_ue5": {self.p("gone.exe") + ":1:1": True}})
        with mock.patch.object(CL, "_cfg", lambda *p: os.path.join(cfg, *p)):
            src = CL._data_sources()
            self.assertEqual(set(src["5"]["src"]), {"intro", "unity_tweaks", "quiet_res_fix"})
            CL._drop_data("5", log=lambda *a: None)
        self.assertEqual(C.load_json(os.path.join(cfg, "intro_state.json"), {}), {"6": {}})
        self.assertEqual(C.load_json(os.path.join(cfg, "unity_tweaks.json"), None), {})
        self.assertEqual(C.load_json(os.path.join(cfg, "quiet_res_fix.json"), None), {})
        self.assertEqual(C.load_json(os.path.join(cfg, "ue_tweaks.json"), {})["_ue5"], {})
        self.assertTrue(os.access(bc, os.W_OK))


# ------------------------------------------------------------------ 10. MAKO

class Mako(TmpCase):
    CONF = ('current_profile = "mako"\n\n[global]\nx = 1\n\n[[profile]]\nname = "mako"\nbase_fps_cap = 40\n\n'
            '[[profile]]\nname = "Game"\nbase_fps_cap = 0\n\n[profile.handheld]\nbase_fps_cap = 35\n\n'
            '[profile.docked]\nbase_fps_cap = 35\n')

    def test_restore_caps_only_ours(self):
        conf = self.p("conf.toml")
        write_bytes(conf, self.CONF.encode())
        recs = {"mako|shared": {"profile": "mako", "mode": "shared", "orig": 0, "ours": 40},
                "Game|handheld": {"profile": "Game", "mode": "handheld", "orig": 30, "ours": 35},
                "Game|docked": {"profile": "Game", "mode": "docked", "orig": 60, "ours": 45}}   # гравець змінив
        back, skip = M.restore_caps(recs, conf)
        self.assertEqual(sorted(back), ["Game/handheld", "mako/shared"])
        self.assertEqual(skip, ["Game/docked"])
        text = read_bytes(conf).decode()
        self.assertIn('name = "mako"\nbase_fps_cap = 0\n', text)
        self.assertIn("[profile.handheld]\nbase_fps_cap = 30\n", text)
        self.assertIn("[profile.docked]\nbase_fps_cap = 35\n", text)
        self.assertIn('name = "Game"\nbase_fps_cap = 0\n', text)

    def test_mako_run_present(self):
        run = self.p("bin", "mako-run")
        with mock.patch.object(M, "RUN", run):
            self.assertFalse(M.mako_run_present())
            self.assertFalse(asyncio.run(main.Plugin.__new__(main.Plugin).mako_run_present()))
            write_bytes(run, b"#!/bin/sh\n")
            self.assertTrue(M.mako_run_present())


# ------------------------------------------------------------------ звук

class Audio(unittest.TestCase):
    def test_revert_all(self):
        calls = []
        with mock.patch.object(AU, "boost_path", lambda: __file__), \
                mock.patch.object(AU, "set_speaker_boost", lambda db: calls.append(("boost", db)) or 0), \
                mock.patch.object(AU, "speakers_awake", lambda: True), \
                mock.patch.object(AU, "set_speakers_awake", lambda on: calls.append(("awake", on)) or False):
            done, left = AU.revert_all()
        self.assertEqual(calls, [("boost", 0), ("awake", False)])
        self.assertEqual(len(done), 2)
        self.assertEqual(left, [])

    def test_revert_error_reported(self):
        def bad(on):
            raise RuntimeError("systemctl")
        with mock.patch.object(AU, "boost_path", lambda: "/nope/none"), \
                mock.patch.object(AU, "speakers_awake", lambda: True), \
                mock.patch.object(AU, "set_speakers_awake", bad):
            done, left = AU.revert_all()
        self.assertEqual(done, [])
        self.assertIn("systemctl", left[0])


# ------------------------------------------------------------------ main: «Повернути все» і «Підготувати до видалення»

def bare():
    p = main.Plugin.__new__(main.Plugin)
    p.settings = dict(main.DEFAULT_SETTINGS)
    p.device = dict(DEV, label="Legion")
    p.games = {}
    p.appid = None
    p._detect_game = lambda: None
    p._on_loop = lambda fn: fn()
    p._installed_games = lambda shortcuts=True: {"7": {"name": "Гра Сім"}}
    p.emits = []
    p._emit = lambda name, *a: p.emits.append(name)
    return p


class PluginRevert(TmpCase):
    def setUp(self):
        super().setUp()
        self.cfg = self.p("cfg")
        os.makedirs(os.path.join(self.cfg, "hlx_games"))
        self.audio = []
        self.hlx = []
        pts = [mock.patch.object(main.H, "game_file", lambda a: os.path.join(self.cfg, "hlx_games", f"{a}.json")),
               mock.patch.object(main.H, "remove", lambda a, log=print, keep=False: self.hlx.append(a) or {}),
               mock.patch.object(UE, "STATE_FILE", os.path.join(self.cfg, "ue.json")),
               mock.patch.object(UE, "UNITY_STATE", os.path.join(self.cfg, "unity.json")),
               mock.patch.object(IN, "STATE_FILE", os.path.join(self.cfg, "intro.json")),
               mock.patch.object(RF, "QUIET_MARK", os.path.join(self.cfg, "mark.json")),
               mock.patch.object(C, "CFG_DIR", self.cfg),
               mock.patch.object(C, "QUIET_STEAM_FILE", os.path.join(self.cfg, "quiet_res_steam.json")),
               mock.patch.object(main, "CFG_DIR", self.cfg),
               mock.patch.object(main, "HOME", self.p("home")),
               mock.patch.object(main, "TUNE_FILE", os.path.join(self.cfg, "tune.json")),
               mock.patch.object(main, "GAMES_FILE", os.path.join(self.cfg, "games.json")),
               mock.patch.object(main, "MAKO_CAP_FILE", os.path.join(self.cfg, "mako_cap.json")),
               mock.patch.object(main.Plugin, "PRESETS_DONE", os.path.join(self.cfg, "presets.json")),
               mock.patch.object(main.Plugin, "RESTORE_FILE", os.path.join(self.cfg, "restore.json")),
               mock.patch.object(main.Plugin, "DATA_DIR", self.p("home", ".local", "share", "autofps")),
               mock.patch.object(main.SC, "shortcuts", lambda: {2147483649: {"opts": "mako-run autofps-launch %command%"},
                                                                 2147483650: {"opts": ""}}),
               mock.patch.object(AU, "revert_all", lambda: (self.audio.append(1) or ["підсилення динаміків вимкнено"], []))]
        for pt in pts:
            pt.start()
            self.addCleanup(pt.stop)
        self.entry, self.gus, self.eng = RestoreNow.unreal_game(self)
        C.save_json(os.path.join(self.cfg, "tune.json"), {"7:legion_go_s": self.entry})
        C.save_json(os.path.join(self.cfg, "hlx_games", "10.json"), {"enabled": True, "files": [{"rel": "a"}]})
        self.bc = self.p("common", "U", "U_Data", "boot.config")
        write_bytes(self.bc, b"x=1\n")
        write_bytes(self.p("common", "U", "U_Data", "Managed", "a.dll"), b"")
        os.chmod(self.bc, stat.S_IREAD)
        C.save_json(os.path.join(self.cfg, "unity.json"), {"11": {"install": self.p("common", "U"), "files": {}}})
        C.save_json(os.path.join(self.cfg, "games.json"), {"7": {"base": 40}, "12@quiet": {}})
        C.save_json(os.path.join(self.cfg, "quiet_res_steam.json"), ["13"])
        C.save_json(os.path.join(self.cfg, "dock_touched.json"), ["14", "15"])
        C.save_json(os.path.join(self.cfg, "resolution.json"), {"15": "1280x800"})

    def test_revert_all_graphics_at_once(self):
        p = bare()
        r = p._revert_all_sync()
        self.assertTrue(r["ok"], r)
        self.assertIn(b"sg.ShadowQuality=3", read_bytes(self.gus))   # одразу, не «з наступного запуску»
        e = C.load_json(os.path.join(self.cfg, "tune.json"), {})["7:legion_go_s"]
        self.assertNotIn("applied_values", e)
        self.assertFalse(e.get("restore_pending"))
        self.assertTrue(os.access(self.bc, os.W_OK))                 # Unity boot.config — з правом запису
        self.assertEqual(self.audio, [1])                            # підсилення динаміків
        self.assertEqual(self.hlx, ["10"])
        self.assertTrue(any("Гра Сім" in x for x in r["done_list"]))

    def test_revert_running_game_pending(self):
        p = bare()
        p.appid = "7"
        r = p._revert_all_sync()
        self.assertIn(b"sg.ShadowQuality=0", read_bytes(self.gus))
        self.assertTrue(any("запущена" in x for x in r["skipped"]))
        e = C.load_json(os.path.join(self.cfg, "tune.json"), {})["7:legion_go_s"]
        self.assertTrue(e["restore_pending"])

    def test_prepare_refused_during_game(self):
        p = bare()
        p.appid = "7"
        r = p._prepare_uninstall_sync()
        self.assertFalse(r["ok"])
        self.assertTrue(r["running"])
        self.assertIn(b"sg.ShadowQuality=0", read_bytes(self.gus))   # нічого не змінено
        self.assertEqual(self.hlx, [])

    def test_prepare_full(self):
        conf = self.p("mako", "conf.toml")
        write_bytes(conf, b'[[profile]]\nname = "mako"\nbase_fps_cap = 40\n')
        C.save_json(os.path.join(self.cfg, "mako_cap.json"),
                    {"recs": {"mako|shared": {"profile": "mako", "mode": "shared", "orig": 0, "ours": 40}}})
        data = self.p("home", ".local", "share", "autofps", "hlx", "x.bin")
        write_bytes(data, b"0" * 300000)
        p = bare()
        p.pw = types.SimpleNamespace(available=False)
        with mock.patch.object(M, "plugin_version", lambda: None), mock.patch.object(M, "CONF", conf), \
                mock.patch.object(M, "RUN", self.p("nope")):
            r = p._prepare_uninstall_sync()
        self.assertTrue(r["ok"], r)
        for k in ("done", "left", "launch_appids", "res_appids", "data_mb"):
            self.assertIn(k, r)
        self.assertIn(b"sg.ShadowQuality=3", read_bytes(self.gus))
        self.assertIn(b"base_fps_cap = 0", read_bytes(conf))         # MAKO видалено — напряму в conf.toml
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "mako_cap.json")))
        self.assertEqual(set(r["launch_appids"]), {"7", "10", "11", "12", "2147483649"})
        self.assertEqual(r["res_appids"], ["13", "14"])
        self.assertEqual(r["res_user"], {"15": "1280x800"})
        self.assertGreater(r["data_mb"], 0)
        self.assertFalse(r["mako_run"])

    def test_prepare_mako_via_ui(self):
        C.save_json(os.path.join(self.cfg, "mako_cap.json"),
                    {"recs": {"mako|shared": {"profile": "mako", "mode": "shared", "orig": 0, "ours": 40}}})
        p = bare()
        with mock.patch.object(M, "plugin_version", lambda: "5.6"):
            r = p._prepare_uninstall_sync()
        self.assertIn("autofps_mako_cap_restore", p.emits)
        self.assertTrue(r["mako_cap"]["recs"])

    def test_prepare_left_when_cannot_restore(self):
        e = dict(self.entry, install=self.p("gone"))
        C.save_json(os.path.join(self.cfg, "tune.json"), {"7:legion_go_s": e})
        p = bare()
        r = p._prepare_uninstall_sync()
        self.assertFalse(r["ok"])
        self.assertTrue(any("графіка" in x for x in r["left"]))
        self.assertTrue(os.path.exists(self.gus + AT.BAK))           # копію оригіналу не прибираємо

    def test_delete_plugin_data(self):
        data = self.p("home", ".local", "share", "autofps", "hlx", "x.bin")
        write_bytes(data, b"0" * 4096)
        p = bare()
        r = p._delete_plugin_data_sync()
        self.assertFalse(r["ok"])                                    # FSR 4 ще в грі — оригінали в цій теці
        self.assertTrue(os.path.exists(data))
        C.save_json(os.path.join(self.cfg, "hlx_games", "10.json"), {"enabled": False, "files": []})
        r = asyncio.run(p.delete_plugin_data())
        self.assertTrue(r["ok"], r)
        self.assertFalse(os.path.exists(data))
        p.appid = "7"
        self.assertFalse(p._delete_plugin_data_sync()["ok"])

    def test_uninstall_hook_does_not_revert(self):
        # Decky кличе _uninstall і при кожному оновленні — там нічого з ігор не прибираємо
        import inspect
        src = inspect.getsource(main.Plugin._uninstall)
        self.assertNotIn("_revert", src)
        self.assertNotIn("prepare_uninstall", src)


class DeadCode(unittest.TestCase):
    def test_apply_profile_removed(self):
        self.assertFalse(os.path.exists(os.path.join(ROOT, "defaults", "bin", "apply_profile.py")))
        for fn in ("autotune.py",):
            with open(os.path.join(ROOT, "defaults", "bin", fn), encoding="utf-8") as f:
                self.assertNotIn("apply_profile", f.read())


if __name__ == "__main__":
    unittest.main()
