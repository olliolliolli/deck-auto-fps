// Синя картка профілю на вкладці «Гра»: фаза, ліміт, вати, жовтий знак «ліміт не діє»

import { profileSummary } from "../format";
import type { Status } from "../types";
import { C } from "./theme";
import { Check } from "./widgets";

export function ProfileCard({ st }: { st: Status }) {
  const { running, auto, sub, title, limitWarn, chip } = profileSummary(st);
  return (
    <div
      style={{
        border: `2px solid ${C.accent}`,
        background: "rgba(26,159,255,0.10)",
        borderRadius: "12px",
        padding: "10px 12px",
        display: "flex",
        gap: "10px",
        alignItems: "center",
        marginTop: "10px",
      }}
    >
      <Check color={C.accent} size={26} />
      <div style={{ minWidth: 0 }}>
        <div style={{ display: "flex", flexWrap: "wrap", gap: "4px 8px", alignItems: "center" }}>
          <div style={{ fontSize: "15px", fontWeight: 800, textTransform: "uppercase" }}>{title}</div>
          <div
            style={{
              fontSize: "10px",
              fontWeight: 800,
              padding: "2px 7px",
              borderRadius: "999px",
              background: C.accent,
              color: "#fff",
              textTransform: "uppercase",
            }}
          >
            {auto ? "авто" : "вручну"}
          </div>
          {limitWarn && (
            <div
              style={{
                fontSize: "10px",
                fontWeight: 800,
                padding: "2px 7px",
                borderRadius: "999px",
                background: "rgba(255,181,71,0.18)",
                border: `1px solid ${C.warn}`,
                color: C.warn,
                whiteSpace: "nowrap",
              }}
            >
              ⚠ {chip}
            </div>
          )}
        </div>
        <div style={{ ...C.dim, marginTop: "2px" }}>
          {sub.join(" • ")}
          {running && st.fps_now != null ? ` • зараз ${Math.round(st.fps_now)}` : ""}
        </div>
        {limitWarn && st.limit_note && <div style={{ ...C.dim, color: C.warn, marginTop: "2px" }}>{st.limit_note}</div>}
      </div>
    </div>
  );
}

