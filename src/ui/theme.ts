// Кольори й стилі AutoFPS

export const C = {
  card: { background: "rgba(255,255,255,0.05)", borderRadius: "12px", padding: "10px 12px" } as const,
  dim: { fontSize: "12px", lineHeight: "16px", color: "#9aa7b8", overflowWrap: "anywhere" } as const,   // довгі шляхи / параметри запуску не виходять за ширину
  label: {
    fontSize: "11px",
    fontWeight: 700,
    letterSpacing: "0.08em",
    color: "#8fa3bf",
    textTransform: "uppercase",
    margin: "12px 0 6px",
  } as const,
  accent: "#1a9fff",
  grad: "linear-gradient(135deg,#5b6cff,#b24bff)",     // фірмовий градієнт AutoFPS (як у значку)
  ok: "#4cd964",
  warn: "#ffb547",
  pill: "rgba(255,255,255,0.08)",
};
