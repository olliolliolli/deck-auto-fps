// Тихий режим (0.91): вимогливі ігри запускаються з виходом 1440×900 — через «Роздільність гри» Steam
// (SetAppResolutionOverride). Ставимо лише там, де гравець не вибрав свою, і повертаємо «Default» лише
// тим іграм, яким її ставили ми й де вона досі наша. На ТВ — нічого: там роздільність веде логіка телевізора.

export const QUIET_PREV = "autofps_quiet_res";   // appid → роздільність, яку поставив тихий режим

export type QuietOp = { appid: string; res: string };

/** Що змінити: want — {appid: "1440x900"} від бекенда, prev — що ставили раніше, cur — поточне значення Steam
 *  (null — Steam не відповів: таку гру цього разу не чіпаємо, пам'ять про неї лишаємо як була). */
export function planQuietRes(
  want: Record<string, string>,
  prev: Record<string, string>,
  cur: Record<string, string | null>,
): { ops: QuietOp[]; next: Record<string, string> } {
  const ops: QuietOp[] = [];
  const next: Record<string, string> = {};
  for (const [id, r] of Object.entries(want)) {
    const c = cur[id];
    if (c === null || c === undefined) {
      if (prev[id] === r) next[id] = r;
      continue;
    }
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
    const c = cur[id];
    if (c === null || c === undefined) {
      next[id] = r;                                            // повернемо рідну наступного разу
      continue;
    }
    if (c === r) ops.push({ appid: id, res: "Default" });   // досі наша — повертаємо рідну
  }
  return { ops, next };
}

/** Після спроби: Steam відхилив 1440×900 — гра не наша; не повернув рідну — пам'ятаємо, щоб спробувати знову. */
export function settleQuietRes(
  next: Record<string, string>,
  prev: Record<string, string>,
  failed: QuietOp[],
): Record<string, string> {
  const out = { ...next };
  for (const op of failed) {
    if (op.res === "Default") {
      if (prev[op.appid]) out[op.appid] = prev[op.appid];
    } else {
      delete out[op.appid];
    }
  }
  return out;
}

/** Ігри, яким 1440×900 справді стоїть у Steam від тихого режиму (для бекенда: res_fix і підбір графіки). */
export function appliedQuietRes(want: Record<string, string>, next: Record<string, string>): string[] {
  return Object.keys(want).filter((id) => next[id] === want[id]).sort();
}
