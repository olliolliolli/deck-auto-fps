// Передрелізне рев'ю 1.0: банер «AutoFPS підготовлено до видалення» (п. 6) і колишні файли HelixSR —
// окремою кнопкою, а не разом із кешем (п. 1).
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { life } from "../../src/lifecycle";
import { PreparedBanner } from "../../src/ui/PreparedBanner";
import { UninstallSection } from "../../src/ui/UninstallSection";
import { callsOf, onCall } from "./mocks/decky-api";

describe("банер «підготовлено до видалення»", () => {
  it("не показується без прапорця", () => {
    render(<PreparedBanner prepared={false} />);
    expect(screen.queryByTestId("prepared-banner")).toBeNull();
  });

  it("«Увімкнути знову» знімає прапорець і ховає банер", async () => {
    life.prepared = true;
    onCall("uninstall_reenable", () => ({ ok: true }));
    render(<PreparedBanner prepared />);
    expect(screen.getByTestId("prepared-banner").textContent).toMatch(/нічого не змінює в іграх/);
    fireEvent.click(screen.getByRole("button", { name: "Увімкнути знову" }));
    await waitFor(() => expect(screen.queryByTestId("prepared-banner")).toBeNull());
    expect(callsOf("uninstall_reenable")).toHaveLength(1);
    expect(life.prepared).toBe(false);
  });

  it("бекенд не зняв прапорець — банер лишається", async () => {
    onCall("uninstall_reenable", () => ({ ok: false }));
    render(<PreparedBanner prepared />);
    fireEvent.click(screen.getByRole("button", { name: "Увімкнути знову" }));
    await waitFor(() => expect(callsOf("uninstall_reenable")).toHaveLength(1));
    expect(screen.getByTestId("prepared-banner")).toBeTruthy();
  });
});

describe("видалення кешу і колишні файли HelixSR", () => {
  it("кеш — без HelixSR; HelixSR — окрема кнопка з підтвердженням", async () => {
    (globalThis as Record<string, unknown>).SteamClient = {
      Apps: { GetResolutionOverrideForApp: vi.fn(() => Promise.resolve("Default")), SetAppResolutionOverride: vi.fn() },
    };
    onCall("prepare_uninstall", () => ({ ok: true, done: [], left: [], launch_appids: [], res_appids: [], res_user: {},
                                         data_mb: 300, takeover_mb: 42, mako_cap: null, mako_run: true }));
    onCall("delete_plugin_data", (...a: unknown[]) =>
      a[0] ? { ok: true, freed_mb: 42, error: "" } : { ok: true, freed_mb: 258, error: "", kept_takeover_mb: 42 });
    render(<UninstallSection gameRunning={false} />);
    fireEvent.click(screen.getByRole("button", { name: "Підготувати до видалення" }));
    fireEvent.click(screen.getByRole("button", { name: /Точно\?/ }));
    await screen.findByTestId("uninstall-summary");
    expect(screen.getByText(/Колишні файли HelixSR \(42 МБ\).*лишаються/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Видалити кеш \(300 МБ\)/ }));
    fireEvent.click(screen.getByRole("button", { name: /Точно\?/ }));
    await waitFor(() => expect(callsOf("delete_plugin_data")).toHaveLength(1));
    expect(callsOf("delete_plugin_data")[0][0]).toBe(false);
    const helix = await screen.findByRole("button", { name: /Видалити й колишні файли HelixSR \(42 МБ\)/ });
    fireEvent.click(helix);
    expect(callsOf("delete_plugin_data")).toHaveLength(1);                     // перше натискання — підтвердження
    fireEvent.click(screen.getByRole("button", { name: /Точно\?/ }));
    await waitFor(() => expect(callsOf("delete_plugin_data")).toHaveLength(2));
    expect(callsOf("delete_plugin_data")[1][0]).toBe(true);
    await waitFor(() => expect(screen.queryByRole("button", { name: /колишні файли HelixSR/ })).toBeNull());
    life.prepared = false;
  });
});
