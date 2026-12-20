"""0.88: надійність HLX FSR 4 Lite (ідеї HelixSR-Decky): докачка, перевірка архіву, read-only, обрив."""
import hashlib
import io
import logging
import os
import shutil
import stat
import sys
import tempfile
import time
import types
import unittest
import zipfile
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
import hlx  # noqa: E402
import fsr_common as F  # noqa: E402

POSIX = os.name == "posix"
sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731


class FakeCurl:
    """Підміна curl -C -: віддає дані шматками, записує, з якого байта просили продовжити."""

    def __init__(self, data, chunks):
        self.data, self.chunks, self.starts = data, list(chunks), []

    def __call__(self, url, part, timeout):
        have = os.path.getsize(part) if os.path.exists(part) else 0
        self.starts.append(have)
        n, rc = self.chunks.pop(0) if self.chunks else (len(self.data), 0)
        with open(part, "ab") as f:
            f.write(self.data[have:have + n])
        return rc, "" if rc == 0 else "Connection reset"


class DownloadResume(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dest = os.path.join(self.tmp, "a.zip")
        self.data = os.urandom(10000)
        self.log = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def get(self, curl, size=None, digest=None, tries=3):
        with mock.patch.object(F, "_curl_resume", curl):
            return F.download_verified("u", self.dest, len(self.data) if size is None else size,
                                       digest or sha(self.data), log=self.log.append, tries=tries)

    def test_resume_after_break(self):
        curl = FakeCurl(self.data, [(4000, 18), (len(self.data), 0)])     # обрив на 4000 Б
        self.get(curl)
        self.assertEqual(curl.starts, [0, 4000])                          # друга спроба — з місця обриву
        with open(self.dest, "rb") as f:
            self.assertEqual(f.read(), self.data)
        self.assertFalse(os.path.exists(self.dest + ".part"))
        self.assertTrue(any("докачую" in m for m in self.log))

    def test_break_keeps_part_for_next_time(self):
        with self.assertRaises(RuntimeError):
            self.get(FakeCurl(self.data, [(3000, 56)]), tries=1)
        self.assertEqual(os.path.getsize(self.dest + ".part"), 3000)
        self.assertFalse(os.path.exists(self.dest))
        curl = FakeCurl(self.data, [])
        self.get(curl)                                                    # наступний запуск плагіна
        self.assertEqual(curl.starts, [3000])

    def test_bad_checksum_discards(self):
        with self.assertRaisesRegex(RuntimeError, "контрольна сума"):
            self.get(FakeCurl(self.data, []), digest="0" * 64)
        self.assertEqual(os.listdir(self.tmp), [])

    def test_oversized_part_restarts(self):
        with open(self.dest + ".part", "wb") as f:
            f.write(b"x" * 20000)
        curl = FakeCurl(self.data, [])
        self.get(curl)
        self.assertEqual(curl.starts, [0])

    def test_no_range_support_restarts(self):
        with open(self.dest + ".part", "wb") as f:
            f.write(self.data[:100])
        curl = FakeCurl(self.data, [(0, 33), (len(self.data), 0)])
        self.get(curl)
        self.assertEqual(curl.starts, [100, 0])

    def test_unknown_size(self):
        self.get(FakeCurl(self.data, []), size=0)
        self.assertTrue(os.path.isfile(self.dest))


def zip_bytes(files, root="HelixSR-9.9.8"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel, data in files:
            z.writestr(f"{root}/{rel}", data)
    return buf.getvalue()


HLX_DLL = b"HLX" * 100 + hlx.MAGIC + b"\0" * 16
GOOD = [(hlx.HLX_REL, HLX_DLL), ("helixsr-scaler/OptiScaler.dll", b"opti" * 10),
        ("helixsr-scaler/OptiScaler.ini", b"[Upscalers]\nDx12Upscaler=auto\n"),
        ("helixsr-scaler/OptiScaler/" + hlx.DLL, HLX_DLL), ("LICENSE", b"MIT"), ("tools/setup.sh", b"rm -rf /")]


class HlxHome(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.orig = (hlx.C.HOME, hlx.C.CFG_DIR, hlx.C.game_facts, hlx.check_latest)
        hlx.C.HOME = self.home
        hlx.C.CFG_DIR = os.path.join(self.home, "cfg")
        hlx.C.game_facts = lambda a: {}

    def tearDown(self):
        hlx.C.HOME, hlx.C.CFG_DIR, hlx.C.game_facts, hlx.check_latest = self.orig
        for r, ds, fs in os.walk(self.tmp):                              # read-only теки з тестів
            for n in ds + fs:
                try:
                    os.chmod(os.path.join(r, n), 0o755)
                except OSError:
                    pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def release(self, data):
        hlx.check_latest = lambda force=False: {"version": "9.9.8", "url": "u", "size": len(data),
                                                "sha256": sha(data), "error": ""}

    def cache_files(self):
        c = os.path.join(self.home, ".cache", "autofps")
        return sorted(os.listdir(c)) if os.path.isdir(c) else []


class HlxDownload(HlxHome):
    def test_full_release_with_break(self):
        data = zip_bytes(GOOD)
        self.release(data)
        curl = FakeCurl(data, [(len(data) // 2, 18)])
        with mock.patch.object(F, "_curl_resume", curl):
            self.assertEqual(hlx.download(lambda m: None, allow_unverified=True), "9.9.8")
        self.assertEqual(curl.starts, [0, len(data) // 2])
        self.assertEqual(hlx.installed_version(), "9.9.8")
        pkg = hlx.package("9.9.8")
        self.assertFalse(os.path.exists(os.path.join(pkg, "tools")))       # лише потрібні файли
        self.assertEqual(self.cache_files(), [])                             # ні архіву, ні .part

    def assert_rejected(self, files, pattern):
        data = zip_bytes(files) if isinstance(files, list) else files
        self.release(data)
        with mock.patch.object(F, "_curl_resume", FakeCurl(data, [])):
            with self.assertRaisesRegex(Exception, pattern):
                hlx.download(lambda m: None, allow_unverified=True)
        self.assertIsNone(hlx.installed_version())
        self.assertFalse(os.path.exists(hlx.package("9.9.8")))
        self.assertFalse(os.path.exists(hlx.package("9.9.8") + ".tmp"))
        self.assertEqual(self.cache_files(), [])

    def test_incomplete_archive(self):
        self.assert_rejected([f for f in GOOD if not f[0].endswith("OptiScaler.dll")], "бракує")

    def test_corrupted_member_crc(self):
        data = bytearray(zip_bytes([(r, b * 50 if r.endswith(".ini") else b) for r, b in GOOD]))
        i = data.find(b"HelixSR-9.9.8/helixsr-scaler/OptiScaler.ini")
        data[i + 80] ^= 0xFF                                                  # біт у стиснутих даних
        self.assert_rejected(bytes(data), "(?i)crc|bad|error|invalid")

    def test_truncated_archive(self):
        self.assert_rejected(zip_bytes(GOOD)[:-200], "(?i)zip")

    def test_zip_slip_and_duplicates(self):
        self.assert_rejected(GOOD + [("helixsr-scaler/../../../evil.dll", b"x")], "небезпечний")
        self.assert_rejected(GOOD + [("helixsr-scaler/optiscaler.dll", b"x")], "двічі")

    def test_old_package_survives_failed_swap(self):
        data = zip_bytes(GOOD)
        self.release(data)
        with mock.patch.object(F, "_curl_resume", FakeCurl(data, [])):
            hlx.download(lambda m: None, allow_unverified=True)
        pkg = hlx.package("9.9.8")
        tmp = pkg + ".tmp2"
        shutil.copytree(pkg, tmp)
        real = os.replace

        def flaky(a, b):
            if a == tmp:
                raise OSError("диск зайнятий")
            return real(a, b)
        with mock.patch.object(hlx.os, "replace", flaky):
            with self.assertRaises(OSError):
                hlx._finish(tmp, "9.9.8", lambda m: None)
        self.assertEqual(hlx.installed_version(), "9.9.8")                  # старий пакет на місці


class HlxGameFiles(HlxHome):
    def setUp(self):
        super().setUp()
        pkg = hlx.package("9.9.9")
        for rel, data in GOOD[:4]:
            p = os.path.join(pkg, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(data)
        self.ffx = b"MZ" + b"".join(hlx.FFX_EXPORTS) + b"orig"
        self.g = os.path.join(self.tmp, "game")
        os.makedirs(os.path.join(self.g, "Bin"))
        for rel, data in (("Bin/game.exe", b"MZ"), ("Bin/" + hlx.DLL, self.ffx)):
            with open(os.path.join(self.g, rel), "wb") as f:
                f.write(data)
        self.dll = os.path.join(self.g, "Bin", hlx.DLL)

    def leftovers(self):
        return [os.path.join(r, n) for r, _, fs in os.walk(self.g) for n in fs if n.endswith(hlx.TMP)]

    @unittest.skipUnless(POSIX, "права 0444/0555 — POSIX (SteamOS)")
    def test_read_only_dll_roundtrip(self):
        os.chmod(self.dll, 0o444)
        hlx.install("7", self.g)
        self.assertTrue(hlx.has_magic(self.dll))
        hlx.remove("7")
        with open(self.dll, "rb") as f:
            self.assertEqual(f.read(), self.ffx)
        self.assertEqual(stat.S_IMODE(os.stat(self.dll).st_mode), 0o444)    # права оригіналу повернуто
        self.assertFalse(os.path.exists(os.path.join(self.g, "Bin", hlx.AMD_COPY)))
        self.assertEqual(self.leftovers(), [])

    @unittest.skipUnless(POSIX, "права 0444/0555 — POSIX (SteamOS)")
    def test_read_only_leftovers_from_crash(self):
        tmpf = self.dll + hlx.TMP
        with open(tmpf, "wb") as f:
            f.write(b"stale")
        os.chmod(tmpf, 0o444)
        b = os.path.join(hlx._backup_dir("7"), "Bin", hlx.DLL)
        os.makedirs(os.path.dirname(b))
        with open(b, "wb") as f:
            f.write(b"old backup")
        os.chmod(b, 0o444)
        hlx.install("7", self.g)                                             # раніше — PermissionError
        hlx.remove("7")
        with open(self.dll, "rb") as f:
            self.assertEqual(f.read(), self.ffx)
        self.assertEqual(self.leftovers(), [])

    @unittest.skipUnless(POSIX and os.geteuid() != 0, "тека 0555 — POSIX, не root")
    def test_read_only_dir_changes_nothing(self):
        os.chmod(os.path.join(self.g, "Bin"), 0o555)
        with self.assertRaises(OSError):
            hlx.install("7", self.g)
        os.chmod(os.path.join(self.g, "Bin"), 0o755)
        self.assertEqual(sorted(os.listdir(os.path.join(self.g, "Bin"))), sorted(["game.exe", hlx.DLL]))
        with open(self.dll, "rb") as f:
            self.assertEqual(f.read(), self.ffx)
        self.assertFalse(hlx.load_game("7").get("enabled"))
        self.assertFalse(os.path.exists(hlx._backup_dir("7")))

    def test_process_killed_mid_install_recovers(self):
        real, n = os.replace, [0]

        def killed(a, b):
            n[0] += str(a).endswith(hlx.TMP)                                 # лише файли гри (не кеш / стан)
            if n[0] == 2:                                                    # друга заміна — процес убито
                raise SystemExit("kill")
            return real(a, b)
        with mock.patch.object(hlx.os, "replace", killed):
            with self.assertRaises(SystemExit):
                hlx.install("7", self.g)
        self.assertTrue(hlx.load_game("7").get("pending"))                  # намір записано до заміни
        stem, method = hlx.ensure("7", log=lambda m: None)                  # наступний запуск гри
        self.assertEqual(method, "hlx-direct")
        self.assertTrue(hlx.has_magic(self.dll))
        with open(os.path.join(self.g, "Bin", hlx.AMD_COPY), "rb") as f:
            self.assertEqual(f.read(), self.ffx)                             # оригінал AMD, не HLX
        self.assertEqual(self.leftovers(), [])
        hlx.remove("7")
        with open(self.dll, "rb") as f:
            self.assertEqual(f.read(), self.ffx)
        self.assertEqual(sorted(os.listdir(os.path.join(self.g, "Bin"))), sorted(["game.exe", hlx.DLL]))

    @unittest.skipUnless(hlx.fcntl is not None, "flock — Linux")
    def test_other_process_holds_lock(self):
        hlx.install("7", self.g)
        os.makedirs(hlx.root(), exist_ok=True)
        fd = os.open(os.path.join(hlx.root(), ".lock"), os.O_RDWR | os.O_CREAT)
        hlx.fcntl.flock(fd, hlx.fcntl.LOCK_EX)                               # меню AutoFPS саме змінює файли
        try:
            t0 = time.monotonic()
            self.assertEqual(hlx.ensure("7", log=lambda m: None, wait=0.4), (None, ""))
            self.assertLess(time.monotonic() - t0, 2)                       # гра не чекає довго
        finally:
            hlx.fcntl.flock(fd, hlx.fcntl.LOCK_UN)
            os.close(fd)
        self.assertEqual(hlx.ensure("7", log=lambda m: None), (None, "hlx-direct"))

    def test_lock_reentrant(self):
        with hlx.LOCK:
            hlx.install("7", self.g)                                         # install → remove → _finish
            hlx.remove("7")
        self.assertEqual(hlx.LOCK.depth, 0)


class RefFramework(unittest.TestCase):
    def test_partial_dll_never_cached(self):
        tmp = tempfile.mkdtemp()
        orig = (F.root_dir, F.http_get)
        F.root_dir = lambda: tmp
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as zz:
            zz.writestr("dinput8.dll", b"REF" * 1000)
        data = z.getvalue()
        F.http_get = lambda url, dest=None, timeout=60: '{"tag_name": "nightly-1", "assets": []}'
        try:
            info = {"tag": "nightly-1", "url": "u", "sha256": sha(data), "size": len(data)}
            with mock.patch.object(F, "_release_asset", return_value=info), \
                    mock.patch.object(F, "_curl_resume", FakeCurl(data, [])), \
                    mock.patch.object(F.shutil, "copyfileobj", side_effect=OSError("обрив")):
                with self.assertRaises(OSError):
                    F.fetch_reframework("nightly", "REFramework.zip", log=lambda m: None)
            cache = os.path.join(tmp, "reframework", "nightly", "unified", "nightly-1")
            self.assertEqual(os.listdir(cache), [])                          # ні dll, ні .tmp, ні архіву
            with mock.patch.object(F, "_release_asset", return_value=info), \
                    mock.patch.object(F, "_curl_resume", FakeCurl(data, [])):
                dll, tag = F.fetch_reframework("nightly", "REFramework.zip", log=lambda m: None)
            with open(dll, "rb") as f:
                self.assertEqual(f.read(), b"REF" * 1000)
        finally:
            F.root_dir, F.http_get = orig
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
