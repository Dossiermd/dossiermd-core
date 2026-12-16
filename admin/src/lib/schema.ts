import type { components } from "@/lib/api.gen";

/**
 * Server DTO types, GENERATED from the OpenAPI contract (`openapi.json`) into
 * `api.gen.ts` — the single source of truth shared with the patient web SPA.
 *
 * Regenerate with `npm run gen:api` (or copy web/src/lib/api.gen.ts) after any
 * backend schema change. See CLAUDE.md → "Cross-platform contract".
 */
export type Schemas = components["schemas"];
