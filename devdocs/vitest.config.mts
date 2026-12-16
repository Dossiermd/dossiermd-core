import path from "node:path";
import { defineConfig } from "vitest/config";

// Unit tests for the playground's pure logic (src/components/playground/**/*.test.ts).
export default defineConfig({
  resolve: { alias: { "@/lib": path.resolve(import.meta.dirname, "../web/src/lib") } },
  test: { include: ["src/**/*.test.ts"], environment: "node" },
});
