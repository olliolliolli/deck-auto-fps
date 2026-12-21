// Спільні елементи інтерфейсу AutoFPS (кнопки, перемикачі, вибір зі списку)

import { DialogButton, Focusable, ModalRoot, NavEntryPositionPreferences, showModal } from "@decky/ui";
import { useState } from "react";
import { C } from "./theme";

export function Note({ children }: { children: any }) {
  return <div style={{ ...C.dim, padding: "4px 0 6px" }}>{children}</div>;
}

export function Label({ children }: { children: any }) {
  return <div style={C.label}>{children}</div>;
}

export function Check({ color, size = 18 }: { color: string; size?: number }) {
  return (
    <div
      style={{
        width: size,
        height: size,
        minWidth: size,
        borderRadius: "50%",
        background: color,
        color: "#fff",
        fontSize: size * 0.62,
        fontWeight: 800,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
      }}
    >
      ✓
    </div>
  );
}

/** Кнопка з помітною підсвіткою фокусу з геймпада: власний фон перекриває стандартну підсвітку
 *  Steam, тому рамку й сяйво малюємо самі. onGamepadFocus / onGamepadBlur прокидаються далі. */
export function FButton({ style, onGamepadFocus, onGamepadBlur, ...rest }: any) {
  const [focus, setFocus] = useState(false);
  return (
    <DialogButton
      {...rest}
      noFocusRing
      onGamepadFocus={(e: any) => {
        setFocus(true);
        onGamepadFocus?.(e);
      }}
      onGamepadBlur={(e: any) => {
        setFocus(false);
        onGamepadBlur?.(e);
      }}
      style={{
        boxSizing: "border-box",
        borderRadius: "10px",
        color: C.text,
        transition: "box-shadow 100ms",
        ...style,
        ...(focus
          ? { outline: "2px solid #ffffff", outlineOffset: "-2px", boxShadow: C.focus }
          : {}),
      }}
    />
  );
}

/** Кнопка дії в стилі плагіна (замість сірої ButtonItem Decky): на всю ширину, підсвітка фокусу,
 *  опис — під кнопкою. layout ігнорується (завжди «below»). */
export function ActionButton({ children, description, disabled, onClick, danger }: any) {
  const warn = !!danger;
  return (
    <div data-afps-block style={{ width: "100%", margin: "6px 0" }}>
      <FButton
        disabled={disabled}
        onClick={onClick}
        style={{
          width: "100%",
          padding: "9px 10px",
          borderRadius: "10px",
          fontSize: "14px",
          fontWeight: 700,
          lineHeight: "18px",
          whiteSpace: "normal",
          background: warn ? "rgba(255,107,107,0.14)" : C.tint,
          color: disabled ? C.dim.color : warn ? "#ffb3b3" : C.text,
          border: `1px solid ${warn ? "rgba(255,107,107,0.35)" : C.edge}`,
          opacity: disabled ? 0.6 : 1,
        }}
      >
        {children}
      </FButton>
      {description && <div style={{ ...C.dim, padding: "4px 2px 0" }}>{description}</div>}
    </div>
  );
}

/** Перемикач у кольорах AutoFPS (замість сірого ToggleField): назва ліворуч, доріжка з градієнтом
 *  плагіна праворуч; опис — під перемикачем, коли він у фокусі. why — чому вимкнено (видно завжди). */
export function AToggle({ label, description, checked, onChange, disabled, why }: {
  label: string;
  description?: string;
  checked: boolean;
  onChange: (v: boolean) => void;
  disabled?: boolean;
  why?: string;
}) {
  const [focus, setFocus] = useState(false);
  return (
    <div data-afps-block style={{ width: "100%", margin: "4px 0" }}>
      <FButton
        disabled={disabled}
        onClick={() => !disabled && onChange(!checked)}
        onGamepadFocus={() => setFocus(true)}
        onGamepadBlur={() => setFocus(false)}
        onMouseEnter={() => setFocus(true)}
        onMouseLeave={() => setFocus(false)}
        style={{
          width: "100%",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: "10px",
          padding: "9px 12px",
          borderRadius: "10px",
          background: checked && !disabled ? C.tint : C.pill,
          color: disabled ? C.dim.color : C.text,
          fontSize: "14px",
          fontWeight: 700,
          lineHeight: "18px",
          textAlign: "left",
          whiteSpace: "normal",
          opacity: disabled ? 0.7 : 1,
        }}
      >
        <span style={{ minWidth: 0 }}>{label}</span>
        <span
          style={{
            position: "relative",
            flex: "0 0 auto",
            width: "40px",
            height: "22px",
            borderRadius: "11px",
            background: checked && !disabled ? C.grad : "rgba(255,255,255,0.14)",
            boxShadow: checked && !disabled ? "0 0 8px rgba(150,90,255,0.55)" : "inset 0 1px 3px rgba(0,0,0,0.6)",
            transition: "background 0.15s",
          }}
        >
          <span
            style={{
              position: "absolute",
              top: "3px",
              left: checked ? "21px" : "3px",
              width: "16px",
              height: "16px",
              borderRadius: "50%",
              background: checked && !disabled ? "#fff" : "#a6a8c8",
              transition: "left 0.15s",
            }}
          />
        </span>
      </FButton>
      {why ? (
        <div style={{ ...C.dim, padding: "4px 2px 0", color: C.warn }}>{why}</div>
      ) : (
        focus && description && <div style={{ ...C.dim, padding: "4px 2px 0" }}>{description}</div>
      )}
    </div>
  );
}

/** Згорнутий блок «▸ Додатково»: вміст лише коли відкрито (стан пам'ятається між оновленнями). */
export const moreOpen: Record<string, boolean> = {};
export function MoreBlock({ id, title = "Додатково", children }: { id: string; title?: string; children: any }) {
  const [open, setOpen] = useState(!!moreOpen[id]);
  return (
    <>
      <FButton
        onClick={() => {
          moreOpen[id] = !open;
          setOpen(!open);
        }}
        style={{
          width: "100%",
          marginTop: "10px",
          padding: "7px 10px",
          borderRadius: "10px",
          background: "transparent",
          border: `1px solid ${C.pill}`,
          color: C.dim.color,
          fontSize: "13px",
          fontWeight: 700,
          textAlign: "left",
        }}
      >
        {open ? "▾" : "▸"} {title}
      </FButton>
      {open && <div style={{ paddingTop: "2px" }}>{children}</div>}
    </>
  );
}

export type PickOpt<T> = { data: T; label: string; group?: string };

/** Вибір зі списку — модальне вікно в кольорах AutoFPS: ✓ біля вибраного, фокус одразу на ньому. */
export function PickModal<T extends string | number>({ title, options, value, onPick, closeModal }: {
  title: string;
  options: PickOpt<T>[];
  value: T | null;
  onPick: (v: T) => void;
  closeModal?: () => void;
}) {
  let lastGroup: string | undefined;
  return (
    <ModalRoot closeModal={closeModal}>
      <Focusable
        style={{
          background: "linear-gradient(180deg, rgba(36,30,72,0.97), rgba(14,18,30,0.97))",
          border: "1px solid rgba(150,90,255,0.45)",
          borderRadius: "14px",
          padding: "12px",
          maxHeight: "70vh",
          overflowY: "auto",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: "8px", marginBottom: "8px" }}>
          <div style={{ width: "6px", height: "18px", borderRadius: "3px", background: C.grad }} />
          <div style={{ fontSize: "16px", fontWeight: 800 }}>{title}</div>
        </div>
        {options.map((o, i) => {
          const head = o.group && o.group !== lastGroup ? o.group : null;
          lastGroup = o.group;
          const sel = o.data === value;
          return (
            <div key={`${String(o.data)}-${i}`}>
              {head && <div style={{ ...C.label, margin: i ? "10px 0 4px" : "0 0 4px" }}>{head}</div>}
              <FButton
                preferredFocus={sel}
                onClick={() => {
                  onPick(o.data);
                  closeModal?.();
                }}
                style={{
                  width: "100%",
                  margin: "2px 0",
                  padding: "8px 12px",
                  borderRadius: "10px",
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: "8px",
                  textAlign: "left",
                  fontSize: "14px",
                  fontWeight: sel ? 800 : 600,
                  background: sel ? C.grad : C.pill,
                  color: "#fff",
                }}
              >
                <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{o.label}</span>
                {sel && <span style={{ flexShrink: 0 }}>✓</span>}
              </FButton>
            </div>
          );
        })}
      </Focusable>
    </ModalRoot>
  );
}

/** Кнопка вибору: повна назва ліворуч, ▾ праворуч; список — у PickModal. */
export function Select<T extends string | number>({ options, value, onPick, placeholder, title, prefix }: {
  options: PickOpt<T>[];
  value: T | null;
  onPick: (v: T) => void;
  placeholder: string;
  title: string;
  /** підпис перед вибраним значенням (напр. «Гра: ») */
  prefix?: string;
}) {
  const cur = options.find((o) => o.data === value);
  return (
    <FButton
      onClick={() => showModal(<PickModal title={title} options={options} value={value} onPick={onPick} />)}
      style={{
        width: "100%",
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        gap: "8px",
        padding: "9px 12px",
        borderRadius: "10px",
        background: C.pill,
        color: C.text,
        fontSize: "14px",
        fontWeight: 700,
        textAlign: "left",
      }}
    >
      <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
        {prefix ?? ""}
        {cur?.label ?? placeholder}
      </span>
      <span style={{ color: C.label.color, flexShrink: 0 }}>▾</span>
    </FButton>
  );
}

/** Кнопки-«пігулки» (як у концепті): навігація геймпадом вліво/вправо. maintainX — кілька рядів
 *  пігулок один під одним: вгору / вниз — на пігулку над / під поточною, а не на першу в ряду. */
export function Pills({ options, value, onPick, small, maintainX }: {
  options: { id: string; label: string }[];
  value: string;
  onPick: (id: string) => void;
  small?: boolean;
  maintainX?: boolean;
}) {
  const long = !!small;
  return (
    <Focusable
      style={{ display: "flex", gap: "6px" }}
      flow-children="horizontal"
      navEntryPreferPosition={maintainX ? NavEntryPositionPreferences?.MAINTAIN_X : undefined}
    >
      {options.map((o) => (
        <FButton
          key={o.id}
          onClick={() => onPick(o.id)}
          style={{
            flex: 1,
            minWidth: 0,
            padding: long ? "8px 2px" : "8px 0",
            borderRadius: "10px",
            fontVariantNumeric: "tabular-nums",
            overflowWrap: "anywhere",
            fontSize: long ? "12px" : "15px",
            lineHeight: "16px",
            whiteSpace: "normal",
            fontWeight: 700,
            background: o.id === value ? C.grad : C.pill,
            boxShadow: o.id === value ? C.glow : "none",
            color: o.id === value ? "#fff" : C.text,
          }}
        >
          {o.label}
        </FButton>
      ))}
    </Focusable>
  );
}

export function BigButton({ children, onClick, disabled }: { children: any; onClick: () => void; disabled?: boolean }) {
  return (
    <FButton
      disabled={disabled}
      onClick={onClick}
      style={{
        width: "100%",
        marginTop: "12px",
        padding: "10px 8px",
        whiteSpace: "normal",
        lineHeight: "20px",
        borderRadius: "10px",
        background: disabled ? C.pill : C.grad,
        boxShadow: disabled ? "none" : C.glow,
        color: "#fff",
        fontSize: "15px",
        fontWeight: 800,
        textTransform: "uppercase",
        letterSpacing: "0.03em",
      }}
    >
      {children}
    </FButton>
  );
}

export function FooterNote({ text, ok = true }: { text: string; ok?: boolean }) {
  if (!text) return null;
  return (
    <div style={{ display: "flex", gap: "6px", alignItems: "center", justifyContent: "center", marginTop: "8px", ...C.dim }}>
      {ok ? <Check color={C.ok} size={14} /> : <span style={{ color: C.warn }}>⚠</span>}
      <span>{text}</span>
    </div>
  );
}
