// Кольори й стилі AutoFPS — фіолетово-індиго, у тон Lenovo Legion Go S

export const C = {
  card: {
    background: "linear-gradient(145deg,#22223e,#141625) padding-box, linear-gradient(120deg,#62599a,#343652 55%,#504078) border-box",
    border: "1px solid transparent",
    boxShadow: "inset 0 1px rgba(255,255,255,0.04)",
    boxSizing: "border-box",
    minWidth: 0,
    overflowWrap: "anywhere",
    fontVariantNumeric: "tabular-nums",
    color: "#f4f2ff",
    borderRadius: "12px",
    padding: "10px 12px",
  } as const,
  dim: { fontSize: "12px", lineHeight: "17px", color: "#c5c6e0", overflowWrap: "anywhere" } as const,
  heading: { fontSize: "14px", lineHeight: "18px", fontWeight: 700, marginBottom: "4px" } as const,
  metric: { fontSize: "17px", lineHeight: "22px", fontWeight: 800, color: "#fff", fontVariantNumeric: "tabular-nums" } as const,
  label: {
    fontSize: "12px",
    lineHeight: "16px",
    borderLeft: "3px solid #998aff",
    paddingLeft: "8px",
    fontWeight: 700,
    letterSpacing: "0.035em",
    color: "#d6cfff",
    margin: "12px 0 6px",
  } as const,
  accent: "#6c5cff",                                          // основний колір (вибране, позначки)
  grad: "linear-gradient(135deg,#4f6bff,#9a4dff)",           // фірмовий градієнт AutoFPS (значок, активне)
  glow: "inset 0 1px rgba(255,255,255,0.32), 0 2px 10px rgba(108,92,255,0.36)",
  tint: "rgba(124,92,255,0.16)",                              // напівпрозоре тло кнопок дії
  edge: "rgba(140,110,255,0.45)",                             // рамка кнопок дії
  focus: "0 0 0 1px #907bff, 0 0 10px rgba(139,112,255,0.8)",
  text: "#ece9ff",
  ok: "#4cd964",
  warn: "#ffb547",
  pill: "rgba(143,136,224,0.15)",
};
