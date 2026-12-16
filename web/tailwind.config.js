/** @type {import('tailwindcss').Config} */
export default {
  darkMode: "class",
  content: ["./index.html", "./src/**/*.{ts,tsx}", "../shared/src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        border: "hsl(var(--border))",
        input: "hsl(var(--input))",
        ring: "hsl(var(--ring))",
        background: "hsl(var(--background))",
        foreground: "hsl(var(--foreground))",
        primary: {
          DEFAULT: "hsl(var(--primary))",
          foreground: "hsl(var(--primary-foreground))",
        },
        secondary: {
          DEFAULT: "hsl(var(--secondary))",
          foreground: "hsl(var(--secondary-foreground))",
        },
        destructive: {
          DEFAULT: "hsl(var(--destructive))",
          foreground: "hsl(var(--destructive-foreground))",
        },
        muted: {
          DEFAULT: "hsl(var(--muted))",
          foreground: "hsl(var(--muted-foreground))",
        },
        accent: {
          DEFAULT: "hsl(var(--accent))",
          foreground: "hsl(var(--accent-foreground))",
        },
        card: {
          DEFAULT: "hsl(var(--card))",
          foreground: "hsl(var(--card-foreground))",
        },
        success: {
          DEFAULT: "hsl(var(--success))",
          foreground: "hsl(var(--success-foreground))",
        },
        popover: {
          DEFAULT: "hsl(var(--popover))",
          foreground: "hsl(var(--popover-foreground))",
        },
        // Sidebar surface — a warm paper tone sharing the page's undertone (see --sidebar).
        sidebar: "hsl(var(--sidebar))",
        // Tertiary label tone + the editorial accent set (each with a soft tint surface),
        // for category/status colour across cards, dots and sparklines. Mirrors the design
        // export's --ink-3 / --sage / --clay / --ochre / --plum / --steel(=slate).
        "ink-3": "hsl(var(--ink-3))",
        "teal-bright": "hsl(var(--teal-bright))",
        sage: { DEFAULT: "hsl(var(--sage))", tint: "hsl(var(--sage-tint))" },
        clay: { DEFAULT: "hsl(var(--clay))", tint: "hsl(var(--clay-tint))" },
        ochre: { DEFAULT: "hsl(var(--ochre))", tint: "hsl(var(--ochre-tint))" },
        plum: { DEFAULT: "hsl(var(--plum))", tint: "hsl(var(--plum-tint))" },
        steel: { DEFAULT: "hsl(var(--steel))", tint: "hsl(var(--steel-tint))" },
      },
      borderRadius: {
        lg: "var(--radius)",
        md: "calc(var(--radius) - 5px)",
        sm: "calc(var(--radius) - 8px)",
      },
      fontFamily: {
        sans: ["Hanken Grotesk", "ui-sans-serif", "system-ui", "sans-serif"],
        serif: ["Newsreader", "Georgia", "ui-serif", "serif"],
      },
      boxShadow: {
        // The design's soft layered card lift (themed via --shadow-card).
        card: "var(--shadow-card)",
      },
      keyframes: {
        "fade-in": { from: { opacity: "0" }, to: { opacity: "1" } },
        "slide-up": {
          from: { opacity: "0", transform: "translateY(6px)" },
          to: { opacity: "1", transform: "translateY(0)" },
        },
        // Horizontal fade+slide for the time-range selector's presets↔custom swap.
        "range-swap": {
          from: { opacity: "0", transform: "translateX(8px)" },
          to: { opacity: "1", transform: "translateX(0)" },
        },
      },
      animation: {
        "fade-in": "fade-in 0.2s ease-out",
        "slide-up": "slide-up 0.25s ease-out",
        "range-swap": "range-swap 0.2s ease-out",
      },
    },
  },
  plugins: [],
};
