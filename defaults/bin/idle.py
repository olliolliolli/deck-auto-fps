"""Бездіяльність гравця: пасивне читання віртуального геймпада Steam (/dev/input/event*).

Без EVIOCGRAB — лише бачимо, чи йде ввід у гру. Поки відкрите меню Steam / QAM, Steam Input
не шле подій у віртуальний геймпад гри, тож пауза в меню Steam теж виглядає як бездіяльність.
Нема доступу до пристрою (uaccess) — функція просто недоступна."""
import glob
import os
import struct
import time

EV_KEY, EV_ABS = 1, 3
EVENT = struct.Struct("llHHi")              # timeval (2×long), type, code, value
STICKS = {0, 1, 3, 4}                       # ABS_X/Y, ABS_RX/RY
TRIGGERS = {2, 5}                           # ABS_Z/RZ
HATS = {16, 17}                             # ABS_HAT0X/Y
PAD_PREFIX = "microsoft x-box 360 pad"      # так Steam називає віртуальний геймпад гри (/devices/virtual)


def _name(ev):
    try:
        with open(f"/sys/class/input/{ev}/device/name") as f:
            return f.read().strip()
    except OSError:
        return ""


def active_event(etype, code, value):
    """Чи це справжній ввід гравця (а не шум стіка)."""
    if etype == EV_KEY:
        return True
    if etype != EV_ABS:
        return False
    if code in STICKS:
        return abs(value) > 9000
    if code in TRIGGERS:
        return value > 40
    if code in HATS:
        return value != 0
    return False


class InputIdle:
    RESCAN_S = 30

    def __init__(self):
        self.fds = {}
        self.last = time.time()
        self.scan_t = 0.0
        self.available = None
        self.seen = False                       # віртуальний геймпад уже давав події в цій сесії
        self.abs, self.keys = {}, set()         # що зараз утримується (ядро не повторює незмінні значення)

    def _scan(self, now):
        self.scan_t = now
        for path in glob.glob("/dev/input/event*"):
            ev = os.path.basename(path)
            if ev in self.fds:
                continue
            name = _name(ev).lower()
            try:
                virtual = "/devices/virtual/" in os.path.realpath(f"/sys/class/input/{ev}/device")
            except OSError:
                virtual = False
            if not name.startswith(PAD_PREFIX) or not virtual:
                continue
            try:
                self.fds[ev] = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
        self.available = bool(self.fds)

    def poll(self, now=None):
        """Вичитати накопичене; повертає секунди від останнього вводу гравця."""
        now = now or time.time()
        if now - self.scan_t > self.RESCAN_S:
            self._scan(now)
        for ev, fd in list(self.fds.items()):
            try:
                while True:
                    buf = os.read(fd, EVENT.size * 64)
                    if not buf:
                        break
                    for off in range(0, len(buf) - EVENT.size + 1, EVENT.size):
                        _s, _us, etype, code, value = EVENT.unpack_from(buf, off)
                        if etype in (EV_KEY, EV_ABS):
                            self.seen = True
                        if etype == EV_KEY:
                            (self.keys.add if value else self.keys.discard)((ev, code))
                        elif etype == EV_ABS:
                            self.abs[(ev, code)] = (code, value)
                        if active_event(etype, code, value):
                            self.last = now
                    if len(buf) < EVENT.size * 64:
                        break
            except BlockingIOError:
                continue
            except OSError:                      # пристрій зник (перепідключення)
                try:
                    os.close(fd)
                except OSError:
                    pass
                self.fds.pop(ev, None)
        if self.keys or any(active_event(EV_ABS, c, v) for c, v in self.abs.values()):
            self.last = now                      # затиснутий курок / стік / кнопка — гравець грає
        if not self.seen:
            self.last = now                      # геймпад мовчить з самого старту — грають тачем/мишею
        return now - self.last

    def touch(self, now=None):
        self.last = now or time.time()
        self.seen = False
        self.abs, self.keys = {}, set()

    def close(self):
        for fd in self.fds.values():
            try:
                os.close(fd)
            except OSError:
                pass
        self.fds = {}
