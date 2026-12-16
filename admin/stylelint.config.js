// Stylelint for the operator console. Same stance as the patient web SPA
// (web/stylelint.config.js): the only hand-written CSS is src/index.css (theme tokens
// shared with web); lint for broken CSS, not formatting. Kept as a sibling config rather
// than a shared file because admin is a separate npm project with its own node_modules.
export default {
  extends: ["stylelint-config-standard", "stylelint-config-tailwindcss"],
  rules: {
    "rule-empty-line-before": null,
    "at-rule-empty-line-before": null,
    "comment-empty-line-before": null,
    "custom-property-empty-line-before": null,
    "declaration-empty-line-before": null,
    "color-function-notation": null,
    "alpha-value-notation": null,
    "property-no-vendor-prefix": null,
    "selector-class-pattern": null,
    "no-descending-specificity": null,
    "at-rule-prelude-no-invalid": [true, { ignoreAtRules: ["apply"] }],
  },
};
