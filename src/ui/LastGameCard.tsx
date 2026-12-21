// 1.0.4: компактна картка «Остання гра» на вкладці «Гра» (під карткою профілю): виміряний FPS гри / ціль,
// вати APU / системи, відеопам'ять, роздільність / рендер і 1–2 рядки пояснення. Дані — get_status → last_game.

import type { LastGame } from "../types";
import { C } from "./theme";

const res = (r?: string | null) => (r ? r.replace("x", "×") : "");

/** Рядки «назва — значення» картки (лише відомі дані). */
export function lastGameRows(lg: LastGame): [string, string][] {
  const rows: [string, string][] = [];
  if (lg.fps != null) {
    const low = lg.low1 != null ? ` · 1% low ${Math.round(lg.low1)}` : "";
    rows.push(["FPS гри", `${lg.fps.toFixed(1)}${lg.target ? ` / ${lg.target}` : ""}${low}`]);
  }
  const w: string[] = [];
  if (lg.soc_w != null) w.push(`${lg.soc_w.toFixed(1)} Вт APU`);
  if (lg.sys_w != null) w.push(`${lg.sys_w.toFixed(1)} Вт системи`);
  if (w.length) rows.push(["Живлення", w.join(" · ")]);
  if (lg.gtt_peak != null) {
    rows.push([
      "Пам'ять GPU",
      lg.gtt_total_gb ? `${(lg.gtt_peak * lg.gtt_total_gb).toFixed(1)} / ${lg.gtt_total_gb} ГБ` : `${Math.round(lg.gtt_peak * 100)} %`,
    ]);
  }
  if (lg.res) rows.push(["Роздільність", lg.render && lg.render !== lg.res ? `${res(lg.res)} · рендер ${res(lg.render)}` : res(lg.res)]);
  return rows;
}

export function LastGameCard({ lg }: { lg: LastGame | null | undefined }) {
  if (!lg) return null;
  const rows = lastGameRows(lg);
  if (!rows.length && !(lg.why || []).length && !lg.power && !lg.spikes && !lg.low) return null;
  const mins = lg.dur ? Math.max(1, Math.round(lg.dur / 60)) : null;
  const miss = lg.fps != null && !!lg.target && lg.fps < lg.target * 0.95;
  return (
    <div style={{ ...C.card, marginTop: "8px" }} data-testid="last-game">
      <div style={{ ...C.heading, marginBottom: "2px" }}>Остання гра{mins ? ` · ${mins} хв` : ""}</div>
      {rows.map(([k, v]) => (
        <div key={k} style={{ display: "flex", justifyContent: "space-between", gap: "8px", fontSize: "13px", lineHeight: "19px" }}>
          <span style={{ color: "#c5c6e0" }}>{k}</span>
          <span style={{ fontWeight: 700, color: k === "FPS гри" && miss ? C.warn : C.text, textAlign: "right" }}>{v}</span>
        </div>
      ))}
      {(lg.why || []).slice(0, 2).map((t, i) => (
        <div key={i} style={{ ...C.dim, marginTop: "4px", color: i === 0 && miss ? C.warn : "#c5c6e0" }}>
          {i === 0 && miss ? "⚠ " : ""}
          {t}
        </div>
      ))}
      {[lg.power, lg.spikes, lg.low].filter(Boolean).map((t, i) => (
        <div key={`x${i}`} style={{ ...C.dim, marginTop: "4px" }} data-testid={["last-game-power", "last-game-spikes", "last-game-low"][[lg.power, lg.spikes, lg.low].indexOf(t)]}>
          {t}
        </div>
      ))}
    </div>
  );
}
