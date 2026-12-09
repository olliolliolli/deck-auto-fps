#!/usr/bin/env python3
"""Звук без root: буфер PulseAudio для окремої гри (тріск у Proton-іграх, напр. Stellar Blade при
стрільбі) і правило WirePlumber «динаміки не засинають» (клацання на початку звуку після тиші).

Обидва — загальновідомі способи для PipeWire; для конкретних ігор/пристрою підтверджень мало, тому
все вмикається вручну і так само прибирається (крім ігор зі списку KNOWN)."""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autofps_common as C  # noqa: E402

# ігри з відомим тріском — буфер за замовчуванням (мс); гравець може змінити або вимкнути (0)
KNOWN = {"3489700": 60}          # Stellar Blade: тріск при стрільбі / багатьох звуках
CHOICES = [0, 30, 50, 60, 90]
RULE_NAME = "60-autofps-speakers-awake.conf"
RULE = """# AutoFPS: динаміки не засинають у тиші (клацання на початку звуку). Прибрати — у меню AutoFPS.
monitor.alsa.rules = [
  {
    matches = [
      {
        node.name = "~alsa_output.pci-.*"
        alsa.components = "~HDA:10ec.*"
      }
    ]
    actions = {
      update-props = {
        session.suspend-timeout-seconds = 0
      }
    }
  }
]
"""


def _dir():
    return os.path.join(C.CFG_DIR, "audio")


def rule_path():
    return os.path.join(C.HOME, ".config", "wireplumber", "wireplumber.conf.d", RULE_NAME)


def latency(appid):
    """Буфер для гри в мс (0 — не чіпаємо); None — не задано, тоді KNOWN."""
    p = os.path.join(_dir(), str(appid))
    try:
        with open(p) as f:
            v = f.read().strip()
        return int(v) if v.isdigit() else None
    except OSError:
        return None


def effective(appid):
    v = latency(appid)
    return KNOWN.get(str(appid), 0) if v is None else v


def set_latency(appid, ms):
    ms = max(0, min(500, int(ms)))
    os.makedirs(_dir(), exist_ok=True)
    with open(os.path.join(_dir(), str(appid)), "w") as f:
        f.write(str(ms))
    return effective(appid)


def _env():
    env = {k: v for k, v in os.environ.items() if k not in ("LD_LIBRARY_PATH", "LD_PRELOAD")}
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{os.getuid()}/bus")
    return env


def _restart(units):
    r = subprocess.run(["systemctl", "--user", "restart", *units], env=_env(),
                       capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:200] or "systemctl --user не спрацював")


def speakers_awake():
    return os.path.isfile(rule_path())


def set_speakers_awake(on):
    p = rule_path()
    if on:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(RULE)
    elif os.path.exists(p):
        os.remove(p)
    _restart(["wireplumber"])            # правило діє після перезапуску менеджера сесії
    return speakers_awake()


def restart_audio():
    """Звук спотворений / зник (напр. після сну): перезапуск PipeWire для користувача."""
    _restart(["pipewire", "pipewire-pulse", "wireplumber", "filter-chain"])
    return True


def main():
    # обгортка гри: друкує буфер у мс (порожньо — не чіпати)
    if len(sys.argv) >= 3 and sys.argv[1] == "latency":
        ms = effective(sys.argv[2])
        print(ms if ms else "")


if __name__ == "__main__":
    main()
