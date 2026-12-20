"""Передрелізне рев'ю 1.0: виправлення знахідок.

1. «Видалити кеш» не стирає єдині оригінали файлів гри (left / непорожній бекап / бекап без запису); колишні файли
   HelixSR — лише окремим підтвердженням.
2. SD-карту вийнято: прибирання FSR 4 нічого не змінює й не звітує «прибрано».
3. Бюджет обгортки: hlx ensure знає залишок (AUTOFPS_DEADLINE_S), SIGTERM — відкат і needs_menu, мало часу — needs_menu
   одразу.
4. Тести не пишуть у справжню домашню теку.
5. «Чи запущена гра» — не лише за current.json: процеси (SteamAppId, префікс Proton, exe / аргумент з теки гри).
6. uninstall_prepared у статусі + «Увімкнути знову».  7. update_channel лише stable|test.
8. Оновлювач: стабільний X.Y.Z не новіший за тестову X.Y.Z-bN; stable — /releases/latest; підказка про канал.
9. _load_json_cached — і за inode.  10. Без подвійних рядків FSR 4 у left.  11. prefix_key — стійке порівняння."""
import asyncio
import glob
import inspect
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(ROOT, "defaults", "bin")
sys.path.insert(0, ROOT)
sys.path.insert(0, BIN)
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
import fsr_common as F  # noqa: E402
import hlx  # noqa: E402
import intro as IN  # noqa: E402
import res_fix as RF  # noqa: E402
import safe_io as S  # noqa: E402
import ue_tweaks as UE  # noqa: E402
import audio as AU  # noqa: E402
import test_100_revert as R  # noqa: E402

POSIX = os.name == "posix"
BASH_OK = shutil.which("bash") and (sys.platform != "win32" or os.environ.get("AUTOFPS_BASH_TESTS"))
FFX = b"MZ" + b"".join(hlx.FFX_EXPORTS) + b"orig"
HLX = b"H" * 40 + hlx.MAGIC + b"\0" * 16
QUIET = lambda m: None  # noqa: E731


def fwd(p):
    return p.replace("\\", "/")


def put(root, files):
    for rel, data in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)


def put1(path, data):
    put(os.path.dirname(path), {os.path.basename(path): data})


def read(p):
    with open(p, "rb") as f:
        return f.read()


def bare():
    p = main.Plugin.__new__(main.Plugin)
    p.settings = dict(main.DEFAULT_SETTINGS)
    p.device = {"id": "legion_go_s", "res": [1920, 1200], "start_level": 4, "label": "Legion"}
    p.games = {}
    p.appid = None
    p._detect_game = lambda: None
    p._on_loop = lambda fn: fn()
    p._installed_games = lambda shortcuts=True: {}
    p.emits = []
    p._emit = lambda name, *a: p.emits.append(name)
    return p


def fake_proc(root, procs):
    """Тека як /proc: {pid: {"env": {k: v}, "cmdline": [args]}}."""
    for pid, info in procs.items():
        dd = os.path.join(root, str(pid))
        os.makedirs(dd, exist_ok=True)
        with open(os.path.join(dd, "environ"), "wb") as f:
            f.write(b"\0".join(f"{k}={v}".encode() for k, v in (info.get("env") or {}).items()) + b"\0")
        with open(os.path.join(dd, "cmdline"), "wb") as f:
            f.write(b"\0".join(a.encode() for a in info.get("cmdline") or []) + b"\0")
    return root


def win_arg(path):
    """Шлях Unix як аргумент процесу Wine (Z:\\…)."""
    return ("Z:" if POSIX else "") + path.replace("/", "\\")


class HlxHome(unittest.TestCase):
    """Тимчасова домашня тека для hlx (як HlxBase у test_100_files_a1) і main.DATA_DIR у ній же."""

    def setUp(self):
        self.tmp = fwd(tempfile.mkdtemp())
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
        pt = mock.patch.object(main.Plugin, "DATA_DIR", os.path.join(self.home, ".local", "share", "autofps"))
        pt.start()
        self.addCleanup(pt.stop)

    def tearDown(self):
        hlx.C.HOME, hlx.C.CFG_DIR, hlx.C.game_facts, F.find_target = self.saved
        for r, ds, fs in os.walk(self.tmp):
            for n in ds + fs:
                try:
                    os.chmod(os.path.join(r, n), 0o755)
                except OSError:
                    pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def acf(self, appid, build):
        os.makedirs(self.lib, exist_ok=True)
        with open(os.path.join(self.lib, f"appmanifest_{appid}.acf"), "w") as f:
            f.write(f'"AppState"\n{{\n"appid" "{appid}"\n"installdir" "G{appid}"\n"StateFlags" "4"\n'
                    f'"buildid" "{build}"\n}}\n')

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


# ------------------------------------------------------------------ 1. «Видалити кеш»

class DeleteCache(HlxHome):
    def data(self, *parts):
        return os.path.join(main.Plugin.DATA_DIR, *parts)

    def test_failed_restore_keeps_cache(self):
        # справжній сценарій: оригінал повернути не вдалося (бекап зіпсований, копії .amd.dll немає) →
        # files=[], left=[dll], бекап лишено — «Видалити кеш» відмовляє
        g = self.direct_game()
        hlx.install("7", g, log=QUIET)
        put(hlx._backup_dir("7"), {hlx.DLL: b"broken"})
        os.remove(os.path.join(g, hlx.AMD_COPY))
        rec = hlx.remove("7", QUIET)
        self.assertEqual(rec["files"], [])
        self.assertTrue(rec["left"])
        r = bare()._delete_plugin_data_sync()
        self.assertFalse(r["ok"])
        self.assertIn("оригінальних файлів гри", r["error"])
        self.assertTrue(os.path.isfile(os.path.join(hlx._backup_dir("7"), hlx.DLL)))

    def test_left_or_backup_blocks(self):
        put1(self.data("hlx", "x.bin"), b"cache")
        C.save_json(hlx.game_file("5"), {"name": "П'ять", "files": [], "left": ["a.dll"]})
        r = bare()._delete_plugin_data_sync()
        self.assertFalse(r["ok"])
        self.assertIn("П'ять", r["error"])
        C.save_json(hlx.game_file("5"), {"name": "П'ять", "files": [], "left": []})
        put(hlx._backup_dir("5"), {"Bin/a.dll": b"orig"})                       # запис чистий, а бекап є
        self.assertFalse(bare()._delete_plugin_data_sync()["ok"])
        shutil.rmtree(hlx._backup_dir("5"))
        put(hlx._backup_dir("3762296189"), {"a.dll": b"orig"})                  # бекап без запису (Nexus)
        r = bare()._delete_plugin_data_sync()
        self.assertFalse(r["ok"])
        self.assertIn("3762296189", r["error"])
        self.assertTrue(os.path.isfile(self.data("hlx", "x.bin")))

    def test_takeover_needs_separate_confirm(self):
        put1(self.data("hlx", "x.bin"), b"0" * 4096)
        put1(self.data("optiscaler", "y.bin"), b"y")
        put1(self.data("hlx", "helixsr-takeover", "20260101", "Game", "dxgi.dll"), b"helix")
        os.makedirs(hlx._backup_dir("9"))                                       # порожня тека бекапу — не заважає
        p = bare()
        r = p._delete_plugin_data_sync()
        self.assertTrue(r["ok"], r)
        self.assertGreater(r["kept_takeover_mb"], 0)
        self.assertTrue(os.path.isfile(self.data("hlx", "helixsr-takeover", "20260101", "Game", "dxgi.dll")))
        self.assertFalse(os.path.exists(self.data("hlx", "x.bin")))
        self.assertFalse(os.path.exists(self.data("optiscaler")))
        r = asyncio.run(p.delete_plugin_data(True))
        self.assertTrue(r["ok"], r)
        self.assertFalse(os.path.exists(main.Plugin.DATA_DIR))

    def test_prepare_reports_takeover(self):
        self.assertIn('"takeover_mb": self._takeover_mb()', inspect.getsource(main.Plugin._prepare_uninstall_sync))


# ------------------------------------------------------------------ 2. SD-карту вийнято

class CardRemoved(HlxHome):
    def unplug(self, g):
        away = g + ".unplugged"
        os.rename(g, away)
        return lambda: os.rename(away, g)

    def test_scaler_nothing_changed(self):
        g = self.scaler_game()
        hlx.install("8", g, log=QUIET)
        before = hlx.load_game("8")
        plug = self.unplug(g)
        with self.assertRaises(RuntimeError) as cm:
            hlx.remove("8", QUIET)
        self.assertIn("карта пам'яті", str(cm.exception))
        self.assertEqual(hlx.load_game("8"), before)                            # запис не чіпаємо
        plug()
        self.assertTrue(os.path.isfile(os.path.join(g, "dxgi.dll")))
        hlx.remove("8", QUIET)                                                  # карта на місці — прибирається
        self.assertEqual(self.files(g), ["game.exe", "nvngx_dlss.dll"])

    def test_direct_backup_kept(self):
        g = self.direct_game()
        hlx.install("7", g, log=QUIET)
        plug = self.unplug(g)
        with self.assertRaises(RuntimeError):
            hlx.remove("7", QUIET)
        self.assertTrue(hlx.load_game("7")["files"])
        self.assertTrue(os.path.isfile(os.path.join(hlx._backup_dir("7"), hlx.DLL)))
        res = hlx.remove_all(QUIET, scan_orphans=False)
        self.assertEqual(res["done"], [])
        self.assertTrue(any("карта пам'яті" in x for x in res["left"]), res)
        plug()
        hlx.remove("7", QUIET)
        self.assertEqual(read(os.path.join(g, hlx.DLL)), FFX)
        self.assertEqual(self.files(g), sorted(["game.exe", hlx.DLL]))

    def test_moved_game_still_removed(self):
        g = self.direct_game()
        hlx.install("7", g, log=QUIET)
        moved = os.path.join(self.tmp, "lib2", "common", "G7")
        os.makedirs(os.path.dirname(moved))
        os.rename(g, moved)
        with mock.patch.object(hlx, "find_install", lambda a: moved):
            hlx.remove("7", QUIET)
        self.assertEqual(read(os.path.join(moved, hlx.DLL)), FFX)


# ------------------------------------------------------------------ 3. бюджет обгортки

class EnsureBudget(HlxHome):
    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, {})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_budget_from_env(self):
        os.environ["AUTOFPS_DEADLINE_S"] = "12"
        self.assertEqual(hlx.ensure_budget(), 12.0)
        os.environ["AUTOFPS_DEADLINE_S"] = "500"
        self.assertEqual(hlx.ensure_budget(), hlx.ENSURE_BUDGET)
        os.environ["AUTOFPS_DEADLINE_S"] = "abc"
        self.assertEqual(hlx.ensure_budget(), hlx.ENSURE_BUDGET)
        os.environ.pop("AUTOFPS_DEADLINE_S")
        self.assertEqual(hlx.ensure_budget(), hlx.ENSURE_BUDGET)

    def test_little_time_needs_menu_without_trying(self):
        g = self.scaler_game()
        hlx.install("8", g, log=QUIET)
        os.remove(os.path.join(g, "OptiScaler.ini"))                            # файли змінено → перевстановлення
        os.environ["AUTOFPS_DEADLINE_S"] = "3"
        with mock.patch.object(hlx, "install", side_effect=AssertionError("не мав пробувати")):
            self.assertEqual(hlx.ensure("8", log=QUIET), (None, ""))
        g8 = hlx.load_game("8")
        self.assertTrue(g8["needs_menu"] and g8["enabled"])
        self.assertEqual(g8["error"], hlx.SLOW_ERROR)
        self.assertEqual(self.files(g), ["game.exe", "nvngx_dlss.dll"])        # напівготове прибрано

    def test_little_time_new_version_keeps_installed(self):
        g = self.scaler_game()
        hlx.install("8", g, log=QUIET)
        with open(hlx.state_file(), "w") as f:
            json.dump({"version": "9.9.10"}, f)
        os.environ["AUTOFPS_DEADLINE_S"] = "3"
        with mock.patch.object(hlx, "installed_version", lambda: "9.9.10"), \
                mock.patch.object(hlx, "install", side_effect=AssertionError("не мав пробувати")):
            self.assertEqual(hlx.ensure("8", log=QUIET), ("dxgi", "hlx-scaler"))
        self.assertFalse(hlx.load_game("8").get("needs_menu"))

    def test_sigterm_mid_copy_rolls_back(self):
        g = self.scaler_game()
        hlx.install("8", g, log=QUIET)
        os.remove(os.path.join(g, "OptiScaler.ini"))
        real, n = shutil.copy2, [0]
        old = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, old)

        def term(src, dst, *a, **k):
            n[0] += 1
            if n[0] == 2:
                hlx._on_term(signal.SIGTERM, None)          # те, що зробить обробник SIGTERM від timeout
            return real(src, dst, *a, **k)
        signal.signal(signal.SIGTERM, hlx._on_term)
        with mock.patch.object(hlx.shutil, "copy2", term):
            self.assertEqual(hlx.ensure("8", log=QUIET), (None, ""))
        self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_IGN)      # повторний SIGTERM не обірве відкат
        g8 = hlx.load_game("8")
        self.assertTrue(g8["needs_menu"])
        self.assertFalse(g8.get("pending"))
        self.assertEqual(self.files(g), ["game.exe", "nvngx_dlss.dll"])

    def test_wrapper_passes_deadline(self):
        with open(os.path.join(BIN, "autofps"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn('AUTOFPS_DEADLINE_S=$(( _t > 4 ? _t - 3 : 1 ))', src)

    FAKE = '''import os, shutil, sys, time
sys.path[0] = os.environ["T_BIN"]
import hlx, fsr_common as F
hlx.C.HOME = os.environ["T_HOME"]
hlx.C.CFG_DIR = os.path.join(hlx.C.HOME, "cfg")
hlx.C.game_facts = lambda a: {}
F.find_target = lambda appid, inst, name="", args=None: inst
hlx.MIN_REINSTALL_S = 0.0
real = shutil.copy2
def slow(src, dst, *a, **k):
    time.sleep(float(os.environ.get("T_SLOW", "1.2")))
    return real(src, dst, *a, **k)
hlx.shutil.copy2 = slow
hlx.main()
'''

    def fake_dir(self):
        dd = os.path.join(self.tmp, "fakebin")
        os.makedirs(dd)
        with open(os.path.join(dd, "hlx.py"), "w", encoding="utf-8") as f:
            f.write(self.FAKE)
        shim = os.path.join(dd, "py", "python3")
        os.makedirs(os.path.dirname(shim))
        with open(shim, "w", newline="\n") as f:
            f.write(f'#!/bin/sh\nexec "{fwd(sys.executable)}" "$@"\n')
        os.chmod(shim, 0o755)
        return dd

    def stale_game(self):
        g = self.scaler_game()
        hlx.install("8", g, log=QUIET)
        os.remove(os.path.join(g, "OptiScaler.ini"))
        return g

    @unittest.skipUnless(BASH_OK, "bash (на Windows — AUTOFPS_BASH_TESTS=1)")
    def test_bash_small_budget_slow_hlx_needs_menu(self):
        g = self.stale_game()
        dd = self.fake_dir()
        with open(os.path.join(BIN, "autofps"), encoding="utf-8") as f:
            src = f.read()
        budget = src[src.index('BUDGET_S="${AUTOFPS_BUDGET_S:-25}"'):src.index("# appid: Steam-гра")]
        step = src[src.index('OPTI_DLL=""; OPTI_METHOD=""'):src.index("# --- звук: більший буфер")]
        log = fwd(os.path.join(self.tmp, "w.log"))
        shim = fwd(os.path.join(dd, "py"))
        if len(shim) > 2 and shim[1] == ":":                                    # Git Bash: C:/x → /c/x у PATH
            shim = "/" + shim[0].lower() + shim[2:]
        script = (f'export PATH="{shim}:$PATH"\nDIR="{fwd(dd)}"; LOG="{log}"; APPID=8; '
                  'SKIP_GAME=0; SKIP_FSR=0; MODE=full; NX_INSTALL=""; NX_COMPAT=""; J=()\n'
                  f'log() {{ echo "$*" >>"{log}"; }}\n' + budget + step +
                  'echo "M=[$OPTI_METHOD] D=[$OPTI_DLL]"\n')
        env = dict(os.environ, AUTOFPS_BUDGET_S="6", T_BIN=fwd(BIN), T_HOME=fwd(self.home), T_SLOW="1.2")
        t0 = time.monotonic()
        r = subprocess.run(["bash", "-s"], input=script.encode(), capture_output=True, timeout=60, env=env)
        took = time.monotonic() - t0
        out = r.stdout.decode("utf-8", "replace")
        self.assertIn("M=[] D=[]", out, out + r.stderr.decode("utf-8", "replace"))
        g8 = hlx.load_game("8")
        self.assertTrue(g8.get("needs_menu"), (g8, read(log).decode("utf-8", "replace")))
        self.assertLess(took, 6.5)                                              # сам зупинився до timeout
        self.assertEqual(self.files(g), ["game.exe", "nvngx_dlss.dll"])

    @unittest.skipUnless(POSIX and shutil.which("timeout"), "SIGTERM від timeout — лише POSIX")
    def test_real_sigterm_from_timeout(self):
        g = self.stale_game()
        dd = self.fake_dir()
        env = dict(os.environ, AUTOFPS_DEADLINE_S="60", T_BIN=BIN, T_HOME=self.home, T_SLOW="1.5")
        r = subprocess.run(["timeout", "2", sys.executable, os.path.join(dd, "hlx.py"), "ensure", "8"],
                           capture_output=True, timeout=60, env=env)
        out = r.stdout.decode()
        self.assertIn("DLL=\n", out, r.stderr.decode())
        self.assertTrue(hlx.load_game("8").get("needs_menu"))
        self.assertFalse(hlx.load_game("8").get("pending"))
        self.assertEqual(self.files(g), ["game.exe", "nvngx_dlss.dll"])


# ------------------------------------------------------------------ 4. ізоляція тестів

class TestHome(unittest.TestCase):
    def test_plugin_paths_in_temp_home(self):
        real = os.path.realpath(_home.REAL_HOME)
        self.assertNotEqual(os.path.realpath(_home.HOME), real)
        self.assertEqual(main.HOME, _home.HOME)
        self.assertTrue(main.Plugin.RESTORE_FILE.startswith(_home.HOME), main.Plugin.RESTORE_FILE)
        self.assertNotEqual(os.path.realpath(main.CFG_DIR), os.path.join(real, ".config", "autofps"))

    def test_every_test_file_isolated(self):
        for fn in glob.glob(os.path.join(ROOT, "tests", "test_*.py")):
            with open(fn, encoding="utf-8") as f:
                src = f.read()
            self.assertIn("import _home", src, fn)
            self.assertNotIn("DECKY_USER_HOME = os.path." + 'expanduser("~")', src, fn)

    def test_ci_runs_with_temp_home(self):
        for name in ("build.yml", "release.yml"):
            with open(os.path.join(ROOT, ".github", "workflows", name), encoding="utf-8") as f:
                self.assertIn('HOME="$(mktemp -d)" python3 -m unittest discover', f.read(), name)


# ------------------------------------------------------------------ 5. запущена без обгортки

class RunningWithoutWrapper(R.TmpCase):
    def test_processes_and_game_busy(self):
        inst = self.p("common", "Game")
        os.makedirs(inst)
        compat = self.p("compatdata", "77")
        os.makedirs(os.path.join(compat, "pfx"))
        proc = fake_proc(self.p("proc"), {
            "100": {"env": {"SteamAppId": "55"}},
            "101": {"env": {"WINEPREFIX": compat + "/pfx/"}},
            "102": {"cmdline": ["wine64-preloader", win_arg(os.path.join(inst, "Bin", "Game.exe"))]},
            "103": {"env": {"SteamGameId": str((3762296189 << 32) | 0x02000000)}},
        })
        snap = S.processes(proc)
        self.assertIn("55", snap["appids"])
        self.assertIn("3762296189", snap["appids"])
        self.assertTrue(S.game_busy(snap, "55"))
        self.assertTrue(S.game_busy(snap, "77", compat=compat))
        self.assertTrue(S.game_busy(snap, "1", install=inst))
        self.assertFalse(S.game_busy(snap, "2", install=self.p("common", "Other"), compat=self.p("compatdata", "2")))
        self.assertFalse(S.game_busy(S.processes(self.p("no-proc")), "55"))

    def test_revert_skips_game_running_without_current_json(self):
        cfg = self.p("cfg")
        os.makedirs(os.path.join(cfg, "hlx_games"))
        entry, gus, _eng = R.RestoreNow.unreal_game(self)
        g10 = self.p("common", "G10")
        os.makedirs(g10)
        removed = []
        pts = [mock.patch.object(main.H, "game_file", lambda a: os.path.join(cfg, "hlx_games", f"{a}.json")),
               mock.patch.object(main.H, "remove", lambda a, log=print, keep=False: removed.append(a) or {}),
               mock.patch.object(UE, "STATE_FILE", os.path.join(cfg, "ue.json")),
               mock.patch.object(UE, "UNITY_STATE", os.path.join(cfg, "unity.json")),
               mock.patch.object(IN, "STATE_FILE", os.path.join(cfg, "intro.json")),
               mock.patch.object(RF, "QUIET_MARK", os.path.join(cfg, "mark.json")),
               mock.patch.object(C, "CFG_DIR", cfg),
               mock.patch.object(main, "CFG_DIR", cfg),
               mock.patch.object(main, "HOME", self.p("home")),
               mock.patch.object(main, "TUNE_FILE", os.path.join(cfg, "tune.json")),
               mock.patch.object(main, "GAMES_FILE", os.path.join(cfg, "games.json")),
               mock.patch.object(main, "MAKO_CAP_FILE", os.path.join(cfg, "mako_cap.json")),
               mock.patch.object(main.Plugin, "PRESETS_DONE", os.path.join(cfg, "presets.json")),
               mock.patch.object(AU, "revert_all", lambda: ([], []))]
        for pt in pts:
            pt.start()
            self.addCleanup(pt.stop)
        C.save_json(os.path.join(cfg, "tune.json"), {"7:legion_go_s": entry})
        C.save_json(os.path.join(cfg, "hlx_games", "10.json"), {"enabled": True, "files": [{"rel": "a"}],
                                                               "install": g10, "name": "Десять"})
        p = bare()
        # гра 7 — без обгортки (current.json немає): SteamAppId в оточенні; гра 10 — exe з її теки
        p.PROC = fake_proc(self.p("proc"), {"200": {"env": {"SteamAppId": "7"}},
                                            "201": {"cmdline": [win_arg(os.path.join(g10, "game.exe"))]}})
        r = p._revert_all_sync()
        self.assertIn(b"sg.ShadowQuality=0", read(gus))                         # графіку запущеної гри не чіпали
        self.assertEqual(removed, [])
        self.assertTrue(any("Гра" in x or "7" in x for x in r["skipped"]), r)
        self.assertTrue(any("Десять" in x and "запущена" in x for x in r["skipped"]), r)
        e = C.load_json(os.path.join(cfg, "tune.json"), {})["7:legion_go_s"]
        self.assertTrue(e["restore_pending"])
        p.PROC = self.p("no-proc")                                              # гри закрито — повертається
        r = p._revert_all_sync()
        self.assertIn(b"sg.ShadowQuality=3", read(gus))
        self.assertEqual(removed, ["10"])

    def test_remove_all_busy_callback(self):
        calls = []
        with mock.patch.object(hlx, "game_file", lambda a: self.p("hg", f"{a}.json")), \
                mock.patch.object(hlx, "remove", lambda a, log=print, keep=False: calls.append(a) or {"name": a}):
            C.save_json(self.p("hg", "8.json"), {"enabled": True, "files": [{"rel": "a"}], "install": "/x"})
            res = hlx.remove_all(QUIET, scan_orphans=False, busy=lambda a, inst: inst == "/x")
        self.assertEqual(calls, [])
        self.assertTrue(any("запущена" in x for x in res["left"]))


# ------------------------------------------------------------------ 6, 7. статус і налаштування

class StatusSettings(R.TmpCase):
    def test_status_has_flag(self):
        self.assertIn('"uninstall_prepared": C.uninstall_prepared()', inspect.getsource(main.Plugin._get_status))

    def test_reenable_clears_flag(self):
        with mock.patch.object(C, "CFG_DIR", self.p("cfg")):
            C.mark_uninstall_prepared(True)
            self.assertTrue(C.uninstall_prepared())
            r = asyncio.run(bare().uninstall_reenable())
            self.assertTrue(r["ok"])
            self.assertFalse(C.uninstall_prepared())

    def test_update_channel_choices(self):
        self.assertEqual(main.setting_value("update_channel", "test"), (True, "test"))
        self.assertEqual(main.setting_value("update_channel", "stable"), (True, "stable"))
        self.assertFalse(main.setting_value("update_channel", "garbage")[0])


# ------------------------------------------------------------------ 8. оновлювач

def rel(tag, pre, name="AutoFPS.zip"):
    return {"tag_name": tag, "prerelease": pre, "draft": False,
            "assets": [{"name": name, "browser_download_url": f"https://x/{tag}/{name}"}]}


class Updater(unittest.TestCase):
    def latest(self, version, build=None, channel="stable", resp=None, err=None):
        tmp = tempfile.mkdtemp()
        urls = []
        try:
            meta = {"version": version}
            if build is not None:
                meta["build"] = build
            with open(os.path.join(tmp, "package.json"), "w") as f:
                json.dump(meta, f)

            def get(url, *a, **k):
                urls.append(url)
                if err:
                    raise RuntimeError(err)
                return json.dumps(resp)
            p = main.Plugin.__new__(main.Plugin)
            with mock.patch.object(main, "_PLUGIN_DIR", tmp), mock.patch.object(main.F, "http_get", get):
                return p._autofps_latest(channel), urls
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_same_version_stable_not_offered_after_test_build(self):
        self.assertFalse(main.Plugin._rel_newer("1.0.0", None, "1.0.0", 210))
        self.assertTrue(main.Plugin._rel_newer("1.0.1", None, "1.0.0", 210))
        self.assertTrue(main.Plugin._rel_newer("1.0.0", None, "0.97.0", 202))
        self.assertTrue(main.Plugin._rel_newer("1.0.0", 215, "1.0.0", 210))
        self.assertFalse(main.Plugin._rel_newer("1.0.0", None, "1.0.0", None))

    def test_stable_uses_latest_endpoint(self):
        r, urls = self.latest("0.97.0", 202, resp=rel("v1.0.0", False))
        self.assertEqual(urls, [main.Plugin.AFPS_LATEST])
        self.assertEqual((r["latest"], r["update"], r["error"]), ("1.0.0", True, ""))
        r, urls = self.latest("1.0.0", 230, resp=rel("v1.0.0", False))
        self.assertFalse(r["update"])

    def test_test_channel_uses_list(self):
        r, urls = self.latest("1.0.0", 230, channel="test", resp=[rel("v1.0.0", False), rel("v1.0.1-b231", True)])
        self.assertEqual(urls, [main.Plugin.AFPS_RELEASES])
        self.assertIn("per_page=100", urls[0])
        self.assertEqual((r["latest"], r["latest_build"], r["update"]), ("1.0.1", 231, True))

    def test_no_stable_yet_404(self):
        r, _ = self.latest("0.97.0", 202, err="не вдалося завантажити: The requested URL returned error: 404")
        self.assertEqual((r["latest"], r["update"], r["error"]), (None, False, ""))

    def test_test_install_detected(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        import versions
        p = main.Plugin.__new__(main.Plugin)
        vh = os.path.join(tmp, "version_health.json")
        with mock.patch.object(main.Plugin, "_plugin_meta", staticmethod(lambda: ("1.0.0", None))), \
                mock.patch.object(versions, "FILE", vh):
            self.assertFalse(p._was_test_install())
            C.save_json(vh, {"order": ["0.96.1", "0.97.0"], "v": {}})
            self.assertTrue(p._was_test_install())
            C.save_json(vh, {"order": ["1.0.0"], "v": {}})
            self.assertFalse(p._was_test_install())
        with mock.patch.object(main.Plugin, "_plugin_meta", staticmethod(lambda: ("1.0.0", 240))):
            self.assertTrue(p._was_test_install())

    def test_channel_note_once_in_recent_actions(self):
        src = inspect.getsource(main.Plugin._main)
        self.assertIn('"update_channel" not in saved and self._was_test_install()', src)
        self.assertIn("«Тестові збірки»", src)
        i = src.index("if channel_note:")
        self.assertNotIn("_notify", src[i:i + 400])                              # без тосту


# ------------------------------------------------------------------ 9. кеш JSON і за inode

class JsonCacheInode(R.TmpCase):
    def test_replace_same_size_same_mtime(self):
        path = self.p("a.json")
        with open(path, "w") as f:
            f.write('{"v": 1}')
        st = os.stat(path)
        self.assertEqual(main._load_json_cached(path, None), {"v": 1})
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            f.write('{"v": 2}')
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.replace(tmp, path)
        st2 = os.stat(path)
        if st2.st_ino == st.st_ino:
            self.skipTest("файлова система без inode")
        self.assertEqual((st2.st_size, st2.st_mtime_ns), (st.st_size, st.st_mtime_ns))
        self.assertEqual(main._load_json_cached(path, None), {"v": 2})


# ------------------------------------------------------------------ 10. без подвійних рядків

class NoDoubleLines(R.TmpCase):
    def test_failed_remove_reported_once(self):
        cfg = self.p("cfg")
        os.makedirs(os.path.join(cfg, "hlx_games"))
        pts = [mock.patch.object(main.H, "game_file", lambda a: os.path.join(cfg, "hlx_games", f"{a}.json")),
               mock.patch.object(hlx, "game_file", lambda a: os.path.join(cfg, "hlx_games", f"{a}.json")),
               mock.patch.object(main.H, "remove", mock.Mock(side_effect=RuntimeError(hlx.GONE_ERROR))),
               mock.patch.object(UE, "STATE_FILE", os.path.join(cfg, "ue.json")),
               mock.patch.object(UE, "UNITY_STATE", os.path.join(cfg, "unity.json")),
               mock.patch.object(IN, "STATE_FILE", os.path.join(cfg, "intro.json")),
               mock.patch.object(RF, "QUIET_MARK", os.path.join(cfg, "mark.json")),
               mock.patch.object(C, "CFG_DIR", cfg),
               mock.patch.object(C, "QUIET_STEAM_FILE", os.path.join(cfg, "quiet.json")),
               mock.patch.object(main, "CFG_DIR", cfg),
               mock.patch.object(main, "HOME", self.p("home")),
               mock.patch.object(main, "TUNE_FILE", os.path.join(cfg, "tune.json")),
               mock.patch.object(main, "GAMES_FILE", os.path.join(cfg, "games.json")),
               mock.patch.object(main, "MAKO_CAP_FILE", os.path.join(cfg, "mako_cap.json")),
               mock.patch.object(main.Plugin, "PRESETS_DONE", os.path.join(cfg, "presets.json")),
               mock.patch.object(main.Plugin, "RESTORE_FILE", os.path.join(cfg, "restore.json")),
               mock.patch.object(main.Plugin, "DATA_DIR", self.p("home", ".local", "share", "autofps")),
               mock.patch.object(main.SC, "shortcuts", lambda: {}),
               mock.patch.object(main.M, "plugin_version", lambda: None),
               mock.patch.object(AU, "revert_all", lambda: ([], []))]
        for pt in pts:
            pt.start()
            self.addCleanup(pt.stop)
        C.save_json(os.path.join(cfg, "hlx_games", "8.json"), {"enabled": True, "files": [{"rel": "a"}],
                                                              "name": "Вісім", "install": self.p("sd", "G8")})
        r = bare()._prepare_uninstall_sync()
        lines = [x for x in r["left"] if "Вісім" in x or "8:" in x]
        self.assertEqual(len(lines), 1, r["left"])
        self.assertIn("карта пам'яті", lines[0])
        self.assertFalse(any("Вісім" in x for x in r["done"]))                  # не «прибрано»


# ------------------------------------------------------------------ 11. prefix_key / prefix_busy

class PrefixKey(R.TmpCase):
    def test_forms_equal(self):
        compat = self.p("compatdata", "7")
        os.makedirs(os.path.join(compat, "pfx"))
        k = S.prefix_key(compat)
        for form in (compat + "/", compat + "/pfx", compat + "/pfx/", os.path.join(compat, "pfx", "user.reg"),
                     compat + "//pfx/"):
            self.assertEqual(S.prefix_key(form), k, form)
        self.assertEqual(S.prefix_key(""), "")
        self.assertNotEqual(S.prefix_key(self.p("compatdata", "70")), k)

    @unittest.skipUnless(POSIX, "символьні посилання")
    def test_symlink_library(self):
        real = self.p("run", "media", "deck", "SDCard")
        os.makedirs(os.path.join(real, "steamapps", "compatdata", "9", "pfx"))
        link = self.p("run", "media", "SDCard")
        os.symlink(real, link)
        a = os.path.join(link, "steamapps", "compatdata", "9", "pfx") + "/"
        b = os.path.join(real, "steamapps", "compatdata", "9")
        self.assertEqual(S.prefix_key(a), S.prefix_key(b))

    def test_prefix_busy_compat_data_path_and_slashes(self):
        compat = self.p("compatdata", "7")
        os.makedirs(os.path.join(compat, "pfx"))
        proc = fake_proc(self.p("proc"), {"1": {"env": {"STEAM_COMPAT_DATA_PATH": compat + "/"}}})
        self.assertTrue(S.prefix_busy(compat, proc))
        self.assertTrue(S.prefix_busy(os.path.join(compat, "pfx"), proc))
        proc2 = fake_proc(self.p("proc2"), {"1": {"env": {"WINEPREFIX": "", "STEAM_COMPAT_DATA_PATH": compat}}})
        self.assertTrue(S.prefix_busy(compat, proc2))                           # порожній WINEPREFIX не зупиняє
        self.assertFalse(S.prefix_busy(self.p("compatdata", "8"), proc))

    @unittest.skipUnless(BASH_OK, "bash (на Windows — AUTOFPS_BASH_TESTS=1)")
    def test_wrapper_pfx_key(self):
        with open(os.path.join(BIN, "autofps"), encoding="utf-8") as f:
            src = f.read()
        fn = src[src.index("    pfx_key() {"):src.index('    WANT_PFX=')]
        fn = fn.replace('"%s"', "'%s'")
        script = fn + 'for p in /a/b/compatdata/7 /a/b/compatdata/7/ /a/b/compatdata/7/pfx /a/b/compatdata/7/pfx/; ' \
                      'do echo "[$(pfx_key "$p")]"; done\n'
        r = subprocess.run(["bash", "-s"], input=script.encode(), capture_output=True, timeout=20)
        out = r.stdout.decode().split()
        self.assertEqual(len(set(out)), 1, out)
        self.assertTrue(out[0].endswith("/a/b/compatdata/7]"), out)


if __name__ == "__main__":
    unittest.main()
