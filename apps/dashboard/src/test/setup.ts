import { cleanup } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { afterEach } from "vitest";

// Unmount rendered trees between tests (vitest does not do it automatically).
afterEach(() => {
  cleanup();
});
