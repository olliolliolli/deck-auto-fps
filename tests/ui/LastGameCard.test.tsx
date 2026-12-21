// 1.0.4: картка «Остання гра» — виміряний FPS / ціль, вати, відеопам'ять, роздільність / рендер, пояснення.
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { LastGame } from "../../src/types";
import { LastGameCard, lastGameRows } from "../../src/ui/LastGameCard";

const romeo: LastGame = {
  dur: 420,
  fps: 36.8,
  target: 40,
  low1: 26.4,
  held_pct: 62,
  soc_w: 24.7,
  sys_w: 35.49,
  gtt_peak: 0.925,
  gtt_total_gb: 8,
  res: "1440x900",
  render: "720x450",
  why: ["Гра не тримає ціль 40 навіть на максимальному живленні", "Наступний запуск — текстури нижче (відеопам'ять)"],
};

describe("LastGameCard", () => {
  it("гра не тримала ціль — FPS / ціль, вати, пам'ять, рендер і жовте пояснення", () => {
    render(<LastGameCard lg={romeo} />);
    expect(screen.getByText("Остання гра · 7 хв")).toBeTruthy();
    expect(screen.getByText("36.8 / 40 · 1% low 26")).toBeTruthy();
    expect(screen.getByText("24.7 Вт APU · 35.5 Вт системи")).toBeTruthy();
    expect(screen.getByText("7.4 / 8 ГБ")).toBeTruthy();
    expect(screen.getByText("1440×900 · рендер 720×450")).toBeTruthy();
    expect(screen.getByText(/⚠\s*Гра не тримає ціль 40/)).toBeTruthy();
    expect(screen.getByText(/Наступний запуск — текстури нижче/)).toBeTruthy();
  });

  it("лише відоме: без ват системи (від мережі) і без обсягу пам'яті — відсоток", () => {
    const rows = lastGameRows({ fps: 40, target: 40, soc_w: 18.2, gtt_peak: 0.5, res: "1920x1200", render: "1920x1200" });
    expect(rows).toEqual([
      ["FPS гри", "40.0 / 40"],
      ["Живлення", "18.2 Вт APU"],
      ["Пам'ять GPU", "50 %"],
      ["Роздільність", "1920×1200"],
    ]);
  });

  it("даних немає — картки немає", () => {
    const { container } = render(<LastGameCard lg={null} />);
    expect(container.textContent).toBe("");
    const r2 = render(<LastGameCard lg={{ why: [] }} />);
    expect(r2.container.textContent).toBe("");
  });

  it("ціль трималась — без жовтого знака, щонайбільше 2 рядки пояснення", () => {
    render(<LastGameCard lg={{ fps: 40, target: 40, why: ["Ціль 40 FPS трималась 96% часу", "a", "b"] }} />);
    expect(screen.queryByText(/⚠/)).toBeNull();
    expect(screen.getByText("Ціль 40 FPS трималась 96% часу")).toBeTruthy();
    expect(screen.queryByText("b")).toBeNull();
  });
});
