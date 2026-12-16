import { readFileSync } from "node:fs";

/** The build's version for `__APP_VERSION__` (src/lib/clientSignal.ts `CLIENT_VERSION`): the
 *  release's `DM_APP_VERSION` when set and non-empty, else package.json's. Shared by the app
 *  and vitest configs so every build and test defines the same constant. */
export function appVersion(): string {
  const stamped = process.env.DM_APP_VERSION?.trim();
  if (stamped) return stamped;
  return (JSON.parse(readFileSync(new URL("./package.json", import.meta.url), "utf8")) as { version: string }).version;
}
