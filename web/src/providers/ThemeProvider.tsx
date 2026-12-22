import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

export type Theme = "light" | "dark" | "system";

/** Selectable accent palettes — `teal` is the default (no `data-accent` attribute).
 *  The colour swatches mirror the `[data-accent]` overrides in index.css and the
 *  Android accent palette. */
export type Accent = "teal" | "green" | "blue" | "violet" | "rose" | "orange";

export const ACCENTS: { value: Accent; label: string; swatch: string }[] = [
  { value: "teal", label: "Teal", swatch: "hsl(173 64% 36%)" },
  { value: "green", label: "Green", swatch: "hsl(142 64% 27%)" },
  { value: "blue", label: "Blue", swatch: "hsl(217 78% 45%)" },
  { value: "violet", label: "Violet", swatch: "hsl(263 62% 52%)" },
  { value: "rose", label: "Rose", swatch: "hsl(346 70% 43%)" },
  { value: "orange", label: "Orange", swatch: "hsl(24 80% 35%)" },
];

interface ThemeContextValue {
  theme: Theme;
  setTheme: (t: Theme, requirePersistence?: boolean) => boolean;
  resolved: "light" | "dark";
  accent: Accent;
  setAccent: (a: Accent, requirePersistence?: boolean) => boolean;
  highContrast: boolean;
  setHighContrast: (v: boolean, requirePersistence?: boolean) => boolean;
}

const ThemeContext = createContext<ThemeContextValue | null>(null);
const STORAGE_KEY = "mm-theme";
const ACCENT_KEY = "mm-accent";
const HC_KEY = "mm-high-contrast";

function readPreference(key: string): string | null {
  try { return localStorage.getItem(key); } catch { return null; }
}
function writePreference(key: string, value: string) {
  try { localStorage.setItem(key, value); return true; } catch { return false; }
}

function systemDark() {
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

function apply(theme: Theme): "light" | "dark" {
  const dark = theme === "dark" || (theme === "system" && systemDark());
  document.documentElement.classList.toggle("dark", dark);
  return dark ? "dark" : "light";
}

function applyAccent(accent: Accent) {
  // Teal is the default palette baked into :root/.dark — no attribute needed.
  if (accent === "teal") document.documentElement.removeAttribute("data-accent");
  else document.documentElement.setAttribute("data-accent", accent);
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [theme, setThemeState] = useState<Theme>(
    () => (readPreference(STORAGE_KEY) as Theme) || "system",
  );
  const [accent, setAccentState] = useState<Accent>(
    () => (readPreference(ACCENT_KEY) as Accent) || "teal",
  );
  const [resolved, setResolved] = useState<"light" | "dark">(() => apply(theme));
  const [highContrast, setHCState] = useState<boolean>(() => {
    const on = readPreference(HC_KEY) === "1";
    document.documentElement.classList.toggle("high-contrast", on);
    return on;
  });

  useEffect(() => {
    setResolved(apply(theme));
  }, [theme]);

  useEffect(() => {
    document.documentElement.classList.toggle("high-contrast", highContrast);
  }, [highContrast]);

  useEffect(() => {
    applyAccent(accent);
  }, [accent]);

  useEffect(() => {
    if (theme !== "system") return;
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => setResolved(apply("system"));
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, [theme]);

  return (
    <ThemeContext.Provider
      value={{
        theme,
        setTheme: (value, requirePersistence = false) => {
          const saved = writePreference(STORAGE_KEY, value);
          if (saved || !requirePersistence) setThemeState(value);
          return saved;
        },
        resolved,
        accent,
        setAccent: (value, requirePersistence = false) => {
          const saved = writePreference(ACCENT_KEY, value);
          if (saved || !requirePersistence) setAccentState(value);
          return saved;
        },
        highContrast,
        setHighContrast: (value, requirePersistence = false) => {
          const saved = writePreference(HC_KEY, value ? "1" : "0");
          if (saved || !requirePersistence) setHCState(value);
          return saved;
        },
      }}
    >
      {children}
    </ThemeContext.Provider>
  );
}

export function useTheme() {
  const ctx = useContext(ThemeContext);
  if (!ctx) throw new Error("useTheme must be used within ThemeProvider");
  return ctx;
}
