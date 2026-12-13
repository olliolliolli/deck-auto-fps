import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";
import { resetBackend } from "./mocks/decky-api";
import { modals } from "./mocks/decky-ui";

afterEach(() => {
  cleanup();
  resetBackend();
  modals.length = 0;
  vi.clearAllMocks();
  delete (globalThis as Record<string, unknown>).SteamClient;
});
