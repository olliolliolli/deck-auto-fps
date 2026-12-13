// Параметри запуску Steam (src/launchOptions.ts) — за зразком steamLaunchOptions.test.ts з decky-lsfg-vk.
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  addWrapper,
  hasLsfg,
  hasWrapper,
  isOldWrapper,
  isShortcut,
  readLaunchOptions,
  removeFgLaunchers,
  removeWrapper,
  WRAPPER,
  writeLaunchOptions,
} from "../../src/launchOptions";

const MAKO = "~/.local/bin/mako-run";

describe("addWrapper / removeWrapper", () => {
  it("порожні параметри", () => {
    expect(addWrapper("")).toBe(`${WRAPPER} %command%`);
    expect(removeWrapper(`${WRAPPER} %command%`)).toBe("");
  });

  it("змінні середовища й інші обгортки лишаються, обгортка — перед %command%", () => {
    expect(addWrapper("PROTON_LOG=1 gamemoderun %command% -dx12")).toBe(`PROTON_LOG=1 gamemoderun ${WRAPPER} %command% -dx12`);
  });

  it("аргументи без %command% зберігаються після нього", () => {
    expect(addWrapper("-skipintro")).toBe(`${WRAPPER} %command% -skipintro`);
    expect(removeWrapper(`${WRAPPER} %command% -skipintro`)).toBe("-skipintro");
  });

  it("повторне додавання нічого не дублює", () => {
    const once = addWrapper("%command%");
    expect(addWrapper(once)).toBe(once);
  });

  it("стара форма (bash …/AutoFPS/bin/autofps) оновлюється до нової", () => {
    const old = "bash /home/deck/homebrew/plugins/AutoFPS/bin/autofps %command%";
    expect(hasWrapper(old)).toBe(true);
    expect(isOldWrapper(old)).toBe(true);
    expect(addWrapper(old)).toBe(`${WRAPPER} %command%`);
    expect(isOldWrapper(addWrapper(old))).toBe(false);
  });

  it("лаунчер MAKO стає першим; інший лаунчер FG замінюється", () => {
    expect(addWrapper("%command%", MAKO)).toBe(`${MAKO} ${WRAPPER} %command%`);
    expect(addWrapper(`~/lsfg ${WRAPPER} %command%`, MAKO)).toBe(`${MAKO} ${WRAPPER} %command%`);
    expect(addWrapper(`${MAKO} ${WRAPPER} %command%`, MAKO)).toBe(`${MAKO} ${WRAPPER} %command%`);
  });
});

describe("лаунчери генерації кадрів", () => {
  it("hasLsfg / removeFgLaunchers", () => {
    expect(hasLsfg(`~/.lsfg ${WRAPPER} %command%`)).toBe(true);
    expect(hasLsfg(`${WRAPPER} %command%`)).toBe(false);
    expect(hasLsfg(`${MAKO} %command%`, MAKO)).toBe(true);
    expect(hasLsfg(`~/lsfg %command%`, MAKO)).toBe(false);
    expect(removeFgLaunchers(`${MAKO} ~/.lsfg ${WRAPPER} %command%`)).toBe(`${WRAPPER} %command%`);
  });

  it("isShortcut — верхня половина u32", () => {
    expect(isShortcut(1091500)).toBe(false);
    expect(isShortcut(0x80000001)).toBe(true);
  });
});

// ------------------------------------------------------------------ SteamClient

type Details = { unAppID?: number; strLaunchOptions?: string; strShortcutLaunchOptions?: string } | null;

function fakeSteam(initial: Record<number, string>, opts: { signed?: boolean; extra?: Details[] } = {}) {
  const state = { ...initial };
  const writes: [string, number, string][] = [];
  const unregister = vi.fn();
  const Apps = {
    RegisterForAppDetails: (appid: number, cb: (d: Details) => void) => {
      for (const d of opts.extra ?? []) cb(d);
      const id = opts.signed ? appid | 0 : appid;
      const v = state[appid] ?? "";
      cb(isShortcut(appid) ? { unAppID: id, strShortcutLaunchOptions: v, strLaunchOptions: "WRONG" } : { unAppID: id, strLaunchOptions: v });
      return { unregister };
    },
    SetAppLaunchOptions: (appid: number, v: string) => {
      writes.push(["app", appid, v]);
      state[appid] = v;
    },
    SetShortcutLaunchOptions: (appid: number, v: string) => {
      writes.push(["shortcut", appid, v]);
      state[appid] = v;
    },
  };
  (globalThis as Record<string, unknown>).SteamClient = { Apps };
  return { state, writes, unregister, Apps };
}

describe("readLaunchOptions / writeLaunchOptions", () => {
  afterEach(() => vi.useRealTimers());

  it("звичайна гра — strLaunchOptions, реєстрацію знято", async () => {
    const s = fakeSteam({ 1091500: "%command% --launcher-skip" });
    expect(await readLaunchOptions(1091500)).toBe("%command% --launcher-skip");
    await new Promise((r) => setTimeout(r, 5));
    expect(s.unregister).toHaveBeenCalledTimes(1);
  });

  it("ярлик (знаковий int32 від Steam) — окреме поле strShortcutLaunchOptions", async () => {
    const id = 0x9a3b2c1d;
    fakeSteam({ [id]: "launch-game abc" }, { signed: true });
    expect(await readLaunchOptions(id)).toBe("launch-game abc");
  });

  it("дані іншої гри ігноруються; без номера — запасний варіант після тайм-ауту", async () => {
    vi.useFakeTimers();
    (globalThis as Record<string, unknown>).SteamClient = {
      Apps: {
        RegisterForAppDetails: (_a: number, cb: (d: Details) => void) => {
          cb(null);
          cb({ unAppID: 42, strLaunchOptions: "чуже" });
          cb({ strLaunchOptions: "без номера" });
          return { unregister: vi.fn() };
        },
      },
    };
    const p = readLaunchOptions(7);
    await vi.advanceTimersByTimeAsync(3000);
    await expect(p).resolves.toBe("без номера");
  });

  it("Steam мовчить — помилка «Steam не відповів»", async () => {
    vi.useFakeTimers();
    (globalThis as Record<string, unknown>).SteamClient = { Apps: { RegisterForAppDetails: () => ({ unregister: vi.fn() }) } };
    const p = readLaunchOptions(7);
    const check = expect(p).rejects.toThrow("Steam не відповів");
    await vi.advanceTimersByTimeAsync(3000);
    await check;
  });

  it("запис гри / ярлика в правильне поле і перевірка читанням", async () => {
    const s = fakeSteam({ 10: "", [0x80000005]: "" });
    expect(await writeLaunchOptions(10, `${WRAPPER} %command%`)).toBe(true);
    expect(await writeLaunchOptions(0x80000005, "x %command%")).toBe(true);
    expect(s.writes).toEqual([
      ["app", 10, `${WRAPPER} %command%`],
      ["shortcut", 0x80000005, "x %command%"],
    ]);
  });

  it("Steam не зберіг — false (після 10 перевірок)", async () => {
    vi.useFakeTimers();
    const s = fakeSteam({ 10: "старе" });
    s.Apps.SetAppLaunchOptions = () => undefined;            // запис мовчки ігнорується
    const p = writeLaunchOptions(10, "нове");
    await vi.advanceTimersByTimeAsync(10 * 200);
    await expect(p).resolves.toBe(false);
  });
});
