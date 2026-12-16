// One runtime from the viewer's committed lock; never resolve/install an e2e copy.
import type * as Installed from "../../viewer/node_modules/@playwright/test";
// @ts-expect-error The pinned ESM entry uses the package's adjacent index.d.ts declarations.
import * as runtime from "../../viewer/node_modules/@playwright/test/index.mjs";
export const test: typeof Installed.test = runtime.test;
export const expect: typeof Installed.expect = runtime.expect;
export const chromium: typeof Installed.chromium = runtime.chromium;
export const defineConfig: typeof Installed.defineConfig = runtime.defineConfig;
export type { Browser, BrowserContext, Page, FullConfig } from "../../viewer/node_modules/@playwright/test";
export type { FullResult, TestCase, TestResult } from "../../viewer/node_modules/playwright/types/testReporter";
