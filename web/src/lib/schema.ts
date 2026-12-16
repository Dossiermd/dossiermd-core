import type { components } from "@/lib/api.gen";

/**
 * Server DTO types, GENERATED from the OpenAPI contract (`openapi.json`) into
 * `api.gen.ts` — the single source of truth for request/response shapes.
 *
 * Use these for new endpoints — e.g. `Schemas["WorkoutSessionOut"]` — instead of
 * hand-writing the shape. Regenerate with `npm run gen:api` after any backend schema
 * change (see CLAUDE.md → "Cross-platform contract & shared client logic").
 *
 * Note: some hand-written types in `types.ts` deliberately narrow the generated ones
 * (string-literal unions instead of `string`, optional ids for editor state). Those stay,
 * but MUST be reconciled against the regenerated `api.gen.ts` diff when the backend changes.
 */
export type Schemas = components["schemas"];
