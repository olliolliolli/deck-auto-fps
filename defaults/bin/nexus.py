#!/usr/bin/env python3
"""Xbox / PC Game Pass на SteamOS через Nexus Launcher (github.com/domsvoboda/nexus-launcher, MIT).

AutoFPS лише встановлює AppImage з GitHub-релізу (sha256 + sha512), без root, і розпізнає ігри,
які Nexus сам додає в Steam (ярлик `/bin/sh … xodus-nexus/shortcuts/launch-game <id>`).
Ігри, префікси, сейви, акаунт і гаманець — справа Nexus; AutoFPS їх не чіпає.

  nexus.py info <gameId>   — для обгортки: INSTALL=… COMPAT=… AC=0|1 (порожньо — не готова)
"""
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autofps_common as C  # noqa: E402

REPO = "domsvoboda/nexus-launcher"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
ASSET_RE = re.compile(r"^(?:Nexus-Launcher|Xodus-Nexus)-(\d+\.\d+\.\d+)-x86_64\.AppImage$")
APP_DIR = os.path.join(C.HOME, ".local", "opt", "xodus-nexus")
APP = os.path.join(APP_DIR, "Nexus-Launcher.AppImage")
STATE = os.path.join(C.HOME, ".config", "xodus-nexus", "launcher-state.json")
OWN = os.path.join(C.CFG_DIR, "nexus.json")             # що встановив AutoFPS (версія, sha)
GAME_ID_RE = re.compile(r"xodus-nexus/shortcuts/launch-game\"?\s+\"?([a-f0-9]{16})\b")


def running():
    import optiscaler as O
    try:
        r = subprocess.run(["pgrep", "-f", r"xodus-nexus\.bin"], capture_output=True, text=True, env=O._env(), timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def latest():
    import optiscaler as O
    rel = json.loads(O.http_get(API, timeout=20))
    if rel.get("draft") or rel.get("prerelease"):
        raise RuntimeError("немає стабільного релізу Nexus")
    a = next((x for x in rel.get("assets", []) if ASSET_RE.match(x.get("name", ""))), None)
    if not a:
        raise RuntimeError("у релізі Nexus немає AppImage")
    s = next((x for x in rel.get("assets", []) if x.get("name") == a["name"] + ".sha512sum"), None)
    d = str(a.get("digest") or "")
    return {"version": ASSET_RE.match(a["name"]).group(1), "url": a["browser_download_url"],
            "sha256": d.split(":", 1)[1] if d.startswith("sha256:") else "",
            "sha512_url": s["browser_download_url"] if s else "", "size": int(a.get("size") or 0),
            "page": rel.get("html_url", "")}


def install(log=print):
    """Завантажити й поставити (або оновити) AppImage. Nexus оновлює себе й сам — це для першого разу."""
    if running():
        raise RuntimeError("Nexus зараз відкритий — закрий його й спробуй ще раз")
    lat = latest()
    if not lat["sha256"] and not lat["sha512_url"]:
        raise RuntimeError("GitHub не дав контрольну суму — не встановлюю")
    import optiscaler as O
    want512 = O.http_get(lat["sha512_url"], timeout=20).split()[0].lower() if lat["sha512_url"] else ""
    os.makedirs(APP_DIR, 0o755, exist_ok=True)
    for old in glob.glob(os.path.join(APP_DIR, ".autofps-dl-*")):
        try:
            os.remove(old)                     # недокачане з минулого разу
        except OSError:
            pass
    fd, tmp = tempfile.mkstemp(dir=APP_DIR, prefix=".autofps-dl-")
    os.close(fd)
    h256, h512 = hashlib.sha256(), hashlib.sha512()
    try:
        O.http_get(lat["url"], dest=tmp, timeout=900)
        with open(tmp, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h256.update(chunk)
                h512.update(chunk)
        if (lat["sha256"] and h256.hexdigest() != lat["sha256"]) or (want512 and h512.hexdigest() != want512):
            raise RuntimeError("контрольна сума не збіглася — файл пошкоджено")
        os.chmod(tmp, 0o755)                   # без запису для групи / інших — інакше self-updater відмовить
        os.replace(tmp, APP)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    C.save_json(OWN, {"version": lat["version"], "sha256": h256.hexdigest(), "t": int(time.time())})
    log(f"Nexus {lat['version']} встановлено: {APP}")
    return {"version": lat["version"], "path": APP}


def remove(log=print):
    """Прибрати лише програму. Ігри, префікси (сейви), налаштування й акаунт лишаються."""
    if running():
        raise RuntimeError("Nexus зараз відкритий — закрий його")
    if not os.path.isfile(OWN):
        raise RuntimeError("Nexus ставив не AutoFPS — прибери його так само, як ставив")
    for p in (APP, OWN):
        try:
            os.remove(p)
        except OSError:
            pass
    log("Nexus прибрано (ігри й сейви лишились)")


def _state(launch=None):
    """launcher-state.json; launch — шлях …/<профіль>/shortcuts/launch-game з ярлика гри."""
    if launch:
        p = os.path.join(os.path.dirname(os.path.dirname(launch)), "launcher-state.json")
        if os.path.isfile(p):
            return C.load_json(p, {}) or {}
    return C.load_json(STATE, {}) or {}


def game(gid, launch=None):
    """Встановлена гра Nexus: {install, exe, compat, anticheat, name} або None."""
    st = _state(launch)
    g = next((x for x in st.get("games", []) if isinstance(x, dict) and x.get("id") == gid), None)
    if not g or g.get("installState", "ready") != "ready" or g.get("updateIncomplete"):
        return None
    root = (st.get("settings") or {}).get("runtimeRoot") or os.path.join(C.HOME, ".local", "share", "xodus-nexus", "runtimes")
    base = os.path.dirname(os.path.normpath(root))
    compat = None
    for c in (os.path.join(base, "compatdata", gid), os.path.join(base, "runtime-prefixes", gid)):
        if os.path.isdir(os.path.join(c, "pfx")):
            compat = c
            break
    path = g.get("path") or ""
    return {"install": path if os.path.isdir(path) else "", "exe": str(g.get("executable") or "").replace("\\", "/"),
            "compat": compat, "anticheat": bool(g.get("antiCheat")), "name": g.get("name") or g.get("title") or gid}


DEFAULT_ROOT = os.path.join(C.HOME, "Games", "Xodus Nexus")
BAD_FS = {"vfat", "msdos", "exfat", "ntfs", "ntfs3", "fuseblk"}     # без symlink / прав — Nexus не запустить гру


def drives():
    """Куди можна ставити ігри: внутрішня пам'ять і змонтовані знімні диски (SD-карта)."""
    import shutil
    out = []

    def free(p):
        try:
            return round(shutil.disk_usage(p).free / 1e9)
        except OSError:
            return None
    out.append({"id": "internal", "label": "Внутрішня", "root": DEFAULT_ROOT, "free_gb": free(C.HOME), "ok": True})
    try:
        with open("/proc/mounts") as f:
            lines = f.readlines()
    except OSError:
        lines = []
    seen = set()
    for ln in lines:
        parts = ln.split()
        if len(parts) < 3:
            continue
        dev, mnt, fs = parts[0], parts[1].replace("\\040", " "), parts[2]
        if not mnt.startswith("/run/media/") or mnt in seen or not os.access(mnt, os.W_OK):
            continue
        seen.add(mnt)
        out.append({"id": mnt, "label": "SD-карта" if "mmcblk" in dev else os.path.basename(mnt),
                    "root": os.path.join(mnt, "Games", "Xodus Nexus"), "free_gb": free(mnt),
                    "ok": fs not in BAD_FS, "fs": fs})
    return out


def install_root():
    return ((_state().get("settings") or {}).get("installRoot")) or DEFAULT_ROOT


def set_install_root(drive_id):
    """Куди Nexus за замовчуванням ставить нові ігри (поле «Install location» на сторінці гри)."""
    if running():
        raise RuntimeError("закрий Nexus — інакше він перезапише свої налаштування")
    if not os.path.isfile(STATE):
        raise RuntimeError("спершу один раз відкрий Nexus (він створить свої налаштування)")
    d = next((x for x in drives() if x["id"] == drive_id), None)
    if not d:
        raise RuntimeError("диск не знайдено (SD-карту вставлено?)")
    if not d["ok"]:
        raise RuntimeError(f"файлова система {d.get('fs')} не підходить для ігор Nexus — потрібна ext4 / btrfs")
    os.makedirs(d["root"], exist_ok=True)
    with open(STATE, encoding="utf-8") as f:
        st = json.load(f)
    st.setdefault("settings", {})["installRoot"] = d["root"]
    tmp = STATE + ".autofps.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)     # як у Nexus — лише для власника
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE)
    return d["root"]


def status():
    own = C.load_json(OWN, {}) or {}
    st = _state()
    games = [g for g in st.get("games", []) if isinstance(g, dict) and g.get("installState", "ready") == "ready"]
    return {"installed": os.path.isfile(APP), "path": APP, "version": own.get("version"), "ours": bool(own),
            "install_root": install_root(), "drives": drives(),
            "configured": os.path.isfile(STATE), "games": len(games), "running": running()}


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "info":
        launch = sys.argv[3] if len(sys.argv) > 3 else None
        g = game(sys.argv[2], launch) if re.fullmatch(r"[a-f0-9]{16}", sys.argv[2]) else None
        if g and g["install"]:
            print(f"INSTALL={g['install']}")
            print(f"COMPAT={g['compat'] or ''}")
            print(f"AC={1 if g['anticheat'] else 0}")
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
