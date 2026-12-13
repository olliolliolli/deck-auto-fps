// Події сну й пробудження від Steam. Назви змінюються між версіями клієнта: на SteamOS 3.9.8
// (Legion Go S, 13.12.2026) System.RegisterForOnSuspendRequest / OnResumeFromSuspend немає, є лише
// User.RegisterForPrepareForSystemSuspendProgress і User.RegisterForResumeSuspendedGamesProgress
// (той самий запасний шлях, що в aarron-lee/SimpleDeckyTDP, BSD-3). Бекенд і сам бачить сон
// (BOOTTIME − monotonic), тож ці події — лише ранній сигнал «засинаємо» і запасний «прокинулись».

type Unreg = { unregister?: () => void } | undefined | null;

const SUSPEND: [string, string][] = [
  ["System", "RegisterForOnSuspendRequest"],
  ["User", "RegisterForPrepareForSystemSuspendProgress"],
];
const RESUME: [string, string][] = [
  ["System", "RegisterForOnResumeFromSuspend"],
  ["User", "RegisterForResumeSuspendedGamesProgress"],
];

/** Підписується на першу наявну подію кожного виду; повертає [назви, функцію відписки]. */
export function registerSleep(sc: any, onSuspend: () => void, onResume: () => void): [string[], () => void] {
  const regs: Unreg[] = [];
  const used: string[] = [];
  const first = (cands: [string, string][], cb: () => void) => {
    for (const [obj, name] of cands) {
      try {
        const o = sc?.[obj];
        if (typeof o?.[name] !== "function") continue;
        regs.push(o[name](() => cb()));        // аргументи Steam (прогрес) бекенду не потрібні
        used.push(`${obj}.${name}`);
        return;
      } catch {
        /* інша версія клієнта — пробуємо наступну назву */
      }
    }
  };
  first(SUSPEND, onSuspend);
  first(RESUME, onResume);
  const off = () =>
    regs.forEach((r) => {
      try {
        r?.unregister?.();
      } catch {
        /* уже знято */
      }
    });
  return [used, off];
}
