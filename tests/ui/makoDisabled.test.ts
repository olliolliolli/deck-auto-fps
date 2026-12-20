import { describe, expect, it } from "vitest";
import { isMakoDisabled, setMakoDisabled } from "../../src/launchOptions";

describe("DISABLE_MAKO=1 (0.99.4)", () => {
  it("вимкнення: прибирає mako-run і ставить змінну перед %command%", () => {
    expect(setMakoDisabled("%command%", true)).toBe("DISABLE_MAKO=1 %command%");
    expect(setMakoDisabled("~/.local/bin/mako-run %command% -dx11", true)).toBe("DISABLE_MAKO=1 %command% -dx11");
    expect(setMakoDisabled("", true)).toBe("DISABLE_MAKO=1 %command%");
    expect(isMakoDisabled("DISABLE_MAKO=1 %command%")).toBe(true);
  });
  it("увімкнення: змінну прибрано, решта лишається", () => {
    expect(setMakoDisabled("DISABLE_MAKO=1 FOO=2 %command%", false)).toBe("FOO=2 %command%");
    expect(isMakoDisabled("FOO=2 %command%")).toBe(false);
  });
  it("не дублює", () => {
    expect(setMakoDisabled("DISABLE_MAKO=1 %command%", true)).toBe("DISABLE_MAKO=1 %command%");
  });
});
