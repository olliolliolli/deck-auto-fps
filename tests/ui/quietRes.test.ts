import { describe, expect, it } from "vitest";
import { appliedQuietRes, planQuietRes, settleQuietRes } from "../../src/quietRes";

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

  it("Steam не відповів (null) — гру не чіпаємо, пам'ять лишаємо", () => {
    expect(planQuietRes({ "7": "1440x900" }, {}, { "7": null })).toEqual({ ops: [], next: {} });
    expect(planQuietRes({ "7": "1440x900" }, { "7": "1440x900" }, { "7": null })).toEqual({ ops: [], next: { "7": "1440x900" } });
    expect(planQuietRes({}, { "7": "1440x900" }, { "7": null })).toEqual({ ops: [], next: { "7": "1440x900" } });
  });

  it("відхилений SetAppResolutionOverride: 1440×900 — не наша, «Default» — спробуємо ще", () => {
    const prev = { "8": "1440x900" };
    const next = settleQuietRes({ "7": "1440x900" }, prev, [
      { appid: "7", res: "1440x900" },
      { appid: "8", res: "Default" },
    ]);
    expect(next).toEqual({ "8": "1440x900" });
  });

  it("бекенду — лише ігри, де 1440×900 справді від нас", () => {
    expect(appliedQuietRes({ "7": "1440x900", "9": "1440x900" }, { "7": "1440x900", "8": "1440x900" })).toEqual(["7"]);
  });
});
