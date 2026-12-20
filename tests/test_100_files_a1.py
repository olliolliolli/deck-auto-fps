"""1.0 (A1): файли ігор — журнал відкату (перенесення парою), HLX/OptiScaler (бекап, порядок, права,
відновлення запису, оновлення гри, прибирання з усіх ігор), античит, завантаження лише перевіреного,
залишки чужих плагінів лише кнопкою."""
import hashlib
import inspect
import json
import logging
import os
import shutil
import stat
import sys
import tempfile
import time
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
import autofps_common as C  # noqa: E402
import fsr_common as F  # noqa: E402
import hlx  # noqa: E402
import journal as J  # noqa: E402

POSIX = os.name == "posix"
FFX = b"MZ" + b"".join(hlx.FFX_EXPORTS) + b"orig"
FFX_NEW = b"MZ" + b"".join(hlx.FFX_EXPORTS) + b"new build"
HLX = b"H" * 40 + hlx.MAGIC + b"\0" * 16
sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731
QUIET = lambda m: None  # noqa: E731


def put(root, files):
    for rel, data in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)


def read(p):
    with open(p, "rb") as f:
        return f.read()


# ------------------------------------------------------------------ журнал

class JournalMoves(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        home = os.path.join(self.tmp, "home")
        self.saved = (C.HOME, C.CFG_DIR, C.CACHE_DIR, C.TUNE_FILE, J.ROOT)
        C.HOME = home
        C.CFG_DIR = os.path.join(home, ".config", "autofps")
        C.CACHE_DIR = os.path.join(home, ".cache", "autofps")
        C.TUNE_FILE = os.path.join(C.CFG_DIR, "tune.json")
        J.ROOT = os.path.join(C.CACHE_DIR, "journal")
        self.game = os.path.join(self.tmp, "game")
        os.makedirs(self.game)

    def tearDown(self):
        J.uninstall()
        C.HOME, C.CFG_DIR, C.CACHE_DIR, C.TUNE_FILE, J.ROOT = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def end_fast(self):
        return J.end("5", 3, 0, 20, session="s1")

    def test_renamed_intro_video_comes_back(self):
        # симуляція аудиту: intro.py перейменовує відео → гра закрилась < 20 с → відкат
        mp4 = os.path.join(self.game, "intro.mp4")
        put(self.game, {"intro.mp4": b"video"})
        J.install("5", "s1")
        os.replace(mp4, mp4 + ".autofps-skip")
        J.uninstall()
        self.assertEqual(os.listdir(self.game), ["intro.mp4.autofps-skip"])
        self.assertTrue(self.end_fast().startswith("rolled-back"))
        self.assertEqual(os.listdir(self.game), ["intro.mp4"])            # раніше — порожньо
        self.assertEqual(read(mp4), b"video")

    def test_rename_back_is_undone_not_deleted(self):
        # intro.py remove (безпечний режим): *.autofps-skip → назад; відкат не видаляє відео
        mp4 = os.path.join(self.game, "intro.mp4")
        put(self.game, {"intro.mp4.autofps-skip": b"video"})
        J.install("5", "s1")
        os.rename(mp4 + ".autofps-skip", mp4)
        J.uninstall()
        self.end_fast()
        self.assertEqual(os.listdir(self.game), ["intro.mp4.autofps-skip"])
        self.assertEqual(read(mp4 + ".autofps-skip"), b"video")

    def test_replace_over_existing_restores_both(self):
        a, b = os.path.join(self.game, "a.dll"), os.path.join(self.game, "b.dll")
        put(self.game, {"a.dll": b"A", "b.dll": b"B"})
        J.install("5", "s1")
        os.replace(a, b)
        J.uninstall()
        self.end_fast()
        self.assertEqual((read(a), read(b)), (b"A", b"B"))

    def test_temp_file_replace_restores_target(self):
        ini = os.path.join(self.game, "x.ini")
        put(self.game, {"x.ini": b"orig"})
        J.install("5", "s1")
        with open(ini + ".autofps.tmp", "w") as f:
            f.write("changed")
        os.replace(ini + ".autofps.tmp", ini)
        put(self.game, {"new.txt": b"n"})
        J.uninstall()
        self.end_fast()
        self.assertEqual(sorted(os.listdir(self.game)), ["x.ini"])
        self.assertEqual(read(ini), b"orig")

    def test_slow_exit_confirms(self):
        mp4 = os.path.join(self.game, "intro.mp4")
        put(self.game, {"intro.mp4": b"video"})
        J.install("5", "s1")
        os.replace(mp4, mp4 + ".autofps-skip")
        J.uninstall()
        self.assertTrue(J.end("5", 600, 0, 20, session="s1").startswith("confirmed"))
        self.assertEqual(os.listdir(self.game), ["intro.mp4.autofps-skip"])

    def test_dir_fd_calls_not_journaled(self):
        # shutil.rmtree видаляє за dir_fd — ім'я відносне до теки, а не до поточної: не журналюємо
        self.assertTrue(J._relative_to_fd({"dir_fd": 3}))
        self.assertTrue(J._relative_to_fd({"src_dir_fd": 3}))
        self.assertFalse(J._relative_to_fd({"dir_fd": None}))

    def run_script(self, name):
        script = os.path.join(self.tmp, name)
        out = os.path.join(self.tmp, name + ".out")
        with open(script, "w", encoding="utf-8") as f:
            f.write("import os, sys\nwith open(sys.argv[1], 'w') as f:\n    f.write(os.replace.__name__)\n")
        argv = sys.argv[:]
        try:
            J.main(["run", "5", script, out])
        finally:
            sys.argv = argv
            J.uninstall()
        return read(out).decode()

    def test_self_transaction_modules_skip_journal(self):
        self.assertEqual(self.run_script("hlx.py"), "replace")             # без перехоплення
        self.assertEqual(self.run_script("intro.py"), "replace")
        self.assertEqual(self.run_script("autotune.py"), "inner")          # решта — через журнал


# ------------------------------------------------------------------ античит

class AntiCheat(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = C.HOME
        C.HOME = os.path.join(self.tmp, "home")

    def tearDown(self):
        C.HOME = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def game(self, files):
        g = os.path.join(self.tmp, "g%d" % len(os.listdir(self.tmp)))
        put(g, dict({"game.exe": b"MZ"}, **files))
        return g

    def test_markers(self):
        cases = {
            "ShooterGame/Binaries/Win64/BattlEye/BEClient_x64.dll": "BattlEye",      # ARK — глибина 3
            "easyanticheat/settings.json": "EasyAntiCheat",                          # малими
            "GameGuard/GameMon.des": "nProtect GameGuard",
            "Bin/XIGNCODE/x3.xem": "XIGNCODE3",
            "AntiCheatExpert/ACE-Base.dll": "ACE (AntiCheatExpert)",
            "mhyprot3.sys": "mhyprot",
            "Bin/EAAntiCheat.GameServiceLauncher.exe": "EA Javelin",
        }
        for rel, label in cases.items():
            self.assertEqual(F.has_anticheat(self.game({rel: b"x"})), label, rel)

    def test_clean_and_too_deep(self):
        self.assertIsNone(F.has_anticheat(self.game({"Bin/x64/data.pak": b"x"})))
        self.assertIsNone(F.has_anticheat(self.game({"a/b/c/d/e/BattlEye/x.dll": b"x"})))   # глибше 4
        self.assertIsNone(F.has_anticheat(os.path.join(self.tmp, "нема")))

    def test_timeout_is_unknown_and_not_cached(self):
        g = self.game({"Bin/x.dll": b"x"})
        self.assertEqual(F.scan_anticheat(g, budget=-1), F.ANTICHEAT_UNKNOWN)
        with mock.patch.object(F, "scan_anticheat", lambda p: F.ANTICHEAT_UNKNOWN):
            self.assertEqual(F.has_anticheat(g), F.ANTICHEAT_UNKNOWN)
        self.assertIsNone(F.has_anticheat(g))                                   # невідоме не закешовано

    def test_cache_by_mtime(self):
        g = self.game({"Bin/x.dll": b"x"})
        self.assertIsNone(F.has_anticheat(g))
        with mock.patch.object(F, "scan_anticheat", side_effect=AssertionError("обхід з кешу не потрібен")):
            self.assertIsNone(F.has_anticheat(g))
        os.makedirs(os.path.join(g, "EasyAntiCheat"))                           # оновлення гри — нова тека
        os.utime(g, (time.time() + 5, time.time() + 5))
        self.assertEqual(F.has_anticheat(g), "EasyAntiCheat")


# ------------------------------------------------------------------ HLX

class HlxBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.saved = (hlx.C.HOME, hlx.C.CFG_DIR, hlx.C.game_facts, F.find_target)
        hlx.C.HOME = self.home
        hlx.C.CFG_DIR = os.path.join(self.home, "cfg")
        hlx.C.game_facts = lambda a: {}
        F.find_target = lambda appid, inst, name="", args=None: inst
        self.pkg = hlx.package("9.9.9")
        put(self.pkg, {hlx.HLX_REL: HLX, "helixsr-scaler/OptiScaler.dll": b"OptiScaler dll",
                       "helixsr-scaler/OptiScaler.ini": b"[Upscalers]\nDx12Upscaler=auto\n",
                       "helixsr-scaler/OptiScaler/" + hlx.DLL: HLX,
                       "helixsr-scaler/OptiScaler/D3D12_OptiScaler/D3D12Core.dll": b"core"})
        self.lib = os.path.join(self.tmp, "lib")

    def tearDown(self):
        hlx.C.HOME, hlx.C.CFG_DIR, hlx.C.game_facts, F.find_target = self.saved
        for r, ds, fs in os.walk(self.tmp):
            for n in ds + fs:
                try:
                    os.chmod(os.path.join(r, n), 0o755)
                except OSError:
                    pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def acf(self, appid, build, updated=0):
        os.makedirs(self.lib, exist_ok=True)
        with open(os.path.join(self.lib, f"appmanifest_{appid}.acf"), "w") as f:
            f.write(f'"AppState"\n{{\n"appid" "{appid}"\n"installdir" "G{appid}"\n"StateFlags" "4"\n'
                    f'"buildid" "{build}"\n"LastUpdated" "{updated}"\n}}\n')

    def direct_game(self, appid="7"):
        g = os.path.join(self.lib, "common", f"G{appid}")
        put(g, {"game.exe": b"MZ", hlx.DLL: FFX})
        self.acf(appid, "100")
        return g

    def scaler_game(self, appid="8"):
        g = os.path.join(self.lib, "common", f"G{appid}")
        put(g, {"game.exe": b"MZ", "nvngx_dlss.dll": b"dlss"})
        self.acf(appid, "200")
        return g

    def files(self, g):
        return sorted(os.path.relpath(os.path.join(r, n), g).replace(os.sep, "/")
                      for r, _ds, fs in os.walk(g) for n in fs)


class HlxBackup(HlxBase):
    def test_lost_backup_restores_from_amd_copy(self):
        g = self.direct_game()
        hlx.install("7", g, log=QUIET)
        shutil.rmtree(hlx._backup_dir("7"))                                     # бекап зник
        rec = hlx.remove("7", QUIET)
        self.assertEqual(read(os.path.join(g, hlx.DLL)), FFX)                   # оригінал з *.amd.dll
        self.assertEqual(self.files(g), sorted(["game.exe", hlx.DLL]))
        self.assertEqual(rec["left"], [])

    def test_backup_kept_when_original_not_returned(self):
        g = self.direct_game()
        hlx.install("7", g, log=QUIET)
        os.remove(os.path.join(hlx._backup_dir("7"), hlx.DLL))
        os.remove(os.path.join(g, hlx.AMD_COPY))                                # копії оригіналу ніде немає
        put(hlx._backup_dir("7"), {"other.txt": b"keep"})
        rec = hlx.remove("7", QUIET)
        self.assertEqual(rec["left"], [hlx.DLL])
        self.assertTrue(os.path.isfile(os.path.join(hlx._backup_dir("7"), "other.txt")))   # не стерто
        self.assertTrue(hlx.has_magic(os.path.join(g, hlx.DLL)))                # не видалено без заміни

    def test_corrupt_backup_not_used(self):
        g = self.direct_game()
        hlx.install("7", g, log=QUIET)
        put(hlx._backup_dir("7"), {hlx.DLL: b"broken"})
        hlx.remove("7", QUIET)
        self.assertEqual(read(os.path.join(g, hlx.DLL)), FFX)


class HlxGameUpdate(HlxBase):
    def test_update_deleted_dll_not_resurrected(self):
        g = self.direct_game()
        hlx.install("7", g, log=QUIET)
        os.remove(os.path.join(g, hlx.DLL))                                     # нова збірка без DLL
        self.acf("7", "101")
        hlx.remove("7", QUIET)
        self.assertEqual(self.files(g), sorted(["game.exe"]))
        self.assertFalse(os.path.exists(hlx._backup_dir("7")))

    def test_same_build_deleted_dll_restored(self):
        g = self.direct_game()
        hlx.install("7", g, log=QUIET)
        os.remove(os.path.join(g, hlx.DLL))
        hlx.remove("7", QUIET)
        self.assertEqual(read(os.path.join(g, hlx.DLL)), FFX)

    def test_full_cycle_direct(self):
        # встановити → оновлення Steam перезаписало DLL → наступний запуск (перевстановлення) →
        # ще оновлення → вимкнути: файли гри — свіжі оригінали, сміття немає
        g = self.direct_game()
        hlx.install("7", g, log=QUIET)
        put(g, {hlx.DLL: FFX_NEW})
        self.acf("7", "101")
        self.assertEqual(hlx.ensure("7", log=QUIET), (None, "hlx-direct"))
        self.assertEqual(read(os.path.join(g, hlx.AMD_COPY)), FFX_NEW)
        put(g, {hlx.DLL: FFX + b"3"})
        self.acf("7", "102")
        hlx.remove("7", QUIET)
        self.assertEqual(self.files(g), sorted(["game.exe", hlx.DLL]))
        self.assertEqual(read(os.path.join(g, hlx.DLL)), FFX + b"3")
        self.assertFalse(os.path.exists(hlx._backup_dir("7")))

    def test_full_cycle_scaler(self):
        g = self.scaler_game()
        hlx.install("8", g, log=QUIET)
        put(g, {"game.exe": b"MZ2", "nvngx_dlss.dll": b"dlss2"})               # оновлення гри
        self.acf("8", "201")
        stem, method = hlx.ensure("8", log=QUIET)
        self.assertEqual((stem, method), ("dxgi", "hlx-scaler"))
        put(g, {"OptiScaler/OptiScaler.log": b"log", "OptiScaler.log": b"log"})
        hlx.remove("8", QUIET)                                                  # журнали OptiScaler — теж наші
        self.assertEqual(self.files(g), sorted(["game.exe", "nvngx_dlss.dll"]))
        self.assertEqual(read(os.path.join(g, "game.exe")), b"MZ2")


class HlxOrder(HlxBase):
    def test_proxy_placed_last_mark_after(self):
        g = self.scaler_game()
        rec = hlx.install("8", g, log=QUIET)
        rels = [f["rel"].replace(os.sep, "/") for f in rec["files"]]
        self.assertEqual(rels[-2:], ["dxgi.dll", hlx.MARK])
        mark = json.loads(read(os.path.join(g, hlx.MARK)))
        self.assertEqual(len(mark["files"]), len(rels) - 1)

    def test_killed_mid_copy_leaves_no_proxy(self):
        g = self.scaler_game()
        real, n = shutil.copy2, [0]

        def killed(src, dst, *a, **k):
            n[0] += 1
            if n[0] == 2:
                raise SystemExit("тайм-аут обгортки")
            return real(src, dst, *a, **k)
        with mock.patch.object(hlx.shutil, "copy2", killed):
            with self.assertRaises(SystemExit):
                hlx.install("8", g, log=QUIET)
        self.assertFalse(os.path.exists(os.path.join(g, "dxgi.dll")))          # гра не вантажить OptiScaler
        self.assertTrue(hlx.load_game("8").get("pending"))
        self.assertEqual(hlx.ensure("8", log=QUIET), ("dxgi", "hlx-scaler"))   # наступний запуск доставляє

    def test_old_record_undo_removes_proxy_first(self):
        files = [{"rel": "dxgi.dll", "own": True}, {"rel": "OptiScaler/a.dll", "own": True},
                 {"rel": "OptiScaler.ini", "own": True}]
        self.assertEqual(hlx._undo_order(files)[0]["rel"], "dxgi.dll")

    def test_slow_copy_rolls_back_and_waits_for_menu(self):
        g = self.scaler_game()
        hlx.install("8", g, log=QUIET)
        os.remove(os.path.join(g, "OptiScaler.ini"))                            # файли змінено → перевстановлення
        with mock.patch.object(hlx, "ENSURE_BUDGET", -1.0):
            self.assertEqual(hlx.ensure("8", log=QUIET), (None, ""))
        g8 = hlx.load_game("8")
        self.assertTrue(g8["needs_menu"] and g8["enabled"])
        self.assertEqual(g8["error"], hlx.SLOW_ERROR)
        self.assertEqual(self.files(g), ["game.exe", "nvngx_dlss.dll"])        # зроблене відкочено
        with mock.patch.object(hlx, "install", side_effect=AssertionError("не мав пробувати знову")):
            self.assertEqual(hlx.ensure("8", log=QUIET), (None, ""))
        hlx.install("8", g, log=QUIET)                                          # меню — без обмеження часу
        self.assertFalse(hlx.load_game("8").get("needs_menu"))


class HlxRecover(HlxBase):
    def test_lost_record_direct(self):
        g = self.direct_game()
        hlx.install("7", g, log=QUIET)
        os.remove(hlx.game_file("7"))                                           # запис загубився
        g2 = hlx.install("7", g, log=QUIET)                                     # раніше — «інший мод FSR 4?»
        self.assertEqual(g2["route"], "direct")
        hlx.remove("7", QUIET)
        self.assertEqual(self.files(g), sorted(["game.exe", hlx.DLL]))
        self.assertEqual(read(os.path.join(g, hlx.DLL)), FFX)

    def test_lost_record_old_mark_without_backup(self):
        g = self.direct_game()
        hlx.install("7", g, log=QUIET)
        os.remove(hlx.game_file("7"))
        shutil.rmtree(hlx._backup_dir("7"))
        put(g, {hlx.MARK: json.dumps({"appid": "7", "version": "9.9.9", "route": "direct"}).encode()})
        with mock.patch.object(hlx, "find_install", lambda a: g):
            hlx.remove("7", QUIET)                                              # позначка 0.9x: за маршрутом
        self.assertEqual(self.files(g), sorted(["game.exe", hlx.DLL]))
        self.assertEqual(read(os.path.join(g, hlx.DLL)), FFX)

    def test_lost_record_scaler_via_remove_all(self):
        g = self.scaler_game()
        hlx.install("8", g, log=QUIET)
        os.remove(hlx.game_file("8"))
        steam = os.path.join(self.home, ".local", "share", "Steam", "steamapps")
        os.makedirs(steam)
        with open(os.path.join(steam, "libraryfolders.vdf"), "w") as f:
            f.write('"libraryfolders" { "0" { "path" "%s" } }' % os.path.dirname(self.lib).replace("\\", "/")
                    + "\n")
        with mock.patch.object(hlx, "steam_libraries", lambda: [os.path.realpath(self.lib)]):
            res = hlx.remove_all(QUIET)
        self.assertEqual(self.files(g), sorted(["game.exe", "nvngx_dlss.dll"]))
        self.assertEqual(res["left"], [])
        self.assertTrue(res["done"])


class HlxRemoveAll(HlxBase):
    def test_all_games_running_skipped(self):
        g7, g8 = self.direct_game(), self.scaler_game()
        hlx.install("7", g7, log=QUIET)
        hlx.install("8", g8, log=QUIET)
        res = hlx.remove_all(QUIET, running="8", scan_orphans=False)
        self.assertEqual(res["appids"], ["7"])
        self.assertEqual(self.files(g7), sorted(["game.exe", hlx.DLL]))
        self.assertTrue(os.path.exists(os.path.join(g8, "dxgi.dll")))
        self.assertTrue(any("запущена" in x for x in res["left"]))
        self.assertFalse(hlx.load_game("7")["enabled"])


class HlxAntiCheatUnknown(HlxBase):
    def test_unknown_keeps_intact_install_without_changes(self):
        g = self.scaler_game()
        hlx.install("8", g, log=QUIET)
        with mock.patch.object(F, "has_anticheat", lambda p: F.ANTICHEAT_UNKNOWN):
            self.assertEqual(hlx.ensure("8", log=QUIET), ("dxgi", "hlx-scaler"))
            os.remove(os.path.join(g, "dxgi.dll"))                              # треба перевстановлювати
            self.assertEqual(hlx.ensure("8", log=QUIET), (None, ""))
        self.assertTrue(hlx.load_game("8")["enabled"])                         # не вимкнено через «невідомо»
        self.assertFalse(os.path.exists(os.path.join(g, "dxgi.dll")))

    def test_unknown_blocks_install_without_risk(self):
        g = self.scaler_game()
        with mock.patch.object(F, "has_anticheat", lambda p: F.ANTICHEAT_UNKNOWN):
            self.assertEqual(hlx.assess("8", g)["anticheat"], F.ANTICHEAT_UNKNOWN)
            with self.assertRaises(RuntimeError):
                hlx.install("8", g, log=QUIET)
        self.assertFalse(os.path.exists(os.path.join(g, "dxgi.dll")))


@unittest.skipUnless(POSIX, "права файлів — POSIX (SteamOS)")
class HlxModes(HlxBase):
    def test_game_files_readable(self):
        for r, _ds, fs in os.walk(self.pkg):
            for n in fs:
                os.chmod(os.path.join(r, n), 0o600)                             # пакет з архіву під umask 077
        g = self.scaler_game()
        old = os.umask(0o077)
        try:
            hlx.install("8", g, log=QUIET)
        finally:
            os.umask(old)
        for rel in ("dxgi.dll", "OptiScaler.ini", "OptiScaler/" + hlx.DLL, hlx.MARK):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(g, rel)).st_mode), 0o644, rel)
        for rel in ("OptiScaler", "OptiScaler/D3D12_OptiScaler"):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(g, rel)).st_mode), 0o755, rel)

    def test_replaced_dll_keeps_game_mode(self):
        g = self.direct_game()
        os.chmod(os.path.join(g, hlx.DLL), 0o755)
        hlx.install("7", g, log=QUIET)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(g, hlx.DLL)).st_mode), 0o755)

    def test_ensure_fixes_old_0600(self):
        g = self.scaler_game()
        hlx.install("8", g, log=QUIET)
        os.chmod(os.path.join(g, "dxgi.dll"), 0o600)
        hlx.ensure("8", log=QUIET)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(g, "dxgi.dll")).st_mode), 0o644)


class HlxDownloadVerified(HlxBase):
    def setUp(self):
        super().setUp()
        shutil.rmtree(hlx.root())                                               # HLX ще не завантажено
        self.saved_cl = hlx.check_latest
        hlx.check_latest = lambda force=False: {"version": "9.9.8", "url": "u-new", "size": 5,
                                                "sha256": "f" * 64, "error": ""}

    def tearDown(self):
        hlx.check_latest = self.saved_cl
        super().tearDown()

    def test_auto_takes_only_known(self):
        seen = {}

        def fake(url, dest, size, want, **k):
            seen.update(url=url, sha=want)
            raise RuntimeError("стоп")
        with mock.patch.object(F, "download_verified", fake):
            with self.assertRaisesRegex(RuntimeError, "стоп"):
                hlx.download(QUIET)
        ver = hlx.verified_version()
        self.assertIn(ver, seen["url"])
        self.assertEqual(seen["sha"], hlx.KNOWN[ver]["sha256"])

    def test_button_takes_latest(self):
        seen = {}

        def fake(url, dest, size, want, **k):
            seen.update(url=url, sha=want)
            raise RuntimeError("стоп")
        with mock.patch.object(F, "download_verified", fake):
            with self.assertRaises(RuntimeError):
                hlx.download(QUIET, allow_unverified=True)
        self.assertEqual((seen["url"], seen["sha"]), ("u-new", "f" * 64))

    def test_installed_package_not_replaced_automatically(self):
        put(hlx.package("9.9.7"), {hlx.HLX_REL: HLX, "helixsr-scaler/OptiScaler.dll": b"x"})
        with mock.patch.object(F, "download_verified", side_effect=AssertionError("без мережі")):
            self.assertEqual(hlx.download(QUIET), "9.9.7")

    def test_reframework_without_digest_refused(self):
        rel = {"tag_name": "nightly-1", "assets": [{"name": "REFramework.zip", "browser_download_url": "x"}]}
        with mock.patch.object(F, "http_get", lambda url, dest=None, timeout=60: json.dumps(rel)):
            with self.assertRaisesRegex(RuntimeError, "контрольну суму"):
                F.fetch_reframework("nightly", "REFramework.zip", QUIET)


class Foreign(HlxBase):
    def test_listed_not_removed_then_cleaned_by_id(self):
        h = self.home
        put(h, {"homebrew/plugins/AutoFPS/plugin.json": b"{}",
                "homebrew/settings/decky-lsfg-vk/s.json": b"x", ".config/lsfg-vk/conf.toml": b"x" * 300000,
                "homebrew/settings/HelixSR-Decky/settings.json": b"{}", "HelixSR/x": b"x"})
        with mock.patch.object(hlx, "steam_libraries", lambda: []):
            items = {i["id"]: i for i in hlx.foreign_leftovers()}
            self.assertEqual(set(items), {"lsfg", "helixsr"})
            self.assertTrue(os.path.exists(os.path.join(h, ".config", "lsfg-vk")))    # перелік нічого не міняє
            self.assertGreater(items["lsfg"]["mb"], 0)
            res = hlx.foreign_cleanup(["lsfg"], QUIET)
        self.assertTrue(res["ok"])
        self.assertFalse(os.path.exists(os.path.join(h, ".config", "lsfg-vk")))
        self.assertTrue(os.path.exists(os.path.join(h, "HelixSR", "x")))                # не вибрано

    def test_plugin_start_does_not_clean_foreign(self):
        import main
        src = inspect.getsource(main.Plugin._cleanup_leftovers)
        self.assertNotIn("cleanup_leftovers(", src.split("\n", 1)[1])
        self.assertTrue(callable(getattr(main.Plugin, "foreign_leftovers", None)))
        self.assertTrue(callable(getattr(main.Plugin, "foreign_cleanup", None)))


if __name__ == "__main__":
    unittest.main()
