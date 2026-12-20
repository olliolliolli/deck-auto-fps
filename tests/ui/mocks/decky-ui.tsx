// Мок @decky/ui для тестів: прості HTML-елементи з тими самими пропсами.
// DialogButton передає подію в onClick, як справжній, тож тести бачать, що отримує обробник.
import type { ReactNode } from "react";
import { vi } from "vitest";

/** Елементи, передані в showModal (останній — модальне вікно, яке зараз «відкрите»). */
export const modals: ReactNode[] = [];
export const showModal = vi.fn((el: ReactNode) => {
  modals.push(el);
  return { Close: vi.fn(), Update: vi.fn() };
});

export function DialogButton({
  children,
  onClick,
  disabled,
  style,
  onGamepadFocus,
  onGamepadBlur,
  onMouseEnter,
  onMouseLeave,
  preferredFocus,
  noFocusRing: _noFocusRing,
  ...rest
}: any) {
  return (
    <button
      type="button"
      disabled={disabled}
      style={style}
      data-preferred-focus={preferredFocus ? "true" : undefined}
      onClick={onClick}
      onFocus={onGamepadFocus}
      onBlur={onGamepadBlur}
      onMouseEnter={onMouseEnter}
      onMouseLeave={onMouseLeave}
      {...rest}
    >
      {children}
    </button>
  );
}

export function Focusable({ children, style, "flow-children": flow }: any) {
  return (
    <div style={style} data-flow={flow}>
      {children}
    </div>
  );
}

export function ModalRoot({ children }: { children: ReactNode; closeModal?: () => void }) {
  return <div role="dialog">{children}</div>;
}

export function PanelSection({ title, children }: { title?: string; children?: ReactNode }) {
  return (
    <section aria-label={title}>
      {title && <h3>{title}</h3>}
      {children}
    </section>
  );
}

export function PanelSectionRow({ children }: { children?: ReactNode }) {
  return <div>{children}</div>;
}

export function Field({ label, children, description }: any) {
  return (
    <div>
      <span>{label}</span>
      {children}
      {description && <div>{description}</div>}
    </div>
  );
}

export function SliderField({ label, value, min, max, onChange }: any) {
  return (
    <label>
      {label}
      <input type="range" value={value} min={min} max={max} onChange={(e) => onChange?.(Number(e.target.value))} />
    </label>
  );
}

export function TextField({ label, value, onChange }: any) {
  return (
    <label>
      {label}
      <input value={value} onChange={onChange} />
    </label>
  );
}

export const staticClasses = new Proxy({}, { get: (_t, k) => String(k) }) as Record<string, string>;

/** Router.MainRunningApp — запущена гра (тести можуть підставити { appid }). */
export const Router: { MainRunningApp?: { appid: number | string } } = {};

export const findModuleExport = vi.fn((_filter: (e: any) => boolean) => undefined);
export const useQuickAccessVisible = () => true;

export const NavEntryPositionPreferences = { FIRST: 0, LAST: 1, MAINTAIN_X: 2, MAINTAIN_Y: 3, PREFERRED_CHILD: 4 };
