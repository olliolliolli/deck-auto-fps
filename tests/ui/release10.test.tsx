// 1.0 (агент C): меню не падає від помилки get_status; «Бекенд не відповідає» після тайм-ауту;
// «Підготувати до видалення» (КОНТРАКТ); «Залишки інших програм»; mako-run без MAKO; хелпер act.
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { removeMakoRun } from "../../src/launchOptions";
import { life } from "../../src/lifecycle";
import type { Status } from "../../src/types";
import { must, useAct } from "../../src/ui/act";
import { ForeignLeftovers } from "../../src/ui/CleanupSection";
import { steamCleanup, UninstallSection } from "../../src/ui/UninstallSection";
import { callsOf, onCall, toaster } from "./mocks/decky-api";

function status(over: Partial<Status> = {}): Status {
  return {
    device: { id: "legion_go_s", label: "Legion Go S", tiers: [30, 40, 60], max_hz: 120, quality_target: 60, res: [1920, 1200] },
    settings: { enabled: true, mode: "auto", autotune: true },
    appid: null,
    phase: "idle",
    base: 40,
    mult: 1,
    out: 40,
    fps_now: null,
    message: "",
    tune: null,
    events: [],
    power: { ac: false, battery: 80, tdp_available: true, level: null, tdp_state: "", mode: "auto" },
    ...over,
  };
}

function steam(extra: Record<string, unknown> = {}) {
  (globalThis as Record<string, unknown>).SteamClient = {
    System: { UI: {}, DisplayManager: {} },
    User: {},
    Apps: {
      GetResolutionOverrideForApp: vi.fn(() => Promise.resolve("Default")),
      SetAppResolutionOverride: vi.fn(),
      GetLaunchOptionsForApp: vi.fn(),
      ...extra,
    },
  };
}

async function content() {
  const factory = (await import("../../src/index")).default as unknown as () => { content: JSX.Element; onDismount: () => void };
  const plugin = factory();
  return plugin;
}

describe("меню: помилка get_status", () => {
  it("{error} з першого запиту — плашка з причиною й «Повторити», без падіння", async () => {
    steam();
    onCall("get_status", () => ({ error: "KeyError: 'device'" }));
    const plugin = await content();
    render(plugin.content);
    expect(await screen.findByText("AutoFPS: помилка бекенда")).toBeTruthy();
    expect(screen.getByText(/KeyError: 'device'/)).toBeTruthy();
    onCall("get_status", () => status());
    fireEvent.click(screen.getByRole("button", { name: "Повторити" }));
    expect(await screen.findByRole("button", { name: "Сервіс" })).toBeTruthy();
    expect(screen.queryByTestId("backend-banner")).toBeNull();
    plugin.onDismount();
  });

  it("помилка після робочого стану — лишається попередній стан і вкладки, зверху плашка", async () => {
    steam();
    onCall("get_status", () => status());
    const plugin = await content();
    render(plugin.content);
    await screen.findByRole("button", { name: "Сервіс" });
    onCall("get_status", () => ({ error: "boom" }));
    await waitFor(() => expect(screen.getByText("AutoFPS: помилка бекенда")).toBeTruthy(), { timeout: 3000 });
    expect(screen.getByRole("button", { name: "Сервіс" })).toBeTruthy();      // рендер не впав
    onCall("get_status", () => ({ settings: { enabled: true } }));           // неповний стан — теж помилка
    await waitFor(() => expect(screen.getByText(/неповний стан/)).toBeTruthy(), { timeout: 3000 });
    plugin.onDismount();
  });

  it("бекенд не відповідає 10 с — «Бекенд AutoFPS не відповідає» з порадою перезапустити Decky", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    try {
      steam();
      onCall("get_status", () => new Promise(() => undefined));             // виклик зависає
      const plugin = await content();
      render(plugin.content);
      expect(screen.getByText("Завантаження…")).toBeTruthy();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10500);
      });
      expect(screen.getByText("Бекенд AutoFPS не відповідає")).toBeTruthy();
      expect(screen.getByText(/Перезапусти Decky/)).toBeTruthy();
      plugin.onDismount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("set_setting повернув false — тост і стан не змінюється", async () => {
    steam();
    onCall("get_status", () => status());
    onCall("set_setting", () => false);
    const plugin = await content();
    render(plugin.content);
    fireEvent.click(await screen.findByRole("button", { name: "Режим" }));
    fireEvent.click(screen.getByRole("button", { name: "Тихо" }));
    await waitFor(() => expect(toaster.toast).toHaveBeenCalledWith(expect.objectContaining({ body: expect.stringMatching(/не збережено/) })));
    plugin.onDismount();
  });
});

describe("Підготувати до видалення", () => {
  it("подвійне підтвердження → prepare_uninstall → Steam: параметри запуску й роздільність → підсумок → кеш", async () => {
    const opts: Record<number, string> = { 10: "~/.local/bin/mako-run ~/.local/bin/autofps-launch %command% -dx12", 11: "%command%" };
    const set = vi.fn();
    steam({
      SetAppResolutionOverride: vi.fn((id: number) => (id === 21 ? Promise.reject(new Error("ні")) : undefined)),
      SetAppLaunchOptions: set,
    });
    localStorage.setItem("autofps_dock_prev", "{}");
    const lo = await import("../../src/launchOptions");
    const rd = vi.spyOn(lo, "readLaunchOptions").mockImplementation(async (id: number) => opts[id] ?? "");
    const wr = vi.spyOn(lo, "writeLaunchOptions").mockImplementation(async (id: number, v: string) => ((opts[id] = v), true));
    onCall("prepare_uninstall", () => ({
      ok: true, done: ["Графіку 3 ігор повернуто"], left: ["Гра X: файл зайнятий"],
      launch_appids: [10, 11], res_appids: [20, 21], data_mb: 312.4,
    }));
    onCall("delete_plugin_data", () => ({ ok: true, freed_mb: 312.4 }));
    render(<UninstallSection gameRunning={false} />);
    const btn = screen.getByRole("button", { name: "Підготувати до видалення" });
    fireEvent.click(btn);
    expect(callsOf("prepare_uninstall")).toHaveLength(0);                    // перше натискання — лише підтвердження
    fireEvent.click(screen.getByRole("button", { name: /Точно\?/ }));
    const sum = await screen.findByTestId("uninstall-summary");
    expect(callsOf("prepare_uninstall")).toHaveLength(1);
    expect(opts[10]).toBe("~/.local/bin/mako-run %command% -dx12");          // лише autofps-launch; MAKO лишився
    expect(wr).toHaveBeenCalledTimes(1);                                       // 11 без обгортки — не чіпали
    const SC = (globalThis as any).SteamClient.Apps;
    expect(SC.SetAppResolutionOverride.mock.calls).toEqual([[20, "Default"], [21, "Default"]]);
    expect(sum.textContent).toMatch(/Графіку 3 ігор повернуто/);
    expect(sum.textContent).toMatch(/параметрів запуску: 1 гра/);
    expect(sum.textContent).toMatch(/Роздільність Steam повернуто .*: 1 гра/);
    expect(sum.textContent).toMatch(/Гра X: файл зайнятий/);
    expect(sum.textContent).toMatch(/роздільність Steam не повернуто/);
    expect(localStorage.getItem("autofps_dock_prev")).toBeNull();
    expect(life.prepared).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: /Видалити кеш \(312 МБ\)/ }));
    expect(callsOf("delete_plugin_data")).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: /Точно\?/ }));
    await waitFor(() => expect(callsOf("delete_plugin_data")).toHaveLength(1));
    await waitFor(() => expect(screen.queryByRole("button", { name: /Видалити кеш/ })).toBeNull());
    expect(screen.getByText(/Тепер видали AutoFPS/)).toBeTruthy();
    rd.mockRestore();
    wr.mockRestore();
    life.prepared = false;
  });

  it("під час гри кнопка недоступна; відмова бекенда — підсумок з причиною, Steam не чіпаємо", async () => {
    steam();
    const { rerender } = render(<UninstallSection gameRunning />);
    expect((screen.getByRole("button", { name: "Підготувати до видалення" }) as HTMLButtonElement).disabled).toBe(true);
    onCall("prepare_uninstall", () => ({ ok: false, done: [], left: ["Спершу закрий гру"], launch_appids: [], res_appids: [], data_mb: 0 }));
    rerender(<UninstallSection gameRunning={false} />);
    fireEvent.click(screen.getByRole("button", { name: "Підготувати до видалення" }));
    fireEvent.click(screen.getByRole("button", { name: /Точно\?/ }));
    expect((await screen.findByTestId("uninstall-summary")).textContent).toMatch(/Спершу закрий гру/);
    expect((globalThis as any).SteamClient.Apps.SetAppResolutionOverride).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: /Видалити кеш/ })).toBeNull();
    expect(life.prepared).toBe(false);
  });

  it("бекенд без prepare_uninstall (виклик відхилено) — кнопка не зависає, тост з причиною", async () => {
    steam();
    onCall("prepare_uninstall", () => Promise.reject(new Error("method not found")));
    render(<UninstallSection gameRunning={false} />);
    fireEvent.click(screen.getByRole("button", { name: "Підготувати до видалення" }));
    fireEvent.click(screen.getByRole("button", { name: /Точно\?/ }));
    expect(await screen.findByText(/method not found/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Підготувати до видалення" })).toBeTruthy();   // знову доступна
    expect(toaster.toast).toHaveBeenCalledWith(expect.objectContaining({ body: expect.stringMatching(/method not found/) }));
  });

  it("steamCleanup: некоректні appid пропускає", async () => {
    steam();
    const r = await steamCleanup({ ok: true, launch_appids: ["x", 0], res_appids: [-1] });
    expect(r).toEqual({ done: [], left: [] });
  });
});

describe("Залишки інших програм", () => {
  it("порожній список / бекенд без функції — розділу немає", async () => {
    onCall("foreign_leftovers", () => []);
    const { container } = render(<ForeignLeftovers reloadKey={0} blocked={false} />);
    await waitFor(() => expect(callsOf("foreign_leftovers")).toHaveLength(1));
    expect(container.textContent).toBe("");
  });

  it("список → вибір → друге натискання → foreign_cleanup(ids) → тост і перечитування", async () => {
    let list = [
      { id: "lsfg", name: "lsfg-vk", path: "~/.local/share/vulkan/implicit_layer.d/VkLayer_LS_frame_generation.json", mb: 12 },
      { id: "helix", name: "HelixSR (вручну)", path: "~/HelixSR", mb: 300 },
    ];
    onCall("foreign_leftovers", () => list);
    onCall("foreign_cleanup", () => ((list = []), { ok: true, freed_mb: 12, errors: [] }));
    render(<ForeignLeftovers reloadKey={0} blocked={false} />);
    expect(await screen.findByText(/Залишки інших програм/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /HelixSR \(вручну\)/ }));   // зняти вибір
    fireEvent.click(screen.getByRole("button", { name: /Прибрати вибране \(12 МБ\)/ }));
    expect(callsOf("foreign_cleanup")).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: /Точно прибрати 1\?/ }));
    await waitFor(() => expect(callsOf("foreign_cleanup")).toEqual([[["lsfg"]]]));
    await waitFor(() => expect(screen.queryByText(/Залишки інших програм/)).toBeNull());
    expect(toaster.toast).toHaveBeenCalledWith(expect.objectContaining({ body: "Звільнено 12 МБ" }));
  });
});

describe("дрібне", () => {
  it("removeMakoRun прибирає лише лаунчер MAKO", () => {
    expect(removeMakoRun("~/.local/bin/mako-run ~/.local/bin/autofps-launch %command%")).toBe("~/.local/bin/autofps-launch %command%");
    expect(removeMakoRun("FOO=1 /home/deck/.local/bin/mako-run %command% -x")).toBe("FOO=1 %command% -x");
    expect(removeMakoRun("%command%")).toBe("%command%");
  });

  it("must: {ok:false} → виняток з причиною", () => {
    expect(() => must({ ok: false, error: "немає місця" })).toThrow("немає місця");
    expect(() => must(null)).toThrow(/не відповів/);
    expect(must({ ok: true, v: 1 } as { ok: boolean; v: number })).toEqual({ ok: true, v: 1 });
  });

  it("useAct: відхилений виклик — тост і кнопка знову доступна", async () => {
    function B() {
      const [busy, run] = useAct();
      return (
        <button disabled={!!busy} onClick={() => run("Завантажую…", () => Promise.reject(new Error("мережа")))}>
          {busy || "Завантажити"}
        </button>
      );
    }
    render(<B />);
    fireEvent.click(screen.getByRole("button"));
    expect(screen.getByRole("button").textContent).toBe("Завантажую…");
    await waitFor(() => expect(screen.getByRole("button").textContent).toBe("Завантажити"));
    expect(toaster.toast).toHaveBeenCalledWith({ title: "AutoFPS", body: "Не вдалося: мережа" });
  });
});

describe("збірка", () => {
  it("index.tsx експортує лише default (rollup Decky: output.exports = default)", async () => {
    const { readFileSync } = await import("node:fs");
    const src = readFileSync(`${process.cwd()}/src/index.tsx`, "utf8");
    expect(src.match(/^export (?!default\b).*/gm) ?? []).toEqual([]);
  });
});
