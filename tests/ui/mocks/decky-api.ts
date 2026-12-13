// Мок @decky/api: виклики бекенда записуються в backend.calls, відповіді задає onCall().
import { vi } from "vitest";

type Handler = (...args: any[]) => unknown;

export const backend = {
  calls: [] as [string, unknown[]][],
  handlers: new Map<string, Handler>(),
};

/** Відповідь бекенда на метод name (без обробника — undefined). */
export function onCall(name: string, fn: Handler) {
  backend.handlers.set(name, fn);
}

/** Аргументи всіх викликів методу name. */
export function callsOf(name: string): unknown[][] {
  return backend.calls.filter(([n]) => n === name).map(([, a]) => a);
}

export const call = vi.fn(async (name: string, ...args: unknown[]) => {
  backend.calls.push([name, args]);
  const h = backend.handlers.get(name);
  return h ? h(...args) : undefined;
});

export const callable =
  (name: string) =>
  (...args: unknown[]) =>
    call(name, ...args);

export const toaster = { toast: vi.fn() };
export const definePlugin = (fn: any) => fn;
export const addEventListener = vi.fn((_event: string, listener: unknown) => listener);
export const removeEventListener = vi.fn();
export const openFilePicker = vi.fn();
export const routerHook = { addRoute: vi.fn(), removeRoute: vi.fn() };

export function resetBackend() {
  backend.calls.length = 0;
  backend.handlers.clear();
}
