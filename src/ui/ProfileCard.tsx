// Картка профілю на вкладці «Гра»: фаза, ліміт, вати, жовтий знак «ліміт не діє»

import { profileSummary } from "../format";
import type { Status } from "../types";
import { C } from "./theme";
import { Check } from "./widgets";

export function ProfileCard({ st }: { st: Status }) {
  const { running, auto, sub, title, limitWarn, chip } = profileSummary(st);
  return (
    <div
      style={{
        ...C.card,
        position: "relative",
        overflow: "hidden",
        border: "1px solid transparent",
        // рамка-градієнт синьо-фіолетова поверх темного тла (як у Legion Go S)
        background: `linear-gradient(135deg, rgba(22,20,46,0.96), rgba(30,22,62,0.96)) padding-box, ${C.grad} border-box`,
        boxShadow: C.glow,
        display: "flex",
        gap: "8px",
        alignItems: "center",
        marginTop: "8px",
      }}
    >
      {/* діагональні смуги в правому нижньому куті */}
      <div
        style={{
          position: "absolute",
          right: "-18px",
          bottom: "-18px",
          width: "90px",
          height: "90px",
          background:
            "repeating-linear-gradient(135deg, rgba(140,90,255,0) 0 10px, rgba(140,90,255,0.11) 10px 22px)",
          transform: "skewX(-20deg)",
          pointerEvents: "none",
        }}
      />
      <Check color={C.grad} size={24} />
      <div style={{ minWidth: 0, position: "relative" }}>
        <div style={{ display: "flex", flexWrap: "wrap", gap: "4px 8px", alignItems: "center" }}>
          <div style={{ fontSize: "14px", lineHeight: "18px", fontWeight: 800 }}>{title}</div>
          <div
            style={{
              fontSize: "11px",
              fontWeight: 800,
              padding: "2px 7px",
              borderRadius: "999px",
              background: C.grad,
              boxShadow: C.glow,
              color: "#fff",
              textTransform: "uppercase",
            }}
          >
            {auto ? "авто" : "вручну"}
          </div>
          {limitWarn && (
            <div
              style={{
                fontSize: "11px",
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
        <div style={{ ...C.dim, marginTop: "4px", fontSize: "13px", lineHeight: "18px", fontWeight: 600, color: C.text }}>
          {sub.join(" • ")}
          {running && st.fps_now != null ? ` • зараз ${Math.round(st.fps_now)}` : ""}
        </div>
        {limitWarn && st.limit_note && <div style={{ ...C.dim, color: C.warn, marginTop: "2px" }}>{st.limit_note}</div>}
      </div>
    </div>
  );
}

