import { AlertTriangle, Bot, Database, Gauge, KeyRound, Layers, Server, Timer } from "lucide-react";
import type { ReactNode } from "react";
import { PageHeader } from "@/components/AdminShell";
import { LineChart } from "@/components/LineChart";
import { RecentErrors } from "@/components/RecentErrors";
import { Badge, Button, Card, EmptyState, Spinner } from "@/components/ui";
import { api, type AdminApiUsage, type GrowthOut, type HistoryPoint, type PoolStat } from "@/lib/api";
import { formatBytes } from "@/lib/format";
import { useLoad } from "@/lib/useLoad";
import { usePresencePoll } from "@/lib/usePresencePoll";

const REFRESH_MS = 10_000;

function num(n: number, digits = 0): string {
  return n.toLocaleString(undefined, { maximumFractionDigits: digits });
}

/** A small labelled stat tile (mirrors the dashboard, with an optional tone for alerts). */
function Stat({
  icon,
  label,
  value,
  sub,
  tone,
}: {
  icon: ReactNode;
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  tone?: "ok" | "warn" | "bad";
}) {
  const ring =
    tone === "bad"
      ? "bg-destructive/10 text-destructive"
      : tone === "warn"
        ? "bg-amber-500/15 text-amber-800 dark:text-amber-300"
        : "bg-primary/10 text-primary";
  return (
    <Card className="flex items-center gap-4">
      <div className={`flex size-11 shrink-0 items-center justify-center rounded-lg ${ring}`}>
        {icon}
      </div>
      <div className="min-w-0">
        <div className="truncate text-2xl font-bold">{value}</div>
        <div className="text-sm text-muted-foreground">{label}</div>
        {sub && <div className="text-xs text-muted-foreground">{sub}</div>}
      </div>
    </Card>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="mt-8">
      <h2 className="mb-3 text-lg font-semibold">{title}</h2>
      {children}
    </div>
  );
}

function Bars({ data }: { data: { date: string; count: number }[] }) {
  if (data.length === 0)
    return <div className="py-6 text-center text-sm text-muted-foreground">No data.</div>;
  const max = Math.max(...data.map((d) => d.count), 1);
  return (
    <div className="flex h-24 items-end gap-0.5" aria-hidden>
      {data.map((d) => (
        <div
          key={d.date}
          title={`${d.date}: ${d.count}`}
          className="flex-1 rounded-t bg-primary/70"
          style={{ height: `${Math.max(2, (d.count / max) * 100)}%` }}
        />
      ))}
    </div>
  );
}

function PoolBar({ pool, label }: { pool: PoolStat; label: string }) {
  const pct = pool.capacity ? Math.round((pool.in_use / pool.capacity) * 100) : 0;
  const tone = pct >= 90 ? "bg-destructive" : pct >= 70 ? "bg-amber-500" : "bg-primary";
  return (
    <div>
      <div className="mb-1 flex justify-between text-sm">
        <span className="text-muted-foreground">{label}</span>
        <span className="font-medium">
          {pool.in_use} / {pool.capacity} ({pct}%)
        </span>
      </div>
      <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
        <div className={`h-full ${tone}`} style={{ width: `${Math.min(100, pct)}%` }} />
      </div>
    </div>
  );
}

function fmtAge(s: number): string {
  if (s < 90) return `${Math.round(s)}s`;
  if (s < 5400) return `${Math.round(s / 60)}m`;
  return `${(s / 3600).toFixed(1)}h`;
}

/** Background-queue health. The ARQ queue includes briefly-deferred jobs, so a small transient
 *  depth is normal; a growing one means the worker is falling behind (heuristic thresholds). */
function queueTone(n: number): "ok" | "warn" | "bad" {
  return n >= 500 ? "bad" : n >= 50 ? "warn" : "ok";
}

function timeLabel(iso: string): string {
  const d = new Date(iso);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

export function ObservabilityPage() {
  const live = useLoad(() => api.observability());
  const hist = useLoad(() => api.observabilityHistory(24));
  const growth = useLoad<GrowthOut>(() => api.observabilityGrowth(30));
  const apiUse = useLoad<AdminApiUsage>(() => api.apiUsage(30));

  // Auto-refresh the live + history views on an interval, only while someone is there: a poll
  // can refresh the session, and an unattended tab must still reach the idle sign-out.
  usePresencePoll(() => {
    live.reload();
    hist.reload();
  }, REFRESH_MS);

  const d = live.data;

  return (
    <>
      <PageHeader
        title="Observability"
        subtitle="Live metrics, database health, and history across the API + worker. Auto-refreshes every 10s."
        action={
          <Button variant="outline" onClick={() => { live.reload(); hist.reload(); growth.reload(); apiUse.reload(); }}>
            Refresh
          </Button>
        }
      />
      {live.loading && !d && <Spinner />}
      {live.error && <EmptyState title="Couldn't load metrics" hint={live.error} />}
      {d && (
        <>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Stat
              icon={<Server className="size-5" />}
              label="API requests"
              value={num(d.http.requests_total)}
              sub={`uptime ${fmtAge(d.uptime_s)}`}
            />
            <Stat
              icon={<AlertTriangle className="size-5" />}
              label="5xx error rate"
              tone={d.http.err_5xx > 0 ? "bad" : "ok"}
              value={`${(d.http.requests_total ? (d.http.err_5xx / d.http.requests_total) * 100 : 0).toFixed(2)}%`}
              sub={`${num(d.http.err_5xx)} total`}
            />
            <Stat
              icon={<Timer className="size-5" />}
              label="Latency p95 / p99"
              value={`${num(d.http.p95_ms, 0)}ms`}
              sub={`p99 ${num(d.http.p99_ms, 0)}ms · avg ${num(d.http.avg_ms, 0)}ms`}
            />
            <Stat
              icon={<Bot className="size-5" />}
              label="Assistant fallback rate"
              tone={d.assistant.fallback_rate > 0.5 ? "bad" : d.assistant.fallback_rate > 0 ? "warn" : "ok"}
              value={`${(d.assistant.fallback_rate * 100).toFixed(0)}%`}
              sub={`${num(d.assistant.fallback_total)}/${num(d.assistant.chat_total)} chats degraded`}
            />
          </div>

          <Section title="Recent errors">
            <RecentErrors errors={d.recent_errors} />
          </Section>

          <Section title="Connection pools">
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <Card>
                <PoolBar pool={d.api_pool} label="API pool" />
              </Card>
              <Card>
                {d.worker_pool ? (
                  <>
                    <PoolBar pool={d.worker_pool} label="Worker pool" />
                    <div className="mt-2 text-xs text-muted-foreground">
                      worker snapshot {d.worker_age_s != null ? `${fmtAge(d.worker_age_s)} ago` : "—"}
                      {d.worker_age_s != null && d.worker_age_s > 180 && (
                        <Badge tone="destructive"> stale — worker may be down</Badge>
                      )}
                    </div>
                  </>
                ) : (
                  <div className="text-sm text-muted-foreground">
                    No worker snapshot yet (the worker writes one each minute).
                  </div>
                )}
              </Card>
            </div>
          </Section>

          <Section title="Database health">
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <Card>
                <div className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
                  <Metric label="Connections" value={num(d.db.connections ?? 0)} />
                  <Metric
                    label="Idle in txn"
                    value={num(d.db.idle_in_transaction ?? 0)}
                    tone={(d.db.idle_in_transaction ?? 0) > 0 ? "warn" : undefined}
                  />
                  <Metric
                    label="Waiting on locks"
                    value={num(d.db.waiting_locks ?? 0)}
                    tone={(d.db.waiting_locks ?? 0) > 0 ? "bad" : undefined}
                  />
                  <Metric
                    label="Longest txn"
                    value={`${num(d.db.longest_xact_s ?? 0, 0)}s`}
                    tone={
                      (d.db.longest_xact_s ?? 0) > 300
                        ? "bad"
                        : (d.db.longest_xact_s ?? 0) > 60
                          ? "warn"
                          : undefined
                    }
                  />
                  <Metric
                    label="Cache hit"
                    value={`${((d.db.cache_hit_ratio ?? 1) * 100).toFixed(1)}%`}
                    tone={(d.db.cache_hit_ratio ?? 1) < 0.99 ? "warn" : undefined}
                  />
                  <Metric label="DB size" value={formatBytes(d.db.db_size_bytes ?? 0)} />
                  <Metric
                    label="XID age"
                    value={num(d.db.xid_age ?? 0)}
                    // Wraparound danger ~2.1B; warn early, alarm as autovacuum-to-prevent-wraparound nears.
                    tone={(d.db.xid_age ?? 0) > 15e8 ? "bad" : (d.db.xid_age ?? 0) > 1e9 ? "warn" : undefined}
                  />
                  <Metric label="MXID age" value={num(d.db.mxid_age ?? 0)} />
                </div>
                {d.db.connections_by_state && (
                  <div className="mt-3 flex flex-wrap gap-1.5">
                    {Object.entries(d.db.connections_by_state).map(([s, n]) => (
                      <Badge key={s} tone="muted">
                        {s}: {n}
                      </Badge>
                    ))}
                  </div>
                )}
              </Card>
              <Card>
                <div className="mb-2 text-sm font-medium">Largest tables</div>
                <table className="w-full text-sm">
                  <tbody>
                    {(d.db.top_tables ?? []).map((t) => (
                      <tr key={t.name} className="border-b border-border last:border-0">
                        <td className="py-1 font-mono text-xs">{t.name}</td>
                        <td className="py-1 text-right text-muted-foreground">{num(t.rows)} rows</td>
                        <td className="py-1 text-right font-medium">{formatBytes(t.bytes)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </Card>
            </div>
          </Section>

          <Section title="Slowest routes (by p95)">
            <Card>
              <table className="w-full text-sm">
                <thead className="border-b border-border text-left text-xs text-muted-foreground">
                  <tr>
                    <th className="py-1.5 font-medium">Route</th>
                    <th className="py-1.5 text-right font-medium">Count</th>
                    <th className="py-1.5 text-right font-medium">avg</th>
                    <th className="py-1.5 text-right font-medium">p95</th>
                    <th className="py-1.5 text-right font-medium">max</th>
                  </tr>
                </thead>
                <tbody>
                  {d.http.top_routes.map((r) => (
                    <tr key={r.route} className="border-b border-border last:border-0">
                      <td className="py-1.5 font-mono text-xs">{r.route}</td>
                      <td className="py-1.5 text-right text-muted-foreground">{num(r.count)}</td>
                      <td className="py-1.5 text-right">{num(r.avg_ms, 0)}ms</td>
                      <td className="py-1.5 text-right font-medium">{num(r.p95_ms, 0)}ms</td>
                      <td className="py-1.5 text-right text-muted-foreground">{num(r.max_ms, 0)}ms</td>
                    </tr>
                  ))}
                  {d.http.top_routes.length === 0 && (
                    <tr>
                      <td colSpan={5} className="py-3 text-center text-muted-foreground">
                        No traffic recorded yet.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </Card>
          </Section>

          <Section title="Background queue & Redis">
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <Stat
                icon={<Layers className="size-5" />}
                label="Queue depth"
                tone={queueTone(d.redis.queue_depth)}
                value={d.redis.reachable ? num(d.redis.queue_depth) : "—"}
                sub={
                  d.redis.reachable
                    ? "pending background jobs"
                    : "Redis unreachable — worker can't run"
                }
              />
              <Stat
                icon={<Database className="size-5" />}
                label="Redis memory"
                value={d.redis.reachable ? formatBytes(d.redis.used_memory_bytes) : "—"}
                sub={
                  d.redis.reachable
                    ? `peak ${formatBytes(d.redis.used_memory_peak_bytes)}`
                    : undefined
                }
              />
              <Stat
                icon={<Server className="size-5" />}
                label="Redis clients"
                value={d.redis.reachable ? num(d.redis.connected_clients) : "—"}
              />
              <Stat
                icon={<Timer className="size-5" />}
                label="Worker snapshot"
                tone={d.worker_age_s != null && d.worker_age_s > 180 ? "bad" : "ok"}
                value={d.worker_age_s != null ? `${fmtAge(d.worker_age_s)} ago` : "—"}
                sub={d.worker_age_s != null && d.worker_age_s > 180 ? "stale — worker may be down" : "written each minute"}
              />
            </div>
          </Section>

          <Section title="Worker jobs">
            <Card>
              <div className="mb-3 flex flex-wrap gap-4 text-sm">
                <span>
                  <span className="font-bold">{num(d.jobs.total)}</span> runs
                </span>
                <span className={d.jobs.failed > 0 ? "text-destructive" : ""}>
                  <span className="font-bold">{num(d.jobs.failed)}</span> failed
                </span>
              </div>
              <table className="w-full text-sm">
                <tbody>
                  {Object.entries(d.jobs.by_name).map(([name, n]) => {
                    const failed = d.jobs.failed_by_name[name] ?? 0;
                    return (
                      <tr key={name} className="border-b border-border last:border-0">
                        <td className="py-1 font-mono text-xs">{name}</td>
                        <td className="py-1 text-right text-muted-foreground">{num(n)} runs</td>
                        <td
                          className={`py-1 text-right ${failed > 0 ? "font-medium text-destructive" : "text-muted-foreground"}`}
                        >
                          {failed > 0 ? `${num(failed)} failed` : "—"}
                        </td>
                        <td className="py-1 text-right font-medium">
                          {d.jobs.durations_ms[name] != null ? `${num(d.jobs.durations_ms[name], 0)}ms p95` : "—"}
                        </td>
                      </tr>
                    );
                  })}
                  {Object.keys(d.jobs.by_name).length === 0 && (
                    <tr>
                      <td className="py-3 text-center text-muted-foreground">No jobs run yet.</td>
                    </tr>
                  )}
                </tbody>
              </table>
            </Card>
          </Section>

          <HistorySection points={hist.data ?? []} />

          <Section title="Growth (new per day)">
            {growth.data ? (
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {Object.entries(growth.data.series).map(([key, series]) => (
                  <Card key={key}>
                    <div className="mb-2 flex items-center justify-between">
                      <span className="text-sm font-medium capitalize">{key}</span>
                      <span className="text-xs text-muted-foreground">
                        {num(series.reduce((a, b) => a + b.count, 0))} in {growth.data!.days}d
                      </span>
                    </div>
                    <Bars data={series} />
                  </Card>
                ))}
              </div>
            ) : (
              <Spinner />
            )}
          </Section>

          <Section title="Public developer API (last 30 days)">
            {apiUse.data ? (
              apiUse.data.active_tokens === 0 && apiUse.data.points.length === 0 ? (
                <Card>
                  <div className="text-sm text-muted-foreground">
                    No API keys minted yet. Usage appears here once users create keys
                    (Settings → Advanced → Developer on the web, or Settings → Advanced → API keys
                    on Android or iOS) and their tokens make requests.
                  </div>
                </Card>
              ) : (
                <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
                  <Stat
                    icon={<KeyRound className="size-5" />}
                    label="Active API keys"
                    value={num(apiUse.data.active_tokens)}
                    sub={`${num(apiUse.data.points.reduce((n, p) => n + p.requests, 0))} requests · ${num(
                      apiUse.data.points.reduce((n, p) => n + p.errors, 0),
                    )} errors`}
                  />
                  <Card className="lg:col-span-2">
                    <ChartTitle title="Requests / day (all tokens; rolled up nightly)" />
                    <LineChart
                      values={apiUse.data.points.map((p) => p.requests)}
                      labels={apiUse.data.points.map((p) => p.day.slice(5))}
                      unit="req"
                      xLabel="Time"
                      yLabel="Requests"
                    />
                  </Card>
                </div>
              )
            ) : (
              <Spinner />
            )}
          </Section>
        </>
      )}
    </>
  );
}

function Metric({ label, value, tone }: { label: string; value: ReactNode; tone?: "warn" | "bad" }) {
  const cls = tone === "bad" ? "text-destructive" : tone === "warn" ? "text-amber-800 dark:text-amber-300" : "";
  return (
    <div className="flex items-center justify-between">
      <span className="text-muted-foreground">{label}</span>
      <span className={`font-medium ${cls}`}>{value}</span>
    </div>
  );
}

/** History charts derived from the persisted snapshots (API role; cumulative counters
 *  diffed into per-interval rates). */
function HistorySection({ points }: { points: HistoryPoint[] }) {
  const apiPts = points.filter((p) => p.role === "api");
  const labels = apiPts.map((p) => timeLabel(p.captured_at));

  // Request + error rate = delta of cumulative counters between consecutive snapshots.
  const reqRate: number[] = [];
  const errRate: number[] = [];
  for (let i = 1; i < apiPts.length; i++) {
    reqRate.push(Math.max(0, apiPts[i].requests_total - apiPts[i - 1].requests_total));
    errRate.push(Math.max(0, apiPts[i].errors_total - apiPts[i - 1].errors_total));
  }
  const p95 = apiPts.map((p) => p.req_p95_ms);
  const poolPct = apiPts.map((p) => (p.pool_capacity ? (p.pool_in_use / p.pool_capacity) * 100 : 0));
  const conns = apiPts.map((p) => p.connections);
  const queue = apiPts.map((p) => p.queue_depth);
  const hasQueue = queue.some((q) => q > 0);

  if (apiPts.length < 2) {
    return (
      <Section title="History (last 24h)">
        <Card>
          <p className="py-6 text-center text-sm text-muted-foreground">
            Collecting snapshots — charts appear once a few minutes of history exist.
          </p>
        </Card>
      </Section>
    );
  }

  return (
    <Section title="History (last 24h)">
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card>
          <ChartTitle title="Requests / interval" />
          <LineChart values={reqRate} labels={labels.slice(1)} unit="req" xLabel="Time" yLabel="Requests" />
        </Card>
        <Card>
          <ChartTitle title="5xx / interval" />
          <LineChart values={errRate} labels={labels.slice(1)} unit="err" xLabel="Time" yLabel="5xx errors" />
        </Card>
        <Card>
          <ChartTitle title="Latency p95 (ms)" />
          <LineChart values={p95} labels={labels} unit="ms" xLabel="Time" yLabel="Latency (ms)" />
        </Card>
        <Card>
          <ChartTitle title="API pool usage (%)" />
          <LineChart values={poolPct} labels={labels} unit="%" xLabel="Time" yLabel="Pool usage (%)" />
        </Card>
        <Card>
          <ChartTitle title="DB connections" />
          <LineChart values={conns} labels={labels} unit="conns" xLabel="Time" yLabel="Connections" />
        </Card>
        {hasQueue && (
          <Card>
            <ChartTitle title="Queue depth (backlog)" />
            <LineChart values={queue} labels={labels} unit="jobs" xLabel="Time" yLabel="Jobs" />
          </Card>
        )}
      </div>
    </Section>
  );
}

function ChartTitle({ title }: { title: string }) {
  return (
    <div className="mb-1 flex items-center gap-2 text-sm font-medium">
      <Gauge className="size-3.5 text-muted-foreground" /> {title}
    </div>
  );
}
