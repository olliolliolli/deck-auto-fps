"""1.0.2: незалежна рецензія AutoFPS 1.0.1 (Codex) — по тесту на кожну виправлену знахідку.
№1 відкат Unreal строгий: часткова невдача — не «успіх», резервні копії невідновлених файлів лишаються.
№2 пошкоджені маркери блоків AutoFPS (Engine.ini) — файл не змінюється.
№3 замок tune.json не отримано — load-modify-save не виконується (обгортка пропускає підбір, плагін повторює).
№4 Engine.ini з блоком графіки — у entry["locked"] (вимкнення підбору / гри знімає «лише читання»).
№5 гравець знизив графіку в меню — нова стеля; оригінал для відкату — окремо (restore_original).
№6 тихий режим 1440×900 не піднімає масштаб рендеру вище, ніж у гравця.
№7 опис UnrealForce: налаштування гри невідомі — старт із «Середньо».
№8 games.json — один запис з ревізією: застарілий знімок не перетирає новіший.
№9 файли callable — у потоці io.
№10 стартовий ліміт MangoHud — одразу після MAKO, до кроків, що з'їдають бюджет запуску.
№11 start_cap: вимкнений обмежувач MangoHud і новий множник MAKO.
№12 перехід UnrealForce → Unreal — лише після успішного прибирання старого блоку."""
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import _home  # noqa: E402  тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
import test_100_revert as R  # noqa: E402  заглушка decky + main
import test_0999_ue_force as UF  # noqa: E402

main = R.main
C = R.C
AT = R.AT
UE = R.UE
ROOT = R.ROOT
BASH_OK = shutil.which("bash") and (sys.platform != "win32" or os.environ.get("AUTOFPS_BASH_TESTS"))


def wb(path, data):
    R.write_bytes(path, data)


def rb(path):
    return R.read_bytes(path)


def bare():
    p = main.Plugin.__new__(main.Plugin)
    p.settings = dict(main.DEFAULT_SETTINGS)
    p.device = {"id": "legion_go_s", "res": [1920, 1200], "start_level": 4, "label": "Legion", "max_hz": 120}
    p.games = {}
    p.appid = None
    p._emit = lambda *a, **k: None
    return p


# ------------------------------------------------------------------ №1 відкат Unreal — строгий

class StrictRestore(R.TmpCase):
    def game(self):
        entry, cfg, eng = R.RestoreNow.unreal_game(self)
        sav = R.fwd(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(cfg))), "SaveGames",
                                 "Settings.sav"))
        wb(sav, b"GVAS-ours")
        wb(sav + AT.BAK, b"GVAS-original")
        wb(eng + AT.BAK, b"[SystemSettings]\r\nr.Foo=1\r\n")
        return entry, cfg, eng, sav

    def test_sav_failure_is_not_success(self):
        entry, cfg, eng, sav = self.game()

        def boom(self, cfg, values):
            self._sav_path = sav
            raise OSError("сейв зайнятий")
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), \
                mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: sav), \
                mock.patch.object(AT.UnrealAdapter, "_sync_sav", boom):
            ok, why = AT.restore_now("7", entry, R.DEV, log=lambda *a: None)
        self.assertFalse(ok)
        self.assertIn("Settings.sav", why)
        self.assertTrue(entry["restore_pending"])
        self.assertEqual(entry["restore_left"], [sav])
        self.assertIn("applied_values", entry)                       # наступна спроба знову повертатиме
        self.assertNotIn("disabled", entry)
        self.assertTrue(os.path.isfile(sav + AT.BAK))                # копія невідновленого файлу — лишається
        self.assertFalse(os.path.exists(cfg + AT.BAK))               # повернуті — прибрано
        self.assertFalse(os.path.exists(eng + AT.BAK))
        self.assertIn(b"sg.ShadowQuality=3", rb(cfg))                # основний файл повернуто
        self.assertNotIn(b"AutoFPS graphics", rb(eng))

    def test_overlay_failure_listed(self):
        entry, cfg, _eng, _sav = self.game()
        ov = R.fwd(os.path.join(os.path.dirname(cfg), "..", "..", "Perf.ini"))
        wb(ov, b"[ScalabilityGroups]\r\nsg.ShadowQuality=0\r\n")
        entry["overlay_original"] = {ov: {"sg.ShadowQuality": "3"}}   # відкат — за переліком змінених накладок

        def busy(path):
            raise OSError("накладка зайнята")
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), \
                mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: None), \
                mock.patch.object(AT.UnrealAdapter, "overlays", lambda self, cfg: [ov]), \
                mock.patch.object(AT.UnrealAdapter, "sg_section", staticmethod(busy)):
            ok, why = AT.restore_now("7", entry, R.DEV, log=lambda *a: None)
        self.assertFalse(ok)
        self.assertIn("Perf.ini", why)
        self.assertEqual(entry["restore_left"], [ov])

    def test_all_restored_is_success(self):
        entry, cfg, eng, sav = self.game()
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), \
                mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: None):
            ok, why = AT.restore_now("7", entry, R.DEV, log=lambda *a: None)
        self.assertTrue(ok, why)
        self.assertTrue(entry["disabled"])
        self.assertNotIn("restore_left", entry)

    def test_pending_branch_keeps_pending(self):
        """autotune.run з restore_pending: часткова невдача — restore_pending лишається, копії — теж."""
        entry, cfg, eng, sav = self.game()
        entry["restore_pending"] = True
        adapter = AT.UnrealAdapter(entry["install"], AT._compat_of("7", entry), R.DEV)
        adapter.entry = entry

        def boom(self, cfg, values):
            self._sav_path = sav
            raise OSError("сейв зайнятий")
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), \
                mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: sav), \
                mock.patch.object(AT.UnrealAdapter, "_sync_sav", boom):
            C.unlock_files([cfg, eng])
            failed = AT.restore_files(adapter, cfg, entry, log=lambda *a: None)
            AT._mark_partial(entry, failed, AT._game_files(adapter, cfg, entry))
        self.assertEqual(failed, [sav])
        self.assertTrue(entry["restore_pending"])
        self.assertTrue(os.path.isfile(sav + AT.BAK))


# ------------------------------------------------------------------ №2 пошкоджені маркери

class DamagedMarkers(R.TmpCase):
    def test_force_block_without_end_untouched(self):
        eng = self.p("Engine.ini")
        raw = ("[SystemSettings]\r\n" + AT.FORCE_BEGIN + "\r\nsg.ShadowQuality=1\r\n"
               "[/Script/Engine.RendererSettings]\r\nr.PlayerSetting=7\r\n").encode()
        wb(eng, raw)
        for block in (None, AT.force_block({"sg.ShadowQuality": "0"})):
            with self.assertRaises(C.BlockDamaged):
                AT.write_force_block(eng, block)
            self.assertEqual(rb(eng), raw)                           # рядки гравця нижче — на місці

    def test_force_stray_end_and_double_begin(self):
        for body in (AT.FORCE_END + "\n", AT.FORCE_BEGIN + "\n" + AT.FORCE_BEGIN + "\n" + AT.FORCE_END + "\n"):
            eng = self.p("E.ini")
            wb(eng, ("[SystemSettings]\n" + body + "r.X=1\n").encode())
            with self.assertRaises(C.BlockDamaged):
                AT.write_force_block(eng, None)

    def test_paired_blocks_still_work(self):
        eng = self.p("Engine.ini")
        wb(eng, ("[SystemSettings]\n" + AT.FORCE_BEGIN + "\nsg.A=1\n" + AT.FORCE_END + "\nr.Keep=1\n").encode())
        self.assertTrue(AT.write_force_block(eng, None))
        self.assertEqual(rb(eng), b"[SystemSettings]\nr.Keep=1\n")

    def test_ue_tweak_and_clean_picture(self):
        for begin, end in ((UE.BEGIN, UE.END), (UE.CLEAN_BEGIN, UE.CLEAN_END)):
            eng = self.p("Engine.ini")
            raw = ("[SystemSettings]\n" + begin + "\nr.MotionBlurQuality=0\n[Core.Log]\nLogX=All\n").encode()
            wb(eng, raw)
            with self.assertRaises(C.BlockDamaged):
                UE.remove_from(eng, begin, end)
            with self.assertRaises(C.BlockDamaged):
                UE.apply_to(eng, [("r.MotionBlurQuality", "0")], begin, end, lock=False)
            self.assertEqual(rb(eng), raw)

    def test_run_logs_and_keeps_file(self):
        eng = self.p("Engine.ini")
        raw = ("[SystemSettings]\n" + UE.CLEAN_BEGIN + "\nr.FilmGrain=0\n[Core.Log]\nLogX=All\n").encode()
        wb(eng, raw)
        logs = []
        with mock.patch.object(UE, "run_ue", lambda *a: None), mock.patch.object(UE, "run_unity", lambda *a: None), \
                mock.patch.object(UE.T, "find_install", lambda a: self.tmp), \
                mock.patch.object(UE.T.UnrealAdapter, "detect", staticmethod(lambda i: True)), \
                mock.patch.object(UE, "engine_ini", lambda i, c: eng), \
                mock.patch.object(UE.T, "find_compat", lambda a: self.tmp):
            UE.run("remove", "5", [], log=logs.append)
        self.assertEqual(rb(eng), raw)
        self.assertTrue(any("пошкоджений" in x for x in logs), logs)


# ------------------------------------------------------------------ №3 замок tune.json

class LockTimeoutTest(R.TmpCase):
    def test_rlock_timeout_raises_before_body(self):
        rl, loc = threading.RLock(), threading.local()
        held, release = threading.Event(), threading.Event()

        def holder():
            with rl:
                held.set()
                release.wait(5)
        t = threading.Thread(target=holder)
        t.start()
        held.wait(5)
        ran = []
        try:
            with mock.patch.object(C, "RLOCK_WAIT_MAIN", 0.05), mock.patch.object(C, "RLOCK_WAIT_THREAD", 0.05):
                with self.assertRaises(C.LockTimeout):
                    with C._file_lock(self.p("tune.json"), rl, loc, timeout=0.05):
                        ran.append(1)
        finally:
            release.set()
            t.join(5)
        self.assertEqual(ran, [])
        self.assertEqual(getattr(loc, "depth", 0), 0)

    def test_flock_timeout_releases_rlock(self):
        rl, loc = threading.RLock(), threading.local()

        def busy(path, timeout):
            raise C.LockTimeout("зайнято")
        with mock.patch.object(C, "_flock", busy):
            with self.assertRaises(C.LockTimeout):
                with C._file_lock(self.p("tune.json"), rl, loc):
                    self.fail("тіло без замка не виконується")
        got = []
        t = threading.Thread(target=lambda: got.append(rl.acquire(timeout=0.5)))
        t.start()
        t.join(5)
        self.assertEqual(got, [True])                                # RLock не лишився взятим

    def test_autotune_skips_run_on_timeout(self):
        @mock.patch.object(AT, "run")
        def go(run):
            with mock.patch.object(C, "tune_lock", side_effect=C.LockTimeout("зайнято")), \
                    mock.patch.object(sys, "argv", ["autotune.py", "5"]), \
                    mock.patch.object(C, "CACHE_DIR", self.p("cache")), \
                    mock.patch.object(AT, "tuning_now", lambda a: False):
                AT.main()
            return run
        self.assertFalse(go().called)

    def test_plugin_modify_tune_retries_later(self):
        tune = self.p("cfg", "tune.json")
        C.save_json(tune, {"5:legion_go_s": {"level": 1}})
        p = bare()
        calls = []

        class Loop:
            def call_soon_threadsafe(self, fn, *a):
                fn(*a)

            def call_later(self, delay, fn):
                calls.append(fn)

        p.loop, p.io = Loop(), object()
        p._run_io = lambda fn: fn()
        real = main._tune_lock
        busy = [True]

        def lock():
            if busy[0]:
                raise C.LockTimeout("обгортка підбирає")
            return real()
        with mock.patch.object(main, "TUNE_FILE", tune), mock.patch.object(main, "_tune_lock", lock):
            self.assertTrue(p._modify_tune("5", lambda e: e.update(level=7)))
            self.assertEqual(C.load_json(tune, {})["5:legion_go_s"]["level"], 1)   # без замка — не писали
            self.assertEqual(len(calls), 1)
            busy[0] = False
            calls[0]()                                                # повтор (потік io)
        self.assertEqual(C.load_json(tune, {})["5:legion_go_s"]["level"], 7)

    def test_record_tune_no_write_without_lock(self):
        p = bare()
        p.hung = False
        with mock.patch.object(main, "_tune_lock", side_effect=C.LockTimeout("x")), \
                mock.patch.object(main.Plugin, "_record_tune_locked", side_effect=AssertionError("без замка")):
            self.assertIsNone(p._record_tune(40.0))


# ------------------------------------------------------------------ №4, №12 — Unreal з GameUserSettings.ini

class UnrealLocks(UF.WithGameUserSettings):
    @staticmethod
    def n(p):
        return os.path.normcase(os.path.normpath(p))

    def test_engine_ini_in_locked_and_unlocked_by_disable(self):
        self.add_gus(self.SG)
        self.seed()
        e = self.run_at()
        self.assertFalse(os.access(self.eng, os.W_OK))
        self.assertIn(self.n(self.eng), [self.n(x) for x in e["locked"]])   # блок графіки — у переліку
        self.assertNotIn("force_ini", e)
        p = bare()
        p.settings = dict(main.DEFAULT_SETTINGS)
        with mock.patch.object(main, "TUNE_FILE", C.TUNE_FILE):
            p._unlock_on_start()                                     # старт плагіна: Engine.ini з блоком — тримаємо
            self.assertFalse(os.access(self.eng, os.W_OK))
            self.assertIn(self.n(self.eng), [self.n(x) for x in C.load_json(C.TUNE_FILE, {})[UF.KEY]["locked"]])
            p._unlock_game_files(UF.APP)                             # вимкнули підбір / гру
        self.assertTrue(os.access(self.eng, os.W_OK))
        self.assertNotIn("locked", C.load_json(C.TUNE_FILE, {})[UF.KEY])

    def test_same_block_relocked_next_run(self):
        self.add_gus(self.SG)
        self.seed()
        self.run_at()
        e = self.run_at()                                            # перелік розблоковано на старті — блок той самий
        self.assertFalse(os.access(self.eng, os.W_OK))
        self.assertIn(self.n(self.eng), [self.n(x) for x in e["locked"]])

    def test_ue_tweak_lock_released_on_game_disable(self):
        self.write(self.eng, "[SystemSettings]\nr.X=1\n")
        UE.apply_to(self.eng, [("r.OneFrameThreadLag", "1")], lock=True)
        C.save_json(UE.STATE_FILE, {UF.APP: {"path": self.eng, "applied": True, "locked": True}})
        self.assertFalse(os.access(self.eng, os.W_OK))
        p = bare()
        with mock.patch.object(main, "TUNE_FILE", C.TUNE_FILE):
            p._unlock_game_files(UF.APP, tweaks=True)
        self.assertTrue(os.access(self.eng, os.W_OK))
        self.assertFalse(C.load_json(UE.STATE_FILE, {})[UF.APP]["locked"])


class ForceMigration(UF.Base):
    def test_two_phase(self):
        e = self.run_at()                                            # гра без GameUserSettings.ini — блок
        self.assertEqual(e["engine"], "unreal_force")
        self.assertIn(AT.FORCE_BEGIN, self.text(self.eng))
        gus = self.add_gus({k: "2" for k in AT.UE_KEYS})            # оновлення гри: з'явився GameUserSettings.ini
        with open(gus, encoding="utf-8") as f:
            gus0 = f.read()
        with mock.patch.object(AT, "write_force_block", side_effect=OSError("Engine.ini зайнятий")):
            e = self.run_at()
        self.assertEqual(e["engine"], "unreal_force")               # адаптер не змінено
        self.assertEqual(e["config"], self.eng)
        self.assertTrue(e["force_migrate"])
        self.assertIn(AT.FORCE_BEGIN, self.text(self.eng))
        self.assertEqual(self.text(gus), gus0)                       # новий шлях ще не чіпали
        e = self.run_at()                                            # наступного запуску — успішно
        self.assertEqual(e["engine"], "unreal")
        self.assertNotIn("force_migrate", e)


# ------------------------------------------------------------------ №5 зниження в меню — нова стеля

class UserLowered(unittest.TestCase):
    def test_ceiling_from_user_lowered(self):
        entry = {"original": {"tex": "3", "shadow": "3"}}
        applied = {"tex": "2", "shadow": "1"}
        cur = {"tex": "0", "shadow": "1"}                            # текстури гравець знизив; тіні — наш запис
        raised, lowered = AT.user_ceiling_levels(entry, cur, applied)
        self.assertEqual((raised, lowered), ([], ["tex"]))
        self.assertEqual(entry["original"], {"tex": "0", "shadow": "3"})
        self.assertEqual(entry["restore_original"], {"tex": "3", "shadow": "3"})
        self.assertEqual(AT.restore_source(entry), {"tex": "3", "shadow": "3"})
        AT.user_ceiling_levels(entry, {"tex": "3", "shadow": "1"}, {"tex": "0", "shadow": "1"})
        self.assertEqual(entry["restore_original"], {"tex": "3", "shadow": "3"})   # незмінний

    def test_never_raise_lowered(self):
        class Rules:
            never_raise = ["*"]

            @staticmethod
            def _never_raise(k):
                return True
        entry = {"original": {"sg.TextureQuality": "3", "sg.ShadowQuality": "3"}, "pre_preset": {"aa": None}}
        applied = {"sg.TextureQuality": "2", "sg.ShadowQuality": "1"}
        raised, lowered = AT.user_ceiling_rules(entry, {"sg.TextureQuality": "0", "sg.ShadowQuality": "1"},
                                                applied, Rules)
        self.assertEqual((raised, lowered), ([], ["sg.TextureQuality"]))
        self.assertEqual(entry["original"]["sg.TextureQuality"], "0")
        self.assertEqual(entry["original"]["sg.ShadowQuality"], "3")
        self.assertEqual(entry["restore_original"], {"aa": None})    # справжній оригінал (до набору) — для відкату

    def test_old_entries_restore_as_before(self):
        self.assertEqual(AT.restore_source({"original": {"a": "1"}}), {"a": "1"})
        self.assertEqual(AT.restore_source({"original": {"a": "1"}, "pre_preset": {"a": "3"}}), {"a": "3"})


class UserLoweredRun(UF.WithGameUserSettings):
    def test_run_lowered_texture_is_new_ceiling(self):
        gus = self.add_gus({**{k: "3" for k in AT.UE_KEYS}, "sg.ResolutionQuality": "100"})
        self.seed()
        e = self.run_at()
        self.assertEqual(e["original"]["sg.TextureQuality"], "3")
        os.chmod(gus, 0o644)
        cur = AT.read_ini_section(gus, "ScalabilityGroups")
        cur["sg.TextureQuality"] = "0"                               # гравець знизив текстури в меню
        self.write(gus, "[ScalabilityGroups]\n" + "".join(f"{k}={v}\n" for k, v in cur.items()))
        e2 = self.run_at()
        self.assertEqual(e2["original"]["sg.TextureQuality"], "0")
        self.assertEqual(e2["restore_original"]["sg.TextureQuality"], "3")
        self.assertEqual(e2["applied_values"]["sg.TextureQuality"], "0")   # вище за гравця — ні
        for k in ("sg.ShadowQuality", "sg.PostProcessQuality"):
            self.assertEqual(e2["original"][k], "3")                 # наші записані значення — не стеля


# ------------------------------------------------------------------ №6 тихий режим і масштаб рендеру

class QuietRender(unittest.TestCase):
    def test_floor_not_above_player(self):
        self.assertEqual(AT.clamp_render([{"sg.ResolutionQuality": "60"}], 900, 720),
                         [{"sg.ResolutionQuality": "80"}])
        self.assertEqual(AT.clamp_render([{"sg.ResolutionQuality": "60"}, {"sg.ResolutionQuality": "50"}], 900, 720,
                                         ceiling={"sg.ResolutionQuality": "60"}),
                         [{"sg.ResolutionQuality": "60"}])
        self.assertEqual(AT.clamp_render([{"scale": 50}], 900, 720, ceiling={"scale": 100}), [{"scale": 80}])

    def test_build_ladder_passes_original(self):
        a = AT.UnrealAdapter("/x", "/y", {"id": "legion_go_s", "res": [1440, 900]})
        lad = AT.build_ladder(a, {"sg.ResolutionQuality": "60"}, None,
                              {"id": "legion_go_s", "res": [1440, 900], "quiet_res": True})
        self.assertTrue(all(int(st["sg.ResolutionQuality"]) <= 60 for st in lad))


# ------------------------------------------------------------------ №7 опис UnrealForce

class ForceNote(unittest.TestCase):
    def test_note(self):
        hh = AT.UnrealForceAdapter("/i", "/c", {"id": "legion_go_s"})
        self.assertIn("налаштування гри невідомі — AutoFPS стартує із «Середньо»", hh.NOTE)
        pc = AT.UnrealForceAdapter("/i", "/c", {"id": "desktop"})
        self.assertIn("стартує із «Високо»", pc.NOTE)
        self.assertEqual(hh.ceiling(), {k: v for k, v in hh.ladder({})[0].items()})   # логіку не змінено
        self.assertTrue(all(int(v) <= 1 for v in hh.ceiling().values()))


# ------------------------------------------------------------------ №8 games.json з ревізією

class GamesRevision(R.TmpCase):
    def test_stale_snapshot_skipped(self):
        path = self.p("games.json")
        p = bare()
        queued = []
        p._run_io = queued.append
        with mock.patch.object(main, "GAMES_FILE", path):
            p.games["1"] = {"limit_bat": "40"}
            p._save_games_bg()                                       # знімок A у черзі io
            p.games["1"]["base"] = 60
            p.games["2"] = {"quiet_res_off": True}
            self.assertTrue(p._save_games())                         # знімок B — одразу
            self.assertFalse(queued[0]())                            # A застарілий — пропущено
        self.assertEqual(C.load_json(path, {}), {"1": {"limit_bat": "40", "base": 60}, "2": {"quiet_res_off": True}})

    def test_set_game_limit_and_quiet_use_revision(self):
        path = self.p("games.json")
        p = bare()
        queued = []
        p._run_io = queued.append
        p._uninstall_undo = lambda: None
        p._quiet_changed = lambda **k: None
        with mock.patch.object(main, "GAMES_FILE", path):
            asyncio.run(p.set_game_limit("5", False, "40"))
            asyncio.run(p.set_game_quiet("5", False))
            for job in reversed(queued):                             # черга дійшла в зворотному порядку
                job()
        self.assertEqual(C.load_json(path, {}), {"5": {"limit_bat": "40", "quiet": "off"}})

    def test_no_direct_writes_left(self):
        with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertEqual(src.count("_save_json(GAMES_FILE, self.games)"), 0)
        self.assertEqual(src.count("_save_json(GAMES_FILE, snap)"), 1)          # лише в _write_games


# ------------------------------------------------------------------ №9 файли callable — у потоці io

class CallablesInIo(R.TmpCase):
    def plugin(self):
        p = bare()
        p.io_calls = []

        async def in_io(fn):
            p.io_calls.append(fn)
            return fn()
        p._in_io = in_io
        p._run_io = lambda fn: fn()
        p._uninstall_undo = lambda: None
        p._emit = lambda *a, **k: None
        return p

    def test_set_game_resolution(self):
        p = self.plugin()
        p._forget_level = lambda a, f: None
        p._save_games_bg = lambda: None
        with mock.patch.object(main, "CFG_DIR", self.p("cfg")), \
                mock.patch.object(main, "TUNE_FILE", self.p("cfg", "tune.json")):
            os.makedirs(self.p("cfg"))
            self.assertTrue(asyncio.run(p.set_game_resolution("5", "1280x800")))
            self.assertEqual(C.load_json(self.p("cfg", "resolution.json"), {}), {"5": "1280x800"})
        self.assertEqual(len(p.io_calls), 1)

    def test_set_game_enabled(self):
        p = self.plugin()
        marks = []
        p._mark_app = lambda a, **k: marks.append((a, k))
        p._unlock_game_files = lambda a=None, tweaks=False: marks.append(("unlock", a, tweaks))
        self.assertTrue(asyncio.run(p.set_game_enabled("5", False)))
        self.assertEqual(len(p.io_calls), 1)
        self.assertIn(("unlock", "5", True), marks)

    def test_hlx_set_ratio(self):
        p = self.plugin()
        p.appid = None
        p._modify_tune = lambda a, fn: True

        async def blocking(fn, *a):
            return {"ratio": 1.5}
        p._blocking = blocking
        r = asyncio.run(p.hlx_set_ratio("5", 1.5))
        self.assertTrue(r["ok"])
        self.assertEqual(len(p.io_calls), 1)

    def test_unlock_game_files_via_io(self):
        p = bare()
        seen = []
        p._run_io = seen.append
        p._unlock_game_files()
        self.assertEqual(len(seen), 1)                               # не в циклі подій


# ------------------------------------------------------------------ №10 стартовий ліміт MangoHud — рано

class EarlyStartCap(unittest.TestCase):
    def src(self):
        with open(os.path.join(ROOT, "defaults", "bin", "autofps"), encoding="utf-8") as f:
            return f.read()

    def test_computed_right_after_mako(self):
        s = self.src()
        i = s.index('autofps_common.py" start_cap')
        self.assertLess(s.index("export AUTOFPS_EXT_FG AUTOFPS_FG_TOOL"), i)
        for step in ('"$DIR/autotune.py"', '"$DIR/res_fix.py"', '"$DIR/ue_tweaks.py"', '"$DIR/hlx.py" ensure'):
            self.assertLess(i, s.index(step), step)
        self.assertEqual(s.count("start_cap"), 1)
        self.assertLess(s.index("fps_limit=%03d"), s.index('"${DEFSIG[@]}" mangohud'))

    @unittest.skipUnless(BASH_OK, "bash (на Windows — AUTOFPS_BASH_TESTS=1)")
    def test_cap_kept_when_budget_spent_later(self):
        s = self.src()
        part = s[s.index("budget() {"):s.index("# appid: Steam-гра")]
        early = s[s.index('START_CAP=""'):s.index("# --- Battle.net буває")]
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        d = tmp.replace("\\", "/")
        fake = os.path.join(tmp, "python3")                          # python3 обгортки: start_cap → 40
        with open(fake, "w", encoding="utf-8", newline="\n") as f:
            f.write('#!/bin/sh\ncase "$2" in start_cap) echo 40 ;; *) echo 0 ;; esac\n')
        os.chmod(fake, 0o755)
        script = (f'PATH="$(cygpath -u "{d}" 2>/dev/null || echo "{d}"):$PATH"; DIR="{d}"; CFG="{d}"; MODE=full; APPID=5; AUTOFPS_EXT_FG=1; BUDGET_S=25; BUDGET_T0=$SECONDS\n'
                  'log() { :; }\n' + part + early +
                  'SECONDS=$(( SECONDS + 100 ))\n'                    # далі бюджет вичерпано (важка гра, HLX)
                  'budget 15 "підбір графіки" >/dev/null || true\n'
                  'echo "CAP=$START_CAP"\n')
        out = subprocess.run(["bash", "-s"], input=script.encode(), capture_output=True, timeout=30)
        self.assertIn(b"CAP=40", out.stdout, out.stderr)


# ------------------------------------------------------------------ №11 start_cap

class StartCap(unittest.TestCase):
    def cap(self, settings, games, mult, ext=True):
        s = dict({"enabled": True, "mode": "auto", "power_profiles": False}, **settings)
        with mock.patch.object(C, "settings_for", return_value=s), \
                mock.patch.object(C, "detect_device", return_value={"max_hz": 120}), \
                mock.patch.object(C, "load_json", return_value=games), \
                mock.patch.object(C, "quiet_for", return_value="off"), \
                mock.patch.dict(sys.modules, {"mako": mock.Mock(multiplier=lambda ac, a: mult)}):
            return C.start_cap("5", ext)

    def test_limiter_off(self):
        self.assertEqual(self.cap({"mango_limiter": False}, {"5": {"base": 40}}, 2), 0)
        self.assertEqual(self.cap({"mango_limiter": False, "mode": "40"}, {}, 2), 0)
        self.assertEqual(self.cap({}, {"5": {"base": 40}}, 2), 40)

    def test_auto_base_clamped_by_new_mult(self):
        self.assertEqual(self.cap({}, {"5": {"base": 60}}, 3), 40)  # 60 при ×2 → ×3 на 120 Гц: не вище 40
        self.assertEqual(self.cap({}, {"5": {"base": 30}}, 3), 30)
        self.assertEqual(self.cap({}, {"5": {}}, 3), 0)


if __name__ == "__main__":
    unittest.main()
