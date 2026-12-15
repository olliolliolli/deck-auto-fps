// Чисті функції інтерфейсу (src/format.ts).
import { describe, expect, it } from "vitest";
import { FPS_MIN, fpsSpan, fpsToMode, fpsToPos, gamePickerOptions, hasMako, hhmm, hm, smoothText, withBuild } from "../../src/format";
import type { Game } from "../../src/types";

describe("hm / hhmm / withBuild / hasMako", () => {
  it("hm", () => {
    expect(hm(100)).toBe("1 год 40 хв");
    expect(hm(59.6)).toBe("60 хв");
    expect(hm(0)).toBe("0 хв");
    expect(hm(120)).toBe("2 год 0 хв");
  });

  it("hhmm — місцевий час з нулями", () => {
    const t = new Date(2026, 11, 13, 7, 5).getTime() / 1000;
    expect(hhmm(t)).toBe("07:05");
  });

  it("withBuild", () => {
    expect(withBuild("0.87.0", 168)).toBe("0.87.0 (збірка 168)");
    expect(withBuild("0.87.0", null)).toBe("0.87.0");
    expect(withBuild(null, 168)).toBeNull();
  });

  it("hasMako: mako-run і mako-launch", () => {
    expect(hasMako("~/.local/bin/mako-run ~/.local/bin/autofps-launch %command%")).toBe(true);
    expect(hasMako("/home/deck/.local/bin/mako-launch %command%")).toBe(true);
    expect(hasMako("~/.local/bin/autofps-launch %command%")).toBe(false);
  });
});

describe("повзунок FPS", () => {
  it("позиції: авто, 15…max, VRR лише якщо екран уміє", () => {
    expect(fpsSpan(120, false)).toEqual({ span: 106, last: 106 });
    expect(fpsSpan(120, true)).toEqual({ span: 106, last: 107 });
  });

  it("туди й назад для кожної позиції", () => {
    for (const vrr of [false, true]) {
      const { last } = fpsSpan(120, vrr);
      for (let p = 0; p <= last; p++) expect(fpsToPos(fpsToMode(p, 120, vrr), 120, vrr)).toBe(p);
    }
  });

  it("крайні значення", () => {
    expect(fpsToMode(0, 120, true)).toBe("auto");
    expect(fpsToMode(1, 120, true)).toBe(String(FPS_MIN));
    expect(fpsToMode(107, 120, true)).toBe("vrr");
    expect(fpsToMode(107, 120, false)).toBe("120");            // без VRR — не вище частоти екрана
    expect(fpsToPos("vrr", 60, false)).toBe(46);                // VRR без VRR-екрана → останній крок
    expect(fpsToPos("240", 120, false)).toBe(106);              // більше за екран → max
    expect(fpsToPos("5", 120, false)).toBe(1);                  // менше за 15 → 15
    expect(fpsToPos("сміття", 120, false)).toBe(0);             // невідоме → авто
  });
});

describe("gamePickerOptions", () => {
  const g = (appid: number, seen = 0, enabled = false): Game => ({ appid, name: `G${appid}`, seen, enabled });

  it("запущена, до 5 нещодавніх за часом, решта — без повторів", () => {
    const games = [g(1, 10), g(2, 70, true), g(3, 30), g(4, 40), g(5, 50), g(6, 60), g(7, 20), g(8)];
    const o = gamePickerOptions(games, 3);
    expect(o.map((x) => [x.data, x.group])).toEqual([
      [3, "Запущена"],
      [2, "Нещодавні"],
      [6, "Нещодавні"],
      [5, "Нещодавні"],
      [4, "Нещодавні"],
      [7, "Нещодавні"],
      [1, "Усі ігри"],
      [8, "Усі ігри"],
    ]);
    expect(o[1].label).toBe("G2 · AutoFPS");
    expect(new Set(o.map((x) => x.data)).size).toBe(games.length);
  });

  it("запущеної гри нема в списку — «Поточна гра (id)»", () => {
    const o = gamePickerOptions([g(1, 5)], 999);
    expect(o[0]).toEqual({ data: 999, label: "Поточна гра (999)", group: "Запущена" });
  });

  it("без запущеної гри", () => {
    expect(gamePickerOptions([g(1), g(2, 3)], null).map((x) => x.group)).toEqual(["Нещодавні", "Усі ігри"]);
  });
});

describe("smoothText (0.90)", () => {
  it("вирок і метрики", () => {
    expect(smoothText({ low1: 38.6, stutters_min: 1.2, verdict: "good" })).toBe("Кадри: рівно · 1% low 39 · ривків ~1/хв");
    expect(smoothText({ low1: 24, stutters_min: 9, verdict: "bad" })).toBe("Кадри: нерівно · 1% low 24 · ривків ~9/хв");
    expect(smoothText({ low1: 27, stutters_min: 0, verdict: null })).toBe("Кадри · 1% low 27 · ривків ~0/хв");
  });
});
