// «Підготувати до видалення» (1.0): бекенд повертає все, що змінив AutoFPS (prepare_uninstall), а тут —
// те, що вміє лише Steam: прибрати AutoFPS з параметрів запуску ігор і роздільність Steam, яку ставив
// AutoFPS. Потім — підсумок і «Видалити кеш (N МБ)» (delete_plugin_data).

import { PanelSection, PanelSectionRow } from "@decky/ui";
import { callable, toaster } from "@decky/api";
import { useEffect, useRef, useState } from "react";
import { hasWrapper, readLaunchOptions, removeWrapper, writeLaunchOptions } from "../launchOptions";
import { life } from "../lifecycle";
import { QUIET_PREV } from "../quietRes";
import { gameTitle, runningAppId } from "../steamApps";
import { errText } from "./act";
import { C } from "./theme";
import { ActionButton, Note } from "./widgets";

declare const SteamClient: any;

export type PrepareResp = {
  ok: boolean;
  done?: string[];
  left?: string[];
  launch_appids?: (number | string)[];
  res_appids?: (number | string)[];
  data_mb?: number;
  error?: string;
};
type DeleteResp = number | { ok?: boolean; freed_mb?: number; mb?: number; error?: string } | null;

const prepareUninstall = callable<[], PrepareResp>("prepare_uninstall");
const deletePluginData = callable<[], DeleteResp>("delete_plugin_data");

/** Ключі localStorage інтерфейсу, у яких AutoFPS пам'ятає роздільності ігор (ТВ, тихий режим). */
export const RES_KEYS = ["autofps_dock_prev", QUIET_PREV];

const mbText = (mb: number) => `${mb >= 10 ? Math.round(mb) : Math.round(mb * 10) / 10} МБ`.replace(".", ",");

/** Частина Steam: параметри запуску й роздільність. Повертає рядки «зроблено» / «не вдалося». */
export async function steamCleanup(r: PrepareResp): Promise<{ done: string[]; left: string[] }> {
  const done: string[] = [];
  const left: string[] = [];
  let lo = 0;
  for (const raw of r.launch_appids ?? []) {
    const id = Number(raw);
    if (!Number.isFinite(id) || id <= 0) continue;
    try {
      const cur = await readLaunchOptions(id);
      if (!hasWrapper(cur)) continue;
      if (await writeLaunchOptions(id, removeWrapper(cur))) lo++;
      else left.push(`${gameTitle(id)}: Steam не зберіг параметри запуску — прибери autofps-launch вручну (Властивості гри → Параметри запуску)`);
    } catch (e) {
      left.push(`${gameTitle(id)}: параметри запуску не прочитано (${errText(e)})`);
    }
  }
  if (lo) done.push(`AutoFPS прибрано з параметрів запуску: ${lo} ${lo === 1 ? "гра" : "ігор"}`);
  let rs = 0;
  for (const raw of r.res_appids ?? []) {
    const id = Number(raw);
    if (!Number.isFinite(id) || id <= 0) continue;
    try {
      await Promise.resolve(SteamClient.Apps.SetAppResolutionOverride(id, "Default"));
      rs++;
    } catch (e) {
      left.push(`${gameTitle(id)}: роздільність Steam не повернуто (${errText(e)}) — Властивості гри → Загальне → Роздільність гри → За замовчуванням`);
    }
  }
  if (rs) done.push(`Роздільність Steam повернуто «За замовчуванням»: ${rs} ${rs === 1 ? "гра" : "ігор"}`);
  for (const k of RES_KEYS) {
    try {
      localStorage.removeItem(k);
    } catch {
      /* сховище недоступне */
    }
  }
  return { done, left };
}

export function UninstallSection({ gameRunning }: { gameRunning: boolean }) {
  const [busy, setBusy] = useState<"" | "prep" | "del">("");
  const [armed, setArmed] = useState<"" | "prep" | "del">("");
  const [res, setRes] = useState<{ done: string[]; left: string[]; mb: number } | null>(null);
  const [freed, setFreed] = useState<number | null>(null);
  const armT = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(armT.current), []);
  const arm = (what: "prep" | "del") => {
    setArmed(what);
    window.clearTimeout(armT.current);
    armT.current = window.setTimeout(() => setArmed(""), 8000);
  };
  const blocked = gameRunning || !!runningAppId();

  const prepare = async () => {
    if (armed !== "prep") return arm("prep");
    setArmed("");
    setBusy("prep");
    setFreed(null);
    try {
      const r = await prepareUninstall();
      if (!r || typeof r !== "object") throw new Error("бекенд не відповів");
      const done = [...(r.done ?? [])];
      const left = [...(r.left ?? [])];
      if (r.error) left.unshift(r.error);
      if (r.ok !== false || (r.launch_appids?.length ?? 0) + (r.res_appids?.length ?? 0) > 0) {
        life.prepared = true;                    // фонові задачі більше не ставлять роздільності
        const s = await steamCleanup(r);
        done.push(...s.done);
        left.push(...s.left);
      }
      setRes({ done, left, mb: Number(r.data_mb ?? 0) });
      toaster.toast({
        title: "AutoFPS: підготовка до видалення",
        body: left.length ? `Повернуто: ${done.length}. Не вдалося: ${left.length} — подробиці у «Сервіс»` : "Усе повернуто. Тепер AutoFPS можна видалити в Decky",
      });
    } catch (e) {
      setRes({ done: [], left: [`Не вдалося: ${errText(e)}`], mb: 0 });
      toaster.toast({ title: "AutoFPS", body: `Підготовка до видалення не вдалася: ${errText(e)}` });
    } finally {
      setBusy("");
    }
  };

  const delData = async () => {
    if (armed !== "del") return arm("del");
    setArmed("");
    setBusy("del");
    try {
      const r = await deletePluginData();
      if (r && typeof r === "object" && r.ok === false) throw new Error(r.error || "бекенд повернув помилку");
      const mb = typeof r === "number" ? r : Number(r?.freed_mb ?? r?.mb ?? 0);
      setFreed(mb);
      toaster.toast({ title: "AutoFPS", body: `Кеш видалено${mb ? `: ${mbText(mb)}` : ""}` });
    } catch (e) {
      toaster.toast({ title: "AutoFPS", body: `Кеш не видалено: ${errText(e)}` });
    } finally {
      setBusy("");
    }
  };

  return (
    <PanelSection title="Видалення AutoFPS">
      <PanelSectionRow>
        <ActionButton
          danger
          disabled={!!busy || blocked}
          description={
            blocked
              ? "Під час гри недоступно — закрий гру"
              : "Повертає все, що змінив AutoFPS, щоб плагін можна було видалити без слідів: графіку ігор, FSR 4 Lite, твіки, параметри запуску, роздільність ігор у Steam, живлення, звук і ліміт MAKO. Після цього видали AutoFPS у Decky"
          }
          onClick={prepare}
        >
          {busy === "prep" ? "Повертаю все…" : armed === "prep" ? "⚠ Точно? Натисни ще раз — повернути все" : "Підготувати до видалення"}
        </ActionButton>
      </PanelSectionRow>
      {res && (
        <div style={{ ...C.card, marginTop: "4px" }} data-testid="uninstall-summary">
          {res.done.map((d, i) => (
            <div key={`d${i}`} style={{ ...C.dim, color: C.ok }}>✓ {d}</div>
          ))}
          {res.left.map((d, i) => (
            <div key={`l${i}`} style={{ ...C.dim, color: C.warn }}>⚠ {d}</div>
          ))}
          {!res.done.length && !res.left.length && <div style={C.dim}>Нічого повертати не треба</div>}
        </div>
      )}
      {res && res.mb > 0 && freed === null && (
        <PanelSectionRow>
          <ActionButton
            danger
            disabled={!!busy}
            description="Завантажений FSR 4 Lite, REFramework і інші файли AutoFPS у ~/.local/share/autofps. Ігор і сейвів не стосується"
            onClick={delData}
          >
            {busy === "del" ? "Видаляю…" : armed === "del" ? "⚠ Точно? Натисни ще раз" : `Видалити кеш (${mbText(res.mb)})`}
          </ActionButton>
        </PanelSectionRow>
      )}
      {res && <Note>Тепер видали AutoFPS у Decky: ⚙ → Плагіни → AutoFPS → Видалити</Note>}
    </PanelSection>
  );
}
