// Стан плагіна в цьому сеансі Steam: після onDismount фонові задачі (набір MAKO, телевізор,
// тихий режим) більше нічого не пишуть у Steam / MAKO; після «Підготувати до видалення» — теж.

export const life = {
  /** false — плагін вимкнено / вивантажено (onDismount) */
  alive: true,
  /** true — гравець натиснув «Підготувати до видалення»: роздільності ігор більше не ставимо */
  prepared: false,
};

/** Можна писати в Steam / MAKO від імені AutoFPS. */
export const mayWrite = () => life.alive && !life.prepared;

// ---- повернення ліміту MAKO (подія autofps_mako_cap_restore): «Підготувати до видалення» чекає,
// поки обробник фронтенду допише MAKO, і лише тоді показує підсумок

let capDone = 0;
let capLastOk: boolean | null = null;
const capWaiters = new Set<() => void>();

/** Скільки повернень ліміту MAKO вже завершено (для waitCapRestore). */
export const capRestoreCount = () => capDone;

/** Обробник autofps_mako_cap_restore завершився (ok — MAKO справді повернув ліміт). */
export function capRestored(ok: boolean) {
  capDone++;
  capLastOk = ok;
  capWaiters.forEach((f) => f());
}

/** Дочекатися повернення, що завершиться після лічильника since: true / false — результат,
 *  null — не дочекались за ms. */
export function waitCapRestore(since: number, ms: number): Promise<boolean | null> {
  if (capDone > since) return Promise.resolve(capLastOk);
  return new Promise((resolve) => {
    const done = () => {
      if (capDone <= since) return;
      capWaiters.delete(done);
      window.clearTimeout(t);
      resolve(capLastOk);
    };
    const t = window.setTimeout(() => {
      capWaiters.delete(done);
      resolve(null);
    }, ms);
    capWaiters.add(done);
  });
}
