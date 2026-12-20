"""0.99.1: легка гра з MAKO ×2 — генерацію кадрів вимикаємо автоматично (з наступного запуску), ліміт 60 справжніх FPS.
War in the North (20.12): GPU 0–1 % на 800 МГц, 40 FPS з MAKO ×2 «тримає, але нерівно» (~29 ривків/хв), турбо не допомогло,
а за хвилину шлях _fg_rough / тихого режиму поставив 1440×900 і написав «Гра вимоглива». Тут: рішення «без генерації»
(прапорець обгортки), перевірка наступної сесії (тримає — позначка міцнішає; ні — генерацію повернуто), вибір гравця,
жодних 900p і «вимоглива» для легкої гри, зняття хибного 900p, тост один раз, радник, стабільність, обгортка."""
import asyncio
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock

import _home  # 1.0: тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
from test_100_stable import APP, Base  # noqa: E402  заглушка decky — там, до імпорту main
import main  # noqa: E402
import advisor as ADV  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WRAPPER = os.path.join(ROOT, "defaults", "bin", "autofps")
BASH_OK = shutil.which("bash") and (sys.platform != "win32" or os.environ.get("AUTOFPS_BASH_TESTS"))
TOAST = ("Гра тримає 60 FPS і без генерації кадрів — вимикаю MAKO-генерацію для неї з наступного запуску: рівніші "
         "кадри й менша затримка. Повернути: вкладка MAKO")


class FgBase(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(main, "CFG_DIR", self.tmp)
        p.start()
        self.addCleanup(p.stop)

    def fg(self, quiet="max_quiet", games=None):
        p = self.plugin(quiet=quiet, games=games)
        p.cur_info["ext_fg"] = 1
        p.device["vrr"] = False                     # екран консолі; ліміт фіксований (bat_mode 40, як на пристрої)
        p.live_sm_s = 300.0
        p.toasts, p.emitted = [], []
        p._notify = lambda t, b: p.toasts.append((t, b))
        p._emit = lambda name, *a: p.emitted.append(name)
        return p

    @staticmethod
    def feed_fps(p, now, fps=40.0, gpu=1.0, span=150, clk=800.0):
        """Чиста гра за останні span с: рівні кадри fps, GPU gpu %, 10-с вікна з медіаною fps."""
        ft = 1000.0 / fps
        p.sm_clean = [(now - span + k * 0.25, ft, False, False, gpu) for k in range(int(span * 4))]
        p.sm_gpu = [(now - span + 10 * j, gpu, fps) for j in range(1, int(span // 10) + 1)]
        p.gpu_hw = [(now - 5, clk, 3268.0, gpu, 800.0), (now - 4, clk, 3270.0, gpu, 800.0),
                    (now - 3, clk, 3266.0, gpu, 800.0)]

    def flag(self):
        return os.path.join(self.tmp, f"fg_off_{APP}")


# ------------------------------------------------------------------ 1. рішення «без генерації»

class Decide(FgBase):
    def test_light_mako_game_next_launch_without_fg_limit_60(self):
        p = self.fg()
        now = self.t0 + 200
        self.feed_fps(p, now)
        p._fg_auto_tick(now)
        fa = p.games[APP]["fg_auto"]
        self.assertEqual((fa["state"], fa["target"], fa["mult"]), ("off", 60, 2))
        self.assertTrue(os.path.isfile(self.flag()))            # обгортка зніме шар MAKO наступного запуску
        self.assertIn("fg_off", p.games[APP]["marks"])
        self.assertEqual((p.arb["kind"], p.quiet_next), ("fg", "fg"))  # арбітр: одна зміна — «генерація вимкнена»
        self.assertEqual(p.toasts, [("AutoFPS: генерація кадрів не потрібна", TOAST)])
        # наступний запуск: обгортка зняла MAKO (ext_fg 0) — 60 справжніх FPS навіть у max_quiet з bat_mode 40
        q = self.fg(games=p.games)
        q.sfg = 0
        q.cur_info["ext_fg"] = 0
        q._fg_auto_start(q.cur_info)
        self.assertTrue(q.fg_off_sess)
        self.assertEqual(q._mode(), "60")
        q.device["max_hz"] = 50
        self.assertEqual(q._mode(), "50")                     # не вище частоти екрана

    def test_heavy_game_keeps_fg(self):
        p = self.fg()
        now = self.t0 + 200
        self.feed_fps(p, now, gpu=90.0, clk=2600.0)
        p._fg_auto_tick(now)
        self.assertNotIn("fg_auto", p.games.get(APP, {}))
        self.assertFalse(os.path.exists(self.flag()))
        self.assertEqual(p.toasts, [])

    def test_too_little_clean_game_waits(self):
        p = self.fg()
        p.live_sm_s = 60.0                                    # < 2 хв чистої гри
        now = self.t0 + 200
        self.feed_fps(p, now)
        p._fg_auto_tick(now)
        self.assertNotIn("fg_auto", p.games.get(APP, {}))

    def test_does_not_hold_base_even_with_mako_no(self):
        p = self.fg()
        now = self.t0 + 200
        self.feed_fps(p, now, fps=33.0)                       # GPU вільний, а 40 не тримає — упор у процесор
        p._fg_auto_tick(now)
        self.assertNotIn("fg_auto", p.games.get(APP, {}))

    def test_toast_once(self):
        p = self.fg()
        now = self.t0 + 200
        for _ in range(5):
            self.feed_fps(p, now)
            p._fg_auto_tick(now)
            p._fg_light_rough(now)
            now += 31
        self.assertEqual(len(p.toasts), 1)
        self.assertIsNotNone(p._fg_auto_blocked())            # уже вимкнено — повторно не вирішуємо

    def test_tv_no_decision(self):
        p = self.fg()
        p.device["tv"] = True
        now = self.t0 + 200
        self.feed_fps(p, now)
        p._fg_auto_tick(now)
        self.assertNotIn("fg_auto", p.games.get(APP, {}))


# ------------------------------------------------------------------ 2. перевірка наступної сесії

class Verify(FgBase):
    def session(self):
        games = {APP: {"fg_auto": {"state": "off", "t": 1, "mult": 2, "target": 60},
                       "marks": {"fg_off": {"t": 1, "n": 1, "s": 0}}, "sess_n": 3}}
        with open(self.flag(), "w", encoding="utf-8") as f:
            f.write("1\n")
        p = self.fg(games=games)
        p.sfg, p.mult = 0, 1
        p.cur_info["ext_fg"] = 0
        p._fg_auto_start(p.cur_info)
        p.base = 60
        p.tdp_state, p.tdp_cur = "max", p._tdp_top()
        return p

    def run_windows(self, p, n, fps):
        now = self.t0 + 200
        for _ in range(n):
            self.feed_fps(p, now, fps=fps, gpu=3.0)
            p._fg_auto_tick(now)
            now += 31

    def test_holds_stays_off_mark_stronger(self):
        p = self.session()
        self.run_windows(p, 6, 60.0)
        self.assertFalse(p.fg_off_fail)
        p._fg_auto_session_end()
        g = p.games[APP]
        self.assertEqual(g["fg_auto"]["state"], "off")
        self.assertEqual(g["marks"]["fg_off"]["n"], 2)        # «генерація не потрібна» міцнішає
        self.assertTrue(os.path.isfile(self.flag()))
        self.assertEqual(p.toasts, [])

    def test_does_not_hold_restores_fg(self):
        p = self.session()
        self.run_windows(p, 4, 45.0)
        g = p.games[APP]
        self.assertTrue(p.fg_off_fail)
        self.assertEqual((g["fg_auto"]["state"], g["fg_auto"]["mult"]), ("need", 2))
        self.assertIn("fg_need", g["marks"])
        self.assertNotIn("fg_off", g["marks"])
        self.assertFalse(os.path.exists(self.flag()))         # наступний запуск — знову MAKO ×2
        self.assertEqual(p._mode(), "40")                     # до кінця гри — ліміт гравця, не 60
        self.assertEqual(len(p.toasts), 1)
        self.assertIn("знову MAKO ×2", p.toasts[0][1])
        # «генерація потрібна» з терміном: найближчі сесії автоматично не вимикаємо
        self.assertIn("не тримала", p._fg_auto_blocked() or "")
        g["sess_n"] = 3 + p.FG_NEED_SESS
        self.assertIsNone(p._fg_auto_blocked())

    def test_not_at_power_ceiling_waits(self):
        p = self.session()
        p.tdp_state, p.tdp_cur = "settled", 0                 # живлення ще може піднятись — не вирок
        self.run_windows(p, 5, 45.0)
        self.assertFalse(p.fg_off_fail)


# ------------------------------------------------------------------ 3. вибір гравця

class UserOverride(FgBase):
    def test_fg_back_by_player_never_auto_again(self):
        games = {APP: {"fg_auto": {"state": "off", "t": 1}}}
        p = self.fg(games=games)
        p.cur_info["started"] = 0                             # гру запущено ще до рішення (плагін перезапущено)
        p._fg_auto_start(p.cur_info)
        self.assertEqual(p.games[APP]["fg_auto"]["state"], "off")
        p.cur_info["started"] = int(self.t0)
        p._fg_auto_start(p.cur_info)                         # гра знову з MAKO ×2 — прапорець прибрали
        self.assertEqual(p.games[APP]["fg_auto"]["state"], "user")
        self.assertFalse(p.fg_off_sess)
        now = self.t0 + 200
        self.feed_fps(p, now)
        p._fg_auto_tick(now)
        self.assertEqual(p.games[APP]["fg_auto"]["state"], "user")
        self.assertEqual(p.toasts, [])

    def test_mako_tab_button(self):
        games = {APP: {"fg_auto": {"state": "off", "t": 1}}}
        with open(self.flag(), "w", encoding="utf-8") as f:
            f.write("1\n")
        p = self.fg(games=games)
        self.assertEqual(asyncio.run(p.fg_auto_state(int(APP)))["state"], "off")
        self.assertTrue(asyncio.run(p.fg_auto_user(int(APP))))
        self.assertEqual(p.games[APP]["fg_auto"]["state"], "user")
        self.assertFalse(os.path.exists(self.flag()))
        self.assertFalse(asyncio.run(p.fg_auto_user(int(APP))))   # лише там, де вимикав AutoFPS

    def test_toggle_on_for_untouched_game_is_noop(self):
        p = self.fg()
        self.assertFalse(asyncio.run(p.fg_auto_user(int(APP))))
        self.assertNotIn("fg_auto", p.games.get(APP, {}))


# ------------------------------------------------------------------ 4. легка гра: не 900p і не «вимоглива»

class LightNotDemanding(FgBase):
    def test_quiet_res_refused_for_light_game(self):
        p = self.fg()
        now = self.t0 + 200
        self.feed_fps(p, now)
        self.assertFalse(p._quiet_set_res(True, "40 FPS з MAKO нерівні"))
        self.assertNotIn("quiet_res", p.games.get(APP, {}))
        self.assertEqual(p.toasts, [])

    def test_fg_rough_light_game_disables_fg_not_900p(self):
        p = self.fg()
        p.tuning = False
        now = self.t0 + 200
        self.feed_fps(p, now)
        res = []
        p._quiet_res_ok = lambda: True
        p._quiet_next_ok = lambda: True
        p._modify_tune = lambda *a, **k: res.append("tune") or True
        p._fg_rough({"n": 200, "avg": 42.0, "low1": 40.0, "low1_raw": 30.0, "stutters_min": 29.0})
        self.assertNotIn("quiet_res", p.games.get(APP, {}))
        self.assertEqual(res, [])
        self.assertEqual(p.games[APP]["fg_auto"]["state"], "off")
        self.assertEqual(p.arb["kind"], "fg")
        self.assertFalse(any("вимоглива" in b for _t, b in p.toasts))

    def test_demanding_text_only_with_gpu_bound(self):
        p = self.fg()
        now = self.t0 + 200
        self.feed_fps(p, now, gpu=50.0, clk=2000.0)
        self.assertTrue(p._quiet_set_res(True, "нерівно"))
        self.assertNotIn("вимоглива", p.toasts[-1][1])
        q = self.fg()
        self.feed_fps(q, now, gpu=97.0, clk=2600.0)
        self.assertTrue(q._quiet_set_res(True, "нерівно"))
        self.assertIn("Гра вимоглива (GPU ~97 %)", q.toasts[-1][1])

    def test_advice_tick_last_minute_short_still_light(self):
        """Хвилинне вікно поради < STAB_MIN_S — колись _stab_light давав «ні», і легка гра йшла в _fg_rough."""
        p = self.fg()
        p.tdp_state = "off"
        now = self.t0 + 200
        self.feed_fps(p, now, span=170)
        # остання хвилина: 50 с чистої гри з ривками (10 с — меню / завантаження, не «чиста гра»)
        p.sm_clean = [r for r in p.sm_clean if r[0] < now - 60] + \
            [(now - 60 + k * 0.25, 80.0 if k % 10 == 5 else 25.0, False, False, 1.0) for k in range(200)]
        p.sm_level_t = now - 170
        st = p._smooth(now - p.SM_EVAL_SPAN, now=now)
        self.assertLess(st["secs"], p.STAB_MIN_S)
        self.assertIsNone(p._stab_light(st, p.sm_level_t, need_stutter=False))   # старий шлях: «не легка»
        calls = []
        p._fg_rough = lambda st: calls.append("fg_rough")
        p._quiet_set_res = lambda *a, **k: calls.append("900p")
        p.fg_bad = p.SM_BAD_WINDOWS
        p._fg_advice_tick(now)
        self.assertEqual(calls, [])
        self.assertEqual(p.games[APP]["fg_auto"]["state"], "off")   # нерівно з MAKO в легкій грі — генерацію геть


# ------------------------------------------------------------------ 5. хибне 900p легкої гри знімається

class Unquiet(FgBase):
    def test_false_900p_removed(self):
        p = self.fg(games={APP: {"quiet_res": "1440x900"}})
        p.quiet_res_on = True                                 # цей запуск ще в 900p — GPU перераховано на рідну
        now = self.t0 + 200
        self.feed_fps(p, now)
        p._fg_auto_tick(now)
        self.assertNotIn("quiet_res", p.games[APP])
        self.assertIn("autofps_quiet_res", p.emitted)         # інтерфейс (quietSync) поверне Steam «Default»
        self.assertEqual(p._quiet_res_map({}), {})

    def test_heavy_game_keeps_900p(self):
        p = self.fg(games={APP: {"quiet_res": "1440x900"}})
        p.quiet_res_on = True
        now = self.t0 + 200
        self.feed_fps(p, now, gpu=20.0, clk=1500.0)           # 20 % у 900p ≈ 36 % у рідній — не легка
        p._fg_auto_tick(now)
        self.assertEqual(p.games[APP].get("quiet_res"), "1440x900")


# ------------------------------------------------------------------ 6. радник і кнопка

class Advisor(FgBase):
    def rec(self):
        return {"bat_s": 0, "prof": {}, "base": 40, "mako": {"mult": 2, "perf": False}, "mako_share": 0.29,
                "gpu_load_med": 1.0}

    def test_done_shown_instead_of_advice(self):
        items = ADV.advise(self.rec(), {"fg_auto": "off"})
        it = [i for i in items if i["id"] == "fg_off_done"][0]
        self.assertIsNone(it["action"])
        self.assertFalse(it["toast"])
        self.assertNotIn("fg_light", [i["id"] for i in items])

    def test_button_when_not_decided(self):
        it = [i for i in ADV.advise(self.rec(), {}) if i["id"] == "fg_light"][0]
        self.assertEqual(it["action"], {"kind": "fg_off", "label": "Вимкнути генерацію зараз"})

    def test_no_advice_after_player_or_failed_check(self):
        for st in ("user", "need"):
            ids = [i["id"] for i in ADV.advise(self.rec(), {"fg_auto": st})]
            self.assertNotIn("fg_light", ids)
            self.assertNotIn("fg_off_done", ids)

    def test_advice_apply_button(self):
        p = self.fg()
        it = [i for i in ADV.advise(self.rec(), {}) if i["id"] == "fg_light"][0]
        with mock.patch.object(main, "_load_json", lambda path, d=None: {"games": {APP: {"items": [it]}}}):
            r = asyncio.run(p.advice_apply(APP, "fg_light"))
        self.assertTrue(r["ok"])
        self.assertEqual(p.games[APP]["fg_auto"]["state"], "off")
        self.assertTrue(os.path.isfile(self.flag()))


# ------------------------------------------------------------------ 7. стабільність: спершу без генерації — перевірка рівня

class Stability(FgBase):
    def games(self, nofg=False):
        rec = {"dev": "legion_go_s", "pw": "p:balanced:b", "gpu": None, "from": "p:balanced:n", "t": 1}
        if nofg:
            rec["nofg"] = True
        return {APP: {"stable": rec, "marks": {"stable": {"t": int(self.t0), "n": 1, "s": 0}},
                      "fg_auto": {"state": "off", "t": 1}}}

    def test_level_rechecked_first_session_without_fg(self):
        p = self.fg(games=self.games())
        p.fg_off_sess = True
        p._stab_load()
        self.assertIsNotNone(p.stab_probe)                    # рівень підібрано з генерацією — сходинка нижче
        self.assertIsNone(p.stab_pw)
        p.stab_steps = 0
        p.live_sm_s = p.STAB_PROBE_MIN_S + 10
        p._stab_session_end()
        self.assertNotIn("stable", p.games[APP])              # ривків немає й без підтримки — рівень знято

    def test_level_with_nofg_not_forced(self):
        p = self.fg(games=self.games(nofg=True))
        p.fg_off_sess = True
        p._stab_load()
        self.assertIsNone(p.stab_probe)
        self.assertEqual(p.stab_pw, "p:balanced:b")

    def test_stutters_without_fg_keep_steps(self):
        p = self.fg(games={APP: {"fg_auto": {"state": "off", "t": 1}}})
        p.fg_off_sess = True
        p._stab_load()
        p.stab_steps, p.stab_pw, p.stab_from = 1, "p:balanced:b", "p:balanced:n"
        p._stab_session_end()
        self.assertTrue(p.games[APP]["stable"]["nofg"])       # ривки й без генерації — рівень про саму гру


# ------------------------------------------------------------------ 8. обгортка: прапорець знімає шар MAKO

def _snippet():
    with open(WRAPPER, encoding="utf-8") as f:
        src = f.read()
    return src[src.index("# --- 0.99.1: легка гра тримає 60 FPS"):src.index("# --- правила рушіїв і уроки падінь")]


class WrapperText(unittest.TestCase):
    def test_flag_before_ext_fg(self):
        with open(WRAPPER, encoding="utf-8") as f:
            src = f.read()
        i = src.index('[ -f "$CFG/fg_off_$APPID" ]')
        self.assertLess(i, src.index("AUTOFPS_EXT_FG=1; AUTOFPS_FG_TOOL=mako"))   # ext_fg цього запуску вже 0
        self.assertLess(i, src.index('python3 "$DIR/engine_rules.py" launch'))


@unittest.skipUnless(BASH_OK, "bash (на Windows — AUTOFPS_BASH_TESTS=1)")
class WrapperBash(FgBase):
    def run_snip(self, flag):
        cfg = self.tmp.replace("\\", "/")
        if flag:
            with open(self.flag(), "w", encoding="utf-8") as f:
                f.write("1\n")
        script = (f'CFG="{cfg}"; APPID={APP}; log() {{ :; }}\n'
                  'export ENABLE_MAKO=1 VK_INSTANCE_LAYERS="VK_LAYER_MANGOHUD_overlay:VK_LAYER_MAKO_render"\n'
                  + _snippet() + 'echo "E=${ENABLE_MAKO:-} D=${DISABLE_MAKO:-} L=${VK_INSTANCE_LAYERS:-}"\n')
        r = subprocess.run(["bash", "-s"], input=script.encode(), capture_output=True, timeout=30)
        return r.stdout.decode("utf-8", "replace").strip()

    def test_flag_strips_mako(self):
        self.assertEqual(self.run_snip(True), "E= D=1 L=VK_LAYER_MANGOHUD_overlay")

    def test_no_flag_keeps_mako(self):
        self.assertEqual(self.run_snip(False), "E=1 D= L=VK_LAYER_MANGOHUD_overlay:VK_LAYER_MAKO_render")


if __name__ == "__main__":
    unittest.main()
