import { afterAll, vi } from "vitest";
import { runStoryTests } from "./test/storyTests";

// Freeze before eager story imports build their dated fixtures. Keep timers real for play/axe.
vi.hoisted(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  const { setUserTimeZone } = await import("./lib/utils");
  setUserTimeZone("Europe/London");
});
afterAll(async () => {
  vi.useRealTimers();
  const { setUserTimeZone } = await import("./lib/utils");
  setUserTimeZone(undefined);
});

// The extension's page stories (vitest.config.ts points `@extension-web` at the stub's
// folder, which has none, when no extension is built in).
runStoryTests({
  ...import.meta.glob("./pages/**/*.stories.tsx", { eager: true }),
  ...import.meta.glob("@extension-web/pages/**/*.stories.tsx", { eager: true }),
});
