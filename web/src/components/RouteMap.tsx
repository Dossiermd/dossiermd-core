import { useQuery } from "@tanstack/react-query";
import { Mountain, Route as RouteIcon, TimerReset, Waypoints } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Spinner } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import type { RoutePoint, WorkoutSession } from "@/lib/types";
import {
  cumulativeDistances,
  elevationStats,
  formatDistance,
  formatDuration,
  sessionDurationSeconds,
  formatPace,
  movingTimeLabel,
  type RouteSplit,
  routeSplits,
} from "@/lib/workouts";

/**
 * GPS route rendering: the primary renderer is {@link BasemapRouteMap} — a REAL OpenStreetMap
 * basemap (Leaflet, lazy-loaded) with the decrypted polyline on top. The dependency-free
 * route-only SVG ({@link RouteMap}) remains as the zero-egress fallback (leaflet load
 * failure / archive offline viewer / tests). Twin math lives in `lib/workouts.ts` ↔ Android
 * `ui/ExerciseScreen.kt`.
 */

// Cap points fed to a renderer — a stride sample keeping first + last. Avoids drawing (and
// spreading) 100k-point tracks; the server caps the stored track at 100k, this caps the draw.
const MAX_RENDER_POINTS = 2000;
function sampleRoute(points: RoutePoint[]): RoutePoint[] {
  const pts = points.filter((p) => Number.isFinite(p.lat) && Number.isFinite(p.lng));
  if (pts.length <= MAX_RENDER_POINTS) return pts;
  const step = Math.ceil(pts.length / MAX_RENDER_POINTS);
  const out: RoutePoint[] = [];
  for (let i = 0; i < pts.length; i += step) out.push(pts[i]);
  if (out[out.length - 1] !== pts[pts.length - 1]) out.push(pts[pts.length - 1]);
  return out;
}

// Loop-based min/max (NEVER Math.min(...arr) — spreading a big array blows the call stack).
function extent(vals: number[]): [number, number] {
  let lo = Infinity;
  let hi = -Infinity;
  for (const v of vals) {
    if (!Number.isFinite(v)) continue;
    if (v < lo) lo = v;
    if (v > hi) hi = v;
  }
  return [lo, hi];
}

// Equirectangular projection into an SVG box, latitude-corrected + aspect-preserving + centred.
function project(points: RoutePoint[], w: number, h: number, pad: number) {
  const [minLat, maxLat] = extent(points.map((p) => p.lat));
  const [minLng, maxLng] = extent(points.map((p) => p.lng));
  const kx = Math.cos(((minLat + maxLat) / 2) * (Math.PI / 180)) || 1;
  const worldW = Math.max((maxLng - minLng) * kx, 1e-9);
  const worldH = Math.max(maxLat - minLat, 1e-9);
  const scale = Math.min((w - 2 * pad) / worldW, (h - 2 * pad) / worldH);
  const offX = (w - worldW * scale) / 2;
  const offY = (h - worldH * scale) / 2;
  return points.map((p) => ({
    x: offX + (p.lng - minLng) * kx * scale,
    y: offY + (maxLat - p.lat) * scale,
  }));
}

export function RouteMap({
  points,
  distanceM,
  className,
}: {
  points: RoutePoint[];
  distanceM?: number | null;
  className?: string;
}) {
  const W = 640;
  const H = 360;
  const path = useMemo(() => {
    const pts = sampleRoute(points);
    if (pts.length < 2) return null;
    const xy = project(pts, W, H, 16);
    const d = xy.map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(" ");
    return { d, start: xy[0], end: xy[xy.length - 1] };
  }, [points]);

  if (!path) {
    return (
      <div className="flex h-40 items-center justify-center rounded-xl border border-border bg-muted/40 text-sm text-muted-foreground">
        No route points to draw.
      </div>
    );
  }
  const label = `Route map — ${formatDistance(distanceM ?? null)}, ${points.length} GPS points`;
  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      className={className ?? "w-full rounded-xl border border-border bg-muted/30"}
      role="img"
      aria-label={label}
    >
      <path
        d={path.d}
        fill="none"
        stroke="hsl(var(--primary))"
        strokeWidth={3}
        strokeLinejoin="round"
        strokeLinecap="round"
        opacity={0.9}
      />
      <circle cx={path.start.x} cy={path.start.y} r={6} className="fill-sage" />
      <circle cx={path.end.x} cy={path.end.y} r={6} className="fill-clay" />
    </svg>
  );
}

/** Resolve a CSS token (an HSL triple like `173 42% 26%`) into a usable colour string. */
function tokenColor(name: string, fallback: string): string {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v ? `hsl(${v})` : fallback;
}

/**
 * Route map on a REAL basemap (product decision 2026-07-23): OpenStreetMap raster tiles via
 * Leaflet — free, no API key, attribution rendered in the map UI per the OSM policy. Leaflet
 * (+ its CSS) is lazy-imported so it stays out of the main bundle; if it can't load, this
 * falls back to the egress-free {@link RouteMap} SVG, which also remains the renderer inside
 * the offline archive viewer. Note the deliberate trade-off: fetching tiles reveals the
 * route's approximate area to the tile server (the SVG never did) — accepted for the product
 * value of a real map; the decrypted coordinates themselves still never leave the client
 * except as tile x/y/z requests.
 */
export function BasemapRouteMap({
  points,
  distanceM,
}: {
  points: RoutePoint[];
  distanceM?: number | null;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(false);
  const pts = useMemo(() => sampleRoute(points), [points]);

  useEffect(() => {
    if (failed || pts.length < 2) return;
    let cancelled = false;
    let map: import("leaflet").Map | null = null;
    (async () => {
      try {
        const [{ default: L }] = await Promise.all([
          import("leaflet"),
          import("leaflet/dist/leaflet.css"),
        ]);
        if (cancelled || !ref.current) return;
        map = L.map(ref.current, { scrollWheelZoom: false });
        L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
          maxZoom: 19,
          attribution:
            '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
        }).addTo(map);
        const latlngs = pts.map((p) => [p.lat, p.lng] as [number, number]);
        const line = L.polyline(latlngs, {
          color: tokenColor("--primary", "#0d6f63"),
          weight: 4,
          opacity: 0.9,
        }).addTo(map);
        const dot = (ll: [number, number], token: string, fb: string) =>
          L.circleMarker(ll, {
            radius: 6,
            weight: 2,
            color: "#ffffff",
            fillColor: tokenColor(token, fb),
            fillOpacity: 1,
          }).addTo(map!);
        dot(latlngs[0], "--sage", "#6b8f4e");
        dot(latlngs[latlngs.length - 1], "--clay", "#c26d4f");
        map.fitBounds(line.getBounds(), { padding: [24, 24] });
      } catch {
        if (!cancelled) setFailed(true);
      }
    })();
    return () => {
      cancelled = true;
      map?.remove();
    };
  }, [pts, failed]);

  if (failed || pts.length < 2) return <RouteMap points={points} distanceM={distanceM} />;
  return (
    <div
      ref={ref}
      className="h-72 w-full overflow-hidden rounded-xl border border-border bg-muted/30"
      role="img"
      aria-label={`Route map — ${formatDistance(distanceM ?? null)}, ${points.length} GPS points`}
    />
  );
}

/** Elevation-over-distance area chart — dependency-free SVG, both axes labelled (convention). */
export function ElevationProfile({ points }: { points: RoutePoint[] }) {
  const data = useMemo(() => {
    // Downsample for the chart, and use loop-based min/max (no Math.min(...arr) spread).
    const sampled = sampleRoute(points);
    const dist = cumulativeDistances(sampled);
    const pts = sampled
      .map((p, i) => ({ d: dist[i], e: p.ele as number, has: p.ele != null }))
      .filter((p) => p.has && Number.isFinite(p.e));
    if (pts.length < 2) return null;
    const maxD = pts[pts.length - 1].d || 1;
    const [minE, maxE] = extent(pts.map((p) => p.e));
    const spanE = maxE - minE || 1;
    return { pts, maxD, minE, maxE, spanE };
  }, [points]);

  if (!data) return null;
  const W = 640;
  const H = 140;
  const padL = 40;
  const padB = 22;
  const padT = 8;
  const padR = 8;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const x = (d: number) => padL + (d / data.maxD) * plotW;
  const y = (e: number) => padT + (1 - (e - data.minE) / data.spanE) * plotH;
  const line = data.pts.map((p, i) => `${i === 0 ? "M" : "L"}${x(p.d).toFixed(1)} ${y(p.e).toFixed(1)}`).join(" ");
  const area = `${line} L${x(data.maxD).toFixed(1)} ${padT + plotH} L${padL} ${padT + plotH} Z`;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label={`Elevation profile — ${Math.round(data.minE)} to ${Math.round(data.maxE)} metres`}>
      <path d={area} className="fill-primary/15" />
      <path d={line} fill="none" stroke="var(--primary, #0d9488)" strokeWidth={2} />
      {/* axes */}
      <line x1={padL} y1={padT} x2={padL} y2={padT + plotH} className="stroke-border" />
      <line x1={padL} y1={padT + plotH} x2={W - padR} y2={padT + plotH} className="stroke-border" />
      <text x={padL - 6} y={y(data.maxE) + 3} textAnchor="end" className="fill-muted-foreground text-[10px]">
        {Math.round(data.maxE)}
      </text>
      <text x={padL - 6} y={y(data.minE) + 3} textAnchor="end" className="fill-muted-foreground text-[10px]">
        {Math.round(data.minE)}
      </text>
      <text x={padL - 30} y={padT + plotH / 2} textAnchor="middle" transform={`rotate(-90 ${padL - 30} ${padT + plotH / 2})`} className="fill-muted-foreground text-[10px]">
        Elevation (m)
      </text>
      <text x={padL + plotW / 2} y={H - 4} textAnchor="middle" className="fill-muted-foreground text-[10px]">
        Distance ({(data.maxD / 1000).toFixed(1)} km)
      </text>
    </svg>
  );
}

function Stat({ icon, label, value }: { icon: React.ReactNode; label: string; value: string }) {
  return (
    <div className="flex items-center gap-2">
      <span className="text-muted-foreground [&_svg]:size-4">{icon}</span>
      <div className="leading-tight">
        <p className="font-serif text-sm font-semibold tabular-nums">{value}</p>
        <p className="text-[11px] text-muted-foreground">{label}</p>
      </div>
    </div>
  );
}

/**
 * Per-kilometre splits. Two rules, both from real rides:
 *  - **Nothing to say → nothing rendered.** A track with no timestamps (a bare GPX with no
 *    `<time>`) yields `seconds: 0` on every split, so every pace/time cell would read "—".
 *    An all-em-dash table reads as broken rather than as absent; show the map and the
 *    elevation profile only.
 *  - **Capped, not endless.** A 131 km ride is 131 rows; they scroll inside a 320px box with
 *    a sticky header rather than pushing the charts and records below it off the page.
 */
export function SplitsTable({ splits }: { splits: RouteSplit[] }) {
  if (splits.length < 2 || !splits.some((s) => s.seconds > 0)) return null;
  return (
    <div
      className="max-h-80 overflow-y-auto rounded-lg border border-border"
      role="group"
      aria-label="Per-kilometre splits"
      tabIndex={0}
    >
      <table className="w-full text-sm">
        <thead className="sticky top-0 z-10 bg-muted text-xs text-muted-foreground">
          <tr>
            <th className="px-3 py-1.5 text-left font-medium">Km</th>
            <th className="px-3 py-1.5 text-right font-medium">Pace</th>
            <th className="px-3 py-1.5 text-right font-medium">Time</th>
          </tr>
        </thead>
        <tbody>
          {splits.map((s) => (
            <tr key={s.km} className="border-t border-border tabular-nums">
              <td className="px-3 py-1.5">{s.km}</td>
              <td className="px-3 py-1.5 text-right">{s.pace}</td>
              <td className="px-3 py-1.5 text-right">{formatDuration(s.seconds)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/**
 * The full route panel for a cardio session: lazy-fetches the track, then shows summary stats
 * (from the session's Tier-0 fields), the route map, the elevation profile, and per-km splits.
 */
export function RouteCard({ familyId, session }: { familyId: string; session: WorkoutSession }) {
  const route = useQuery({
    queryKey: ["workout-route", familyId, session.id],
    queryFn: () => api.getWorkoutRoute(familyId, session.id),
    enabled: !!session.has_route,
  });
  const points = route.data?.points ?? [];
  const splits = useMemo(() => routeSplits(points), [points]);
  const ele = useMemo(() => elevationStats(points), [points]);

  const knownMoving = (session.moving_seconds != null && Number.isFinite(session.moving_seconds) && session.moving_seconds >= 0)
    || movingTimeLabel(session.source, session.duration_min) === "Moving";
  const movingLabel = knownMoving ? movingTimeLabel(session.source, session.duration_min) : "Duration";
  const moving = sessionDurationSeconds(session);
  const dist = session.total_distance_m ?? null;
  const avgPace = dist && moving > 0 ? formatPace(dist, moving) : "—";

  if (!session.has_route) return null;
  return (
    <div className="mt-3 space-y-3 rounded-xl border border-border bg-card p-3">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Stat icon={<RouteIcon />} label="Distance" value={formatDistance(dist)} />
        <Stat
          icon={<TimerReset />}
          label={movingLabel}
          value={moving === 0 && knownMoving ? "0s" : formatDuration(moving)}
        />
        <Stat icon={<Waypoints />} label="Avg pace" value={avgPace} />
        <Stat
          icon={<Mountain />}
          label="Elevation ↑"
          value={session.elevation_gain_m != null ? `${Math.round(session.elevation_gain_m)} m` : "—"}
        />
      </div>
      {route.isLoading ? (
        <div className="flex h-40 items-center justify-center">
          <Spinner className="size-5" />
        </div>
      ) : (
        <>
          <BasemapRouteMap points={points} distanceM={dist} />
          <ElevationProfile points={points} />
          {(session.break_count ?? 0) > 0 && (
            <p className="text-xs text-muted-foreground">
              {session.break_count} break{session.break_count === 1 ? "" : "s"} · elevation gain{" "}
              {ele.gain} m / loss {ele.loss} m
            </p>
          )}
          <SplitsTable splits={splits} />
        </>
      )}
    </div>
  );
}
