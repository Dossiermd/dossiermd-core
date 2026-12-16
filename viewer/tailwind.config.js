import web from "../web/tailwind.config.js";

/** @type {import('tailwindcss').Config} */
// The viewer renders the SAME components as the patient SPA, so it must resolve the SAME
// utilities: theme + plugins are re-used from web/tailwind.config.js (imported, not copied,
// so they can never drift). Only `content` differs — it also scans ../web/src and
// ../shared/src because the viewer bundles components straight out of both.
export default {
  darkMode: web.darkMode,
  content: [
    "./index.html",
    "./src/**/*.{ts,tsx}",
    "../web/src/**/*.{ts,tsx}",
    "../shared/src/**/*.{ts,tsx}",
  ],
  theme: web.theme,
  plugins: web.plugins,
};
