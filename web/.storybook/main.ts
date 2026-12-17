import { relative } from "node:path";
import { fileURLToPath, URL } from "node:url";
import type { StorybookConfig } from "@storybook/react-vite";
import { clientExtensionRoot } from "../../shared/scripts/clientExtension.mjs";

const extensionRoot = clientExtensionRoot();

// Storybook for the patient web SPA. It renders our shared UI primitives (components/ui/*)
// and shared components in isolation, with the real Tailwind theme (preview.tsx imports
// src/index.css) so light/dark/high-contrast all render true-to-app. The a11y addon runs
// axe on every story — the same accessibility bar CLAUDE.md makes binding.
const config: StorybookConfig = {
  // The extension's stories sit beside its pages, when DM_CLIENT_EXTENSION names one.
  stories: [
    "../src/**/*.stories.@(ts|tsx)",
    ...(extensionRoot
      ? [`${relative(fileURLToPath(new URL(".", import.meta.url)), extensionRoot)}/web/**/*.stories.@(ts|tsx)`]
      : []),
  ],
  addons: ["@storybook/addon-a11y"],
  framework: { name: "@storybook/react-vite", options: {} },
  core: { disableTelemetry: true },
  // The framework picks up the app's vite.config.ts by default, which carries things that
  // are wrong for Storybook: (1) the `mm-csp-meta` plugin injects a `script-src 'self'`
  // CSP into the built HTML, which would break the static Storybook bundle; (2) the
  // third-party licence notice is for the shipped app, and Storybook's own packages publish
  // no licence file, so it would refuse this never-shipped bundle; (3) the heavy
  // Cornerstone3D optimizeDeps (DICOM viewer) that no story needs. Strip them here, and
  // re-assert the `@` alias so component imports resolve.
  async viteFinal(vite) {
    const appOnly = new Set(["mm-csp-meta", "dmd-third-party-licences"]);
    vite.plugins = (vite.plugins ?? []).filter(
      (p) => !p || typeof p !== "object" || !appOnly.has((p as { name?: string }).name ?? ""),
    );
    vite.resolve = {
      ...(vite.resolve ?? {}),
      alias: {
        ...((vite.resolve?.alias as Record<string, string> | undefined) ?? {}),
        "@": fileURLToPath(new URL("../src", import.meta.url)),
      },
    };
    vite.optimizeDeps = { ...(vite.optimizeDeps ?? {}), exclude: [], include: [] };
    return vite;
  },
};

export default config;
