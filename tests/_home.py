"""1.0: тимчасова домашня тека для тестів — щоб прогін не писав у справжні ~/.config/autofps і ~/.cache/autofps.

Імпортується ПЕРШИМ (до модулів плагіна): autofps_common рахує HOME / CFG_DIR при імпорті з AUTOFPS_HOME /
os.path.expanduser("~"), а main.py — з decky.DECKY_USER_HOME. isolate() повертає ту саму тимчасову теку на весь
процес (усі тестові файли одного прогону ділять одну заглушку decky), підпроцеси успадковують HOME / USERPROFILE.
REAL_HOME і snapshot() — для перевірки, що справжня домашня тека не змінилась (test_zz_home_guard.py)."""
import atexit
import os
import shutil
import tempfile

REAL_HOME = os.environ.get("AFPS_REAL_HOME") or os.path.expanduser("~")
WATCH = (os.path.join(".config", "autofps"), os.path.join(".cache", "autofps"),
         os.path.join(".local", "share", "autofps"))


def snapshot(home=None):
    """{відносний шлях: (розмір, mtime_ns)} файлів AutoFPS у домашній теці home (типово — справжній)."""
    home = home or REAL_HOME
    out = {}
    for sub in WATCH:
        base = os.path.join(home, sub)
        for r, _dirs, files in os.walk(base):
            for f in files:
                p = os.path.join(r, f)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                out[os.path.relpath(p, home)] = (st.st_size, st.st_mtime_ns)
    return out


BEFORE = snapshot()
HOME = os.environ.get("AFPS_TEST_HOME") or ""
if not HOME or not os.path.isdir(HOME):
    HOME = tempfile.mkdtemp(prefix="afps-home-").replace("\\", "/")
    os.environ["AFPS_TEST_HOME"] = HOME
    atexit.register(shutil.rmtree, HOME, True)
os.environ["AFPS_REAL_HOME"] = REAL_HOME
os.environ["HOME"] = HOME
os.environ["USERPROFILE"] = HOME          # Windows: os.path.expanduser бере USERPROFILE
# AUTOFPS_HOME не ставимо: bash-тести дають обгортці свій HOME, а AUTOFPS_HOME переважив би його в python-кроках


def isolate():
    """Тимчасова домашня тека цього прогону (для decky.DECKY_USER_HOME)."""
    return HOME
