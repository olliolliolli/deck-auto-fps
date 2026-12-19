// Димовий тест: index.tsx завантажується з @decky/ui / @decky/api, плагін реєструє й знімає слухачі.
import { act, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { addEventListener, callsOf, onCall, removeEventListener } from "./mocks/decky-api";

describe("плагін", () => {
  it("створюється, малює заголовок і прибирає за собою", async () => {
    vi.useFakeTimers();
    const unregister = vi.fn();
    const sleepUnreg = vi.fn();
    let suspendCb: (() => void) | null = null;
    (globalThis as Record<string, unknown>).SteamClient = {
      System: { UI: { RegisterForSystemKeyEvents: vi.fn(() => ({ unregister })) }, DisplayManager: {} },
      User: {
        RegisterForPrepareForSystemSuspendProgress: vi.fn((cb: () => void) => ((suspendCb = cb), { unregister: sleepUnreg })),
        RegisterForResumeSuspendedGamesProgress: vi.fn(() => ({ unregister: sleepUnreg })),
      },
      Apps: {
        // 7 — ставимо 1440×900; 8 — Steam не відповів; 9 — Steam відхилив зміну (проміс)
        GetResolutionOverrideForApp: vi.fn((id: number) => {
          if (id === 8) throw new Error("немає гри");
          return Promise.resolve("Default");
        }),
        SetAppResolutionOverride: vi.fn((id: number) => (id === 9 ? Promise.reject(new Error("ні")) : undefined)),
      },
    };
    onCall("quiet_res_state", () => ({ want: { "7": "1440x900", "8": "1440x900", "9": "1440x900" }, tv: false, res: "1440x900" }));
    onCall("display_state", () => ({ enabled: false, external: null, games: {}, handheld: {} }));
    onCall("mako_cap_pending", () => null);
    const factory = (await import("../../src/index")).default as unknown as () => {
      name: string;
      titleView: JSX.Element;
      onDismount: () => void;
    };
    const plugin = factory();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(plugin.name).toBe("AutoFPS");
    const events = addEventListener.mock.calls.map((c) => c[0]).sort();
    expect(events).toEqual(["autofps_display", "autofps_mako_cap", "autofps_mako_cap_restore", "autofps_quiet_res", "autofps_toast"]);
    expect(callsOf("display_state")).toHaveLength(1);
    expect(callsOf("quiet_res_state")).toHaveLength(1);       // тихий режим: роздільність Steam — при старті
    const steam = (globalThis as any).SteamClient.Apps.SetAppResolutionOverride.mock.calls.map((c: unknown[]) => c[0]);
    expect(steam).toEqual([7, 9]);                            // 8 (Steam не відповів) — не чіпаємо
    expect(callsOf("quiet_res_applied")).toEqual([[["7"]]]);  // бекенду — лише справді поставлене

    suspendCb!();                                            // Steam: «готую до сну» → бекенд on_suspend
    expect(callsOf("on_suspend")).toHaveLength(1);

    render(plugin.titleView);
    expect(screen.getByText("AutoFPS")).toBeTruthy();

    plugin.onDismount();
    expect(removeEventListener.mock.calls.map((c) => c[0]).sort()).toEqual(events);
    expect(unregister).toHaveBeenCalledTimes(1);
    expect(sleepUnreg).toHaveBeenCalledTimes(2);
    vi.useRealTimers();
  });
});
