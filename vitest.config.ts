// Тести інтерфейсу (vitest + jsdom). @decky/ui і @decky/api підміняються моками з tests/ui/mocks:
// справжній @decky/ui у Steam приходить від Decky Loader (DFL), а @decky/api потребує живого loader.
import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

const here = (p: string) => fileURLToPath(new URL(p, import.meta.url));

export default defineConfig({
  resolve: {
    alias: {
      "@decky/ui": here("./tests/ui/mocks/decky-ui.tsx"),
      "@decky/api": here("./tests/ui/mocks/decky-api.ts"),
    },
  },
  test: {
    environment: "jsdom",
    include: ["tests/ui/**/*.test.{ts,tsx}"],
    setupFiles: ["tests/ui/setup.ts"],
  },
});
