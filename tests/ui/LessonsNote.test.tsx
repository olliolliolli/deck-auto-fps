// Уроки падінь (0.92): видно, що вимкнено для гри, і кнопка «Увімкнути для цієї гри» знімає саме цей урок.
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Status } from "../../src/types";
import { LessonsNote } from "../../src/ui/LessonsNote";
import { callsOf, onCall, toaster } from "./mocks/decky-api";

function status(over: Partial<Status> = {}): Status {
  return {
    device: { id: "legion_go_s", label: "Legion Go S", tiers: [], max_hz: 120, quality_target: 60, res: [1920, 1200] },
    settings: { enabled: true, mode: "auto", autotune: true },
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

const lessons = {
  appid: "379720",
  items: [
    { var: "mako", label: "Генерація кадрів MAKO", why: "гра впала з цим (fast_exit)", state: "suspect" },
    { var: "ue5_tweak", label: "UE5 твік", why: "гра впала після повернення (uecc)", state: "confirmed" },
  ],
};

describe("LessonsNote", () => {
  it("нічого не показує без уроків", () => {
    const { container } = render(<LessonsNote st={status()} />);
    expect(container.textContent).toBe("");
    render(<LessonsNote st={status({ lessons: { appid: "1", items: [] } })} />);
    expect(screen.queryByText(/вимкнено після падінь/)).toBeNull();
  });

  it("кожен урок — окрема кнопка; натискання знімає лише його", async () => {
    onCall("lessons_allow", () => ({ ok: true }));
    render(<LessonsNote st={status({ lessons })} />);
    expect(screen.getByText(/вимкнено після падінь/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Увімкнути для цієї гри: Генерація кадрів MAKO/ }));
    await waitFor(() => expect(callsOf("lessons_allow")).toHaveLength(1));
    expect(callsOf("lessons_allow")[0]).toEqual(["379720", "mako"]);
    await waitFor(() => expect(screen.queryByRole("button", { name: /MAKO/ })).toBeNull());
    expect(screen.getByRole("button", { name: /UE5 твік/ })).toBeTruthy();
    expect(toaster.toast).toHaveBeenCalled();
  });
});
