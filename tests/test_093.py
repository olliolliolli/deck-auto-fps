"""0.93: «Прибирання» — сканування залишків видалених ігор (cleanup.scan) і видалення вибраного (cleanup.delete):
класифікація, незмонтована бібліотека, ярлики, інструменти, повторна перевірка, межі коренів, симлінки."""
import asyncio
import json
import logging
import os
import shutil
import struct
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
import cleanup as CL  # noqa: E402
import doctor  # noqa: E402
import hlx as H  # noqa: E402
import nexus as NX  # noqa: E402

SC_KEEP = 3000000001          # ярлик, що досі є
SC_GONE = 3000000002          # ярлик, якого вже немає


def bvdf(dct):
    out = b""
    for k, v in dct.items():
        kb = k.encode() + b"\0"
        if isinstance(v, dict):
            out += b"\x00" + kb + bvdf(v) + b"\x08"
        elif isinstance(v, int):
            out += b"\x02" + kb + struct.pack("<i", v - 2 ** 32 if v >= 2 ** 31 else v)
        else:
            out += b"\x01" + kb + v.encode() + b"\0"
    return out


def can_symlink(tmp):
    try:
        os.symlink(tmp, os.path.join(tmp, ".probe"))
        os.remove(os.path.join(tmp, ".probe"))
        return True
    except (OSError, NotImplementedError):
        return False


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.cfg = os.path.join(self.home, ".config", "autofps")
        os.makedirs(self.cfg)
        self.pts = [mock.patch.object(C, "HOME", self.home), mock.patch.object(C, "CFG_DIR", self.cfg),
                    mock.patch.object(NX, "STATE", os.path.join(self.tmp, "nexus-state.json"))]
        for p in self.pts:
            p.start()
        CL._LAST.update(gen=0, t=0.0, items={}, order=[], error=None)
        CL._HINT.update(t=0.0, total=0)
        self.steam = os.path.join(self.home, ".local", "share", "Steam")
        self.lib = os.path.realpath(os.path.join(self.steam, "steamapps"))
        self.sd = os.path.join(self.tmp, "sdcard")                 # бібліотека є у vdf, але не змонтована
        self.build()

    def tearDown(self):
        for p in self.pts:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, path, text="x", binary=False):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb" if binary else "w", **({} if binary else {"encoding": "utf-8"})) as f:
            f.write(text)
        return path

    def manifest(self, appid, name, installdir, lib=None):
        self.write(os.path.join(lib or self.lib, f"appmanifest_{appid}.acf"),
                   f'"AppState"\n{{\n\t"appid"\t\t"{appid}"\n\t"name"\t\t"{name}"\n\t"installdir"\t\t"{installdir}"\n}}\n')

    def p(self, *parts):
        return os.path.join(self.lib, *parts)

    def build(self):
        fwd = lambda s: s.replace(os.sep, "/")  # noqa: E731
        self.write(self.p("libraryfolders.vdf"),
                   '"libraryfolders"\n{\n'
                   f'\t"0"\n\t{{\n\t\t"path"\t\t"{fwd(self.steam)}"\n\t\t"apps"\n\t\t{{\n\t\t\t"100"\t\t"1"\n\t\t}}\n\t}}\n'
                   f'\t"1"\n\t{{\n\t\t"path"\t\t"{fwd(self.sd)}"\n\t\t"apps"\n\t\t{{\n\t\t\t"700"\t\t"5"\n\t\t}}\n\t}}\n}}\n')
        # встановлена гра і Proton
        self.manifest(100, "Installed", "Installed Game")
        self.write(self.p("common", "Installed Game", "game.exe"), "exe")
        self.write(self.p("compatdata", "100", "pfx", "user.reg"), "reg")
        self.write(self.p("shadercache", "100", "cache.foz"), "c" * 100)
        self.manifest(1493710, "Proton Experimental", "Proton - Experimental")
        self.write(self.p("common", "Proton - Experimental", "proton"), "p")
        self.write(self.p("compatdata", "1493710", "pfx", "user.reg"), "reg")
        self.write(self.p("common", "Steam Controller Configs", "x.vdf"), "c")
        # видалена гра 200: кеш, префікс (сейви), тека в common
        self.write(self.p("shadercache", "200", "fozpipelinesv6", "steamapp_pipeline_cache.foz"), "s" * 5000)
        self.write(self.p("compatdata", "200", "pfx", "drive_c", "users", "steamuser", "save.sav"), "save")
        self.write(self.p("common", "Removed Game", "mods", "mod.pak"), "m" * 2000)
        self.write(self.p("compatdata", "0", "pfx", "user.reg"), "reg")
        # гра 700 — на незмонтованій SD-карті, а її префікс і кеш — у домашній бібліотеці
        self.write(self.p("compatdata", "700", "pfx", "save.sav"), "sd save")
        self.write(self.p("shadercache", "700", "cache.foz"), "sd cache")
        # ярлики не-Steam: один є, другого вже немає
        self.write(os.path.join(self.steam, "userdata", "1", "config", "shortcuts.vdf"),
                   bvdf({"shortcuts": {"0": {"appid": SC_KEEP, "AppName": "Battle.net", "Exe": "/bin/sh"}}}) + b"\x08",
                   binary=True)
        self.write(self.p("compatdata", str(SC_KEEP), "pfx", "user.reg"), "reg")
        self.write(self.p("shadercache", str(SC_GONE), "cache.foz"), "g" * 300)
        # наш FSR 4 Lite у видаленій грі 300 (тека лишилась із чужими файлами)
        self.sm2 = self.p("common", "SM2")
        self.write(os.path.join(self.sm2, "bin", "dxgi.dll"), "d" * 4000)
        self.write(os.path.join(self.sm2, "saves", "slot.sav"), "save")
        H.save_game("300", {"enabled": True, "install": self.sm2, "name": "Space Marine 2",
                            "files": [{"rel": "bin/dxgi.dll", "own": True}]})
        # записи AutoFPS: про видалену гру 200 і про встановлену 100
        C.save_json(os.path.join(self.cfg, "tune.json"), {"200:legion_go_s": {"level": 2}, "100:legion_go_s": {"level": 1}})
        C.save_json(os.path.join(self.cfg, "games.json"), {"200": {"tdp": {}}, "100": {"tdp": {}}})
        C.save_json(os.path.join(self.cfg, "lessons.json"), {"games": {"200": {"mako": {}}}, "classes": {"ue5": {"mako": {"games": {"200": 1}}}}})
        self.write(os.path.join(self.cfg, "mode_200"), "1")
        self.write(os.path.join(self.cfg, "fast_100"), "1")
        H.save_game("200", {"enabled": False, "files": [], "name": "Removed Game"})

    def scan(self, **kw):
        r = CL.scan(budget=30, **kw)
        return r, {it["id"]: it for it in r["items"]}


class TestScan(Base):
    def test_classification(self):
        r, items = self.scan()
        self.assertIsNone(r["error"])
        got = {(it["kind"], os.path.basename(it["path"]) if it["kind"] not in ("autofps_files", "autofps_data")
                else str(it["appid"])) for it in items.values()}
        self.assertEqual(got, {
            ("autofps_files", "300"),
            ("shadercache", "200"), ("shadercache", str(SC_GONE)),
            ("game_dir", "Removed Game"), ("game_dir", "SM2"),
            ("prefix", "200"),
            ("autofps_data", "200"),
        })

    def test_flags_names_sizes(self):
        _r, items = self.scan()
        by = {(it["kind"], it["appid"]): it for it in items.values()}
        self.assertTrue(by[("shadercache", 200)]["safe"])
        self.assertFalse(by[("prefix", 200)]["safe"])
        self.assertIn("сейви", by[("prefix", 200)]["note"])
        gd = next(it for it in items.values() if it["kind"] == "game_dir" and it["path"].endswith("Removed Game"))
        self.assertFalse(gd["safe"])
        self.assertIn("моди", gd["note"])
        self.assertGreaterEqual(by[("shadercache", 200)]["size"], 5000)
        self.assertFalse(by[("shadercache", 200)]["pending"])
        self.assertEqual(by[("prefix", 200)]["name"], "Removed Game")      # назва з запису AutoFPS
        self.assertEqual(by[("shadercache", SC_GONE)]["name"], f"AppID {SC_GONE}")
        self.assertTrue(by[("autofps_data", 200)]["safe"])
        # наші файли в теці SM2 — усередині пункту «тека без гри»: без подвійного рахунку
        sm2 = by[("autofps_files", 300)]
        self.assertEqual(sm2["name"], "Space Marine 2")
        self.assertEqual(sm2["within"], f"game_dir:{self.sm2}")
        self.assertGreaterEqual(sm2["size"], 4000)

    def test_no_vdf_no_items(self):
        os.remove(self.p("libraryfolders.vdf"))
        r, items = self.scan()
        self.assertEqual(items, {})
        self.assertIn("libraryfolders.vdf", r["error"])

    def test_unknown_shortcuts_skip_shortcut_ids(self):
        os.remove(os.path.join(self.steam, "userdata", "1", "config", "shortcuts.vdf"))
        _r, items = self.scan()
        self.assertFalse(any(it["appid"] >= 2 ** 31 for it in items.values()))

    def test_tmp_manifest_counts_as_installed_and_blocks_dirs(self):
        self.write(self.p("appmanifest_200.acf.123.tmp"), "")
        _r, items = self.scan()
        self.assertFalse(any(it["appid"] == 200 for it in items.values()))
        self.assertFalse(any(it["kind"] == "game_dir" for it in items.values()))   # теку гри не знаємо

    def test_running_game_not_offered(self):
        _r, items = self.scan(running="200")
        self.assertFalse(any(it["appid"] == 200 for it in items.values()))

    def test_nexus_game_dir_not_offered(self):
        with open(NX.STATE, "w", encoding="utf-8") as f:
            json.dump({"games": [{"id": "a" * 16, "path": self.p("common", "Removed Game")}]}, f)
        _r, items = self.scan()
        self.assertFalse(any(it["path"].endswith("Removed Game") for it in items.values()))

    def test_symlinks_not_offered(self):
        if not can_symlink(self.tmp):
            self.skipTest("немає прав на симлінки")
        outside = os.path.join(self.tmp, "outside")
        self.write(os.path.join(outside, "keep.txt"), "keep")
        os.symlink(outside, self.p("compatdata", "201"))
        os.symlink(outside, self.p("common", "Linked"))
        _r, items = self.scan()
        self.assertFalse(any(it["path"].endswith(("201", "Linked")) for it in items.values()))

    def test_hlx_record_of_removed_shortcut_without_folder(self):
        # гра Nexus: ярлик видалено, теки гри немає, запис «увімкнено» з файлами — запис можна прибрати
        H.save_game(str(SC_GONE), {"enabled": True, "install": os.path.join(self.tmp, "nexus", "Gone"),
                                   "files": [{"rel": "dxgi.dll", "own": True}]})
        # а запис гри, чия тека є й наші файли в ній, — ні (спершу autofps_files)
        _r, items = self.scan()
        self.assertIn(f"autofps_data:{SC_GONE}", items)
        r = CL.delete([f"autofps_data:{SC_GONE}"], log=lambda *a: None)
        self.assertTrue(r["ok"], r["errors"])
        self.assertFalse(os.path.exists(H.game_file(str(SC_GONE))))
        self.assertTrue(os.path.exists(H.game_file("300")))
        self.assertNotIn("autofps_data:300", items)

    def test_removable_disk_absent(self):
        n = os.path.normpath
        present = {n("/run/media"), n("/run/media/deck"), n("/run/media/deck/SDCard"), n("/run/media/deck/SDCard/Games")}
        with mock.patch.object(CL.os.path, "exists", side_effect=lambda p: n(p) in present):
            self.assertFalse(CL._removable_absent("/run/media/deck/SDCard/Games/Xodus Nexus/Indiana"))   # диск є
            self.assertTrue(CL._removable_absent("/run/media/deck/Other/steamapps/common/X"))           # диска немає
            self.assertTrue(CL._removable_absent("/run/media/SDCard/Games/X"))
            self.assertFalse(CL._removable_absent("/home/deck/x"))

    def test_hint_in_doctor(self):
        with mock.patch.object(CL, "leftovers_total", return_value=600 * 2 ** 20):
            it = doctor._check_leftovers()
        self.assertEqual(it["level"], "warn")
        self.assertIn("Прибирання", it["detail"])
        self.assertIsNone(it["fix"])                                   # без автоматичного видалення
        with mock.patch.object(CL, "leftovers_total", return_value=100 * 2 ** 20):
            self.assertIsNone(doctor._check_leftovers())
        self.assertGreater(CL.leftovers_total(budget=30), 0)
        self.assertTrue(os.path.isdir(self.p("shadercache", "200")))   # підказка нічого не видаляє


class TestDelete(Base):
    def test_delete_safe_selection(self):
        _r, items = self.scan()
        safe = [i for i, it in items.items() if it["safe"]]
        r = CL.delete(safe, log=lambda *a: None)
        self.assertTrue(r["ok"], r["errors"])
        self.assertGreater(r["freed"], 5000)
        self.assertFalse(os.path.exists(self.p("shadercache", "200")))
        self.assertFalse(os.path.exists(self.p("shadercache", str(SC_GONE))))
        self.assertFalse(os.path.exists(os.path.join(self.sm2, "bin", "dxgi.dll")))
        # небезпечне не вибрано — лишилось; встановлене, інструменти, SD-гра — не чіпали
        for keep in (("compatdata", "200", "pfx", "drive_c", "users", "steamuser", "save.sav"),
                     ("common", "Removed Game", "mods", "mod.pak"), ("common", "Installed Game", "game.exe"),
                     ("compatdata", "100"), ("shadercache", "100"), ("compatdata", "1493710"),
                     ("compatdata", "700"), ("shadercache", "700"), ("compatdata", "0"), ("compatdata", str(SC_KEEP))):
            self.assertTrue(os.path.exists(self.p(*keep)), keep)
        self.assertTrue(os.path.exists(os.path.join(self.sm2, "saves", "slot.sav")))
        # записи AutoFPS: про 200 — геть, про 100 — на місці; класові уроки лишаються
        tune = C.load_json(os.path.join(self.cfg, "tune.json"), {})
        self.assertEqual(list(tune), ["100:legion_go_s"])
        self.assertEqual(list(C.load_json(os.path.join(self.cfg, "games.json"), {})), ["100"])
        ls = C.load_json(os.path.join(self.cfg, "lessons.json"), {})
        self.assertEqual(ls["games"], {})
        self.assertIn("200", ls["classes"]["ue5"]["mako"]["games"])
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "mode_200")))
        self.assertTrue(os.path.exists(os.path.join(self.cfg, "fast_100")))
        self.assertFalse(os.path.exists(H.game_file("200")))
        self.assertFalse(H.load_game("300")["enabled"])
        self.assertEqual(r["data_appids"], ["200"])
        # видалене зникло з результату сканування
        self.assertFalse(set(safe) & {it["id"] for it in CL.snapshot()["items"]})

    def test_delete_risky_when_selected(self):
        _r, items = self.scan()
        ids = [i for i, it in items.items() if it["kind"] in ("prefix", "game_dir")]
        r = CL.delete(ids, log=lambda *a: None)
        self.assertTrue(r["ok"], r["errors"])
        self.assertFalse(os.path.exists(self.p("compatdata", "200")))
        self.assertFalse(os.path.exists(self.p("common", "Removed Game")))
        self.assertTrue(os.path.isdir(self.p("compatdata")))                # саму теку бібліотеки — ні
        self.assertTrue(os.path.isdir(self.p("common", "Installed Game")))

    def test_recheck_reinstalled(self):
        _r, items = self.scan()
        self.manifest(200, "Removed Game", "Removed Game")                  # гру встановили між скан. і видал.
        r = CL.delete([f"shadercache:{self.p('shadercache', '200')}", f"prefix:{self.p('compatdata', '200')}",
                       f"game_dir:{self.p('common', 'Removed Game')}", "autofps_data:200"], log=lambda *a: None)
        self.assertFalse(r["ok"])
        self.assertEqual(r["deleted"], [])
        self.assertTrue(os.path.exists(self.p("shadercache", "200")))
        self.assertTrue(os.path.exists(self.p("compatdata", "200")))
        self.assertTrue(os.path.exists(self.p("common", "Removed Game")))
        self.assertIn("200:legion_go_s", C.load_json(os.path.join(self.cfg, "tune.json"), {}))

    def test_only_ids_from_last_scan(self):
        self.scan()
        r = CL.delete([f"prefix:{self.p('compatdata', '100')}", "prefix:/", "autofps_data:100"], log=lambda *a: None)
        self.assertEqual(r["deleted"], [])
        self.assertEqual(len(r["errors"]), 3)
        self.assertTrue(os.path.exists(self.p("compatdata", "100")))

    def test_forged_paths_refused(self):
        _r, items = self.scan()
        sid = f"shadercache:{self.p('shadercache', '200')}"
        outside = os.path.join(self.tmp, "outside")
        self.write(os.path.join(outside, "keep.txt"), "keep")
        for bad in (self.lib, self.p("shadercache"), outside, self.p("shadercache", "200", ".."),
                    self.p("common", "Installed Game"), os.path.join(self.sd, "steamapps", "shadercache", "200")):
            CL._LAST["items"][sid] = dict(items[sid], path=bad)
            r = CL.delete([sid], log=lambda *a: None)
            self.assertEqual(r["deleted"], [], bad)
        # бібліотека, якої не змонтовано
        CL._LAST["items"][sid] = dict(items[sid], lib=os.path.normpath(os.path.join(self.sd, "steamapps")))
        self.assertEqual(CL.delete([sid], log=lambda *a: None)["deleted"], [])
        # інсталяція / інструмент під виглядом префікса
        pid = f"prefix:{self.p('compatdata', '200')}"
        for a in ("100", "1493710", "0", "700", str(SC_KEEP)):
            CL._LAST["items"][pid] = dict(items[pid], appid=int(a), path=self.p("compatdata", a))
            self.assertEqual(CL.delete([pid], log=lambda *a: None)["deleted"], [], a)
        for keep in (self.lib, outside, self.p("common", "Installed Game"), self.p("compatdata", "100"),
                     self.p("compatdata", "1493710"), self.p("compatdata", "0"), self.p("compatdata", "700"),
                     self.p("shadercache", "200")):
            self.assertTrue(os.path.exists(keep), keep)

    def test_symlink_item_refused_target_intact(self):
        if not can_symlink(self.tmp):
            self.skipTest("немає прав на симлінки")
        outside = os.path.join(self.tmp, "outside")
        self.write(os.path.join(outside, "keep.txt"), "keep")
        _r, items = self.scan()
        link = self.p("compatdata", "201")
        os.symlink(outside, link)
        pid = f"prefix:{self.p('compatdata', '200')}"
        CL._LAST["items"][pid] = dict(items[pid], appid=201, path=link)
        r = CL.delete([pid], log=lambda *a: None)
        self.assertEqual(r["deleted"], [])
        self.assertTrue(os.path.exists(os.path.join(outside, "keep.txt")))
        # симлінк усередині теки, що видаляється: видаляється посилання, а не ціль
        os.symlink(outside, self.p("common", "Removed Game", "link"))
        gid = f"game_dir:{self.p('common', 'Removed Game')}"
        r = CL.delete([gid], log=lambda *a: None)
        self.assertEqual(r["deleted"], [gid])
        self.assertTrue(os.path.exists(os.path.join(outside, "keep.txt")))

    def test_game_running_blocks(self):
        _r, items = self.scan()
        r = CL.delete(list(items), game_running=True, log=lambda *a: None)
        self.assertFalse(r["ok"])
        self.assertEqual(r["deleted"], [])
        self.assertTrue(os.path.exists(self.p("shadercache", "200")))

    def test_busy_path_refused(self):
        _r, items = self.scan()
        sid = f"shadercache:{self.p('shadercache', '200')}"
        with mock.patch.object(CL, "_busy", return_value=True):
            r = CL.delete([sid], log=lambda *a: None)
        self.assertEqual(r["deleted"], [])
        self.assertTrue(os.path.exists(self.p("shadercache", "200")))

    def test_main_callable_drops_games_in_memory(self):
        self.scan()
        p = main.Plugin.__new__(main.Plugin)
        p.appid = None
        p.games = {"200": {"tdp": {}}, "100": {"tdp": {}}}
        p._detect_game = lambda: None
        with mock.patch.object(main, "GAMES_FILE", os.path.join(self.cfg, "games.json")):
            r = asyncio.run(p.cleanup_delete(["autofps_data:200"]))
            self.assertTrue(r["ok"], r["errors"])
            self.assertEqual(list(p.games), ["100"])
            self.assertEqual(list(C.load_json(os.path.join(self.cfg, "games.json"), {})), ["100"])
            r = asyncio.run(p.cleanup_delete([f"prefix:{self.p('compatdata', '200')}"], 12345))
            self.assertEqual(r["deleted"], [])                           # фронтенд бачить запущену гру
            self.assertTrue(os.path.exists(self.p("compatdata", "200")))


if __name__ == "__main__":
    unittest.main()
