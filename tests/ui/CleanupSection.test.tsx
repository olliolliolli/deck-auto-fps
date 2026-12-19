// Прибирання (0.93): безпечне вибрано за замовчуванням, ризиковане — ні (червона примітка); видалення — лише
// з другого натискання; після — тост «Звільнено …» і повторне сканування; під час гри видаляти не можна.
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { type CleanItem, CleanupSection, fmtSize, selectedSize } from "../../src/ui/CleanupSection";
import { callsOf, onCall, toaster } from "./mocks/decky-api";

const GB = 2 ** 30;
const MB = 2 ** 20;
const item = (o: Partial<CleanItem> & Pick<CleanItem, "id" | "kind">): CleanItem => ({
  appid: 200,
  name: "Removed Game",
  path: "/x",
  size: MB,
  safe: true,
  note: "кеш шейдерів — Steam створить заново",
  pending: false,
  ...o,
});
const ITEMS: CleanItem[] = [
  item({ id: "shadercache:/sc/200", kind: "shadercache", size: GB }),
  item({ id: "prefix:/cd/200", kind: "prefix", size: 300 * MB, safe: false, note: "можуть бути сейви, якщо гра не синхронізує їх через Steam Cloud" }),
  item({ id: "game_dir:/c/SM2", kind: "game_dir", appid: 0, name: "SM2", size: 400 * MB, safe: false, note: "можуть бути моди/налаштування" }),
  item({ id: "autofps_files:300", kind: "autofps_files", appid: 300, name: "Space Marine 2", size: 317 * MB, within: "game_dir:/c/SM2" }),
];
const snap = (items = ITEMS) => ({ items, error: null, pending: 0, t: 1 });

const toggle = (name: RegExp) => screen.getByRole("button", { name });
const knob = (name: RegExp) => (toggle(name).querySelector("span:last-child > span") as HTMLElement).style.left;

describe("CleanupSection", () => {
  it("fmtSize і розмір вибраного без подвійного рахунку", () => {
    expect(fmtSize(GB)).toBe("1,0 ГБ");
    expect(fmtSize(317 * MB)).toBe("317 МБ");
    expect(fmtSize(1536)).toBe("2 КБ");
    expect(selectedSize(ITEMS, new Set(["game_dir:/c/SM2", "autofps_files:300"]))).toBe(400 * MB);
    expect(selectedSize(ITEMS, new Set(["autofps_files:300"]))).toBe(317 * MB);
  });

  it("групи з сумою; безпечне вибрано, ризиковане — ні й з червоною приміткою", async () => {
    onCall("cleanup_scan", () => snap());
    render(<CleanupSection gameRunning={false} />);
    fireEvent.click(screen.getByRole("button", { name: "Сканувати" }));
    await screen.findByText(/Кеш шейдерів · 1,0 ГБ/);
    expect(screen.getByText(/Префікси Proton \(compatdata\) · 300 МБ/)).toBeTruthy();
    expect(knob(/Removed Game · 1,0 ГБ/)).toBe("21px");
    expect(knob(/Removed Game · 300 МБ/)).toBe("3px");
    expect(knob(/SM2 · 400 МБ/)).toBe("3px");
    expect(knob(/Space Marine 2 · 317 МБ/)).toBe("21px");
    const red = screen.getByText(/⚠ можуть бути сейви/) as HTMLElement;
    expect(red.style.color).toBe("rgb(255, 107, 107)");
    expect(screen.getByRole("button", { name: /Видалити вибране \(1,3 ГБ\)/ })).toBeTruthy();
  });

  it("видалення — лише з другого натискання; тост і повторне сканування", async () => {
    onCall("cleanup_scan", () => snap());
    onCall("cleanup_delete", () => ({ ok: true, freed: GB, deleted: ["shadercache:/sc/200"], errors: [], data_appids: [] }));
    render(<CleanupSection gameRunning={false} />);
    fireEvent.click(screen.getByRole("button", { name: "Сканувати" }));
    fireEvent.click(await screen.findByRole("button", { name: /Видалити вибране/ }));
    expect(callsOf("cleanup_delete")).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: /Точно видалити 2\? Натисни ще раз/ }));
    await waitFor(() => expect(callsOf("cleanup_delete")).toHaveLength(1));
    expect(callsOf("cleanup_delete")[0][0]).toEqual(["shadercache:/sc/200", "autofps_files:300"]);
    await waitFor(() => expect(callsOf("cleanup_scan")).toHaveLength(2));
    expect(toaster.toast).toHaveBeenCalledWith(expect.objectContaining({ body: "Звільнено 1,0 ГБ" }));
  });

  it("вибір ризикованого додає його розмір і скидає підтвердження", async () => {
    onCall("cleanup_scan", () => snap());
    render(<CleanupSection gameRunning={false} />);
    fireEvent.click(screen.getByRole("button", { name: "Сканувати" }));
    fireEvent.click(await screen.findByRole("button", { name: /Видалити вибране/ }));
    fireEvent.click(toggle(/SM2 · 400 МБ/));
    // наші файли (317 МБ) уже в теці SM2 — не рахуємо двічі: 1 ГБ + 400 МБ
    expect(screen.getByRole("button", { name: /Видалити вибране \(1,4 ГБ\)/ })).toBeTruthy();
  });

  it("під час гри кнопка видалення недоступна", async () => {
    onCall("cleanup_scan", () => snap());
    render(<CleanupSection gameRunning={true} />);
    fireEvent.click(screen.getByRole("button", { name: "Сканувати" }));
    const del = (await screen.findByRole("button", { name: /Видалити вибране/ })) as HTMLButtonElement;
    expect(del.disabled).toBe(true);
    expect(screen.getByText(/Під час гри видалення недоступне/)).toBeTruthy();
  });

  it("порожній результат — «не знайдено»", async () => {
    onCall("cleanup_scan", () => snap([]));
    render(<CleanupSection gameRunning={false} />);
    fireEvent.click(screen.getByRole("button", { name: "Сканувати" }));
    await screen.findByText(/Залишків видалених ігор не знайдено/);
    expect(screen.queryByRole("button", { name: /Видалити вибране/ })).toBeNull();
  });
});
