/** Strict archive-only decoder. The schema is generated from PortableExplanationEnvelopeV1;
 * pytest pins it to that model. No network, schema fetching, or public API dependency. */
import schema from "./portableExplanation.schema.json";
import type { PortableExplanationRow } from "./datasets";
import { recordComparisonMatches } from "@/lib/recordComparison";

type Node = { $ref?: string; anyOf?: Node[]; const?: unknown; enum?: unknown[];
  type?: string; required?: string[]; properties?: Record<string, Node>;
  additionalProperties?: boolean | Node; items?: Node; minItems?: number; maxItems?: number;
  minLength?: number; maxLength?: number; minimum?: number; maximum?: number;
  maxProperties?: number; pattern?: string; format?: string };
const definitions = schema.$defs as Record<string, Node>;
const object = (v: unknown): v is Record<string, unknown> => v !== null && typeof v === "object" && !Array.isArray(v);
function matches(v: unknown, s: Node, depth = 0): boolean {
  if (depth > 24) return false;
  if (s.$ref) return matches(v, definitions[s.$ref.substring(s.$ref.lastIndexOf("/") + 1)], depth + 1);
  if (s.anyOf) return s.anyOf.some(n => matches(v, n, depth + 1));
  if ("const" in s && v !== s.const) return false;
  if (s.enum && !s.enum.includes(v)) return false;
  if (s.type === "null") return v === null;
  if (s.type === "boolean") return typeof v === "boolean";
  if (s.type === "string") {
    // Pydantic/Python string limits count Unicode code points, not UTF-16 units.
    if (typeof v !== "string") return false;
    const length = [...v].length;
    if (length < (s.minLength ?? 0) || length > (s.maxLength ?? Infinity)) return false;
    // Semgrep: patterns come from the bundled schema, never from the archive.
    // nosemgrep: detect-non-literal-regexp
    if (s.pattern && !new RegExp(s.pattern).test(v)) return false;
    if (s.format === "uuid" && !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(v)) return false;
    if ((s.format === "date" || s.format === "date-time") && !Number.isFinite(Date.parse(v))) return false;
  } else if (s.type === "number" || s.type === "integer") {
    if (typeof v !== "number" || !Number.isFinite(v) || (s.type === "integer" && !Number.isInteger(v))) return false;
    if (v < (s.minimum ?? -Infinity) || v > (s.maximum ?? Infinity)) return false;
  } else if (s.type === "array") {
    if (!Array.isArray(v) || v.length < (s.minItems ?? 0) || v.length > (s.maxItems ?? Infinity)) return false;
    return v.every(item => matches(item, s.items ?? {}, depth + 1));
  } else if (s.type === "object") {
    if (!object(v) || Object.keys(v).length > (s.maxProperties ?? Infinity)) return false;
    if (s.required?.some(key => !(key in v))) return false;
    return Object.entries(v).every(([key, value]) => {
      const property = s.properties?.[key];
      if (property) return matches(value, property, depth + 1);
      return s.additionalProperties !== false && (typeof s.additionalProperties !== "object" || matches(value, s.additionalProperties, depth + 1));
    });
  }
  return true;
}
const unsafe = /[a-z][a-z0-9+.-]*:\/\/|mailto:|javascript:|www\.|<[^>]+>|\[[^\]]*\]\([^)]*\)/i;
export function decodeExplanation(value: unknown): PortableExplanationRow | null {
  try {
    if (new TextEncoder().encode(JSON.stringify(value)).length > 512_000 || !matches(value, schema as Node)) return null;
    const row = value as PortableExplanationRow;
    const result = row.result;
    if (row.request.portable_origin != null) return null;
    const refs = [row.request.request.source, ...(row.request.request.related_sources ?? [])];
    const key = (r: { kind: string; id: string }) => `${r.kind}:${r.id}`;
    if (new Set(refs.map(key)).size !== refs.length || row.links.length !== refs.length || row.request.revisions.length !== refs.length || row.origin.sources.length !== refs.length) return null;
    if (row.links.some((l, i) => l.ordinal !== i || key(l.source) !== key(refs[i])) || row.request.revisions.some((r, i) => key(r.source) !== key(refs[i])) || row.origin.sources.some((l, i) => l.ordinal !== i)) return null;
    if (key(result.sources[0].source) !== key(refs[0]) || new Set(result.sources.map(s => key(s.source))).size !== result.sources.length) return null;
    const blocks = result.sources.flatMap(s => s.blocks);
    const ids = new Set(blocks.map(b => b.id));
    const accepted = row.request.selected_block_ids;
    if (new Set(accepted).size !== accepted.length) return null;
    const explicit = row.request.request.block_ids;
    if (explicit != null && (explicit.length !== ids.size || new Set(explicit).size !== explicit.length || explicit.some(id => !ids.has(id)))) return null;
    if (ids.size !== blocks.length || blocks.reduce((n, b) => n + [...b.text].length, 0) > 24_000 || ids.size !== row.request.selected_block_ids.length || row.request.selected_block_ids.some(id => !ids.has(id))) return null;
    if (result.sources.some(s => (s.coverage.scope === "selected_passages" && Object.keys(s.canonical).length > 0) || ("id" in s.canonical && s.canonical.id !== s.source.id) || ("member_id" in s.canonical && s.canonical.member_id !== row.member_id))) return null;
    if (result.sources.some(s => !s.blocks.length || s.family_id !== row.family_id || s.member_id !== row.member_id || !row.request.revisions.some(r => key(r.source) === key(s.source) && r.revision === s.revision) || s.blocks.some(b => key(b.source) !== key(s.source) || !b.id.startsWith(`${key(s.source)}/`)))) return null;
    if (row.disposition === "source_current_basic" && result.mode !== "basic") return null;
    if (row.disposition === "source_current_generation_identity_matched" && (result.mode !== "explanation" || !row.request.generation_identity || result.provenance?.generation_identity !== row.request.generation_identity)) return null;
    if (result.mode === "basic" && (result.statements.length || result.provenance)) return null;
    if (result.mode === "explanation" && !result.provenance) return null;
    if (["historical_retained", "generation_verification_unavailable"].includes(row.disposition) && !result.historical) return null;
    const limits = { summary: 3, uncertainty: 6, next_steps: 6, questions: 3, connections: 4 };
    if (Object.entries(limits).some(([section, limit]) => result.statements.filter(s => s.section === section).length > limit)) return null;
    if (new Set(result.references.map(r => r.id)).size !== result.references.length || new Set(result.terms.map(t => t.term.trim().toLowerCase())).size !== result.terms.length) return null;
    if ([...result.statements, ...result.terms].some(item => {
      const text = "text" in item ? item.text : item.term;
      return !text.trim() || unsafe.test(text) || new Set(item.evidence_ids).size !== item.evidence_ids.length || item.evidence_ids.some(id => !ids.has(id));
    })) return null;
    const blockSources = new Map(blocks.map(b => [b.id, key(b.source)]));
    if (result.statements.some(s => s.section === "connections" && new Set(s.evidence_ids.map(id => blockSources.get(id))).size < 2)) return null;
    if (result.terms.some(t => !result.references.some(r => r.id === t.reference_id))) return null;
    const comparisonRequested = row.request.request.comparison ?? false;
    if (comparisonRequested !== (result.comparison != null)) return null;
    if (result.comparison) {
      if (row.request.request.mode !== "basic" || (row.request.request.related_sources ?? []).length !== 1 || result.mode !== "basic" || result.sources.length !== 2 || result.comparison.method !== "literal_fields_v1" || !result.comparison.items.length) return null;
      const leftIds = new Set(result.sources[1].blocks.map(block => block.id));
      const rightIds = new Set(result.sources[0].blocks.map(block => block.id));
      if (result.comparison.items.some(item => {
        const all = [...item.left_evidence_ids, ...item.right_evidence_ids];
        const reason = item.reason ?? null;
        if (!all.length || new Set(all).size !== all.length) return true;
        if (item.left_evidence_ids.some(id => !leftIds.has(id)) || item.right_evidence_ids.some(id => !rightIds.has(id))) return true;
        if (item.status === "cannot_compare") return reason == null || reason === "text_only";
        return !item.left_evidence_ids.length || !item.right_evidence_ids.length || (reason !== null && reason !== "text_only");
      })) return null;
      if (!recordComparisonMatches(result.sources, result.comparison)) return null;
    }
    const saved = result.saved_question_indices ?? [];
    if (saved.length > 3 || new Set(saved).size !== saved.length || saved.some(index => !Number.isInteger(index) || index < 0 || index >= result.statements.length || result.statements[index].section !== "questions") || (saved.length > 0 && result.mode !== "explanation")) return null;
    return row;
  } catch { return null; }
}
