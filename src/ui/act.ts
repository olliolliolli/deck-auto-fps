// Дії з кнопок: «зайнято» на час виклику, тост із причиною збою, кнопка ніколи не лишається
// назавжди в «Завантажую…» (виклик бекенда відхилено, MAKO / Steam не відповіли).

import { toaster } from "@decky/api";
import { useRef, useState } from "react";

/** Текст помилки для гравця: Error → message, решта — рядком (обрізано). */
export function errText(e: unknown): string {
  const s = e instanceof Error ? e.message : typeof e === "string" ? e : (() => {
    try {
      return JSON.stringify(e);
    } catch {
      return String(e);
    }
  })();
  return (s || "невідома помилка").slice(0, 300);
}

export function toastErr(e: unknown, title = "AutoFPS") {
  toaster.toast({ title, body: `Не вдалося: ${errText(e)}` });
}

/** Відповідь бекенда {ok:false, error} → виняток (для act): так помилка дійде до тосту. */
export function must<T extends { ok?: boolean; error?: string; message?: string } | null | undefined>(r: T): NonNullable<T> {
  if (!r) throw new Error("бекенд не відповів");
  if (r.ok === false) throw new Error(r.error || r.message || "бекенд повернув помилку");
  return r as NonNullable<T>;
}

/** Виконати дію без стану «зайнято»: збій — тостом. Повертає результат або undefined. */
export async function safe<T>(fn: () => Promise<T>, title = "AutoFPS"): Promise<T | undefined> {
  try {
    return await fn();
  } catch (e) {
    toastErr(e, title);
    return undefined;
  }
}

/** [busy, act]: act(label, fn) — label показується на кнопці, поки fn виконується; повторне
 *  натискання під час дії ігнорується; збій — тостом; finally — кнопка знову доступна. */
export function useAct(title = "AutoFPS") {
  const [busy, setBusy] = useState("");
  const cur = useRef("");
  const act = async <T,>(label: string, fn: () => Promise<T>): Promise<T | undefined> => {
    if (cur.current) return undefined;
    cur.current = label || "…";
    setBusy(cur.current);
    try {
      return await fn();
    } catch (e) {
      toastErr(e, title);
      return undefined;
    } finally {
      cur.current = "";
      setBusy("");
    }
  };
  return [busy, act] as const;
}
