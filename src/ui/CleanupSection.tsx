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

export function CleanupSection({ gameRunning }: { gameRunning: boolean }) {
  const [snap, setSnap] = useState<CleanSnap | null>(null);
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState<"" | "scan" | "delete">("");
  const [armed, setArmed] = useState(false);
  const armT = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(armT.current), []);

  const scan = async () => {
    setBusy("scan");
    setArmed(false);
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
    }
    setBusy("");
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
    </PanelSection>
  );
}
