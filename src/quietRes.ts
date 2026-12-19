// Тихий режим (0.91): вимогливі ігри запускаються з виходом 1440×900 — через «Роздільність гри» Steam
// (SetAppResolutionOverride). Ставимо лише там, де гравець не вибрав свою, і повертаємо «Default» лише
// тим іграм, яким її ставили ми й де вона досі наша. На ТВ — нічого: там роздільність веде логіка телевізора.

export const QUIET_PREV = "autofps_quiet_res";   // appid → роздільність, яку поставив тихий режим

export type QuietOp = { appid: string; res: string };

/** Що змінити: want — {appid: "1440x900"} від бекенда, prev — що ставили раніше, cur — поточне значення Steam. */
export function planQuietRes(
  want: Record<string, string>,
  prev: Record<string, string>,
  cur: Record<string, string | null>,
): { ops: QuietOp[]; next: Record<string, string> } {
  const ops: QuietOp[] = [];
  const next: Record<string, string> = {};
  for (const [id, r] of Object.entries(want)) {
    const c = cur[id];
    if (c === r) {
      next[id] = r;
      continue;
    }
    if (c && c !== "Default" && prev[id] !== c) continue;   // власна роздільність гравця — не чіпаємо
    ops.push({ appid: id, res: r });
    next[id] = r;
  }
  for (const [id, r] of Object.entries(prev)) {
    if (id in want) continue;
    if (cur[id] === r) ops.push({ appid: id, res: "Default" });   // досі наша — повертаємо рідну
  }
  return { ops, next };
}
