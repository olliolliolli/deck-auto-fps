"""Звідки береться споживання: лише читання sysfs / procfs, без root і без стану.

SoC (APU) — amdgpu gpu_metrics v2.x: socket, ядра CPU, решта SoC, графіка (мВт).
Уся система — BAT0 power_now (лише від батареї). Різниця — екран, пам'ять, втрати VRM, SSD, Wi-Fi.
Частка MAKO в роботі GPU — з /proc/<pid>/fdinfo (drm-engine-*), як у nvtop / gputop."""
import glob
import os
import struct
import time


def _first(pattern):
    for p in sorted(glob.glob(pattern)):
        return p
    return None


def parse_gpu_metrics(b):
    """gpu_metrics v2.1+ (APU: Z1 / 780M, Steam Deck) → dict у ватах; None — інший формат."""
    if not b or len(b) < 112:
        return None
    size, fmt, rev = struct.unpack_from("<HBB", b, 0)
    if fmt != 2 or rev < 1:
        return None

    def w(off):
        v = struct.unpack_from("<H", b, off)[0]
        return None if v == 0xFFFF else v / 1000.0
    cores = [v for v in struct.unpack_from("<8H", b, 48) if v != 0xFFFF]
    act = struct.unpack_from("<H", b, 28)[0]
    return {
        "socket_w": w(40),
        "cpu_w": round(sum(cores) / 1000.0, 2) if cores else w(42),
        "soc_w": w(44),
        "gfx_w": w(46),
        "gfx_busy": None if act == 0xFFFF else act / 100.0,
        "throttle": struct.unpack_from("<I", b, 108)[0],
    }


def gpu_metrics(path=None):
    path = path or _first("/sys/class/drm/card*/device/gpu_metrics")
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            return parse_gpu_metrics(f.read())
    except OSError:
        return None


def throttle_kind(bits):
    """Біти throttle_status SMU 13.0.4 (припущення з драйвера): 0–3 — обмеження потужності,
    4–7 — температура. Повертає 'power' / 'hot' / None."""
    if not bits:
        return None
    if bits & 0x670:                 # THM_CORE/GFX/SOC (4–6), PROCHOT (9–10)
        return "hot"
    if bits & 0x198F:                # SPL / FPPT / SPPT / SPPT_APU (0–3), TDC (7–8), EDC (11–12)
        return "power"
    return None


def soc_power():
    """Потужність усього APU (згладжена драйвером), Вт."""
    for d in glob.glob("/sys/class/hwmon/hwmon*"):
        try:
            with open(os.path.join(d, "name")) as f:
                if f.read().strip() != "amdgpu":
                    continue
            with open(os.path.join(d, "power1_average")) as f:
                return int(f.read()) / 1e6
        except (OSError, ValueError):
            continue
    return None


def backlight_pct():
    d = _first("/sys/class/backlight/*")
    if not d:
        return None
    try:
        with open(os.path.join(d, "brightness")) as f:
            cur = int(f.read())
        with open(os.path.join(d, "max_brightness")) as f:
            mx = int(f.read())
        return round(cur * 100.0 / mx, 1) if mx else None
    except (OSError, ValueError):
        return None


def find_pids(comm):
    out = []
    for d in glob.glob("/proc/[0-9]*"):
        try:
            with open(os.path.join(d, "comm")) as f:
                if f.read().strip() == comm:
                    out.append(int(os.path.basename(d)))
        except (OSError, ValueError):
            continue
    return out


def drm_fds(pid):
    """fd процесу, що ведуть на /dev/dri/renderD* (у гри їх ~6 з ~2000 — шукати раз і кешувати)."""
    out = []
    base = f"/proc/{pid}/fd"
    try:
        names = os.listdir(base)
    except OSError:
        return out
    for n in names:
        try:
            if os.readlink(os.path.join(base, n)).startswith("/dev/dri/render"):
                out.append(n)
        except OSError:
            continue
    return out


def parse_fdinfo(texts):
    """Сума drm-engine-gfx/compute (нс) по унікальних drm-client-id."""
    seen, total = set(), 0
    for t in texts:
        cid, ns = None, 0
        for ln in t.splitlines():
            if ln.startswith("drm-client-id:"):
                cid = ln.split(":", 1)[1].strip()
            elif ln.startswith("drm-engine-gfx:") or ln.startswith("drm-engine-compute:"):
                try:
                    ns += int(ln.split(":", 1)[1].split()[0])
                except (ValueError, IndexError):
                    pass
        if cid is None or cid in seen:
            continue
        seen.add(cid)
        total += ns
    return total


def drm_engine_ns(pid, fds):
    texts = []
    for n in fds:
        try:
            with open(f"/proc/{pid}/fdinfo/{n}") as f:
                texts.append(f.read())
        except OSError:
            continue
    return parse_fdinfo(texts) if texts else None


def _ppid_map():
    kids = {}
    for st in glob.glob("/proc/[0-9]*/stat"):
        try:
            with open(st) as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
            kids.setdefault(ppid, []).append(int(st.split("/")[2]))
        except (OSError, ValueError, IndexError):
            continue
    return kids


def descendants(root, kids=None):
    kids = _ppid_map() if kids is None else kids
    out, todo = [], [root]
    while todo:
        for c in kids.get(todo.pop(), []):
            out.append(c)
            todo.append(c)
    return out


def comm(pid):
    try:
        with open(f"/proc/{pid}/comm") as f:
            return f.read().strip()
    except OSError:
        return ""


class MakoShare:
    """Частка MAKO (mako-fg-host) у роботі GPU разом з грою: Δнс MAKO / Δнс (гра + MAKO)."""

    FD_TTL = 300

    def __init__(self):
        self.prev = None
        self.fds = {}

    def _fds(self, pid, now):
        c = self.fds.get(pid)
        if not c or now - c[0] > self.FD_TTL:
            c = (now, drm_fds(pid))
            self.fds[pid] = c
        return c[1]

    def sample(self, root_pid, now=None, tree=None):
        """root_pid — процес обгортки AutoFPS: гра (через pressure-vessel) і mako-fg-host — його нащадки."""
        now = now or time.time()
        tree = descendants(root_pid) if tree is None and root_pid else (tree or [])
        mako = [p for p in tree if comm(p) == "mako-fg-host"]
        if not mako:
            self.prev = None
            return None
        self.fds = {p: c for p, c in self.fds.items() if p in tree}      # мертві pid — геть
        g = sum(drm_engine_ns(p, self._fds(p, now)) or 0 for p in tree if p not in mako)
        m = sum(drm_engine_ns(p, self._fds(p, now)) or 0 for p in mako)
        if not g:
            return None
        prev, self.prev = self.prev, (g, m)
        if not prev:
            return None
        dg, dm = g - prev[0], m - prev[1]
        if dg < 0 or dm < 0 or dg + dm <= 0:
            return None
        return dm / float(dg + dm)


def pd_contract():
    """Узгоджена потужність USB-PD (Вт) з ucsi-source-psy (hwmon in0_max × curr1_max)."""
    best = None
    for d in glob.glob("/sys/class/power_supply/ucsi-source-psy-*"):
        try:
            with open(os.path.join(d, "online")) as f:
                if f.read().strip() != "1":
                    continue
            with open(os.path.join(d, "voltage_max")) as f:
                v = int(f.read()) / 1e6
            with open(os.path.join(d, "current_max")) as f:
                a = int(f.read()) / 1e6
        except (OSError, ValueError):
            continue
        if v and a:
            best = max(best or 0, round(v * a, 1))
    return best


def battery_full_wh():
    for d in glob.glob("/sys/class/power_supply/BAT*"):
        for name in ("energy_full", "energy_full_design"):
            try:
                with open(os.path.join(d, name)) as f:
                    v = int(f.read()) / 1e6
                if v > 1:
                    return v
            except (OSError, ValueError):
                continue
    return None


def snapshot(bat_w=None, discharging=False):
    """Один зразок: усе в ватах; rest_w — лише від батареї (system − socket)."""
    gm = gpu_metrics() or {}
    soc = soc_power() or gm.get("socket_w")
    out = {"soc": soc, "gfx": gm.get("gfx_w"), "cpu": gm.get("cpu_w"), "misc": gm.get("soc_w"),
           "throttle": throttle_kind(gm.get("throttle")), "br": backlight_pct(),
           "sys": bat_w if discharging else None}
    out["rest"] = round(bat_w - soc, 2) if discharging and bat_w and soc else None
    return out
