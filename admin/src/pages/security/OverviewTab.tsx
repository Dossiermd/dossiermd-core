import type { ReactNode } from "react";
import { DataTable, type DataTableColumn } from "@/components/DataTable";
import { LineChart } from "@/components/LineChart";
import { Badge, Button, Card, Spinner } from "@/components/ui";
import { secopsApi } from "@/lib/secopsApi";
import {
  formatLocal,
  formatUtc,
  POSTURE_LABEL,
  POSTURE_TONE,
  refusalMessage,
  SENSOR_LABEL,
  SENSOR_TONE,
  SEVERITY_LABEL,
  SEVERITY_TONE,
  STATE_LABEL,
} from "@/lib/secopsLabels";
import type {
  SecopsAlertOut,
  SecopsPostureCheckOut,
  SecopsSensorOut,
  SecopsTrendPoint,
  Severity,
} from "@/lib/secopsTypes";
import { useLoad } from "@/lib/useLoad";

const HOURS = 24;
const SEVERITIES: Severity[] = ["critical", "high", "medium", "low"];
const TREND_SERIES: { key: Exclude<keyof SecopsTrendPoint, "bucket">; label: string }[] = [
  { key: "account", label: "Account" },
  { key: "data", label: "Data" },
  { key: "operator", label: "Operator" },
  { key: "platform", label: "Platform" },
];

export function Stamp({ iso }: { iso: string }) {
  return (
    <span className="whitespace-nowrap">
      {formatUtc(iso)}
      <span className="block text-xs text-muted-foreground">{formatLocal(iso)}</span>
    </span>
  );
}

export function LoadFailure({ what, error, onRetry }: { what: string; error: string; onRetry: () => void }) {
  // useLoad stringifies anything that isn't an ApiError, which adds this prefix.
  const reason = refusalMessage(new Error(error.replace(/^Error: /, "")));
  return (
    <Card>
      <div role="alert">
        <p className="font-medium">Couldn't load {what}.</p>
        <p className="mt-1 text-sm text-muted-foreground">{reason}</p>
        {error.includes("(503)") && (
          <p className="mt-1 text-sm text-muted-foreground">
            A 503 here means Redis isn't answering, or a wide read took longer than 5 seconds. Check Redis
            first; if it's up, try a shorter window. Until it's back, use python -m app.cli secops on the server.
          </p>
        )}
      </div>
      <Button variant="outline" className="mt-3" onClick={onRetry}>
        Retry
      </Button>
    </Card>
  );
}

export function Section({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section aria-label={title} className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-lg font-semibold">{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

const ATTENTION_COLUMNS: DataTableColumn<SecopsAlertOut>[] = [
  {
    key: "severity",
    header: "Severity",
    render: (alert) => <Badge tone={SEVERITY_TONE[alert.severity]}>{SEVERITY_LABEL[alert.severity]}</Badge>,
  },
  { key: "title", header: "Alert", render: (alert) => alert.title },
  { key: "entity", header: "Entity", render: (alert) => alert.entity_label },
  { key: "state", header: "State", render: (alert) => STATE_LABEL[alert.state] },
  { key: "occurrences", header: "Seen", align: "right", render: (alert) => alert.occurrences },
  { key: "last_seen", header: "Last seen", render: (alert) => <Stamp iso={alert.last_seen_at} /> },
];

const POSTURE_COLUMNS: DataTableColumn<SecopsPostureCheckOut>[] = [
  { key: "check", header: "Check", render: (check) => check.label },
  {
    key: "status",
    header: "Status",
    render: (check) => <Badge tone={POSTURE_TONE[check.status]}>{POSTURE_LABEL[check.status]}</Badge>,
  },
  { key: "detail", header: "Detail", render: (check) => check.detail },
];

function TrendChart({
  label,
  values,
  hours,
  labels,
}: {
  label: string;
  values: number[];
  hours: number;
  labels: string[];
}) {
  const total = values.reduce((sum, value) => sum + value, 0);
  return (
    <Card>
      <h3 className="mb-2 text-sm font-medium">{label}</h3>
      <LineChart
        values={values}
        labels={labels}
        xLabel="Hour (UTC)"
        yLabel="Signals"
        summary={`${label} signals per hour over the last ${hours} hours: ${total} in total, peak ${Math.max(...values)}.`}
      />
    </Card>
  );
}

function sensorHeadline(sensors: SecopsSensorOut[], off: boolean): string {
  if (sensors.length === 0) return "No sensor readings.";
  if (off) return "Security monitoring is off here.";
  return `${sensors.filter((sensor) => sensor.state === "live").length} of ${sensors.length} sensors live.`;
}

function SensorBanner({ sensors, off }: { sensors: SecopsSensorOut[]; off: boolean }) {
  const rest = off ? [] : sensors.filter((sensor) => sensor.state !== "live");
  return (
    <Card>
      <p className="font-medium">{sensorHeadline(sensors, off)}</p>
      {rest.length > 0 && (
        <ul className="mt-2 divide-y divide-border text-sm">
          {rest.map((sensor) => (
            <li key={sensor.id} className="space-y-1 py-2">
              <div className="flex flex-wrap items-center gap-2">
                <span>{sensor.label}</span>
                <Badge tone={SENSOR_TONE[sensor.state]}>{SENSOR_LABEL[sensor.state]}</Badge>
              </div>
              {sensor.since && (
                <div className="text-muted-foreground">
                  Since <Stamp iso={sensor.since} />
                </div>
              )}
              <div className="text-muted-foreground">Can't see: {sensor.cannot_see}</div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

export function OverviewTab() {
  const overview = useLoad(() => secopsApi.overview(HOURS));
  const posture = useLoad(() => secopsApi.posture());

  if (overview.error) return <LoadFailure what="the overview" error={overview.error} onRetry={overview.reload} />;
  if (!overview.data) return <Spinner />;

  const { attention, generated_at, hours, open_by_severity, posture_failures, sensors, shadow_fires_24h, trends } =
    overview.data;
  const open = SEVERITIES.reduce((sum, severity) => sum + open_by_severity[severity], 0);
  const off = sensors.length > 0 && sensors.every((sensor) => sensor.state === "off");
  const trendLabels = trends.map((point) => formatUtc(point.bucket).slice(11, 16));

  return (
    <div className="space-y-8">
      <Section
        title="Needs attention"
        aside={
          <span className="text-sm text-muted-foreground">
            As of <Stamp iso={generated_at} />
          </span>
        }
      >
        <Card>
          <DataTable
            rows={attention}
            columns={ATTENTION_COLUMNS}
            rowKey={(alert) => alert.id}
            caption="Alerts that need attention"
            empty={off ? "No live alerts open, because monitoring is off." : "No live alerts open."}
          />
          {open > attention.length && (
            <p className="mt-2 text-sm text-muted-foreground">
              Showing the first {attention.length} of {open}.
            </p>
          )}
        </Card>
      </Section>

      <Section title="Open by severity">
        <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {SEVERITIES.map((severity) => (
            <Card key={severity}>
              <dt className="text-sm text-muted-foreground">{SEVERITY_LABEL[severity]}</dt>
              <dd className="text-2xl font-bold">{open_by_severity[severity]}</dd>
            </Card>
          ))}
        </dl>
        <p className="text-sm text-muted-foreground">
          Shadow fires in the last 24 hours: at least {shadow_fires_24h}. Shadow rules are counted here and never raised.
        </p>
      </Section>

      <Section title="Trends">
        <div className="grid gap-3 lg:grid-cols-2">
          {TREND_SERIES.map(({ key, label }) => (
            <TrendChart
              key={key}
              label={label}
              hours={hours}
              labels={trendLabels}
              values={trends.map((point) => point[key])}
            />
          ))}
        </div>
      </Section>

      <Section title="Sensors">
        <SensorBanner sensors={sensors} off={off} />
      </Section>

      <Section
        title="Posture checks"
        aside={<Badge tone={posture_failures > 0 ? "destructive" : "muted"}>{posture_failures} failing</Badge>}
      >
        {posture.error ? (
          <LoadFailure what="the posture checks" error={posture.error} onRetry={posture.reload} />
        ) : posture.data ? (
          <Card>
            <DataTable
              rows={posture.data.checks}
              columns={POSTURE_COLUMNS}
              rowKey={(check) => check.id}
              caption="Posture checks"
              empty="No posture checks reported."
            />
            <p className="mt-2 text-sm text-muted-foreground">
              The Redis check can only read OK here. With Redis down this page answers 503 and doesn't load.
            </p>
          </Card>
        ) : (
          <Spinner />
        )}
      </Section>
    </div>
  );
}
