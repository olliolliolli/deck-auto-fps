import { describe, expect, it } from "vitest";
import { planQuietRes } from "../../src/quietRes";

describe("тихий режим: роздільність Steam для вимогливих ігор", () => {
  it("вимоглива гра — 1440×900, невимоглива — не чіпаємо", () => {
    const r = planQuietRes({ "7": "1440x900" }, {}, { "7": "Default", "8": "Default" });
    expect(r.ops).toEqual([{ appid: "7", res: "1440x900" }]);
    expect(r.next).toEqual({ "7": "1440x900" });
  });

  it("власна роздільність гравця важливіша", () => {
    const r = planQuietRes({ "7": "1440x900" }, {}, { "7": "1280x800" });
    expect(r.ops).toEqual([]);
    expect(r.next).toEqual({});
  });

  it("тихий режим вимкнено (або для гри) — повертаємо рідну лише там, де досі наша", () => {
    expect(planQuietRes({}, { "7": "1440x900" }, { "7": "1440x900" }).ops).toEqual([{ appid: "7", res: "Default" }]);
    expect(planQuietRes({}, { "7": "1440x900" }, { "7": "1280x800" }).ops).toEqual([]);
  });

  it("уже стоїть — без повторного запису", () => {
    const r = planQuietRes({ "7": "1440x900" }, { "7": "1440x900" }, { "7": "1440x900" });
    expect(r.ops).toEqual([]);
    expect(r.next).toEqual({ "7": "1440x900" });
  });
});
