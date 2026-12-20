// 0.99.5: гра, вибрана на вкладці «Гра», — одне джерело правди для всіх вкладок і get_status.
// Запуск нової гри один раз перемикає вибір на неї (далі гравець може вибрати іншу); вихід з гри вибір не змінює.

import { useEffect, useState } from "react";
import { runningAppId } from "./steamApps";

let lastSelected: number | null = null;
let seenRunning: number | null = null;
export const selListeners = new Set<(id: number | null) => void>();

/** Вибрати гру (усі вкладки й опит стану перемикаються на неї). */
export function selectGame(id: number | null) {
  if (id === lastSelected) return;
  lastSelected = id;
  selListeners.forEach((f) => f(id));
}

/** Гру ще не вибирали (вибір за замовчуванням робить список ігор). */
export function nothingSelected(): boolean {
  return lastSelected === null;
}

/** Гра, для якої меню показує й змінює налаштування. */
export function selectedGame(): number | null {
  return lastSelected ?? runningAppId();
}

/** Запустилась нова гра — вибір один раз переходить на неї. */
export function followRunning(running: number | null = runningAppId()) {
  if (running !== null && running !== seenRunning) selectGame(running);
  seenRunning = running;
}

/** Для тестів: як після перезапуску плагіна. */
export function resetSelection() {
  lastSelected = null;
  seenRunning = null;
}

export function useSelected(): number | null {
  const [id, setId] = useState<number | null>(selectedGame());
  useEffect(() => {
    selListeners.add(setId);
    setId(selectedGame());                               // вибір міг змінитися між рендером і підпискою
    return () => {
      selListeners.delete(setId);
    };
  }, []);
  return id;
}
