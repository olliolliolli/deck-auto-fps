// Кольори й стилі AutoFPS — фіолетово-індиго, у тон Lenovo Legion Go S

export const C = {
  card: {
    background: "linear-gradient(180deg, rgba(124,92,255,0.08), rgba(124,92,255,0.03))",
    border: "1px solid rgba(140,110,255,0.16)",
    borderRadius: "12px",
    padding: "10px 12px",
  } as const,
  dim: { fontSize: "12px", lineHeight: "16px", color: "#a6a8c8", overflowWrap: "anywhere" } as const,   // довгі шляхи / параметри запуску не виходять за ширину
  label: {
    fontSize: "11px",
    fontWeight: 700,
    letterSpacing: "0.12em",
    color: "#a89ddc",
    textTransform: "uppercase",
    margin: "12px 0 6px",
  } as const,
  accent: "#6c5cff",                                          // основний колір (вибране, позначки)
  grad: "linear-gradient(135deg,#4f6bff,#9a4dff)",           // фірмовий градієнт AutoFPS (значок, активне)
  glow: "0 0 14px rgba(124,92,255,0.55)",                     // світіння активного елемента
  tint: "rgba(124,92,255,0.16)",                              // напівпрозоре тло кнопок дії
  edge: "rgba(140,110,255,0.45)",                             // рамка кнопок дії
  focus: "0 0 14px rgba(150,110,255,0.95)",                   // підсвітка фокусу геймпада
  text: "#ece9ff",
  ok: "#4cd964",
  warn: "#ffb547",
  pill: "rgba(140,120,255,0.10)",
};
