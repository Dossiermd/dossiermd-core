import type { MetricType } from "./types";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { selectMeasurementRegistry } from "./measurementReference";
import { indexBounds, type BoundsByMetric } from "@/lib/measurementBounds";

/**
 * The per-metric plausibility bounds, fetched once and cached for the session.
 *
 * Kept out of `measurementBounds.ts` on purpose: that module is viewer-reachable, and
 * anything the offline archive viewer bundles must stay pure (no `lib/api`, no TanStack
 * Query) or the viewer build's module firewall fails — see web/CLAUDE.md. Same split as
 * `rollup.ts` (pure) vs `useMeasurementSeries.ts` (fetching).
 *
 * The values never change without a deploy, so this is effectively static: a long stale time
 * keeps every logging dialog from re-requesting them.
 */
export function useMeasurementBounds(): BoundsByMetric {
  const q = useQuery({
    queryKey: ["measurement-reference"],
    queryFn: () => api.getMeasurementReference(),
    staleTime: 24 * 60 * 60 * 1000,
    gcTime: 24 * 60 * 60 * 1000,
    // A failure here must never block logging — the server enforces the same bounds anyway,
    // so the client-side check is a courtesy, not the gate.
    retry: 1,
  });
  const {registry}=selectMeasurementRegistry(q.data);
  return indexBounds(Object.entries(registry).flatMap(([metric_type,d])=>d.bounds ? [{metric_type:metric_type as MetricType,unit:d.canonical_unit,...d.bounds}] : []));
}
