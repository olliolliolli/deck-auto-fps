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
        # рев'ю-4 №1: шлях сейву старого запису не довірений — у restore_left мітка, не знайдений кандидат
        self.assertEqual(entry["restore_left"], [AT.UnrealAdapter.SAV_TAG])
        self.assertTrue(os.path.isfile(sav2))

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
    def deferred_revert(self):
        """«Повернути все»: файли повернуто, а запис tune.json відкладено (замок зайнятий)."""
        p = R.bare()
        deferred = []
        p._retry_locked = lambda fn, what, err=None, **k: deferred.append(fn) or True
        real = main._tune_lock

        def lock():
            f = sys._getframe(1)
            if f.f_code.co_name == "job" and f.f_back.f_back.f_code.co_name == "_revert_core":
                raise C.LockTimeout("обгортка")                     # збереження після відкату — замок зайнятий
            return real()
        with mock.patch.object(main, "_tune_lock", lock):
            p._revert_all_sync()
        self.assertEqual(len(deferred), 1)
        return p, deferred[0], os.path.join(self.cfg, "tune.json")

    def test_deferred_save_keeps_newer_fields(self):
        _p, flush, tune = self.deferred_revert()
        t = C.load_json(tune, {})
        t["7:legion_go_s"]["mem_drop"] = 2                           # новіше від плагіна / обгортки
        C.save_json(tune, t)
        flush()
        e = C.load_json(tune, {})["7:legion_go_s"]
        self.assertEqual(e.get("mem_drop"), 2)                       # не перетерто старим знімком
        self.assertNotIn("applied_values", e)                        # а відкат записано

    def test_retune_after_deferred_revert_stays(self):
        """Рев'ю-3 №3: «Підібрати заново» після відкладеного «Повернути все» — у ту саму чергу, після нього."""
        p, flush, tune = self.deferred_revert()
        self.assertTrue(asyncio.run(p.retune("7"))["ok"])
        flush()
        e = C.load_json(tune, {})["7:legion_go_s"]
        self.assertFalse(e.get("disabled"))
        self.assertFalse(e.get("restore_pending"))
        self.assertTrue(e.get("start_from_user"))

    def test_newer_command_on_disk_not_undone(self):
        """Новіша команда встигла записатися повз чергу (cmd_gen змінився) — відкладений відкат її не скасовує."""
        _p, flush, tune = self.deferred_revert()
        t = C.load_json(tune, {})
        t["7:legion_go_s"].update(cmd_gen=1, level=4)
        t["7:legion_go_s"].pop("disabled", None)
        C.save_json(tune, t)
        flush()
        e = C.load_json(tune, {})["7:legion_go_s"]
        self.assertFalse(e.get("disabled"))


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
    def test_save_games_from_loop_in_background(self):
        """Рев'ю-3 №8: з циклу подій games.json пишеться лише у фоні — ні замка, ні диска (fsync) у циклі."""
        path = self.p("games.json")
        p = T.bare()
        p.io = object()
        queued = []
        p._games_bg = queued.append
        lock = p._games_sync()["io_lock"]
        lock.acquire()                                               # фоновий запис саме триває
        try:
            with mock.patch.object(main, "GAMES_FILE", path):
                p.games["5"] = {"base": 40}
                t0 = time.monotonic()
                self.assertTrue(p._save_games())
                self.assertLess(time.monotonic() - t0, 0.5)          # не чекали
                self.assertFalse(os.path.exists(path))               # і не писали самі
        finally:
            lock.release()
        with mock.patch.object(main, "GAMES_FILE", path):
            queued[0]()                                              # записалось у фоні
        self.assertEqual(C.load_json(path, {}), {"5": {"base": 40}})

    def test_games_writer_own_thread(self):
        """Фоновий запис games.json — не в черзі io (там може висіти steamosctl)."""
        path = self.p("games.json")
        p = T.bare()
        p.io = object()
        p._run_io = mock.Mock(side_effect=AssertionError("черга io"))
        with mock.patch.object(main, "GAMES_FILE", path):
            p.games["5"] = {"base": 40}
            p._save_games()
            p.__dict__["_games_pool"].shutdown(wait=True)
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


# ------------------------------------------------------------------ третє коло (Codex, коміт 63e4c43)

class R3SavOnlyKnown(R.TmpCase):
    """Рев'ю-3 №1: відомий сейв — лише він; інший знайдений сейв не отримує чужий оригінал."""
    def game(self):
        entry, cfg, eng = R.RestoreNow.unreal_game(self)
        saves = R.fwd(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(cfg))), "SaveGames"))
        b = saves + "/B_Settings.sav"
        wb(b, b"GVAS-B")
        entry.update(sav_original={"ShadowQuality": "High"})
        return entry, cfg, saves, b

    def run_restore(self, entry, b):
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), \
                mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: b), \
                mock.patch.object(G, "GvasFmt", mock.Mock(side_effect=AssertionError("сейв B не чіпаємо"))):
            return AT.restore_now("7", entry, R.DEV, log=quiet)

    def test_known_unavailable_other_untouched(self):
        entry, _cfg, saves, b = self.game()
        a = saves + "/gone_dir/A_Settings.sav"                      # тека недоступна — не підтверджено «видалено»
        entry.update(sav_path=a, restore_pending=True, restore_left=[a])
        ok, _why = self.run_restore(entry, b)
        self.assertFalse(ok)
        self.assertEqual(entry["restore_left"], [a])
        self.assertEqual(rb(b), b"GVAS-B")

    def test_known_deleted_is_done(self):
        entry, _cfg, saves, b = self.game()
        a = saves + "/A_Settings.sav"                               # тека є, файлу немає — повертати нікуди
        entry.update(sav_path=a, restore_pending=True, restore_left=[a])
        ok, why = self.run_restore(entry, b)
        self.assertTrue(ok, why)
        self.assertEqual(rb(b), b"GVAS-B")

    def test_switch_resets_original(self):
        """Підбір: відомого сейву вже немає, знайдено інший — оригінал попереднього не переноситься."""
        entry, cfg, saves, b = self.game()
        entry["sav_path"] = saves + "/A_Settings.sav"
        ad = AT.UnrealAdapter(entry["install"], AT._compat_of("7", entry), R.DEV)
        ad.entry = entry

        class Fmt(FakeGvas):
            VALS = [("ShadowQuality", "Medium")]

            def write(self, changed):
                pass
        with mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: b), \
                mock.patch.object(G, "GvasFmt", Fmt), mock.patch.object(AT, "backup_once", quiet):
            ad._sync_sav(cfg, {"sg.ShadowQuality": "0", "sg.ResolutionQuality": "100"})
        self.assertEqual(entry["sav_path"], b)
        self.assertEqual(entry["sav_original"], {"ShadowQuality": "Medium"})


class R3QueueAfterError(R.TmpCase):
    """Рев'ю-3 №2: повтор упав не на замку (диск заповнено) — черга не «зависає»."""
    def test_next_command_runs_after_failures(self):
        tune = self.p("cfg", "tune.json")
        C.save_json(tune, {"5:legion_go_s": {"level": 1}})
        p = T.bare()
        calls = []

        class Loop:
            def call_soon_threadsafe(self, fn, *a):
                fn(*a)

            def call_later(self, delay, fn):
                calls.append(fn)

        def run_io(fn):                                              # як справжній _run_io: помилку лише в журнал
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        p.loop, p.io, p._run_io = Loop(), object(), run_io
        real = main._tune_lock
        mode = ["busy"]

        def lock():
            if mode[0] == "busy":
                raise C.LockTimeout("обгортка")
            if mode[0] == "full":
                raise OSError(28, "диск заповнено")
            return real()
        with mock.patch.object(main, "TUNE_FILE", tune), mock.patch.object(main, "_tune_lock", lock):
            self.assertTrue(p._modify_tune("5", lambda e: e.update(level=2)))
            mode[0] = "full"
            n = 0
            while calls and n < 20:
                calls.pop(0)()
                n += 1
            self.assertEqual(p._tune_queue()["q"], {})              # повтори вичерпано — черга звільнена
            mode[0] = "ok"
            self.assertTrue(p._modify_tune("5", lambda e: e.update(level=3)))
        self.assertEqual(C.load_json(tune, {})["5:legion_go_s"]["level"], 3)


class R3OverlayMissing(R.TmpCase):
    """Рев'ю-3 №4: накладка недоступна (тека зникла) — не «повернуто»; видалена (тека на місці) — повертати нікуди."""
    def run_restore(self, ov):
        entry, cfg, _eng = R.RestoreNow.unreal_game(self)
        entry["overlay_original"] = {ov: {"sg.ShadowQuality": "3"}}
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), \
                mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: None), \
                mock.patch.object(AT.UnrealAdapter, "overlays", lambda self, cfg: []):
            return AT.restore_now("7", entry, R.DEV, log=quiet), entry

    def test_unavailable_dir_not_restored(self):
        (ok, _why), entry = self.run_restore(self.p("card", "Perf.ini"))
        self.assertFalse(ok)
        self.assertEqual(entry["restore_left"], [self.p("card", "Perf.ini")])

    def test_deleted_file_done(self):
        os.makedirs(self.p("here"))
        (ok, why), _entry = self.run_restore(self.p("here", "Perf.ini"))
        self.assertTrue(ok, why)


class R3SafeModePartial(R.TmpCase):
    """Рев'ю-3 №5: безпечний режим — частковий відкат запам'ятовується (restore_left), повтор не перепише
    вже повернутий основний ini; restore_pending не ставиться (підбір продовжиться в повному режимі)."""
    def test_safe_partial_then_retry(self):
        entry, cfg, eng = R.RestoreNow.unreal_game(self)
        sav = R.fwd(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(cfg))), "SaveGames",
                                 "Settings.sav"))
        wb(sav, b"GVAS-ours")
        entry.update(sav_path=sav, sav_original={"ShadowQuality": "High"})
        tune = self.p("cfg", "tune.json")
        C.save_json(tune, {"7:legion_go_s": entry})
        env = {"AUTOFPS_SAFE": "1", "STEAM_COMPAT_DATA_PATH": AT._compat_of("7", entry)}
        busy = [True]

        def sync_sav(self, cfg, values):
            if busy[0]:
                self._sav_path = sav
                raise OSError("сейв зайнятий")
        pts = [mock.patch.object(C, "CFG_DIR", self.p("cfg")), mock.patch.object(C, "TUNE_FILE", tune),
               mock.patch.object(C, "CACHE_DIR", self.p("cache")),
               mock.patch.object(C, "settings_for", lambda a, *k, **kw: {"autotune": True}),
               mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: None),
               mock.patch.object(AT.UnrealAdapter, "_sync_sav", sync_sav),
               mock.patch.dict(os.environ, env)]
        for pt in pts:
            pt.start()
            self.addCleanup(pt.stop)
        AT.run("7", [], device=R.DEV, log=quiet)
        e = C.load_json(tune, {})["7:legion_go_s"]
        self.assertEqual([R.fwd(x) for x in e.get("restore_left") or []], [sav])
        self.assertFalse(e.get("restore_pending"))
        self.assertIn(b"sg.ShadowQuality=3", rb(cfg))
        C.unlock_files([cfg])
        wb(cfg, b"[ScalabilityGroups]\r\nsg.ShadowQuality=1\r\n")  # гравець змінив графіку в меню
        busy[0] = False
        AT.run("7", [], device=R.DEV, log=quiet)
        self.assertIn(b"sg.ShadowQuality=1", rb(cfg))                # повтор — лише сейв
        e = C.load_json(tune, {})["7:legion_go_s"]
        self.assertNotIn("restore_left", e)
        self.assertNotIn("applied_values", e)


class R3GroundQuality(R.TmpCase):
    """Рев'ю-3 №7: GroundQuality → LandscapeQuality; відомий сейв налаштувань — і з 1–2 групами."""
    def adapter(self):
        return ForcePlayerCeiling.adapter(self)

    def test_ground_maps_to_landscape(self):
        self.assertEqual(AT.ue_group("GroundQuality"), "sg.LandscapeQuality")

        class Fmt(FakeGvas):
            VALS = FakeGvas.VALS + [("GroundQuality", "Low")]
        f = self.adapter()
        with mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: "x.sav"), \
                mock.patch.object(G, "GvasFmt", Fmt):
            top = f.ceiling()
        self.assertEqual(top["sg.LandscapeQuality"], "0")

    def test_known_save_with_one_group(self):
        known = self.p("pfx", "G", "Saved", "SaveGames", "VideoSettings.sav")
        wb(known, b"GVAS")

        class Fmt(FakeGvas):
            VALS = [("ShadowQuality", "Low")]
        f = self.adapter()
        f.entry = {"settings_sources": [known]}
        with mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: None), \
                mock.patch.object(G, "GvasFmt", Fmt):
            top = f.ceiling()
        self.assertEqual(top["sg.ShadowQuality"], "0")


class R3EcoNoFalseSuccess(R.TmpCase):
    """Рев'ю-3 №6: графіку не записано — живлення, економ і порада не змінюються."""
    def plugin(self, items):
        adv = self.p("advice.json")
        C.save_json(adv, {"games": {"5": {"items": items}}})
        p = T.bare()

        async def in_io(fn):
            return fn()
        p._in_io = in_io
        p._tune_entry = lambda a=None: {"level": 2, "steps": 8}
        p._modify_tune_sync = lambda a, fn: False                    # запис не вдався
        p._save_games_bg = quiet
        return p, adv

    def test_trial_failed(self):
        p, adv = self.plugin([{"id": "eco", "sig": "s", "action": {"kind": "eco_trial", "steps": 1}}])
        p.games["5"] = {"tdp": {"x:bat:full": 15}}
        with mock.patch.object(main.Plugin, "ADVICE_FILE", adv):
            r = asyncio.run(p.advice_apply("5", "eco"))
        self.assertFalse(r["ok"])
        self.assertEqual(p.games["5"], {"tdp": {"x:bat:full": 15}})   # живлення не скинуто
        self.assertEqual(len(C.load_json(adv, {})["games"]["5"]["items"]), 1)   # порада лишилась

    def test_revert_failed_keeps_eco(self):
        p, adv = self.plugin([{"id": "eco_kept", "sig": "s", "action": {"kind": "eco_revert"}}])
        eco = {"state": "kept", "from_level": 1, "from_tdp": {"x:bat:full": 15}}
        p.games["5"] = {"eco": dict(eco)}
        with mock.patch.object(main.Plugin, "ADVICE_FILE", adv):
            r = asyncio.run(p.advice_apply("5", "eco_kept"))
        self.assertFalse(r["ok"])
        self.assertEqual(p.games["5"].get("eco"), eco)              # колишня сходинка й живлення не загубились


# ------------------------------------------------------------------ четверте коло (Codex, коміт 2e1e1f2)

class R4Fmt(FakeGvas):
    VALS = [("ShadowQuality", "Low")]
    written = []

    def write(self, changed):
        R4Fmt.written.append((self.path, dict(changed)))


class R4LegacySav(R.TmpCase):
    """Рев'ю-4 №1: старий sav_original без sav_path — чужий оригінал у знайдений сейв не пишемо."""
    def setUp(self):
        super().setUp()
        R4Fmt.written = []

    def game(self, cands):
        entry, cfg, eng = R.RestoreNow.unreal_game(self)
        b = R.fwd(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(cfg))), "SaveGames",
                               "B_Settings.sav"))
        wb(b, b"GVAS-B")
        entry.update(sav_original={"ShadowQuality": "High"})          # оригінал A — зі старої версії

        def settings_sav(self, cfg):
            self._sav_errors, self._sav_cands = [], list(cands(b))
            return b
        return entry, cfg, b, settings_sav

    def test_restore_mismatch_not_applied(self):
        entry, _cfg, b, ss = self.game(lambda b: [b])
        R4Fmt.VALS = [("ShadowQuality", "Medium")]                    # ні оригінал A, ні те, що ставив AutoFPS
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), mock.patch.object(AT.UnrealAdapter, "settings_sav", ss), \
                mock.patch.object(G, "GvasFmt", R4Fmt), mock.patch.object(AT, "backup_once", quiet):
            ok, _why = AT.restore_now("7", entry, R.DEV, log=quiet)
        self.assertFalse(ok)
        self.assertEqual(R4Fmt.written, [])                           # B не змінено
        self.assertEqual(entry["sav_original"], {"ShadowQuality": "High"})   # оригінал не загублено
        self.assertEqual(entry["restore_left"], [AT.UnrealAdapter.SAV_TAG])
        self.assertNotIn("sav_path", entry)

    def test_restore_two_candidates_not_applied(self):
        entry, _cfg, b, ss = self.game(lambda b: [b, b + "2"])
        R4Fmt.VALS = [("ShadowQuality", "High")]
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), mock.patch.object(AT.UnrealAdapter, "settings_sav", ss), \
                mock.patch.object(G, "GvasFmt", R4Fmt), mock.patch.object(AT, "backup_once", quiet):
            ok, _why = AT.restore_now("7", entry, R.DEV, log=quiet)
        self.assertFalse(ok)
        self.assertEqual(R4Fmt.written, [])

    def test_values_match_without_our_backup_not_applied(self):
        """Рев'ю-5: значення збігаються, але нашої резервної копії цього файлу немає — це не доказ, що сейв той самий."""
        entry, _cfg, b, ss = self.game(lambda b: [b])
        R4Fmt.VALS = [("ShadowQuality", "Low")]
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), mock.patch.object(AT.UnrealAdapter, "settings_sav", ss), \
                mock.patch.object(G, "GvasFmt", R4Fmt), mock.patch.object(AT, "backup_once", quiet):
            ok, _why = AT.restore_now("7", entry, R.DEV, log=quiet)
        self.assertFalse(ok)
        self.assertEqual(R4Fmt.written, [])
        self.assertEqual(entry["sav_original"], {"ShadowQuality": "High"})

    def test_reliable_single_match_migrated(self):
        """Один кандидат, наша резервна копія саме цього файлу є, у ньому саме те, що ставив AutoFPS
        (sg.ShadowQuality=0 → Low) — прив'язати й повернути."""
        entry, _cfg, b, ss = self.game(lambda b: [b])
        wb(b + AT.BAK, b"GVAS-A-orig")
        R4Fmt.VALS = [("ShadowQuality", "Low")]
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")), mock.patch.object(AT.UnrealAdapter, "settings_sav", ss), \
                mock.patch.object(G, "GvasFmt", R4Fmt), mock.patch.object(AT, "backup_once", quiet):
            ok, why = AT.restore_now("7", entry, R.DEV, log=quiet)
        self.assertTrue(ok, why)
        self.assertEqual(R4Fmt.written, [(b, {"ShadowQuality": "High"})])

    def test_tuning_mismatch_keeps_legacy_apart(self):
        entry, cfg, b, ss = self.game(lambda b: [b])
        R4Fmt.VALS = [("ShadowQuality", "Medium")]
        ad = AT.UnrealAdapter(entry["install"], AT._compat_of("7", entry), R.DEV)
        ad.entry = entry
        with mock.patch.object(AT.UnrealAdapter, "settings_sav", ss), mock.patch.object(G, "GvasFmt", R4Fmt), \
                mock.patch.object(AT, "backup_once", quiet):
            ad._sync_sav(cfg, {"sg.ShadowQuality": "0", "sg.ResolutionQuality": "100"})
        self.assertEqual(entry["sav_original_legacy"], {"ShadowQuality": "High"})   # не загублено
        self.assertEqual(entry["sav_original"], {"ShadowQuality": "Medium"})        # для B — свій оригінал
        self.assertEqual(entry["sav_path"], b)


class R4UnavailableDuringTuning(R.TmpCase):
    """Рев'ю-4 №2: відомий сейв тимчасово недоступний під час підбору — шлях і оригінал лишаються."""
    def test_keeps_path_and_original(self):
        R4Fmt.written = []
        entry, cfg, eng = R.RestoreNow.unreal_game(self)
        a = self.p("card", "SaveGames", "A_Settings.sav")             # тека зникла (карта пам'яті)
        entry.update(sav_path=a, sav_original={"ShadowQuality": "High"})
        ad = AT.UnrealAdapter(entry["install"], AT._compat_of("7", entry), R.DEV)
        ad.entry = entry
        with mock.patch.object(AT.UnrealAdapter, "settings_sav", lambda self, cfg: self.p_b), \
                mock.patch.object(AT.UnrealAdapter, "p_b", self.p("b.sav"), create=True), \
                mock.patch.object(G, "GvasFmt", R4Fmt), mock.patch.object(AT, "backup_once", quiet):
            ad._sync_sav(cfg, {"sg.ShadowQuality": "0", "sg.ResolutionQuality": "100"})
        self.assertEqual(entry["sav_path"], a)
        self.assertEqual(entry["sav_original"], {"ShadowQuality": "High"})
        self.assertEqual(R4Fmt.written, [])


class R4EcoDeferredFailure(R.TmpCase):
    """Рев'ю-4 №3: tune.json зайнятий, спроби вичерпано — живлення, економ і порада не змінюються (не «прийнято
    в чергу» = успіх)."""
    def plugin(self, items):
        adv, tune = self.p("advice.json"), self.p("tune.json")
        C.save_json(adv, {"games": {"5": {"items": items}}})
        C.save_json(tune, {"5:legion_go_s": {"level": 2, "steps": 8}})
        p = T.bare()

        async def in_io(fn):
            return fn()
        p._in_io = in_io
        p._save_games_bg = quiet
        p.loop, p.io = mock.Mock(), object()                         # відкладений повтор був би можливий
        pts = [mock.patch.object(main.Plugin, "ADVICE_FILE", adv), mock.patch.object(main, "TUNE_FILE", tune),
               mock.patch.object(main, "_tune_lock", side_effect=C.LockTimeout("обгортка")),
               mock.patch.object(main.time, "sleep", quiet)]
        for pt in pts:
            pt.start()
            self.addCleanup(pt.stop)
        return p, adv, tune

    def test_trial_lock_exhausted(self):
        p, adv, tune = self.plugin([{"id": "eco", "sig": "s", "action": {"kind": "eco_trial", "steps": 1}}])
        p._tune_entry = lambda a=None: {"level": 2, "steps": 8}
        p.games["5"] = {"tdp": {"x:bat:full": 15}}
        r = asyncio.run(p.advice_apply("5", "eco"))
        self.assertFalse(r["ok"])
        self.assertEqual(p.games["5"], {"tdp": {"x:bat:full": 15}})
        self.assertEqual(len(C.load_json(adv, {})["games"]["5"]["items"]), 1)
        self.assertEqual(p._tune_queue()["q"], {})                  # нічого не відкладено «на потім»
        self.assertEqual(C.load_json(tune, {})["5:legion_go_s"]["level"], 2)

    def test_revert_lock_exhausted(self):
        p, adv, _tune = self.plugin([{"id": "eco_kept", "sig": "s", "action": {"kind": "eco_revert"}}])
        eco = {"state": "kept", "from_level": 1, "from_tdp": {"x:bat:full": 15}}
        p.games["5"] = {"eco": dict(eco)}
        r = asyncio.run(p.advice_apply("5", "eco_kept"))
        self.assertFalse(r["ok"])
        self.assertEqual(p.games["5"].get("eco"), eco)
        self.assertEqual(len(C.load_json(adv, {})["games"]["5"]["items"]), 1)


class R4AutoEcoRevert(R.TmpCase):
    """Рев'ю-4 №4, №5: автоматичне повернення економу після сесії — запис у потоці io; «повернув» — лише після успіху."""
    def plugin(self, ok):
        p = T.bare()
        p.games["5"] = {"eco": {"state": "trial", "from_level": 1, "t": 7, "from_tdp": {"x:bat:full": 15}}}
        p._save_games_bg = quiet
        p.notes, p.jobs = [], []
        p._notify = lambda title, body, toast=False: p.notes.append(body)
        p._run_io = p.jobs.append
        p._modify_tune_sync = lambda a, fn: ok
        return p

    def test_not_on_loop_and_success_message_after_write(self):
        p = self.plugin(True)
        p._eco_revert_bg("5", {"w": 12.0})
        self.assertEqual(p.notes, [])                                # нічого не записано в циклі подій
        self.assertIn("eco", p.games["5"])
        p.jobs[0]()                                                  # потік io
        self.assertNotIn("eco", p.games["5"])
        self.assertEqual(p.games["5"]["tdp"], {"x:bat:full": 15})
        self.assertTrue(any("повернув графіку" in n for n in p.notes))

    def test_failure_no_success_message(self):
        p = self.plugin(False)
        p._eco_revert_bg("5", {"w": 12.0})
        p.jobs[0]()
        self.assertIn("eco", p.games["5"])                           # економ лишається — «Як було»
        self.assertFalse(any("повернув графіку" in n for n in p.notes))

    def test_advisor_finish_uses_background(self):
        import inspect
        src = inspect.getsource(main.Plugin._advisor_finish)
        self.assertIn("_eco_revert_bg(", src)
        self.assertNotIn("self._eco_revert(appid)", src)


if __name__ == "__main__":
    unittest.main()
