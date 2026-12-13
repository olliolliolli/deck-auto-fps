// Синя картка профілю: жовтий знак, коли ліміт зараз не діє, і чип «через MAKO» / «з наступного запуску».
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { profileSummary } from "../../src/format";
import type { Status } from "../../src/types";
import { ProfileCard } from "../../src/ui/ProfileCard";

function status(over: Partial<Status> = {}): Status {
  return {
    device: { id: "legion_go_s", label: "Legion Go S", tiers: [30, 40, 60], max_hz: 120, quality_target: 60, res: [1920, 1200] },
    settings: { enabled: true, mode: "auto", autotune: true },
    appid: "1091500",
    phase: "locked",
    base: 40,
    mult: 1,
    out: 40,
    fps_now: 39.6,
    message: "",
    tune: null,
    events: [],
    power: { ac: false, battery: 80, tdp_available: true, level: null, tdp_state: "", mode: "auto", telemetry: { temp: 60, watts: 14.4 } },
    ...over,
  };
}

const chip = () => screen.queryByText(/^⚠/);

describe("ProfileCard", () => {
  it("ліміт діє — без жовтого знака", () => {
    render(<ProfileCard st={status({ limit_live: true, limit_via: "mako" })} />);
    expect(chip()).toBeNull();
    expect(screen.getByText("стабільно")).toBeTruthy();
    expect(screen.getByText(/40 FPS • 14 Вт • зараз 40/)).toBeTruthy();
  });

  it("MAKO ще не застосував ліміт — «⚠ через MAKO»", () => {
    render(<ProfileCard st={status({ limit_live: false, limit_via: "mako" })} />);
    expect(chip()?.textContent).toBe("⚠ через MAKO");
  });

  it("MangoHud — «⚠ з наступного запуску» і пояснення під карткою", () => {
    const note = "Ліміт MangoHud діє з наступного запуску гри";
    render(<ProfileCard st={status({ limit_live: false, limit_via: "mango", limit_note: note })} />);
    expect(chip()?.textContent).toBe("⚠ з наступного запуску");
    expect(screen.getByText(note)).toBeTruthy();
  });

  it("інша причина — «⚠ ліміт не діє»", () => {
    render(<ProfileCard st={status({ limit_live: false, limit_via: "gamescope" })} />);
    expect(chip()?.textContent).toBe("⚠ ліміт не діє");
  });

  it("гра не запущена — без знака, «готово до гри» і прогноз батареї", () => {
    render(
      <ProfileCard
        st={status({ appid: null, limit_live: false, limit_note: "з наступного запуску", forecast: { w: 14, min_now: 100, min_full: 200, n: 3 } })}
      />,
    );
    expect(chip()).toBeNull();
    expect(screen.getByText("готово до гри")).toBeTruthy();
    expect(screen.getByText(/ліміт: авто • 14 Вт • у цій грі ≈1 год 40 хв/)).toBeTruthy();
  });

  it("чип «авто» / «вручну»", () => {
    const { rerender } = render(<ProfileCard st={status()} />);
    expect(screen.getByText("авто")).toBeTruthy();
    rerender(<ProfileCard st={status({ power: { ...status().power!, mode: "40" } })} />);
    expect(screen.getByText("вручну")).toBeTruthy();
  });
});

describe("profileSummary", () => {
  it("VRR, генерація кадрів, вати від батареї та час роботи", () => {
    const s = profileSummary(
      status({
        mult: 2,
        render: "FSR 4",
        power: { ...status().power!, mode: "vrr" },
        battery: { watts: 17.6, wh: 40, discharging: true, minutes: 135 },
      }),
    );
    expect(s.auto).toBe(true);
    expect(s.sub).toEqual(["VRR до 120", "FG ×2", "18 Вт", "FSR 4", "батарея ≈2 год 15 хв"]);
  });

  it("на зарядці вати — з телеметрії, без прогнозу батареї", () => {
    const s = profileSummary(status({ battery: { watts: 3, wh: 40, discharging: false, minutes: 50 } }));
    expect(s.sub).toEqual(["40 FPS", "14 Вт"]);
  });

  it("невідома фаза показується як є; без базового FPS — «—»", () => {
    const s = profileSummary(status({ phase: "new_phase", base: 0 }));
    expect(s.title).toBe("new_phase");
    expect(s.sub[0]).toBe("—");
  });

  it("limit_note без «наступного запуску» і MAKO → «через MAKO»", () => {
    const s = profileSummary(status({ limit_note: "MAKO ще перечитує профіль", limit_via: "mako" }));
    expect(s.limitWarn).toBe(true);
    expect(s.chip).toBe("через MAKO");
  });
});
