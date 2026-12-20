// «Підготувати до видалення» (1.0): бекенд повертає все, що змінив AutoFPS (prepare_uninstall), а тут —
// те, що вміє лише Steam / MAKO через фронтенд: прибрати AutoFPS (і mako-run, якщо MAKO вже немає) з
// параметрів запуску ігор, повернути роздільність Steam, дочекатися повернення ліміту MAKO. Потім —
// підсумок і «Видалити кеш (N МБ)» (delete_plugin_data).

import { PanelSection, PanelSectionRow } from "@decky/ui";
import { callable, toaster } from "@decky/api";
import { useEffect, useRef, useState } from "react";
import { hasWrapper, readLaunchOptions, removeMakoRun, removeWrapper, writeLaunchOptions } from "../launchOptions";
import { capRestoreCount, life, waitCapRestore } from "../lifecycle";
import { QUIET_PREV } from "../quietRes";
import { gameTitle, runningAppId } from "../steamApps";
import { errText } from "./act";
import { C } from "./theme";
import { ActionButton, Note } from "./widgets";

declare const SteamClient: any;

export type PrepareResp = {
  ok: boolean;
  /** під час гри: нічого не змінено */
  running?: boolean;
  done?: string[];
  left?: string[];
  launch_appids?: (number | string)[];
  res_appids?: (number | string)[];
  /** роздільність, яку гравець сам вибрав у меню AutoFPS: їй повертати саме це значення */
  res_user?: Record<string, string>;
  data_mb?: number;
  /** колишні файли HelixSR гравця, які AutoFPS переніс із тек ігор (hlx/helixsr-takeover), МБ — «Видалити кеш» їх лишає */
  takeover_mb?: number;
  /** не null — бекенд надіслав autofps_mako_cap_restore; обробник фронтенду повертає ліміт MAKO */
  mako_cap?: unknown;
  /** чи існує ~/.local/bin/mako-run; false — прибрати mako-run з параметрів запуску */
  mako_run?: boolean;
  error?: string;
};
type DeleteResp = { ok?: boolean; freed_mb?: number; error?: string; kept_takeover_mb?: number } | number | null;

const prepareUninstall = callable<[], PrepareResp>("prepare_uninstall");
/** withTakeover — разом із колишніми файлами HelixSR гравця (окреме підтвердження) */
const deletePluginData = callable<[withTakeover?: boolean], DeleteResp>("delete_plugin_data");

/** Роздільності ігор на телевізорі: {appid: [було до ТВ, поставив AutoFPS]} (index.tsx, dockSync). */
export const DOCK_PREV = "autofps_dock_prev";
/** Ключі localStorage інтерфейсу, у яких AutoFPS пам'ятає роздільності ігор (ТВ, тихий режим). */
export const RES_KEYS = [DOCK_PREV, QUIET_PREV];
/** Скільки чекати, поки обробник фронтенду поверне ліміт MAKO (мс). */
export const CAP_WAIT = 15000;

const mbText = (mb: number) => `${mb >= 10 ? Math.round(mb) : Math.round(mb * 10) / 10} МБ`.replace(".", ",");
const games = (n: number) => `${n} ${n === 1 ? "гра" : n >= 2 && n <= 4 ? "гри" : "ігор"}`;

function readDockPrev(): Record<string, [string, string]> {
  try {
    const v = JSON.parse(localStorage.getItem(DOCK_PREV) || "{}");
    return v && typeof v === "object" ? v : {};
  } catch {
    return {};
  }
}

async function getRes(id: number): Promise<string | null> {
  try {
    const v = await Promise.resolve(SteamClient.Apps.GetResolutionOverrideForApp(id));
    return v ? String(v) : "Default";
  } catch {
    return null;
  }
}

/** Яку роздільність Steam поставити кожній грі: res_appids → вибір гравця (res_user) або «Default»;
 *  ігри з DOCK_PREV (телевізор), де досі стоїть роздільність від AutoFPS, — те, що було до ТВ. */
export async function resPlan(r: PrepareResp): Promise<Record<string, string>> {
  const user = r.res_user ?? {};
  const plan: Record<string, string> = {};
  for (const raw of r.res_appids ?? []) {
    const id = String(raw);
    if (Number(id) > 0) plan[id] = user[id] || "Default";
  }
  for (const [id, pair] of Object.entries(readDockPrev())) {
    if (!(Number(id) > 0) || !Array.isArray(pair)) continue;
    const [was, set] = pair;
    const cur = await getRes(Number(id));
    if (cur !== null && cur !== set) continue;          // гравець змінив сам після ТВ — не чіпаємо
    plan[id] = user[id] || (id in plan ? plan[id] : was || "Default");
  }
  return plan;
}

/** Частина Steam: параметри запуску й роздільність. Повертає рядки «зроблено» / «не вдалося». */
export async function steamCleanup(r: PrepareResp): Promise<{ done: string[]; left: string[] }> {
  const done: string[] = [];
  const left: string[] = [];
  const noMako = r.mako_run === false;
  let lo = 0;
  let mk = 0;
  for (const raw of r.launch_appids ?? []) {
    const id = Number(raw);
    if (!Number.isFinite(id) || id <= 0) continue;
    try {
      const cur = await readLaunchOptions(id);
      let next = hasWrapper(cur) ? removeWrapper(cur) : cur;
      const hadMako = noMako && /mako-(?:run|launch)/.test(next);
      if (hadMako) next = removeMakoRun(next);           // MAKO видалено — без mako-run гра не запуститься
      if (next === cur.trim() || next === cur) continue;
      if (await writeLaunchOptions(id, next)) {
        if (hasWrapper(cur)) lo++;
        if (hadMako) mk++;
      } else left.push(`${gameTitle(id)}: Steam не зберіг параметри запуску — прибери autofps-launch вручну (Властивості гри → Параметри запуску)`);
    } catch (e) {
      left.push(`${gameTitle(id)}: параметри запуску не прочитано (${errText(e)})`);
    }
  }
  if (lo) done.push(`AutoFPS прибрано з параметрів запуску: ${games(lo)}`);
  if (mk) done.push(`mako-run прибрано з параметрів запуску (MAKO не встановлено): ${games(mk)}`);
  let rs = 0;
  const plan = await resPlan(r);
  for (const [sid, res] of Object.entries(plan)) {
    const id = Number(sid);
    try {
      await Promise.resolve(SteamClient.Apps.SetAppResolutionOverride(id, res));
      rs++;
    } catch (e) {
      left.push(`${gameTitle(id)}: роздільність Steam не повернуто (${errText(e)}) — Властивості гри → Загальне → Роздільність гри`);
    }
  }
  if (rs) done.push(`Роздільність ігор у Steam повернуто: ${games(rs)}`);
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
  const [busy, setBusy] = useState<"" | "prep" | "del" | "helix">("");
  const [armed, setArmed] = useState<"" | "prep" | "del" | "helix">("");
  const [res, setRes] = useState<{ done: string[]; left: string[]; mb: number; helixMb: number; changed: boolean } | null>(null);
  const [freed, setFreed] = useState<number | null>(null);
  const [keptHelix, setKeptHelix] = useState(0);
  const [delErr, setDelErr] = useState("");
  const armT = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(armT.current), []);
  const arm = (what: "prep" | "del" | "helix") => {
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
    setDelErr("");
    try {
      const capSince = capRestoreCount();                // подія може прийти й до відповіді виклику
      const r = await prepareUninstall();
      if (!r || typeof r !== "object") throw new Error("бекенд не відповів");
      const done = [...(r.done ?? [])];
      const left = [...(r.left ?? [])];
      if (r.error) left.unshift(r.error);
      const changed = !r.running;                        // під час гри бекенд нічого не змінив
      if (changed) {
        life.prepared = true;                            // фонові задачі більше не ставлять роздільності
        const s = await steamCleanup(r);
        done.push(...s.done);
        left.push(...s.left);
        if (r.mako_cap) {
          const ok = await waitCapRestore(capSince, CAP_WAIT);
          if (ok === true) done.push("Ліміт справжніх кадрів у MAKO повернуто");
          else if (ok === false) left.push("Ліміт у MAKO не повернуто: MAKO не відповів — перевір «Ліміт справжніх кадрів» у вкладці MAKO");
          else left.push("Не дочекався повернення ліміту MAKO — перевір «Ліміт справжніх кадрів» у вкладці MAKO");
        }
      }
      setRes({ done, left, mb: Number(r.data_mb ?? 0), helixMb: Number(r.takeover_mb ?? 0), changed });
      toaster.toast({
        title: "AutoFPS: підготовка до видалення",
        body: !changed
          ? left[0] ?? "Зараз запущена гра — закрий її"
          : left.length
            ? `Повернуто: ${done.length}. Не вдалося: ${left.length} — подробиці у «Сервіс»`
            : "Усе повернуто. Тепер AutoFPS можна видалити в Decky",
      });
    } catch (e) {
      setRes({ done: [], left: [`Не вдалося: ${errText(e)}`], mb: 0, helixMb: 0, changed: false });
      toaster.toast({ title: "AutoFPS", body: `Підготовка до видалення не вдалася: ${errText(e)}` });
    } finally {
      setBusy("");
    }
  };

  const delData = async (helix = false) => {
    const what = helix ? "helix" : "del";
    if (armed !== what) return arm(what);
    setArmed("");
    setBusy(what);
    setDelErr("");
    try {
      const r = await deletePluginData(helix);
      if (r && typeof r === "object" && r.ok === false) throw new Error(r.error || "бекенд відмовив");
      const mb = typeof r === "number" ? r : Number(r?.freed_mb ?? 0);
      setFreed((freed ?? 0) + mb);
      setKeptHelix(helix || typeof r !== "object" || !r ? 0 : Number(r.kept_takeover_mb ?? 0));
      toaster.toast({ title: "AutoFPS", body: `${helix ? "Колишні файли HelixSR видалено" : "Кеш видалено"}${mb ? `: ${mbText(mb)}` : ""}` });
    } catch (e) {
      setDelErr(errText(e));                             // напр. FSR 4 ще стоїть у грі (оригінали — у кеші)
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
      {res?.changed && res.mb > 0 && freed === null && (
        <PanelSectionRow>
          <ActionButton
            danger
            disabled={!!busy}
            description={
              delErr
                ? `Не видалено: ${delErr}`
                : "Завантажений FSR 4 Lite, REFramework і інші файли AutoFPS у ~/.local/share/autofps. Ігор і сейвів не стосується. Поки в кеші лежать оригінальні файли хоч однієї гри (FSR 4 не прибрано або оригінал не повернувся), кеш не видаляється" +
                  (res.helixMb > 0
                    ? `. Колишні файли HelixSR (${mbText(res.helixMb)}), які AutoFPS забрав із тек ігор, лишаються — їх видаляє окрема кнопка`
                    : "")
            }
            onClick={() => delData(false)}
          >
            {busy === "del" ? "Видаляю…" : armed === "del" ? "⚠ Точно? Натисни ще раз" : `Видалити кеш (${mbText(res.mb)})`}
          </ActionButton>
        </PanelSectionRow>
      )}
      {freed !== null && keptHelix > 0 && (
        <PanelSectionRow>
          <ActionButton
            danger
            disabled={!!busy}
            description={
              delErr
                ? `Не видалено: ${delErr}`
                : "Файли HelixSR, які AutoFPS переніс із тек ігор, коли брав FSR 4 на себе (~/.local/share/autofps/hlx/helixsr-takeover). AutoFPS їх не використовує; видаляй, лише якщо HelixSR тобі більше не потрібен"
            }
            onClick={() => delData(true)}
          >
            {busy === "helix" ? "Видаляю…" : armed === "helix" ? "⚠ Точно? Натисни ще раз" : `Видалити й колишні файли HelixSR (${mbText(keptHelix)})`}
          </ActionButton>
        </PanelSectionRow>
      )}
      {res?.changed && <Note>Тепер видали AutoFPS у Decky: ⚙ → Плагіни → AutoFPS → Видалити</Note>}
    </PanelSection>
  );
}
