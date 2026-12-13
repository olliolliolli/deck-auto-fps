// UE5 твік: загальний перемикач (settings.ue5_tweak) не змішується з позначкою окремої гри.
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Status } from "../../src/types";
import { Ue5Section } from "../../src/ui/Ue5Section";
import { callsOf, onCall, toaster } from "./mocks/decky-api";

function status(over: Partial<Status> = {}, settings: Partial<Status["settings"]> = {}): Status {
  return {
    device: { id: "legion_go_s", label: "Legion Go S", tiers: [], max_hz: 120, quality_target: 60, res: [1920, 1200] },
    settings: { enabled: true, mode: "auto", autotune: true, ...settings },
    appid: null,
    phase: "idle",
    base: 0,
    mult: 1,
    out: 0,
    fps_now: null,
    message: "",
    tune: null,
    events: [],
    ...over,
  };
}

const toggle = () => screen.getByRole("button", { name: /UE5 твік/ });
const knobLeft = () => (toggle().querySelector("span:last-child > span") as HTMLElement).style.left;

describe("Ue5Section", () => {
  it("за замовчуванням (ключа нема) — увімкнено; false — вимкнено", () => {
    const update = vi.fn(async () => undefined);
    const { rerender } = render(<Ue5Section st={status()} update={update} />);
    expect(knobLeft()).toBe("21px");
    rerender(<Ue5Section st={status({}, { ue5_tweak: false })} update={update} />);
    expect(knobLeft()).toBe("3px");
  });

  it("перемикач міняє лише загальне налаштування, позначку гри не чіпає", () => {
    const update = vi.fn(async () => undefined);
    render(<Ue5Section st={status({ ue5_crashed: true, ue5_crashed_appid: "5008520" })} update={update} />);
    fireEvent.click(toggle());
    expect(update).toHaveBeenCalledWith("ue5_tweak", false);
    expect(callsOf("ue5_enable_game")).toHaveLength(0);
  });

  it("позначка гри видна лише коли твік загалом увімкнено", () => {
    const st = { ue5_crashed: true, ue5_crashed_appid: "5008520" };
    const { rerender } = render(<Ue5Section st={status(st)} update={vi.fn(async () => undefined)} />);
    expect(screen.getByText(/вимкнено після падіння/)).toBeTruthy();
    expect(screen.getByText(/Гра 5008520/)).toBeTruthy();         // назви нема в кеші Steam
    rerender(<Ue5Section st={status(st, { ue5_tweak: false })} update={vi.fn(async () => undefined)} />);
    expect(screen.queryByText(/вимкнено після падіння/)).toBeNull();
    rerender(<Ue5Section st={status({ ue5_crashed: false, ue5_crashed_appid: "5008520" })} update={vi.fn(async () => undefined)} />);
    expect(screen.queryByText(/вимкнено після падіння/)).toBeNull();
  });

  it("«Увімкнути для цієї гри» знімає позначку лише цієї гри, загальне налаштування не міняє", async () => {
    const update = vi.fn(async () => undefined);
    onCall("ue5_enable_game", () => ({ ok: true }));
    render(<Ue5Section st={status({ ue5_crashed: true, ue5_crashed_appid: "5008520" })} update={update} />);
    fireEvent.click(screen.getByRole("button", { name: "Увімкнути для цієї гри" }));
    await waitFor(() => expect(toaster.toast).toHaveBeenCalled());
    expect(callsOf("ue5_enable_game")).toEqual([["5008520"]]);
    expect(update).not.toHaveBeenCalled();
    expect((toaster.toast.mock.calls[0][0] as { body: string }).body).toContain("з наступного запуску");
  });

  it("помилка бекенда — зрозумілий тост, кнопка знову доступна", async () => {
    onCall("ue5_enable_game", () => {
      throw new Error("нема доступу");
    });
    render(<Ue5Section st={status({ ue5_crashed: true, ue5_crashed_appid: "5008520" })} update={vi.fn(async () => undefined)} />);
    const btn = screen.getByRole("button", { name: "Увімкнути для цієї гри" });
    fireEvent.click(btn);
    await waitFor(() => expect(toaster.toast).toHaveBeenCalled());
    expect((toaster.toast.mock.calls[0][0] as { body: string }).body).toContain("Не вдалося: Error: нема доступу");
    await waitFor(() => expect(btn).toHaveProperty("disabled", false));
  });
});
