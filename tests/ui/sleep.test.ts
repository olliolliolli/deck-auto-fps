// Підписка на сон / пробудження з урахуванням різних версій клієнта Steam.
import { describe, expect, it, vi } from "vitest";
import { registerSleep } from "../../src/sleep";

const reg = () => {
  const unregister = vi.fn();
  let cb: ((...a: unknown[]) => void) | null = null;
  const fn = vi.fn((c: (...a: unknown[]) => void) => {
    cb = c;
    return { unregister };
  });
  return { fn, unregister, fire: (...a: unknown[]) => cb?.(...a) };
};

describe("registerSleep", () => {
  it("SteamOS 3.9.8: лише User.* — підписка через запасні назви", () => {
    const s = reg();
    const r = reg();
    const onS = vi.fn();
    const onR = vi.fn();
    const [used, off] = registerSleep(
      { System: {}, User: { RegisterForPrepareForSystemSuspendProgress: s.fn, RegisterForResumeSuspendedGamesProgress: r.fn } },
      onS,
      onR,
    );
    expect(used).toEqual(["User.RegisterForPrepareForSystemSuspendProgress", "User.RegisterForResumeSuspendedGamesProgress"]);
    s.fire({ progress: 1 });
    r.fire({ progress: 1 });
    expect(onS).toHaveBeenCalledWith();                     // аргументи Steam не передаються далі
    expect(onR).toHaveBeenCalledTimes(1);
    off();
    expect(s.unregister).toHaveBeenCalledTimes(1);
    expect(r.unregister).toHaveBeenCalledTimes(1);
  });

  it("System.* має перевагу, якщо є", () => {
    const sys = reg();
    const usr = reg();
    const [used] = registerSleep(
      { System: { RegisterForOnSuspendRequest: sys.fn }, User: { RegisterForPrepareForSystemSuspendProgress: usr.fn } },
      vi.fn(),
      vi.fn(),
    );
    expect(used).toEqual(["System.RegisterForOnSuspendRequest"]);
    expect(usr.fn).not.toHaveBeenCalled();
  });

  it("помилка в одній назві — пробує наступну; без SteamClient — нічого не ламає", () => {
    const usr = reg();
    const [used] = registerSleep(
      {
        System: {
          RegisterForOnSuspendRequest: () => {
            throw new Error("not implemented");
          },
        },
        User: { RegisterForPrepareForSystemSuspendProgress: usr.fn },
      },
      vi.fn(),
      vi.fn(),
    );
    expect(used).toEqual(["User.RegisterForPrepareForSystemSuspendProgress"]);
    const [none, off] = registerSleep(undefined, vi.fn(), vi.fn());
    expect(none).toEqual([]);
    expect(() => off()).not.toThrow();
  });
});
