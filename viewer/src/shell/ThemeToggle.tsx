/**
 * One button, three states: follow the system, force light, force dark. A three-way cycle
 * beats a two-way switch here because "auto" is the honest default for a page with no
 * account — and losing it would be a one-way door.
 */
import { Monitor, Moon, Sun } from "lucide-react";
import { useEffect, useState } from "react";
import { applyTheme, nextTheme, readTheme, setTheme, type Theme } from "./theme";

const ICON: Record<Theme, typeof Sun> = { auto: Monitor, light: Sun, dark: Moon };
const LABEL: Record<Theme, string> = {
  auto: "Theme: follow the system",
  light: "Theme: light",
  dark: "Theme: dark",
};

export function ThemeToggle() {
  const [theme, setThemeState] = useState<Theme>(readTheme);

  // While on "auto", the OS can change under us — repaint when it does.
  useEffect(() => {
    if (theme !== "auto") return;
    const query = globalThis.matchMedia?.("(prefers-color-scheme: dark)");
    if (!query) return;
    const onChange = () => applyTheme("auto");
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, [theme]);

  const Icon = ICON[theme];
  return (
    <button
      type="button"
      onClick={() => {
        const next = nextTheme(theme);
        setTheme(next);
        setThemeState(next);
      }}
      // The label states the CURRENT mode; the title says what the click does, so the
      // control is understandable without pressing it.
      aria-label={LABEL[theme]}
      title={`${LABEL[theme]} — switch to ${nextTheme(theme)}`}
      // A 44×44 hit frame on the button itself, in every theme state.
      className="flex size-11 min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-xl border border-border bg-card text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
    >
      <Icon className="size-[18px]" aria-hidden />
    </button>
  );
}
