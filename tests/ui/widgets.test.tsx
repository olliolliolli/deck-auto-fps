// AToggle, MoreBlock, PickModal / Select (модальний вибір гри), Pills, ActionButton.
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ActionButton, AToggle, MoreBlock, Pills, PickModal, Select } from "../../src/ui/widgets";
import { modals, showModal } from "./mocks/decky-ui";

describe("AToggle", () => {
  it("клік передає в onChange протилежне значення (boolean, не подію)", () => {
    const onChange = vi.fn();
    render(<AToggle label="Чиста картинка" checked={false} onChange={onChange} />);
    fireEvent.click(screen.getByRole("button", { name: /Чиста картинка/ }));
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledWith(true);
  });

  it("увімкнений → вимикає", () => {
    const onChange = vi.fn();
    render(<AToggle label="X" checked onChange={onChange} />);
    fireEvent.click(screen.getByRole("button"));
    expect(onChange).toHaveBeenCalledWith(false);
  });

  it("вимкнений (disabled) не перемикається, а «чому» видно завжди", () => {
    const onChange = vi.fn();
    render(<AToggle label="X" checked={false} disabled why="Лише на Legion Go S" description="опис" onChange={onChange} />);
    const btn = screen.getByRole("button");
    expect(btn).toHaveProperty("disabled", true);
    fireEvent.click(btn);
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByText("Лише на Legion Go S")).toBeTruthy();
    expect(screen.queryByText("опис")).toBeNull();          // why замість опису
  });

  it("опис з'являється лише у фокусі (геймпад або миша)", () => {
    render(<AToggle label="X" checked={false} description="Пояснення" onChange={() => undefined} />);
    const btn = screen.getByRole("button");
    expect(screen.queryByText("Пояснення")).toBeNull();
    fireEvent.focus(btn);                                    // onGamepadFocus у моку DialogButton
    expect(screen.getByText("Пояснення")).toBeTruthy();
    fireEvent.blur(btn);
    expect(screen.queryByText("Пояснення")).toBeNull();
    fireEvent.mouseEnter(btn);
    expect(screen.getByText("Пояснення")).toBeTruthy();
    fireEvent.mouseLeave(btn);
    expect(screen.queryByText("Пояснення")).toBeNull();
  });

  it("повзунок праворуч і градієнт, коли увімкнено; сірий — коли вимкнено", () => {
    const { container, rerender } = render(<AToggle label="X" checked onChange={() => undefined} />);
    const knob = () => container.querySelector("button > span:last-child > span") as HTMLElement;
    const track = () => container.querySelector("button > span:last-child") as HTMLElement;
    expect(knob().style.left).toBe("21px");
    expect(track().style.background).toContain("linear-gradient");
    rerender(<AToggle label="X" checked={false} onChange={() => undefined} />);
    expect(knob().style.left).toBe("3px");
    expect(track().style.background).not.toContain("linear-gradient");
    rerender(<AToggle label="X" checked disabled onChange={() => undefined} />);
    expect(track().style.background).not.toContain("linear-gradient");   // вимкнений не «світиться»
  });
});

describe("MoreBlock", () => {
  it("згорнутий за замовчуванням; клік розгортає й згортає", () => {
    render(
      <MoreBlock id="t-basic">
        <div>Вміст</div>
      </MoreBlock>,
    );
    const btn = screen.getByRole("button", { name: /Додатково/ });
    expect(btn.textContent).toContain("▸");
    expect(screen.queryByText("Вміст")).toBeNull();
    fireEvent.click(btn);
    expect(btn.textContent).toContain("▾");
    expect(screen.getByText("Вміст")).toBeTruthy();
    fireEvent.click(btn);
    expect(screen.queryByText("Вміст")).toBeNull();
  });

  it("пам'ятає стан між перемальовуваннями (за id), інші блоки незалежні", () => {
    const { unmount } = render(
      <MoreBlock id="t-remember" title="Головне">
        <div>A</div>
      </MoreBlock>,
    );
    fireEvent.click(screen.getByRole("button", { name: /Головне/ }));
    unmount();
    render(
      <>
        <MoreBlock id="t-remember" title="Головне">
          <div>A</div>
        </MoreBlock>
        <MoreBlock id="t-other" title="Інше">
          <div>B</div>
        </MoreBlock>
      </>,
    );
    expect(screen.getByText("A")).toBeTruthy();
    expect(screen.queryByText("B")).toBeNull();
  });
});

const GAMES = [
  { data: 1, label: "Cyberpunk 2077", group: "Запущена" },
  { data: 2, label: "Hellraiser", group: "Нещодавні" },
  { data: 3, label: "Stellar Blade", group: "Нещодавні" },
  { data: 4, label: "Control", group: "Усі ігри" },
];

describe("PickModal (модальний вибір гри)", () => {
  it("заголовок групи — один раз, ✓ і фокус на вибраному", () => {
    render(<PickModal title="Вибери гру" options={GAMES} value={3} onPick={() => undefined} />);
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(screen.getAllByText("Нещодавні")).toHaveLength(1);
    expect(screen.getByText("Запущена")).toBeTruthy();
    const sel = screen.getByRole("button", { name: /Stellar Blade/ });
    expect(sel.textContent).toContain("✓");
    expect(sel.getAttribute("data-preferred-focus")).toBe("true");
    const other = screen.getByRole("button", { name: /Hellraiser/ });
    expect(other.textContent).not.toContain("✓");
    expect(other.getAttribute("data-preferred-focus")).toBeNull();
  });

  it("клік вибирає значення (не подію) і закриває вікно", () => {
    const onPick = vi.fn();
    const closeModal = vi.fn();
    render(<PickModal title="Вибери гру" options={GAMES} value={1} onPick={onPick} closeModal={closeModal} />);
    fireEvent.click(screen.getByRole("button", { name: /Control/ }));
    expect(onPick).toHaveBeenCalledWith(4);
    expect(closeModal).toHaveBeenCalledTimes(1);
  });
});

describe("Select", () => {
  it("показує вибране або заглушку", () => {
    const { rerender } = render(<Select title="Вибери гру" options={GAMES} value={2} placeholder="Завантаження…" onPick={() => undefined} />);
    expect(screen.getByRole("button").textContent).toContain("Hellraiser");
    rerender(<Select title="Вибери гру" options={GAMES} value={null} placeholder="Завантаження…" onPick={() => undefined} />);
    expect(screen.getByRole("button").textContent).toContain("Завантаження…");
  });

  it("відкриває PickModal через showModal; вибір у вікні доходить до onPick", () => {
    const onPick = vi.fn();
    render(<Select title="Вибери гру" options={GAMES} value={1} placeholder="—" onPick={onPick} />);
    fireEvent.click(screen.getByRole("button"));
    expect(showModal).toHaveBeenCalledTimes(1);
    render(<>{modals[modals.length - 1]}</>);
    fireEvent.click(screen.getByRole("button", { name: /Stellar Blade/ }));
    expect(onPick).toHaveBeenCalledWith(3);
  });
});

describe("Pills і ActionButton", () => {
  it("пігулка передає свій id", () => {
    const onPick = vi.fn();
    render(<Pills options={[{ id: "bat", label: "Батарея" }, { id: "ac", label: "Зарядка" }]} value="bat" onPick={onPick} />);
    fireEvent.click(screen.getByRole("button", { name: "Зарядка" }));
    expect(onPick).toHaveBeenCalledWith("ac");
  });

  it("ActionButton: опис під кнопкою; onClick отримує подію кліку", () => {
    // саме тому функцію з параметрами не можна передавати напряму (див. onclick.test.ts)
    const onClick = vi.fn();
    render(
      <ActionButton description="Пояснення" onClick={onClick}>
        Дія
      </ActionButton>,
    );
    expect(screen.getByText("Пояснення")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Дія" }));
    expect(onClick).toHaveBeenCalledTimes(1);
    expect(onClick.mock.calls[0][0]).toHaveProperty("type", "click");
  });
});
