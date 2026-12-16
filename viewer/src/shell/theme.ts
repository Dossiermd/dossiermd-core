/**
 * Light / dark, with no account to ask.
 *
 * Web's `ThemeProvider` is off-limits here (it is session-scoped and API-backed), and the
 * archive has no user record, so the choice is the browser's: "auto" follows
 * `prefers-color-scheme`, and an explicit choice is remembered best-effort through
 * `safeStorage` (a `file://` page may have no storage at all — see that module).
 *
 * Toggling the `.dark` class swaps web's whole design-token set in one go, exactly as the
 * app does it; `main.tsx` applies the stored choice before React mounts so there is no
 * flash of the wrong theme.
 */
import { safeStorage } from "~/compat/safeStorage";

export type Theme = "auto" | "light" | "dark";

const STORAGE_KEY = "dmd.viewer.theme";
const ORDER: Theme[] = ["auto", "light", "dark"];

export function readTheme(): Theme {
  const stored = safeStorage.get(STORAGE_KEY);
  return stored === "light" || stored === "dark" || stored === "auto" ? stored : "auto";
}

export function prefersDark(): boolean {
  // matchMedia is missing in some very old engines and stubbed in some test environments;
  // "not dark" is the safe answer, never a crash.
  return globalThis.matchMedia?.("(prefers-color-scheme: dark)").matches ?? false;
}

/** Paint the theme. Returns the effective (resolved) mode. */
export function applyTheme(theme: Theme): "light" | "dark" {
  const dark = theme === "dark" || (theme === "auto" && prefersDark());
  document.documentElement.classList.toggle("dark", dark);
  return dark ? "dark" : "light";
}

export function setTheme(theme: Theme): void {
  if (theme === "auto") safeStorage.remove(STORAGE_KEY);
  else safeStorage.set(STORAGE_KEY, theme);
  applyTheme(theme);
}

/** auto → light → dark → auto. */
export function nextTheme(theme: Theme): Theme {
  return ORDER[(ORDER.indexOf(theme) + 1) % ORDER.length];
}

/** Apply whatever was stored — called once, before React mounts. */
export function applyStoredTheme(): Theme {
  const theme = readTheme();
  applyTheme(theme);
  return theme;
}
