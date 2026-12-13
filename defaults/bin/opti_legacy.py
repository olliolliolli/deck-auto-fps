#!/usr/bin/env python3
"""Відкат старого OptiScaler / FSR 4 «один файл» / мосту FSR2→FSR4 від AutoFPS (до 0.87).

Самі способи прибрано; тут лише те, що потрібно, аби повернути ігрові файли як були:
  migrate()  — на старті плагіна: для кожної гри з ~/.config/autofps/optiscaler_games/*.json,
               де стоїть enabled, повернути оригінали (якщо тека гри доступна; інакше — наступного разу).
  uninstall(appid) — те саме для однієї гри (кнопка у вкладці FSR 4, HLX перед установкою)."""
import glob
import os
import re
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autofps_common as C  # noqa: E402
import fsr_common as F  # noqa: E402

# sha256 файлів FSR 4, які клав «один файл» (видаляємо лише свої)
OUR_SHAS = {
    "c7720bc16bede334f59a1a32cd22edbcbbb159685ed5240e61350a5fb0bc8a94",
    "a2b136b6affd35a49b141a936be935f7d5ddc8d8f9b8c9afbe62ff9ddb2538a0",
    "4e7dc37aebea3a90e3d3cc43e24cb2b54176b2535315f20dbe63b3b7cfc56b1e",
    "a0a0af61d475e30a70966b3459f3793df772faf8f26ae3261d10554ff592cbd5",
    "c33a287f3048bf02311cae430b6a977500b94ca7b315cd7bff751e6b03e483e3",
    "74f20189e0ec76288c86d69057b3feb4750f4680118a9852fb743b343274ac1d",
    "b374b19081cc066365d0c6da4808d768e16469b0cbdfc478b6e95999947d5364",
}
BRIDGE_STATUS = "autofps_fsr_status.json"


def games_dir():
    return os.path.join(C.CFG_DIR, "optiscaler_games")


def game_file(appid):
    return os.path.join(games_dir(), f"{appid}.json")


def load_game(appid):
    return C.load_json(game_file(appid), {})


def save_game(appid, data):
    C.save_json(game_file(appid), data)


def _remove_files(game):
    target = game.get("target")
    if not target or not os.path.isdir(target):
        return
    for name in game.get("files", []):
        p = os.path.join(target, name)
        if os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True)
        elif os.path.exists(p):
            os.remove(p)
    for name in ("OptiScaler.log", "fakenvapi.log", "dlssg_to_fsr3.log"):
        p = os.path.join(target, name)
        if os.path.exists(p):
            os.remove(p)
    # REFramework ставили ми (не було свого dinput8.dll) — прибрати і його слід
    if game.get("ref") and "dinput8.dll" not in game.get("backups", []):
        shutil.rmtree(os.path.join(target, "reframework"), ignore_errors=True)
        for pat in ("*_fw_config.txt", "re*_framework_log.txt", "*_framework_log.txt"):
            for f in glob.glob(os.path.join(target, pat)):
                os.remove(f)
    # повернути вбудоване масштабування гри (лише ці ключі, решту налаштувань не чіпаємо)
    if game.get("ref"):
        for bak in glob.glob(os.path.join(game.get("install") or target, "*.ini.autofps-upscale.bak")):
            ini = bak[:-len(".autofps-upscale.bak")]
            try:
                with open(bak, encoding="utf-8", errors="ignore") as f:
                    old = dict(re.findall(r"^(AppUpScalingTypeFSR[12])=(\d+)", f.read(), re.M))
                with open(ini, encoding="utf-8", errors="ignore") as f:
                    text = f.read()
                for k, v in old.items():
                    text = re.sub(rf"^{k}=\d+", f"{k}={v}", text, flags=re.M)
                with open(ini, "w", encoding="utf-8") as f:
                    f.write(text)
                os.remove(bak)
            except OSError:
                pass
    for name in game.get("backups", []):
        b = os.path.join(target, name + ".b")
        if os.path.exists(b):
            dest = os.path.join(target, name)
            if os.path.exists(dest):
                os.remove(dest)
            shutil.move(b, dest)


def _direct_remove(game):
    """Прибрати amdxcffx64/amdxc64, які поклали ми, і повернути файли гри (якщо були)."""
    install = game.get("install") or ""
    for rel in game.get("direct_files", []):
        p = os.path.join(install, rel)
        try:
            if os.path.isfile(p) and F.sha256(p) in OUR_SHAS:
                os.remove(p)
        except OSError:
            pass
    for rel in game.get("direct_backups", []):
        p = os.path.join(install, rel)
        if os.path.isfile(p + ".autofps.b") and not os.path.exists(p):
            shutil.move(p + ".autofps.b", p)
    m = os.path.join(game.get("target") or install, F.DIRECT_MARKER)
    if os.path.isfile(m):
        os.remove(m)
    game.update(direct_files=[], direct_backups=[])


def _bridge_remove(game):
    target = game.get("target") or ""
    for name in game.get("bridge_files", []):
        p = os.path.join(target, name)
        try:
            if os.path.isfile(p):
                os.remove(p)
        except OSError:
            pass
    for name in game.get("bridge_backups", []):
        p = os.path.join(target, name)
        if os.path.isfile(p + ".autofps.b") and not os.path.exists(p):
            shutil.move(p + ".autofps.b", p)
    for extra in (BRIDGE_STATUS, "autofps_fsr.log"):
        try:
            os.remove(os.path.join(target, extra))
        except OSError:
            pass
    game.update(bridge_files=[], bridge_backups=[])


def reachable(game):
    """Тека гри доступна (SD-карта вставлена) — інакше відкат відкладаємо, щоб не загубити бекапи."""
    d = game.get("target") or game.get("install") or ""
    return bool(d) and os.path.isdir(d)


def uninstall(appid, log=print):
    appid = str(appid)
    game = load_game(appid)
    if not game:
        return {}
    if not reachable(game):
        raise RuntimeError("тека гри недоступна (SD-карта?) — спробую, коли з'явиться")
    if game.get("direct_files"):
        _direct_remove(game)
    if game.get("bridge_files"):
        _bridge_remove(game)
    _remove_files(game)
    game.update(installed=False, enabled=False, files=[], backups=[], updated=int(time.time()))
    save_game(appid, game)
    log(f"старий FSR 4 / OptiScaler AutoFPS прибрано з {game.get('target')}, оригінальні файли повернуто")
    return game


def enabled_games():
    out = []
    for fn in sorted(glob.glob(os.path.join(games_dir(), "*.json"))):
        appid = os.path.splitext(os.path.basename(fn))[0]
        if C.load_json(fn, {}).get("enabled"):
            out.append(appid)
    return out


def migrate(log=print, running=None):
    """Повертає (прибрано, лишилось). Запущену гру й недоступні теки — наступного разу."""
    done, left = [], []
    for appid in enabled_games():
        if running and str(running) == appid:
            left.append(appid)
            continue
        try:
            uninstall(appid, log)
            done.append(appid)
        except Exception as e:  # noqa: BLE001
            log(f"старий OptiScaler {appid}: {e}")
            left.append(appid)
    for fn in glob.glob(os.path.join(C.CFG_DIR, "dlloverride_*")):   # ручні перевизначення часів мосту —
        try:                                                         # обгортка їх більше не читає
            os.remove(fn)
        except OSError:
            pass
    return done, left
