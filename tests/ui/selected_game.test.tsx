// 0.99.5: усі налаштування — для гри з вкладки «Гра». Вибір спільний для вкладок і опиту стану; запуск гри
// перемикає вибір один раз; підписи «для всіх ігор»; свій ліміт гри «як для всіх / своє»; MAKO Default —
// не змінюється мовчки (кнопка «Окремий профіль для цієї гри»).
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetSelection, selectedGame, selectGame } from "../../src/selection";
import type { Status } from "../../src/types";
import { callsOf, onCall } from "./mocks/decky-api";
import { modals, Router } from "./mocks/decky-ui";

const GAMES = [
  { appid: 10, name: "Alpha", enabled: true, seen: 2 },
  { appid: 20, name: "Beta", enabled: true, seen: 1 },
];

function status(over: Partial<Status> = {}): Status {
  return {
    device: { id: "legion_go_s", label: "Legion Go S", tiers: [30, 40, 60], max_hz: 120, quality_target: 60, res: [1920, 1200], vrr: true },
    settings: { enabled: true, mode: "auto", autotune: true, bat_mode: "40", ac_mode: "vrr", quiet: "max_quiet" },
    appid: null,
    phase: "idle",
    base: 40,
    mult: 1,
    out: 40,
    fps_now: null,
    message: "",
    tune: null,
    events: [],
    power: { ac: false, battery: 80, tdp_available: true, level: null, tdp_state: "", mode: "40" },
    limit: { bat: "40", ac: "vrr", bat_src: "all", ac_src: "all", all_bat: "40", all_ac: "vrr", now: "40", src: "all" },
    quiet: { mode: "max_quiet", appid: null, game_off: false, active: null, temp_target: null, ceil: null, res: null },
    ...over,
  };
}

async function setup(running: number | null = null) {
  if (running === null) delete Router.MainRunningApp;
  else Router.MainRunningApp = { appid: running };
  (globalThis as Record<string, unknown>).SteamClient = {
    System: { UI: {}, DisplayManager: {} },
    User: {},
    Apps: { GetResolutionOverrideForApp: vi.fn(() => Promise.resolve("Default")), SetAppResolutionOverride: vi.fn() },
  };
  const lo = await import("../../src/launchOptions");
  vi.spyOn(lo, "readLaunchOptions").mockImplementation(async () => "~/.local/bin/autofps-launch %command%");
  onCall("list_games", () => GAMES);
  onCall("check_updates", () => ({}));
  onCall("health", () => []);
  const factory = (await import("../../src/index")).default as unknown as () => { content: JSX.Element; onDismount: () => void };
  return factory();
}

/** Меню відкривається на останній вкладці — тести починають з «Гра». */
async function showMenu(plugin: { content: JSX.Element }) {
  render(plugin.content);
  fireEvent.click(await screen.findByRole("button", { name: "Гра" }));
}

/** Вибрати гру через список на поточній вкладці (кнопка вибору → вікно → назва гри). */
async function pick(current: RegExp, name: string) {
  fireEvent.click(await screen.findByRole("button", { name: current }));
  const modal = render(<>{modals[modals.length - 1]}</>);
  fireEvent.click(modal.getByRole("button", { name: new RegExp(name) }));
  modal.unmount();
}

const statusArgs = () => callsOf("get_status").map((a) => a[0]);

beforeEach(() => {
  resetSelection();
  localStorage.clear();
});
afterEach(() => {
  delete Router.MainRunningApp;
  delete (window as any).DeckyBackend;
});

describe("вибрана гра — одна для всіх вкладок", () => {
  it("вибір на «Гра» діє на FSR 4 / MAKO / Графіка і get_status", async () => {
    onCall("get_status", (a: unknown) => status({ selected_appid: a == null ? null : String(a) }));
    const plugin = await setup();
    await showMenu(plugin);
    await screen.findByRole("button", { name: "Сервіс" });
    await waitFor(() => expect(selectedGame()).toBe(10));           // нічого не вибрано — перша гра списку
    await waitFor(() => expect(statusArgs()).toContain(10));
    await pick(/Alpha/, "Beta");
    expect(selectedGame()).toBe(20);
    await waitFor(() => expect(statusArgs()[statusArgs().length - 1]).toBe(20));   // стан — одразу для Beta

    const h0 = callsOf("hlx_status").length;
    fireEvent.click(screen.getByRole("button", { name: "FSR 4" }));
    expect(await screen.findByRole("button", { name: /Гра: Beta/ })).toBeTruthy();
    await waitFor(() => expect(callsOf("hlx_status").length).toBeGreaterThan(h0));
    expect(callsOf("hlx_status").slice(h0).map((a) => a[0])).toEqual([20]);   // вкладка FSR 4 — для Beta

    fireEvent.click(screen.getByRole("button", { name: "Графіка" }));
    expect(await screen.findByRole("button", { name: /Гра: Beta/ })).toBeTruthy();
    // вибір на іншій вкладці — той самий спільний вибір
    await pick(/Гра: Beta/, "Alpha");
    fireEvent.click(screen.getByRole("button", { name: "MAKO" }));
    expect(await screen.findByRole("button", { name: /Гра: Alpha/ })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Гра" }));
    expect(await screen.findByRole("button", { name: /^Alpha/ })).toBeTruthy();
    plugin.onDismount();
  });

  it("запуск гри перемикає вибір один раз; далі вибір гравця; інша запущена — примітка", async () => {
    selectGame(20);                                                    // гравець дивився на Beta
    onCall("get_status", (a: unknown) => status({ appid: "10", selected_appid: String(a), selected_running: String(a) === "10" }));
    const plugin = await setup(10);                                    // запустилась Alpha
    await showMenu(plugin);
    await waitFor(() => expect(selectedGame()).toBe(10));
    await waitFor(() => expect(statusArgs()).toContain(10));
    act(() => selectGame(20));                                         // гравець повернувся до Beta, гра йде
    const n = statusArgs().length;
    await waitFor(() => expect(statusArgs().length).toBeGreaterThan(n + 1), { timeout: 4000 });
    expect(statusArgs().slice(n).every((a) => a === 20)).toBe(true);  // повторно на Alpha не перемикає
    expect(selectedGame()).toBe(20);
    const note = await screen.findByTestId("other-running");
    expect(note.textContent).toMatch(/Зараз запущена Alpha — вибрано для налаштування: Beta/);
    fireEvent.click(screen.getByRole("button", { name: "Показати запущену гру" }));
    expect(selectedGame()).toBe(10);
    plugin.onDismount();
  });

  it("гру закрили — вибір лишається", async () => {
    onCall("get_status", (a: unknown) => status({ selected_appid: String(a) }));
    const plugin = await setup(10);
    await showMenu(plugin);
    await waitFor(() => expect(selectedGame()).toBe(10));
    act(() => selectGame(20));
    delete Router.MainRunningApp;                                       // гра закрилась
    await new Promise((r) => setTimeout(r, 1700));
    expect(selectedGame()).toBe(20);
    plugin.onDismount();
  });
});

describe("підписи «для всіх ігор»", () => {
  it("глобальні розділи підписано, розділи гри — «для цієї гри»", async () => {
    onCall("get_status", (a: unknown) => status({ selected_appid: a == null ? null : String(a) }));
    const plugin = await setup();
    await showMenu(plugin);
    fireEvent.click(await screen.findByRole("button", { name: "Режим" }));
    for (const t of ["Живлення · для всіх ігор", "Керування FPS · для всіх ігор", "Телевізор · для всіх ігор", "Звук · для всіх ігор"]) expect(screen.getByText(t)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Графіка" }));
    expect(screen.getByText("Графіка ігор · для всіх ігор")).toBeTruthy();
    expect(screen.getByText("Для цієї гри")).toBeTruthy();
    expect(screen.getByText("Підбір графіки")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "FSR 4" }));
    expect(screen.getByText("FSR 4 для цієї гри")).toBeTruthy();
    expect(screen.getByText("Версія FSR 4 Lite · для всіх ігор")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Сервіс" }));
    expect(screen.getByText("Оновлення · для всіх ігор")).toBeTruthy();
    plugin.onDismount();
  });
});

describe("ліміт FPS для цієї гри", () => {
  it("загальний ліміт — на першій сторінці і змінює налаштування для всіх ігор", async () => {
    onCall("get_status", (a: unknown) => status({ selected_appid: String(a) }));
    onCall("set_setting", () => true);
    selectGame(10);
    const plugin = await setup();
    await showMenu(plugin);
    expect(await screen.findByText("Ліміт FPS · для всіх ігор · від батареї")).toBeTruthy();
    expect(screen.getByText(/Діє 40 FPS — загальний ліміт для всіх ігор/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "60" }));
    await waitFor(() => expect(callsOf("set_setting")).toEqual([["bat_mode", "60"]]));
    expect(callsOf("set_game_limit")).toHaveLength(0);
    plugin.onDismount();
  });

  it("свій ліміт гри — лише явним перемикачем; вимкнення повертає загальний", async () => {
    let own: string | null = null;
    onCall("get_status", (a: unknown) =>
      status({
        selected_appid: String(a),
        limit: own
          ? { bat: own, ac: "vrr", bat_src: "game", ac_src: "all", all_bat: "40", all_ac: "vrr", now: own, src: "game" }
          : { bat: "40", ac: "vrr", bat_src: "all", ac_src: "all", all_bat: "40", all_ac: "vrr", now: "40", src: "all" },
      }));
    onCall("set_game_limit", (_a: unknown, _ac: unknown, m: unknown) => ((own = (m as string | null) ?? null), true));
    selectGame(10);
    const plugin = await setup();
    await showMenu(plugin);
    expect(await screen.findByText(/Діє 40 FPS — загальний ліміт для всіх ігор/)).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "30" })).toHaveLength(1);   // лише загальні пігулки
    fireEvent.click(screen.getByRole("button", { name: /Свій ліміт для цієї гри/ }));
    await waitFor(() => expect(callsOf("set_game_limit")).toEqual([["10", false, "40"]]));
    await waitFor(() => expect(screen.getAllByRole("button", { name: "30" })).toHaveLength(2));
    fireEvent.click(screen.getAllByRole("button", { name: "30" })[1]);
    await waitFor(() => expect(callsOf("set_game_limit")[1]).toEqual(["10", false, "30"]));
    expect(await screen.findByText(/Діє 30 FPS — своє значення для цієї гри/)).toBeTruthy();
    expect(callsOf("set_setting")).toHaveLength(0);                    // загальний ліміт не чіпали
    fireEvent.click(screen.getByRole("button", { name: /Свій ліміт для цієї гри/ }));
    await waitFor(() => expect(callsOf("set_game_limit")[2]).toEqual(["10", false, null]));
    await waitFor(() => expect(screen.getAllByRole("button", { name: "30" })).toHaveLength(1));
    plugin.onDismount();
  });

  it("тихий режим для гри: «як для всіх (Максимально тихо)» / «вимкнено для цієї гри»", async () => {
    let off = false;
    onCall("get_status", (a: unknown) =>
      status({ selected_appid: String(a), quiet: { mode: "max_quiet", appid: String(a), game_off: off, active: null, temp_target: null, ceil: null, res: null } }));
    onCall("set_game_quiet", (_a: unknown, on: unknown) => ((off = !on), true));
    selectGame(10);
    const plugin = await setup();
    await showMenu(plugin);
    expect(await screen.findByRole("button", { name: "Як для всіх ігор (Максимально тихо)" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Вимкнено для цієї гри" }));
    await waitFor(() => expect(callsOf("set_game_quiet")).toEqual([["10", false]]));
    expect(await screen.findByText(/Для цієї гри тихий режим вимкнено/)).toBeTruthy();
    plugin.onDismount();
  });
});

describe("MAKO: профіль Default спільний для всіх ігор", () => {
  function mako(bound: { name: string; app: number } | null = null) {
    let own = bound;
    const call = vi.fn(async (_m: string, _p: string, method: string, ...args: unknown[]) => {
      if (method === "get_profiles")
        return {
          current_profile: "mako",
          profile_details: [
            { profile_name: "mako", display_name: "Default", steam_app_id: null },
            ...(own ? [{ profile_name: own.name, display_name: own.name, steam_app_id: own.app }] : []),
          ],
        };
      if (method === "get_profile_config") return { success: true, config: { frame_generation_provisioned: true, multiplier: 2 } };
      if (method === "check_mako_installed") return { installed: true };
      if (method === "capture_game_profile") {
        own = { name: String(args[1]), app: Number(args[0]) };
        return { success: true, profile_name: own.name, message: `Profile for '${own.name}' created successfully` };
      }
      if (method === "update_profile_config_fields") return { success: true };
      return {};
    });
    (window as any).DeckyBackend = { call };
    return call;
  }
  const methods = (call: ReturnType<typeof vi.fn>, name: string) => call.mock.calls.filter((c) => c[2] === name).map((c) => c.slice(3));

  it("гра не запущена: налаштування Default видно з підписом «для всіх ігор», «окремий профіль» недоступний", async () => {
    const call = mako();
    onCall("mako_status", () => ({ installed: true, plugin: "6.0", renderer: "6.0", latest: "6.0", url: "", sha256: "", update: false, check_error: "", name: "MAKO" }));
    onCall("get_status", (a: unknown) => status({ selected_appid: String(a) }));
    selectGame(20);
    const plugin = await setup();
    await showMenu(plugin);
    fireEvent.click(await screen.findByRole("button", { name: "MAKO" }));
    const card = await screen.findByTestId("mako-profile");
    expect(card.textContent).toMatch(/Профіль MAKO Default — спільний для всіх ігор/);
    expect((screen.getByRole("button", { name: "Окремий профіль для цієї гри" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/запусти гру/)).toBeTruthy();
    expect(card.textContent).toMatch(/профіль Default: діють на всі ігри/);
    expect(await screen.findByText("Налаштування MAKO · Default · для всіх ігор")).toBeTruthy();   // видно одразу
    expect(methods(call, "capture_game_profile")).toHaveLength(0);
    plugin.onDismount();
  });

  it("гра запущена: «Окремий профіль для цієї гри» → capture_game_profile, далі налаштування — лише цієї гри", async () => {
    const call = mako();
    onCall("mako_status", () => ({ installed: true, plugin: "6.0", renderer: "6.0", latest: "6.0", url: "", sha256: "", update: false, check_error: "", name: "MAKO" }));
    onCall("get_status", (a: unknown) => status({ appid: "20", selected_appid: String(a), selected_running: String(a) === "20" }));
    onCall("mako_cap_clone", () => true);
    const plugin = await setup(20);
    await showMenu(plugin);
    fireEvent.click(await screen.findByRole("button", { name: "MAKO" }));
    await screen.findByRole("button", { name: /Гра: Beta/ });
    const btn = await screen.findByRole("button", { name: "Окремий профіль для цієї гри" });
    await waitFor(() => expect((btn as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(btn);
    await waitFor(() => expect(methods(call, "capture_game_profile")).toEqual([["20", "Beta", "mako"]]));
    await waitFor(() => expect(callsOf("mako_cap_clone")).toEqual([["mako", "Beta"]]));
    expect(await screen.findByText("Налаштування MAKO · «Beta» · лише ця гра")).toBeTruthy();
    expect(screen.getByTestId("mako-profile").textContent).toMatch(/лише для цієї гри/);
    plugin.onDismount();
  });
});
