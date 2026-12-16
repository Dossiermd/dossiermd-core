import { MEASUREMENT_REGISTRY_V1, MEASUREMENT_REGISTRY_VERSION } from "./units";

/** Compare all fields, independently of JSON object key ordering. */
function same(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (a === null || b === null || typeof a !== "object" || typeof b !== "object") return false;
  if (Array.isArray(a) !== Array.isArray(b)) return false;
  const x = a as Record<string, unknown>;
  const y = b as Record<string, unknown>;
  const keys = Object.keys(x);
  return keys.length === Object.keys(y).length && keys.every(
    k => Object.prototype.hasOwnProperty.call(y, k) && same(x[k], y[k]),
  );
}

export function selectMeasurementRegistry(fetched: unknown) {
  const d = fetched as { registry_version?: unknown; metrics?: unknown } | undefined;
  const compatible = d?.registry_version === MEASUREMENT_REGISTRY_VERSION &&
    same(d.metrics, MEASUREMENT_REGISTRY_V1);
  return {
    registry: MEASUREMENT_REGISTRY_V1,
    source: compatible ? "server" as const : "bundled" as const,
    unsupportedVersion: d !== undefined && !compatible,
  };
}
