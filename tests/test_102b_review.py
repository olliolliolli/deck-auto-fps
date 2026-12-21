"""1.0.2: друге коло незалежної рецензії (Codex, коміт 0d8b243) — по тесту на кожну виправлену знахідку.
№1 «Повернути все» не видаляє резервну копію файлу, який відкат не повернув (restore_left / sav_path).
№2 непрочитаний відомий сейв чи накладка, яку пошук більше не знаходить, — не «повернуто».
№3 повторний відкат — лише невідновлені файли; з вимкненим автопідбором теж; пошкоджений блок — окрема порада.
№4 відкладена зміна tune.json не скасовує новішу команду (черга в порядку натискань).
№5 відкладене збереження «Повернути все» пише лише змінені поля поверх актуального запису.
№6 файл замка не відкрити — LockTimeout, а не запис без замка; прибирання — під замком tune.json.
№7 останній незаписаний знімок games.json — записується при вивантаженні.
№8 apps.json: «seen» і «enabled» не перетирають одне одного.
№9 цикл подій не чекає замка запису games.json; поради радника — файли в потоці io.
№10 gamecheck: тайм-аут замка — збірку не запам'ятовуємо (перевірка повториться).
№11 Engine.ini в UTF-16 — блок графіки розпізнається.
№12 UnrealForce: сейв налаштувань гравця читається — стеля не вища за нього."""
import asyncio
import os
import sys
import threading
import time
import types
import unittest
from unittest import mock

import _home  # noqa: E402  тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
import test_100_revert as R  # noqa: E402  заглушка decky + main
import test_102_review as T  # noqa: E402

main = R.main
C = R.C
AT = R.AT
G = R.G
CL = R.CL


def wb(path, data):
    R.write_bytes(path, data)


def rb(path):
    return R.read_bytes(path)


def quiet(*_a, **_k):
    return None


# ------------------------------------------------------------------ №1 резервні копії невідновлених файлів

class DropBackupsKeepsLeft(R.TmpCase):
    def setup_game(self, left):
        self.cfgdir = self.p("cfg")
        root = self.p("pfx", "AppData", "Local", "Game")
        self.gus = R.fwd(os.path.join(root, "Saved", "Config", "Windows", "GameUserSettings.ini"))
        self.sav = R.fwd(os.path.join(root, "Saved", "SaveGames", "Settings.sav"))
        wb(self.gus, b"[ScalabilityGroups]\r\nsg.ShadowQuality=3\r\n")
        wb(self.sav, b"GVAS-ours")
        wb(self.sav + AT.BAK, b"GVAS-original")
        other = self.p("other", "Saved", "Config", "Windows", "GameUserSettings.ini")
        wb(other, b"x")
        wb(other + AT.BAK, b"x")                                     # гра, графіку якої повернуто — копію геть
        tune = {"7:legion_go_s": {"config": self.gus, "applied_values": {"sg.ShadowQuality": "0"},
                                  "restore_pending": True,
                                  "restore_left": [self.sav] if left is None else left},
                "8:legion_go_s": {"config": other}}
        C.save_json(os.path.join(self.cfgdir, "tune.json"), tune)
        C.save_json(os.path.join(self.cfgdir, "backups.json"), [self.sav + AT.BAK, other + AT.BAK])
        return other

    def run_drop(self):
        p = T.bare()
        with mock.patch.object(C, "CFG_DIR", self.cfgdir), \
                mock.patch.object(main, "TUNE_FILE", os.path.join(self.cfgdir, "tune.json")):
            return p._drop_backups()

    def test_restore_left_sav_backup_kept(self):
        other = self.setup_game(left=None)                          # None — шлях самого сейву
        self.run_drop()
        self.assertTrue(os.path.isfile(self.sav + AT.BAK))           # сейв не повернуто — копія лишається
        self.assertFalse(os.path.exists(other + AT.BAK))             # решта прибирання працює

    def test_unknown_sav_path_whole_game_kept(self):
        self.setup_game(left=["сейв налаштувань"])                  # шлях сейву невідомий
        self.run_drop()
        self.assertTrue(os.path.isfile(self.sav + AT.BAK))


# ------------------------------------------------------------------ №2 відомий сейв / накладка — за переліком

class KnownFilesRestore(R.TmpCase):
    def game(self):
        entry, cfg, eng = R.RestoreNow.unreal_game(self)
        sav = R.fwd(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(cfg))), "SaveGames",
                                 "Settings.sav"))
        wb(sav, b"GVAS-ours")
        wb(sav + AT.BAK, b"GVAS-original")
        return entry, cfg, eng, sav

    def test_unreadable_known_sav_not_restored(self):
        entry, cfg, _eng, sav = self.game()
        entry.update(sav_path=sav, sav_original={"ShadowQuality": "High"})

        def boom(path):
            raise PermissionError("сейв зайнятий")
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), mock.patch.object(G, "GvasFmt", boom):
            ok, why = AT.restore_now("7", entry, R.DEV, log=quiet)
        self.assertFalse(ok)
        self.assertEqual(entry["restore_left"], [sav])
        self.assertTrue(entry["restore_pending"])
        self.assertTrue(os.path.isfile(sav + AT.BAK))

    def test_old_entry_unreadable_sav_candidate(self):
        """Старий запис без sav_path: сейв-кандидат не прочитався — теж не «успіх»."""
        entry, cfg, _eng, sav = self.game()
        entry["sav_original"] = {"ShadowQuality": "High"}
        os.rename(sav, R.fwd(os.path.join(os.path.dirname(sav), "GameSettings.sav")))
        sav2 = R.fwd(os.path.join(os.path.dirname(sav), "GameSettings.sav"))

        def boom(path):
            raise PermissionError("сейв зайнятий")
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), mock.patch.object(G, "GvasFmt", boom), \
                mock.patch.object(G, "sav_allowed", lambda p, a=None: True), \
                mock.patch.object(AT.UnrealAdapter, "locate", lambda self: cfg):   # «/» і на Windows
            ok, _why = AT.restore_now("7", entry, R.DEV, log=quiet)
        self.assertFalse(ok)
        self.assertEqual([R.fwd(x) for x in entry["restore_left"]], [sav2])

    def test_overlay_no_longer_detected_still_restored(self):
        entry, cfg, _eng, _sav = self.game()
        ov = R.fwd(os.path.join(os.path.dirname(cfg), "..", "..", "Perf.ini"))
        wb(ov, b"[ScalabilityGroups]\r\nsg.ShadowQuality=0\r\n")
        entry["overlay_original"] = {ov: {"sg.ShadowQuality": "3"}}
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), \
                mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: None), \
                mock.patch.object(AT.UnrealAdapter, "overlays", lambda self, cfg: []):
            ok, why = AT.restore_now("7", entry, R.DEV, log=quiet)
        self.assertTrue(ok, why)
        self.assertIn(b"sg.ShadowQuality=3", rb(ov))


# ------------------------------------------------------------------ №3 повторний відкат — лише невідновлене

class RetryOnlyLeft(R.TmpCase):
    def test_retry_keeps_player_changes_in_restored_main(self):
        entry, cfg, eng = R.RestoreNow.unreal_game(self)
        C.unlock_files([cfg, eng])
        wb(cfg, b"[ScalabilityGroups]\r\nsg.ShadowQuality=1\r\n")   # гравець змінив графіку після першого відкату
        entry.update(restore_pending=True, restore_left=[eng])
        adapter = AT.UnrealAdapter(entry["install"], AT._compat_of("7", entry), R.DEV)
        adapter.entry = entry
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), \
                mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: None):
            failed = AT.restore_files(adapter, cfg, entry, log=quiet)
        self.assertEqual(failed, [])
        self.assertIn(b"sg.ShadowQuality=1", rb(cfg))                 # основний файл не перезаписано
        self.assertNotIn(b"AutoFPS graphics", rb(eng))                # Engine.ini повернуто

    def test_restore_pending_with_autotune_off(self):
        entry, cfg, _eng = R.RestoreNow.unreal_game(self)
        entry["restore_pending"] = True
        tune = self.p("cfg", "tune.json")
        C.save_json(tune, {"7:legion_go_s": entry})
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), mock.patch.object(C, "TUNE_FILE", tune), \
                mock.patch.object(C, "settings_for", lambda a, *k, **kw: {"autotune": False}), \
                mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: None):
            AT.run("7", [], device=R.DEV, log=quiet)
        e = C.load_json(tune, {})["7:legion_go_s"]
        self.assertNotIn("applied_values", e)
        self.assertFalse(e.get("restore_pending"))
        self.assertIn(b"sg.ShadowQuality=3", rb(cfg))

    def test_retune_drops_stale_restore_left(self):
        """«Підібрати заново» посеред незавершеного відкату — старий перелік не обмежить наступний відкат."""
        tune = self.p("cfg", "tune.json")
        C.save_json(tune, {"5:legion_go_s": {"level": 1, "restore_pending": True, "restore_left": ["/g/Engine.ini"]}})
        p = T.bare()
        with mock.patch.object(main, "TUNE_FILE", tune):
            self.assertTrue(asyncio.run(p.retune("5"))["ok"])
        self.assertNotIn("restore_left", C.load_json(tune, {})["5:legion_go_s"])

    def test_damaged_block_needs_user(self):
        entry, cfg, eng = R.RestoreNow.unreal_game(self)
        C.unlock_files([eng])
        wb(eng, ("[SystemSettings]\r\n" + AT.UnrealAdapter.FORCE_BEGIN + "\r\nsg.ShadowQuality=0\r\n").encode())
        why = AT._mark_partial(entry, [eng], [cfg, eng], drop=False)
        self.assertIn("пошкоджено", why)
        self.assertIn("вручну", entry["note"])


# ------------------------------------------------------------------ №4 черга відкладених змін tune.json

class TuneQueueOrder(R.TmpCase):
    def setup_plugin(self):
        self.tune = self.p("cfg", "tune.json")
        C.save_json(self.tune, {"5:legion_go_s": {"level": 1}})
        p = T.bare()
        self.calls = []
        calls = self.calls

        class Loop:
            def call_soon_threadsafe(self, fn, *a):
                fn(*a)

            def call_later(self, delay, fn):
                calls.append(fn)
        p.loop, p.io = Loop(), object()
        p._run_io = lambda fn: fn()
        return p

    def test_newer_command_not_undone(self):
        p = self.setup_plugin()
        real = main._tune_lock
        busy = [True]

        def lock():
            if busy[0]:
                raise C.LockTimeout("обгортка підбирає")
            return real()

        def restore(e):
            e["restore_pending"] = True

        def retune(e):
            e.pop("restore_pending", None)
            e["level"] = 4
        with mock.patch.object(main, "TUNE_FILE", self.tune), mock.patch.object(main, "_tune_lock", lock):
            self.assertTrue(p._modify_tune("5", restore))            # «Повернути оригінал» — відкладено
            busy[0] = False
            self.assertTrue(p._modify_tune("5", retune))             # «Підібрати заново» — у ту саму чергу
            self.calls[0]()                                          # повтор: обидві по черзі
        self.assertEqual(C.load_json(self.tune, {})["5:legion_go_s"], {"level": 4})

    def test_not_scheduled_is_failure(self):
        p = T.bare()                                                 # без циклу подій повтор не заплановано
        tune = self.p("cfg", "tune.json")
        C.save_json(tune, {"5:legion_go_s": {"level": 1}})
        with mock.patch.object(main, "TUNE_FILE", tune), \
                mock.patch.object(main, "_tune_lock", side_effect=C.LockTimeout("x")):
            self.assertFalse(p._modify_tune("5", lambda e: e.update(level=2)))
        self.assertEqual(p._tune_queue()["q"], {})


# ------------------------------------------------------------------ №5 «Повернути все»: лише змінені поля

class RevertMergeFields(R.PluginRevert):
    def test_deferred_save_keeps_newer_fields(self):
        p = R.bare()
        deferred = []
        p._retry_locked = lambda fn, what, err=None, **k: deferred.append(fn) or True
        real = main._tune_lock
        n = [0]

        def lock():
            if sys._getframe(1).f_code.co_name == "save_tune":      # збереження після відкату — замок зайнятий
                n[0] += 1
                raise C.LockTimeout("обгортка")
            return real()
        tune = os.path.join(self.cfg, "tune.json")
        with mock.patch.object(main, "_tune_lock", lock):
            p._revert_all_sync()
        self.assertEqual(len(deferred), 1)
        t = C.load_json(tune, {})
        t["7:legion_go_s"]["mem_drop"] = 2                           # новіше від плагіна / обгортки
        C.save_json(tune, t)
        deferred[0]()
        e = C.load_json(tune, {})["7:legion_go_s"]
        self.assertEqual(e.get("mem_drop"), 2)                       # не перетерто старим знімком
        self.assertNotIn("applied_values", e)                        # а відкат записано


for _n in [n for n in dir(R.PluginRevert) if n.startswith("test_")]:
    setattr(RevertMergeFields, _n, None)                             # успадковані тести не повторюємо


# ------------------------------------------------------------------ №6 замок: файл не відкрити

class LockOpenFailure(R.TmpCase):
    def fake_fcntl(self):
        m = types.ModuleType("fcntl")
        m.LOCK_EX, m.LOCK_NB, m.LOCK_UN = 2, 4, 8
        m.flock = lambda fd, op: None
        return m

    def test_open_error_is_lock_timeout(self):
        def deny(path, flags, *a):
            raise PermissionError("чужий файл замка")
        with mock.patch.dict(sys.modules, {"fcntl": self.fake_fcntl()}), mock.patch.object(os, "open", deny):
            with self.assertRaises(C.LockTimeout):
                C._flock(self.p("tune.json.lock"), 0.05)

    def test_readonly_lock_file_still_locks(self):
        path = self.p("tune.json.lock")
        wb(path, b"")
        real = os.open

        def ro_only(p, flags, *a):
            if flags & os.O_RDWR:
                raise PermissionError("лише читання")
            return real(p, flags, *a)
        with mock.patch.dict(sys.modules, {"fcntl": self.fake_fcntl()}), mock.patch.object(os, "open", ro_only):
            fd = C._flock(path, 0.05)
        self.assertIsNotNone(fd)
        os.close(fd)

    def test_cleanup_drop_data_under_lock(self):
        cfg = self.p("cfg")
        C.save_json(os.path.join(cfg, "tune.json"), {"5:legion_go_s": {"level": 1}})
        with mock.patch.object(C, "CFG_DIR", cfg), \
                mock.patch.object(C, "tune_lock", side_effect=C.LockTimeout("обгортка")):
            with self.assertRaises(C.LockTimeout):
                CL._drop_data("5", log=quiet)
        self.assertIn("5:legion_go_s", C.load_json(os.path.join(cfg, "tune.json"), {}))


# ------------------------------------------------------------------ №7 games.json при вивантаженні

class GamesFlushOnUnload(R.TmpCase):
    def test_last_snapshot_written(self):
        path = self.p("games.json")
        p = T.bare()
        p._run_io = lambda fn: None                                  # черга io скасована при вивантаженні
        with mock.patch.object(main, "GAMES_FILE", path):
            p.games["5"] = {"res": "1280x800"}
            p._save_games_bg()
            self.assertFalse(os.path.exists(path))
            asyncio.run(p._flush_games_on_unload())
        self.assertEqual(C.load_json(path, {}), {"5": {"res": "1280x800"}})


# ------------------------------------------------------------------ №8 apps.json — одна транзакція

class AppsJsonRace(R.TmpCase):
    def test_seen_and_enabled_both_kept(self):
        path = self.p("apps.json")
        C.save_json(path, {})
        p = T.bare()
        a_read, go = threading.Event(), threading.Event()
        real = main._load_json

        def slow_load(fn, default=None):
            d = real(fn, default)
            if threading.current_thread().name == "A":
                a_read.set()
                go.wait(0.5)                                         # «потік io» ще не записав
            return d
        with mock.patch.object(main, "APPS_FILE", path), mock.patch.object(main, "_load_json", slow_load):
            ta = threading.Thread(target=lambda: p._mark_app("5", enabled=False), name="A")
            ta.start()
            a_read.wait(2)
            tb = threading.Thread(target=lambda: p._mark_app("5", seen=123), name="B")
            tb.start()
            time.sleep(0.1)
            go.set()
            ta.join(3)
            tb.join(3)
        self.assertEqual(C.load_json(path, {}), {"5": {"enabled": False, "seen": 123}})


# ------------------------------------------------------------------ №9 цикл подій не чекає

class LoopDoesNotWait(R.TmpCase):
    def test_save_games_skips_busy_write_lock(self):
        path = self.p("games.json")
        p = T.bare()
        p.io = object()
        queued = []
        p._run_io = queued.append
        lock = p._games_sync()["io_lock"]
        lock.acquire()
        threading.Timer(1.0, lock.release).start()
        with mock.patch.object(main, "GAMES_FILE", path):
            p.games["5"] = {"base": 40}
            t0 = time.monotonic()
            self.assertTrue(p._save_games())
            self.assertLess(time.monotonic() - t0, 0.5)              # не чекали фонового запису
            time.sleep(1.1)
            self.assertEqual(len(queued), 1)
            queued[0]()                                              # записалось слідом у потоці io
        self.assertEqual(C.load_json(path, {}), {"5": {"base": 40}})

    def test_reprobe_writes_in_background(self):
        p = T.bare()
        p.appid = "5"
        p._uninstall_undo = quiet
        p._start_probe = quiet
        p._save_games = mock.Mock(side_effect=AssertionError("запис у циклі подій"))
        p._save_games_bg = mock.Mock()
        self.assertTrue(asyncio.run(p.reprobe()))
        p._save_games_bg.assert_called_once()

    def test_advice_mem_drop_in_io(self):
        adv = self.p("advice.json")
        C.save_json(adv, {"games": {"5": {"items": [{"id": "textures", "sig": "s",
                                                     "action": {"kind": "mem_drop"}}]}}})
        p = T.bare()
        inside = []
        flag = [False]

        async def in_io(fn):
            flag[0] = True
            try:
                return fn()
            finally:
                flag[0] = False
        p._in_io = in_io
        p._modify_tune = lambda a, fn: inside.append(flag[0]) or True
        with mock.patch.object(main.Plugin, "ADVICE_FILE", adv):
            r = asyncio.run(p.advice_apply("5", "textures"))
        self.assertTrue(r["ok"], r)
        self.assertEqual(inside, [True])

    def test_main_thread_rlock_wait_short(self):
        self.assertLessEqual(C.RLOCK_WAIT_MAIN, 1.0)


# ------------------------------------------------------------------ №10 gamecheck — повтор після тайм-ауту

class GamecheckRetry(R.TmpCase):
    def test_build_not_committed_on_timeout(self):
        import gamecheck as GC
        inst = self.p("lib", "steamapps", "common", "Game")
        os.makedirs(inst)
        wb(self.p("lib", "steamapps", "appmanifest_5.acf"), b'"AppState"\n{\n"buildid" "200"\n}\n')
        builds, tune = self.p("cfg", "builds.json"), self.p("cfg", "tune.json")
        C.save_json(builds, {"5": "100"})
        C.save_json(tune, {"5:legion_go_s": {"converged": True, "level": 2}})
        with mock.patch.object(GC, "BUILDS_FILE", builds), mock.patch.object(C, "TUNE_FILE", tune), \
                mock.patch.object(C, "CACHE_DIR", self.p("cache")), \
                mock.patch.dict(os.environ, {"STEAM_COMPAT_INSTALL_PATH": inst}):
            with mock.patch.object(C, "tune_lock", side_effect=C.LockTimeout("зайнято")):
                GC.check("5", [], log=quiet)
            self.assertEqual(C.load_json(builds, {}), {"5": "100"})   # збірку не позначено обробленою
            note = GC.check("5", [], log=quiet)                        # наступний запуск — повтор
        self.assertTrue(note and note["retune"])
        self.assertEqual(C.load_json(builds, {}), {"5": "200"})
        self.assertNotIn("converged", C.load_json(tune, {})["5:legion_go_s"])


# ------------------------------------------------------------------ №11 Engine.ini в UTF-16

class Utf16EngineIni(R.TmpCase):
    def test_force_block_read_utf16(self):
        path = self.p("Engine.ini")
        text = ("[SystemSettings]\r\n" + AT.FORCE_BEGIN + "\r\nsg.TextureQuality=1\r\n" + AT.FORCE_END + "\r\n")
        wb(path, b"\xff\xfe" + text.encode("utf-16-le"))
        self.assertEqual(AT.read_force_block(path), {"sg.TextureQuality": "1"})


# ------------------------------------------------------------------ №12 UnrealForce — стеля не вища за гравця

class FakeGvas:
    VALS = [("ShadowQuality", "Low"), ("TextureQuality", "Low"), ("EffectsQuality", "Medium")]

    def __init__(self, path):
        self.path = path

    def items(self):
        return list(self.VALS)

    def scale(self, k, v):
        return ["low", "medium", "high", "epic"], True


class ForcePlayerCeiling(R.TmpCase):
    def adapter(self):
        f = AT.UnrealForceAdapter(self.p("game"), self.p("compat"), {"id": "legion_go_s"})
        f.cfg = R.fwd(self.p("pfx", "AppData", "Local", "G", "Saved", "Config", "Windows", "Engine.ini"))
        return f

    def test_ceiling_capped_by_readable_save(self):
        f = self.adapter()
        with mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: "x.sav"), \
                mock.patch.object(G, "GvasFmt", FakeGvas):
            top = f.ceiling()
        self.assertEqual(top["sg.ShadowQuality"], "0")              # гравець — «Низько»
        self.assertEqual(top["sg.TextureQuality"], "0")
        self.assertEqual(top["sg.StreamingQuality"], "0")
        self.assertLessEqual(int(top["sg.EffectsQuality"]), 1)

    def test_unreadable_save_keeps_medium(self):
        f = self.adapter()

        def boom(path):
            raise ValueError("RSV2 — зашифровано")
        with mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: "x.sav"), \
                mock.patch.object(G, "GvasFmt", boom):
            top = f.ceiling()
        self.assertTrue(all(int(v) <= 1 for v in top.values()))
        self.assertEqual(top["sg.ShadowQuality"], "1")              # як і було: «Середньо», тіні ≥ 1


if __name__ == "__main__":
    unittest.main()
