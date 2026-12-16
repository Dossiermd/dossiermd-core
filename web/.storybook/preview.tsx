import type { Decorator, Preview } from "@storybook/react";
import { useEffect } from "react";
// The real app stylesheet — Tailwind base/components/utilities + the light/dark/
// high-contrast CSS-variable palette. Importing it here makes every story render on
// the true product surface instead of a bare white page.
import "../src/index.css";

// Mirror the app's theming: it toggles `.dark` and `.high-contrast` on <html>. The
// toolbar switcher lets a reviewer flip a component through all four combinations —
// the same surfaces the WCAG-contrast build check guards.
const withTheme: Decorator = (Story, context) => {
  const theme = String(context.globals.theme ?? "light");
  useEffect(() => {
    const root = document.documentElement;
    root.classList.toggle("dark", theme.startsWith("dark"));
    root.classList.toggle("high-contrast", theme.endsWith("hc"));
    document.body.style.background = "hsl(var(--background))";
    document.body.style.color = "hsl(var(--foreground))";
  }, [theme]);
  return <Story />;
};

const preview: Preview = {
  globalTypes: {
    theme: {
      description: "App theme",
      defaultValue: "light",
      toolbar: {
        title: "Theme",
        icon: "paintbrush",
        items: [
          { value: "light", title: "Light" },
          { value: "dark", title: "Dark" },
          { value: "light-hc", title: "Light · high-contrast" },
          { value: "dark-hc", title: "Dark · high-contrast" },
        ],
        dynamicTitle: true,
      },
    },
  },
  parameters: {
    controls: { matchers: { color: /(background|color)$/i, date: /Date$/i } },
    // axe-core runs on every story via @storybook/addon-a11y — the a11y bar CLAUDE.md
    // makes binding (accessible names, contrast, roles) is checked here, not just by eye.
    a11y: { context: "#storybook-root" },
    layout: "centered",
  },
  decorators: [withTheme],
};

export default preview;
