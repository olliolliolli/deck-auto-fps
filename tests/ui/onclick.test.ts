// @vitest-environment node
// Клас багів «функцію з параметрами передали напряму в onClick»: кнопка Decky кличе обробник
// з подією кліку, і подія стає першим аргументом (у PoE2 Companion так «встановлювався» фільтр
// з подією замість назви). Перевіряємо типами TypeScript усі onClick у src/.
import { readdirSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";
import { describe, expect, it } from "vitest";

const ROOT = fileURLToPath(new URL("../..", import.meta.url));
const HANDLERS = new Set(["onClick", "onOKButton", "onCancelButton", "onSecondaryButton", "onActivate"]);

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
    e.isDirectory() ? sources(join(dir, e.name)) : /\.tsx?$/.test(e.name) ? [join(dir, e.name)] : [],
  );
}

function program(files: string[]) {
  const cfg = ts.readConfigFile(join(ROOT, "tsconfig.json"), ts.sys.readFile).config;
  const { options } = ts.parseJsonConfigFileContent(cfg, ts.sys, ROOT);
  return ts.createProgram(files, { ...options, noEmit: true });
}

/** onClick={f}, де f приймає параметр, який не є подією → «файл:рядок назва(параметр)». */
export function badHandlers(files: string[]): string[] {
  const prog = program(files);
  const checker = prog.getTypeChecker();
  const out: string[] = [];
  for (const sf of prog.getSourceFiles()) {
    if (!files.some((f) => ts.sys.resolvePath(f) === ts.sys.resolvePath(sf.fileName))) continue;
    const visit = (n: ts.Node) => {
      if (ts.isJsxAttribute(n) && HANDLERS.has(n.name.getText(sf)) && n.initializer && ts.isJsxExpression(n.initializer)) {
        const e = n.initializer.expression;
        // стрілки й виклики (() => f(x), f.bind…) — свідомий вибір; перевіряємо лише посилання на функцію
        if (e && (ts.isIdentifier(e) || ts.isPropertyAccessExpression(e))) {
          const type = checker.getTypeAtLocation(e);
          for (const sig of type.getCallSignatures()) {
            const p = sig.getParameters()[0];
            if (!p) continue;
            const pt = checker.getTypeOfSymbolAtLocation(p, e);
            const name = checker.typeToString(pt);
            if (pt.flags & ts.TypeFlags.Any || /Event\b|Event</.test(name)) continue;   // справжній обробник події
            const { line } = sf.getLineAndCharacterOfPosition(n.getStart(sf));
            out.push(`${relative(ROOT, sf.fileName)}:${line + 1} ${e.getText(sf)}(${p.getName()}: ${name})`);
            break;
          }
        }
      }
      ts.forEachChild(n, visit);
    };
    visit(sf);
  }
  return out;
}

describe("onClick без параметрів", () => {
  it("у src/ жодна функція з параметрами не передана напряму в onClick", () => {
    expect(badHandlers(sources(join(ROOT, "src")))).toEqual([]);
  }, 60_000);

  it("перевірка ловить помилку (контрольний приклад)", () => {
    const bad = badHandlers([join(ROOT, "tests/ui/fixtures/onclick_bad.tsx")]);
    expect(bad).toHaveLength(3);
    expect(bad.join("\n")).toMatch(/install\(name: string\)/);
    expect(bad.join("\n")).toMatch(/retune\(appid: string \| undefined\)/);
    expect(bad.join("\n")).toMatch(/api\.enable\(appid: number\)/);
    expect(bad.join("\n")).not.toMatch(/ok|onEvent|anyHandler/);
  }, 60_000);
});
