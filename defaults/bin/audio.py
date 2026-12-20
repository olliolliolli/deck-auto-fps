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
import safe_io as S  # noqa: E402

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
        S.atomic_write(p, RULE.encode("utf-8"), respect_ro=False)
    elif os.path.exists(p):
        os.remove(p)
    _restart(["wireplumber"])            # правило діє після перезапуску менеджера сесії
    return speakers_awake()


# ---------------- Гучніші динаміки (Legion Go S, ALC257)
# Кодек не має підсилення понад 0 дБ, а повзунок Steam — кубічна крива (20 % ≈ −42 дБ): 2-ватні
# динаміки на тлі вентилятора «зникають» задовго до 0. Розумний фільтр PipeWire стоїть лише перед
# вбудованими динаміками: зріз <150 Гц (динаміки їх не відтворюють, лише хриплять) + CAPS CompressX2
# з підсиленням і м'якою межею. Навушники / HDMI / BT — напряму, повзунок Steam керує як і раніше.
BOOST_NAME = "60-autofps-speaker-boost.conf"
BOOST_CHOICES = [0, 6, 9, 12]
BOOST_NODE = "autofps-speaker-boost"
CODEC = "HDA:10ec0257"
CAPS = "/usr/lib/ladspa/caps.so"
BOOST_TPL = """# AutoFPS: гучніші вбудовані динаміки (+{db} дБ). Прибрати — у меню AutoFPS (Ще → Звук).
context.modules = [
  {{ name = libpipewire-module-filter-chain
    flags = [ nofail ]
    args = {{
      node.description = "Speaker Boost (AutoFPS)"
      media.name       = "Speaker Boost (AutoFPS)"
      audio.channels = 2
      audio.position = [ FL FR ]
      filter.graph = {{
        nodes = [
          {{ type = builtin name = hpL label = bq_highpass control = {{ "Freq" = 150.0 "Q" = 0.707 }} }}
          {{ type = builtin name = hpR label = bq_highpass control = {{ "Freq" = 150.0 "Q" = 0.707 }} }}
          {{ type = ladspa name = comp plugin = {caps} label = CompressX2
            control = {{ "measure" = 0 "mode" = 1 "threshold" = 0.3 "strength" = 0.6
                        "attack" = 0.1 "release" = 0.3 "gain (dB)" = {db}.0 }} }}
        ]
        links = [
          {{ output = "hpL:Out" input = "comp:in.l" }}
          {{ output = "hpR:Out" input = "comp:in.r" }}
        ]
        inputs  = [ "hpL:In" "hpR:In" ]
        outputs = [ "comp:out.l" "comp:out.r" ]
      }}
      capture.props = {{
        node.name = "{node}"
        media.class = Audio/Sink
        filter.smart = true
        filter.smart.name = "{node}"
        filter.smart.target = {{ node.name = "{sink}" }}
      }}
      playback.props = {{
        node.name = "{node}-out"
        node.passive = true
        node.dont-move = true
      }}
    }}
  }}
]
"""


def boost_path():
    return os.path.join(C.HOME, ".config", "pipewire", "filter-chain.conf.d", BOOST_NAME)


def _pactl_json(*args):
    import json
    r = subprocess.run(["pactl", "-f", "json", *args], env=_env(), capture_output=True, text=True, timeout=5)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "").strip()[:200] or "pactl не спрацював")
    return json.loads(r.stdout or "[]")


def speaker_sink(sinks):
    """Вбудовані динаміки (ALC257, профіль Speaker): назва вузла або None."""
    for s in sinks or []:
        pr = s.get("properties") or {}
        name = s.get("name") or pr.get("node.name") or ""
        if str(pr.get("alsa.components", "")).startswith(CODEC) and "speaker" in name.lower():
            return name
    return None


def boost_config(sink, db):
    return BOOST_TPL.format(db=int(db), caps=CAPS, node=BOOST_NODE, sink=sink)


def boost_db():
    """Поточне підсилення (дБ), 0 — вимкнено."""
    import re
    try:
        with open(boost_path(), encoding="utf-8") as f:
            m = re.search(r'"gain \(dB\)" = (\d+)', f.read())
        return int(m.group(1)) if m else 0
    except OSError:
        return 0


def _foreign_filters():
    """Свій фільтр динаміків від SteamOS (профіль pipewire-hwconfig) — тоді не накладаємо другий."""
    d = "/run/pipewire/filter-chain.conf.d"
    try:
        return [n for n in os.listdir(d) if n.endswith(".conf")]
    except OSError:
        return []


def _boost_live():
    r = subprocess.run(["pactl", "list", "short", "sinks"], env=_env(), capture_output=True, text=True, timeout=5)
    return BOOST_NODE in (r.stdout or "")


def set_speaker_boost(db, sleep=None, wait_s=6.0):
    """Увімкнути (+6/+9/+12 дБ) або вимкнути (0). Перевіряє, що фільтр піднявся; ні — відкат."""
    import time
    sleep = sleep or time.sleep
    db = int(db)
    if db not in BOOST_CHOICES:
        raise ValueError("підсилення: 0, 6, 9 або 12 дБ")
    p = boost_path()
    if not db:
        if os.path.exists(p):
            os.remove(p)
            _restart(["filter-chain"])
        return 0
    sink = speaker_sink(_pactl_json("list", "sinks"))
    if not sink:
        raise RuntimeError("вбудовані динаміки Legion Go S (ALC257) не знайдено — підключено навушники / HDMI?")
    if not os.path.isfile(CAPS):
        raise RuntimeError(f"немає {CAPS} (CAPS LADSPA) — фільтр не запуститься")
    foreign = _foreign_filters()
    if foreign:
        raise RuntimeError("SteamOS уже має свій фільтр динаміків (" + ", ".join(foreign)[:80] + ") — не накладаю другий")
    prev = None
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            prev = f.read()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    S.atomic_write(p, boost_config(sink, db).encode("utf-8"), respect_ro=False)
    live = False
    try:
        _restart(["filter-chain"])
        t = 0.0
        while t < wait_s and not live:
            live = _boost_live()
            if not live:
                sleep(0.5)
                t += 0.5
    except Exception:  # noqa: BLE001
        live = False
    if live:
        return db
    if prev is None:                         # повернути як було: попереднє підсилення або без нього
        os.remove(p)
    else:
        S.atomic_write(p, prev.encode("utf-8"), respect_ro=False)
    try:
        _restart(["filter-chain"])
    except Exception:  # noqa: BLE001
        pass
    raise RuntimeError("фільтр не запустився — повернув як було")


def revert_all():
    """«Повернути все» / «Підготувати до видалення» (1.0): підсилення динаміків і «динаміки не засинають» —
    геть (файли поза ~/.config/autofps, без нас вони лишились би назавжди). (зроблено, не вдалося)."""
    done, left = [], []
    if os.path.exists(boost_path()):
        try:
            set_speaker_boost(0)
            done.append("підсилення динаміків вимкнено")
        except Exception as e:  # noqa: BLE001
            left.append(f"підсилення динаміків: {e}")
    if speakers_awake():
        try:
            set_speakers_awake(False)
            done.append("«динаміки не засинають» вимкнено")
        except Exception as e:  # noqa: BLE001
            left.append(f"«динаміки не засинають»: {e}")
    return done, left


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
