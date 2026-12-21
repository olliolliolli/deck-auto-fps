// 1.0.6: «Якщо 40 FPS недосяжні — дозволити до N» (вкладка «Гра», ліміт для цієї гри) і нові рядки картки.
import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { GameLimit } from "../../src/types";
import { LastGameCard } from "../../src/ui/LastGameCard";
import { LowFloor } from "../../src/ui/LowFloor";
import { callsOf, onCall } from "./mocks/decky-api";

const limit = (over: Partial<GameLimit> = {}): GameLimit => ({
  bat: "40", ac: "60", bat_src: "game", ac_src: "all", all_bat: "40", all_ac: "60", now: "40", src: "game",
  low_floor: null, low_base: null, low_opts: [36, 35, 32, 30], ...over,
});

describe("LowFloor", () => {
  it("вимкнено за замовчуванням; вибір «до 35» — бекенд set_game_low_floor", async () => {
    onCall("set_game_low_floor", () => true);
    render(<LowFloor appid="3050900" own="40" limit={limit()} />);
    expect(screen.getByText("Якщо 40 FPS недосяжні")).toBeTruthy();
    expect(screen.getByText(/Вимкнено — ліміт не знижується/)).toBeTruthy();
    await act(async () => {
      fireEvent.click(screen.getByText("до 35"));
    });
    expect(callsOf("set_game_low_floor")).toEqual([["3050900", 35]]);
    expect(screen.getByText(/Дозволено до 35/)).toBeTruthy();
  });

  it("«Ні» — вимкнути (null); збережена нижча ціль — пояснення", async () => {
    onCall("set_game_low_floor", () => true);
    render(<LowFloor appid="7" own="40" limit={limit({ low_floor: 35, low_base: 36 })} />);
    expect(screen.getByText(/Зараз діє 36 FPS: 40 гра не тримала/)).toBeTruthy();
    await act(async () => {
      fireEvent.click(screen.getByText("Ні"));
    });
    expect(callsOf("set_game_low_floor")).toEqual([["7", null]]);
  });

  it("лише варіанти бекенду (MAKO ×2: вихід у межах VRR)", () => {
    render(<LowFloor appid="7" own="30" limit={limit({ now: "30", low_opts: [] })} />);
    expect(screen.queryByText(/^до /)).toBeNull();
  });
});

describe("LastGameCard 1.0.6", () => {
  it("рядки «причина ривків» і «нижча ціль»", () => {
    render(<LastGameCard lg={{ fps: 35.1, target: 35, why: [], spikes: "Ривки (20): переважно пам'ять — 12 з 20",
      low: "Ліміт 35 замість 40: 40 гра не тримала навіть після підбору графіки й живлення, а 35 тримає рівно" }} />);
    expect(screen.getByTestId("last-game-spikes").textContent).toMatch(/переважно пам'ять/);
    expect(screen.getByTestId("last-game-low").textContent).toMatch(/Ліміт 35 замість 40/);
  });
});
