// Stylelint for the patient web SPA. Nearly all styling here is Tailwind utility classes
// in TSX; the only hand-written CSS is src/index.css (the light/dark/high-contrast design
// tokens + a handful of base rules). So Stylelint's job here is to catch *broken* CSS —
// invalid hex, duplicate properties, unknown units/properties, malformed at-rules — NOT to
// impose a formatting opinion on an intentionally dense, heavily-commented token file.
//
// We therefore disable the purely-cosmetic rules from stylelint-config-standard (empty-line
// spacing, legacy-vs-modern color notation) rather than auto-fixing, which would reformat the
// whole file for zero correctness gain (and against the surgical-changes rule). The bug-catching
// defaults stay on. stylelint-config-tailwindcss teaches it @tailwind/@apply/@layer/theme().
export default {
  extends: ["stylelint-config-standard", "stylelint-config-tailwindcss"],
  rules: {
    // Formatting opinions — off (see note above). We lint correctness, not layout.
    "rule-empty-line-before": null,
    "at-rule-empty-line-before": null,
    "comment-empty-line-before": null,
    "custom-property-empty-line-before": null,
    "declaration-empty-line-before": null,
    "color-function-notation": null, // legacy rgba() in the shadow tokens is fine
    "alpha-value-notation": null, // 0.04 reads clearer than 4% in a shadow token
    // Intentional in this codebase:
    "property-no-vendor-prefix": null, // -webkit-appearance is a deliberate cross-browser reset
    "selector-class-pattern": null, // Tailwind-style escaped utilities (.print\:hidden) are valid
    "no-descending-specificity": null, // Tailwind layer ordering makes this noisy, not useful
    // Stylelint 17.15 validates at-rule preludes; Tailwind's @apply takes utility classes it
    // can't parse. Every other at-rule keeps the check.
    "at-rule-prelude-no-invalid": [true, { ignoreAtRules: ["apply"] }],
  },
};
