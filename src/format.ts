// Чисті функції інтерфейсу (без @decky/*) — тестуються в tests/ui

import type { Game, Status } from "./types";

export const PHASE: Record<string, string> = {
  idle: "очікування",
  waiting: "чекає старту",
  warmup: "розігрів",
  probe: "вимірювання",
  locked: "стабільно",
  manual: "вручну",
  disabled: "вимкнено",
};

/** 100 → «1 год 40 хв» */
export function hm(min: number): string {
  const h = Math.floor(min / 60);
  const m = Math.round(min % 60);
  return h ? `${h} год ${m} хв` : `${m} хв`;
}

export function hhmm(t: number): string {
  const d = new Date(t * 1000);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

export const hasMako = (o: string) => /mako-(?:run|launch)/.test(o);

export const withBuild = (v: string | null | undefined, b?: number | null) => (v && b ? `${v} (збірка ${b})` : v);

// ------------------------------------------------------------------ картка профілю

/** 0.99.5: вибрана в меню гра зараз запущена (живі поля стану — про неї). Старий бекенд без selected_* —
 *  як раніше: запущена гра і є вибрана. */
export function selRunning(st: Status): boolean {
  if (!st.appid) return false;
  if (st.selected_running !== undefined) return !!st.selected_running;
  return st.selected_appid == null || String(st.selected_appid) === String(st.appid);
}

/** «Авто» / «VRR» / «40 FPS» — значення ліміту для людини. */
export function fpsLabel(m: string): string {
  return m === "auto" ? "Авто" : m === "vrr" ? "VRR" : `${m} FPS`;
}

/** Що показує синя картка профілю (ProfileCard). */
export function profileSummary(st: Status) {
  const running = selRunning(st);
  // ліміт вибраної гри (своє значення гри або «як для всіх»), коли вона не запущена; запущена — живий рівень
  const mode = running ? st.power?.mode ?? st.settings.mode : st.limit?.now ?? st.power?.mode ?? st.settings.mode;
  const auto = ["auto", "vrr"].includes(mode);
  const fps = st.power?.mode === "vrr" ? `VRR до ${st.device.max_hz}` : st.base ? `${st.base} FPS` : "—";
  const watts = st.battery?.discharging ? st.battery.watts : st.power?.telemetry?.watts;
  const sub = [
    running ? fps : `ліміт: ${mode === "vrr" ? "VRR" : auto ? "авто" : `${mode} FPS`}`,
    running && st.mult > 1 ? `FG ×${st.mult}` : "",
    watts ? `${Math.round(watts)} Вт` : "",
    st.render ?? "",
    st.battery?.discharging && st.battery.minutes ? `батарея ≈${hm(st.battery.minutes)}` : "",
    !running && st.forecast?.min_now ? `у цій грі ≈${hm(st.forecast.min_now)}` : "",
  ].filter(Boolean);
  const title = running ? (PHASE[st.phase] ?? st.phase) : "готово до гри";
  // ліміт не діє зараз (MAKO ще не застосував / MangoHud — з наступного запуску)
  const limitWarn = running && (st.limit_live === false || !!st.limit_note);
  const chip = /наступного запуску/.test(st.limit_note ?? "") ? "з наступного запуску" : st.limit_via === "mako" ? "через MAKO" : "ліміт не діє";
  return { running, auto, sub, title, limitWarn, chip };
}

// ------------------------------------------------------------------ повзунок FPS

export const FPS_MIN = 15;
/** Позиції повзунка: 0 — «Авто», 1…span — 15…maxHz FPS, last — «VRR» (якщо екран уміє). */
export function fpsSpan(maxHz: number, vrr: boolean) {
  const span = maxHz - FPS_MIN + 1;
  return { span, last: vrr ? span + 1 : span };
}
export function fpsToPos(m: string, maxHz: number, vrr: boolean): number {
  const { span, last } = fpsSpan(maxHz, vrr);
  return m === "auto" ? 0 : m === "vrr" ? last : /^\d+$/.test(m) ? Math.max(1, Math.min(span, Number(m) - FPS_MIN + 1)) : 0;
}
export function fpsToMode(p: number, maxHz: number, vrr: boolean): string {
  const { last } = fpsSpan(maxHz, vrr);
  return p <= 0 ? "auto" : vrr && p >= last ? "vrr" : String(Math.min(maxHz, FPS_MIN + p - 1));
}

// ------------------------------------------------------------------ вибір гри

export type GameOpt = { data: number; label: string; group?: string };
/** Список у вікні вибору гри: запущена, до 5 нещодавніх, потім усі інші (без повторів). */
export function gamePickerOptions(games: Game[], running: number | null): GameOpt[] {
  const lbl = (g: Game) => `${g.name}${g.enabled ? " · AutoFPS" : ""}`;
  const top: GameOpt[] = [];
  if (running !== null) {
    const g = games.find((x) => x.appid === running);
    top.push({ data: running, label: g ? lbl(g) : `Поточна гра (${running})`, group: "Запущена" });
  }
  const recent = games
    .filter((g) => g.seen > 0 && g.appid !== running)
    .sort((a, b) => b.seen - a.seen)
    .slice(0, 5);
  recent.forEach((g) => top.push({ data: g.appid, label: lbl(g), group: "Нещодавні" }));
  const shown = new Set(top.map((o) => o.data));
  return [...top, ...games.filter((g) => !shown.has(g.appid)).map((g) => ({ data: g.appid, label: lbl(g), group: "Усі ігри" }))];
}

/** Плавність кадрів для меню: «Кадри: рівно · 1% low 39 · ривків ~1/хв». */
export function smoothText(sm: { low1: number; stutters_min: number; verdict: "good" | "mid" | "bad" | null }): string {
  const v = sm.verdict === "good" ? "рівно" : sm.verdict === "bad" ? "нерівно" : sm.verdict === "mid" ? "на межі" : "";
  return ["Кадри" + (v ? `: ${v}` : ""), `1% low ${Math.round(sm.low1)}`, `ривків ~${Math.round(sm.stutters_min)}/хв`].join(" · ");
}
