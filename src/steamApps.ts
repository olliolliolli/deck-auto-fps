// Дані Steam про ігри: запущена гра, назва й обкладинка з локального кешу

import { Router } from "@decky/ui";

export const gameNames: Record<number, string> = {};

export function runningAppId(): number | null {
  const id = Number((Router as any).MainRunningApp?.appid);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

// обкладинка гри з локального кешу Steam (без інтернету)
export function appOverview(appid: number): any {
  try {
    return (window as any).appStore?.GetAppOverviewByAppID(appid) ?? null;
  } catch {
    return null;
  }
}
export function gameImage(appid: number): string | null {
  const o = appOverview(appid);
  if (o?.header_filename) return `/assets/${appid}/${o.header_filename}`;
  try {
    const v = (window as any).appStore?.GetCachedVerticalCapsuleURL?.(o);
    if (Array.isArray(v) && v.length) return v[0];
  } catch {
    /* немає в кеші */
  }
  return null;
}
export function gameTitle(appid: number): string {
  return appOverview(appid)?.display_name ?? gameNames[appid] ?? `Гра ${appid}`;
}
