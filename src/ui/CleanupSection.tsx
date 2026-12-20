// Прибирання (0.93): залишки ігор, яких уже немає в Steam, — сканування й видалення вибраного

import { PanelSection, PanelSectionRow } from "@decky/ui";
import { callable, toaster } from "@decky/api";
import { useEffect, useRef, useState } from "react";
import { appOverview, runningAppId } from "../steamApps";
import { C } from "./theme";
import { ActionButton, AToggle, Label, Note } from "./widgets";

export type CleanItem = {
  id: string;
  kind: "autofps_files" | "shadercache" | "game_dir" | "prefix" | "autofps_data";
  appid: number;
  name: string;
  path: string;
  size: number;
  safe: boolean;
  note: string;
  pending: boolean;
  approx?: boolean;
  within?: string;
};
export type CleanSnap = { items: CleanItem[]; error: string | null; pending: number; t: number };
type DeleteResp = { ok: boolean; freed: number; deleted: string[]; errors: string[]; data_appids: string[] };

/** 1.0: залишки чужих програм (lsfg-vk, HelixSR, поставлені вручну) — від бекенда (A1). */
export type ForeignItem = { id: string; title: string; mb: number; paths: string[]; note?: string };
type ForeignList = { ok: boolean; items?: ForeignItem[]; error?: string };
type ForeignResp = { ok: boolean; removed?: string[]; errors?: string[] };
const foreignLeftovers = callable<[], ForeignList>("foreign_leftovers");
const foreignCleanup = callable<[ids: string[]], ForeignResp>("foreign_cleanup");

const cleanupScan = callable<[running?: number | null], CleanSnap>("cleanup_scan");
const cleanupState = callable<[], CleanSnap>("cleanup_state");
const cleanupDelete = callable<[ids: string[], running?: number | null], DeleteResp>("cleanup_delete");

const KINDS: [CleanItem["kind"], string][] = [
  ["autofps_files", "Файли AutoFPS у видалених іграх"],
  ["shadercache", "Кеш шейдерів"],
  ["game_dir", "Теки видалених ігор"],
  ["prefix", "Префікси Proton (compatdata)"],
  ["autofps_data", "Записи AutoFPS про видалені ігри"],
];

/** 1536 → «1,5 КБ»; ГБ — з одним знаком. */
export function fmtSize(b: number): string {
  const u: [number, string][] = [[2 ** 30, "ГБ"], [2 ** 20, "МБ"], [2 ** 10, "КБ"]];
  for (const [k, s] of u) {
    if (b >= k) return `${(b / k).toFixed(b >= 10 * k || s === "КБ" ? 0 : 1).replace(".", ",")} ${s}`;
  }
  return `${Math.max(0, Math.round(b))} Б`;
}

/** Назва з бібліотеки Steam (гру видалено, але вона лишається у власних) — інакше що дав бекенд. */
function title(it: CleanItem): string {
  if (it.appid > 0) {
    const n = appOverview(it.appid)?.display_name;
    if (n) return n;
  }
  return it.name;
}

/** Розмір вибраного без подвійного рахунку (наші файли в теці, яку теж вибрано). */
export function selectedSize(items: CleanItem[], sel: Set<string>): number {
  return items.filter((i) => sel.has(i.id) && !(i.within && sel.has(i.within))).reduce((s, i) => s + i.size, 0);
}

export const defaultSelection = (items: CleanItem[]) => new Set(items.filter((i) => i.safe).map((i) => i.id));

/** «Залишки інших програм»: показується, лише якщо бекенд щось знайшов; прибирає вибране після
 *  другого натискання. reloadKey — повторне сканування з «Прибирання». */
export function ForeignLeftovers({ reloadKey, blocked }: { reloadKey: number; blocked: boolean }) {
  const [items, setItems] = useState<ForeignItem[]>([]);
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [armed, setArmed] = useState(false);
  const armT = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(armT.current), []);
  const load = async () => {
    try {
      const r = await foreignLeftovers();
      const list = (r?.ok !== false && Array.isArray(r?.items) ? r.items : []).filter((i) => i && typeof i.id === "string");
      setItems(list);
      setSel(new Set(list.map((i) => i.id)));
    } catch {
      setItems([]);                                     // бекенд без цієї функції або збій — розділ не показуємо
    }
  };
  useEffect(() => {
    load();
  }, [reloadKey]);
  if (!items.length) return null;
  const chosen = items.filter((i) => sel.has(i.id));
  const mb = chosen.reduce((s, i) => s + (Number(i.mb) || 0), 0);
  const run = async () => {
    if (!armed) {
      setArmed(true);
      window.clearTimeout(armT.current);
      armT.current = window.setTimeout(() => setArmed(false), 8000);
      return;
    }
    setArmed(false);
    setBusy(true);
    try {
      const r = await foreignCleanup(chosen.map((i) => i.id));
      if (!r) throw new Error("бекенд не відповів");
      const errs = r.errors ?? [];
      const removed = r.removed ?? [];
      toaster.toast({
        title: "AutoFPS: прибирання",
        body: (removed.length ? `Прибрано: ${removed.length} ${removed.length === 1 ? "шлях" : removed.length <= 4 ? "шляхи" : "шляхів"}` : "Нічого не прибрано") +
          (errs.length ? `. Не вдалося: ${errs.join("; ").slice(0, 200)}` : ""),
      });
    } catch (e) {
      toaster.toast({ title: "AutoFPS", body: `Не вдалося: ${String(e instanceof Error ? e.message : e)}` });
    } finally {
      setBusy(false);
      await load();
    }
  };
  return (
    <div data-testid="cleanup-foreign">
      <Label>Залишки інших програм · {fmtSize(items.reduce((s, i) => s + (Number(i.mb) || 0), 0) * 2 ** 20)}</Label>
      <Note>Файли програм, поставлених окремо від AutoFPS (lsfg-vk, HelixSR вручну тощо). Прибирає лише вибране і після підтвердження. Під час гри HelixSR не прибирається</Note>
      {items.map((it) => (
        <div key={it.id}>
          <AToggle
            label={`${it.title || it.id} · ${fmtSize((Number(it.mb) || 0) * 2 ** 20)}`}
            checked={sel.has(it.id)}
            disabled={busy}
            onChange={(v) => {
              setArmed(false);
              setSel((s) => {
                const n = new Set(s);
                if (v) n.add(it.id);
                else n.delete(it.id);
                return n;
              });
            }}
          />
          <div style={{ ...C.dim, padding: "0 2px 4px" }}>
            {it.note ? `${it.note}. ` : ""}
            {(it.paths ?? []).slice(0, 3).join(", ")}
            {(it.paths?.length ?? 0) > 3 ? ` і ще ${it.paths.length - 3}` : ""}
          </div>
        </div>
      ))}
      <PanelSectionRow>
        <ActionButton
          danger
          disabled={busy || blocked || !chosen.length}
          description={blocked ? "Під час гри прибирання недоступне — закрий гру" : undefined}
          onClick={run}
        >
          {busy ? "Прибираю…" : armed ? `⚠ Точно прибрати ${chosen.length}? Натисни ще раз` : `Прибрати вибране (${fmtSize(mb * 2 ** 20)})`}
        </ActionButton>
      </PanelSectionRow>
    </div>
  );
}

export function CleanupSection({ gameRunning }: { gameRunning: boolean }) {
  const [snap, setSnap] = useState<CleanSnap | null>(null);
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState<"" | "scan" | "delete">("");
  const [armed, setArmed] = useState(false);
  const [foreignKey, setForeignKey] = useState(0);
  const armT = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(armT.current), []);

  const scan = async () => {
    setBusy("scan");
    setArmed(false);
    setForeignKey((k) => k + 1);
    try {
      const r = await cleanupScan(runningAppId());
      setSnap(r);
      setSel(defaultSelection(r.items ?? []));
    } catch (e) {
      toaster.toast({ title: "AutoFPS", body: `Сканування не вдалося: ${String(e)}` });
    } finally {
      setBusy("");
    }
  };

  // великі теки бекенд дораховує у фоні — підтягуємо розміри, поки є «рахую…»
  const pending = snap?.pending ?? 0;
  useEffect(() => {
    if (!pending) return;
    const t = window.setInterval(async () => {
      try {
        const r = await cleanupState();
        if (r) setSnap(r);
      } catch {
        /* наступного разу */
      }
    }, 1500);
    return () => window.clearInterval(t);
  }, [pending]);

  const items = snap?.items ?? [];
  const total = selectedSize(items, sel);
  const nSel = items.filter((i) => sel.has(i.id)).length;
  const blocked = gameRunning || !!runningAppId();

  const remove = async () => {
    if (!armed) {
      setArmed(true);
      window.clearTimeout(armT.current);
      armT.current = window.setTimeout(() => setArmed(false), 8000);
      return;
    }
    setArmed(false);
    setBusy("delete");
    try {
      const ids = items.filter((i) => sel.has(i.id)).map((i) => i.id);
      const r = await cleanupDelete(ids, runningAppId());
      toaster.toast({
        title: "AutoFPS: прибирання",
        body: `Звільнено ${fmtSize(r.freed ?? 0)}` + (r.errors?.length ? `. Не вдалося: ${r.errors.join("; ").slice(0, 200)}` : ""),
      });
    } catch (e) {
      toaster.toast({ title: "AutoFPS", body: `Не вдалося: ${String(e)}` });
    } finally {
      setBusy("");
    }
    await scan();
  };

  const toggle = (id: string, v: boolean) => {
    setArmed(false);
    setSel((s) => {
      const n = new Set(s);
      if (v) n.add(id);
      else n.delete(id);
      return n;
    });
  };

  return (
    <PanelSection title="Прибирання">
      <Note>Шукає залишки ігор, яких уже немає в Steam: кеш шейдерів, префікси Proton (там можуть бути сейви), теки, файли й записи AutoFPS. Видаляє лише вибране і після підтвердження</Note>
      <PanelSectionRow>
        <ActionButton disabled={!!busy} onClick={scan}>
          {busy === "scan" ? "Сканую…" : snap ? "Сканувати ще раз" : "Сканувати"}
        </ActionButton>
      </PanelSectionRow>
      {snap?.error && <Note><span style={{ color: "#ff6b6b" }}>{snap.error}</span></Note>}
      {snap && !snap.error && items.length === 0 && <Note>✓ Залишків видалених ігор не знайдено</Note>}
      {KINDS.map(([kind, label]) => {
        const group = items.filter((i) => i.kind === kind);
        if (!group.length) return null;
        const sum = group.reduce((s, i) => s + i.size, 0);
        return (
          <div key={kind} data-testid={`cleanup-${kind}`}>
            <Label>
              {label} · {group.some((i) => i.pending) ? "≥ " : ""}{fmtSize(sum)}
            </Label>
            {group.map((it) => (
              <div key={it.id}>
                <AToggle
                  label={`${title(it)} · ${it.pending ? "рахую…" : `${it.approx ? "≥ " : ""}${fmtSize(it.size)}`}`}
                  checked={sel.has(it.id)}
                  disabled={!!busy}
                  onChange={(v) => toggle(it.id, v)}
                />
                <div style={{ ...C.dim, padding: "0 2px 4px", color: it.safe ? C.dim.color : "#ff6b6b" }}>
                  {it.safe ? it.note : `⚠ ${it.note}`}
                </div>
              </div>
            ))}
          </div>
        );
      })}
      {items.length > 0 && (
        <PanelSectionRow>
          <ActionButton
            danger
            disabled={!!busy || blocked || nSel === 0}
            description={blocked ? "Під час гри видалення недоступне — закрий гру" : undefined}
            onClick={remove}
          >
            {busy === "delete"
              ? "Видаляю…"
              : armed
                ? `⚠ Точно видалити ${nSel}? Натисни ще раз`
                : `Видалити вибране (${fmtSize(total)})`}
          </ActionButton>
        </PanelSectionRow>
      )}
      <ForeignLeftovers reloadKey={foreignKey} blocked={blocked} />
    </PanelSection>
  );
}
