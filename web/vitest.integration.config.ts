import { defineConfig } from "vitest/config";
import config from "./vitest.config.ts";

// Cross-stack tests need the backend test environment as well as web/node_modules.
export default defineConfig({
  ...config,
  test: { ...config.test, include: ["integration/**/*.test.tsx"] },
});
