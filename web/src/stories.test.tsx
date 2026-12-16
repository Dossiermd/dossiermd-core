import { runStoryTests } from "./test/storyTests";

// Primitive + shared-component stories (components/**). Light, fast — the a11y + interaction +
// coverage workhorse. Page stories live in stories.pages.test.tsx so their heavy full-page trees
// run in a separate vitest worker and don't accumulate memory alongside these.
runStoryTests(import.meta.glob("./components/**/*.stories.tsx", { eager: true }));
