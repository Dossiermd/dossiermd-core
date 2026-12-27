import { type ReactNode, useState } from "react";
import { DataTable, type DataTableColumn } from "@/components/DataTable";
import { Button, Card, cx, Field, Select, Spinner } from "@/components/ui";
import { secopsApi } from "@/lib/secopsApi";
import type { SecopsActivityOut, SecopsEventOut } from "@/lib/secopsTypes";
import { useLoad } from "@/lib/useLoad";
import { LoadFailure, Stamp } from "./OverviewTab";

type CountKey = Exclude<
  keyof SecopsActivityOut,
  "generated_at" | "hours" | "rate_limited_by_route" | "probes_by_class"
>;
type CountItem = { key: CountKey; label: string; hint?: string };

const PAGE_SIZE = 50;
const WINDOWS: [number, string][] = [
  [1, "Last hour"],
  [6, "Last 6 hours"],
  [24, "Last 24 hours"],
  [72, "Last 3 days"],
  [168, "Last 7 days"],
];
const CATEGORIES = ["account", "data", "operator", "platform"];
const ROUTE_LABEL: Record<string, string> = {
  auth: "Sign-in",
  public_link: "Public links",
  family_read: "Family reads",
  family_write: "Family writes",
  api_v1: "Public API",
  admin: "Operator console",
  other: "Other",
};
const PROBE_LABEL: Record<string, string> = {
  dotfile: "Dotfiles",
  php: "PHP",
  admin_panel: "Admin panels",
  traversal: "Path traversal",
  backup_file: "Backup files",
};
// Audit kinds are not listed: there are many, and Category reaches them.
const KINDS = [
  "login.failed",
  "login.success",
  "passkey.failed",
  "twofa.failed",
  "reset.requested",
  "reset.completed",
  "recovery.used",
  "session.network_change",
  "admin_login.failed",
  "token.invalid",
  "pat.invalid",
  "pat.used",
  "pat.denied",
  "pat.limited",
  "access.foreign_family",
  "rate_limit.tripped",
  "link.probe",
  "probe.unmatched",
  "webhook.forged",
  "kms.integrity",
  "cipher.auth_failed",
  "vault.key_commitment_mismatch",
  "sensor.collector_degraded",
  "sensor.identity_blind",
  "feed.tor_seen",
  "kms.family_key_request",
  "kms.key_sweep",
  "exec.unexpected",
  "runtime.unexpected",
];

const ACCOUNT_COUNTS: CountItem[] = [
  { key: "logins_ok", label: "Successful sign-ins", hint: "Includes a person's first session after signing up." },
  { key: "logins_failed", label: "Failed sign-ins" },
  { key: "new_device_logins", label: "Sign-ins on a new device" },
  { key: "passkey_failed", label: "Failed passkey sign-ins" },
  { key: "twofa_failed", label: "Failed two-factor codes" },
  { key: "resets_requested", label: "Password resets requested" },
  { key: "resets_completed", label: "Password resets completed" },
  { key: "network_changes", label: "Session network changes" },
  { key: "pat_invalid", label: "Invalid API tokens" },
];
const DATA_COUNTS: CountItem[] = [
  { key: "foreign_family_refusals", label: "Refused family access" },
  { key: "link_probes", label: "Shared-link probes" },
  { key: "bulk_downloads", label: "Bulk downloads" },
  { key: "pat_denied", label: "API tokens refused a scope" },
  { key: "pat_limited", label: "API tokens rate limited" },
];
const PLATFORM_COUNTS: CountItem[] = [
  { key: "token_invalid", label: "Rejected session tokens" },
  { key: "webhook_forged", label: "Forged webhooks" },
  { key: "tor_exit_seen", label: "Tor exit connections" },
];

function Counts({ title, items, activity }: { title: string; items: CountItem[]; activity: SecopsActivityOut }) {
  return (
    <section aria-label={title}>
      <Card className="h-full">
        <h2 className="mb-3 text-lg font-semibold">{title}</h2>
        <dl className="space-y-2 text-sm">
          {items.map(({ key, label, hint }) => (
            <div key={key} className="grid grid-cols-[1fr_auto] gap-x-3">
              <dt className="text-muted-foreground">{label}</dt>
              <dd className="font-medium">{activity[key]}</dd>
              {hint && <dd className="col-span-2 text-xs text-muted-foreground">{hint}</dd>}
            </div>
          ))}
        </dl>
      </Card>
    </section>
  );
}

type Tally = { name: string; count: number };
const tallyColumns = (header: string): DataTableColumn<Tally>[] => [
  { key: "name", header, render: (row) => row.name },
  { key: "count", header: "Count", align: "right", render: (row) => row.count },
];

function Breakdown({
  title,
  header,
  counts,
  labels,
}: {
  title: string;
  header: string;
  counts: Record<string, number>;
  labels: Record<string, string>;
}) {
  const rows = Object.entries(counts)
    .map(([key, count]) => ({ name: labels[key] ?? key, count }))
    .sort((a, b) => b.count - a.count);
  return (
    <Card>
      <h2 className="mb-2 text-lg font-semibold">{title}</h2>
      <DataTable
        rows={rows}
        columns={tallyColumns(header)}
        rowKey={(row) => row.name}
        caption={title}
        empty="None in this window."
      />
    </Card>
  );
}

// The visible fields can tie between rows, since the stored key mixes in hashes this table omits.
type EventRow = SecopsEventOut & { position: number };

const EVENT_COLUMNS: DataTableColumn<EventRow>[] = [
  { key: "bucket", header: "Time", render: (event) => <Stamp iso={event.bucket} /> },
  { key: "kind", header: "Kind", render: (event) => event.kind },
  { key: "category", header: "Category", render: (event) => event.category },
  {
    key: "route",
    header: "Route",
    render: (event) => (event.route_class ? (ROUTE_LABEL[event.route_class] ?? event.route_class) : "—"),
  },
  { key: "threat", header: "Threat tag", render: (event) => event.threat_tag ?? "—" },
  {
    key: "attrs",
    header: "Attributes",
    render: (event) =>
      Object.entries(event.attrs)
        .map(([name, value]) => `${name}=${value}`)
        .join(", ") || "—",
  },
  { key: "count", header: "Count", align: "right", render: (event) => event.count },
  { key: "last_seen", header: "Last seen", render: (event) => <Stamp iso={event.last_seen_at} /> },
];

function Filter({
  label,
  id,
  value,
  onChange,
  options,
}: {
  label: string;
  id: string;
  value: string;
  onChange: (value: string) => void;
  options: [string, string][];
}) {
  return (
    <Field label={label} htmlFor={id}>
      <Select id={id} value={value} onChange={(event) => onChange(event.target.value)}>
        {options.map(([option, text]) => (
          <option key={option} value={option}>
            {text}
          </option>
        ))}
      </Select>
    </Field>
  );
}

// Not `disabled`: a browser drops focus from a button the moment it turns disabled.
function PagerButton({
  unavailable,
  onPage,
  children,
}: {
  unavailable: boolean;
  onPage: () => void;
  children: ReactNode;
}) {
  return (
    <Button
      variant="outline"
      aria-disabled={unavailable}
      className={cx(unavailable && "cursor-not-allowed opacity-50")}
      onClick={() => !unavailable && onPage()}
    >
      {children}
    </Button>
  );
}

const ANY: [string, string] = ["", "All"];

export function ActivityTab() {
  const [hours, setHours] = useState(24);
  const [kind, setKind] = useState("");
  const [category, setCategory] = useState("");
  const [route, setRoute] = useState("");
  const [offset, setOffset] = useState(0);

  const activity = useLoad(() => secopsApi.activity(hours), [hours]);
  const events = useLoad(
    () =>
      secopsApi.events({
        hours,
        ...(kind && { kind }),
        ...(category && { category }),
        ...(route && { route_class: route }),
        limit: PAGE_SIZE,
        offset,
      }),
    [hours, kind, category, route, offset],
  );
  const health = useLoad(() => secopsApi.health());

  const refilter = (apply: (value: string) => void) => (value: string) => {
    apply(value);
    setOffset(0);
  };
  const rows: EventRow[] = (events.data?.items ?? []).map((event, position) => ({ ...event, position }));
  const nextOffset = events.data?.next_offset ?? null;

  return (
    <div className="space-y-6">
      <div className="max-w-xs">
        <Filter
          label="Window"
          id="secops-activity-window"
          value={String(hours)}
          onChange={refilter((value) => setHours(Number(value)))}
          options={WINDOWS.map(([value, text]) => [String(value), text])}
        />
      </div>

      {health.data?.enabled === false && (
        <p role="status" className="text-sm font-medium">
          Security monitoring is off here, so these counts are empty, not quiet.
        </p>
      )}

      {activity.error ? (
        <LoadFailure what="the activity counts" error={activity.error} onRetry={activity.reload} />
      ) : activity.loading || !activity.data ? (
        <Spinner />
      ) : (
        <>
          <div className="grid gap-3 lg:grid-cols-3">
            <Counts title="Account signals" items={ACCOUNT_COUNTS} activity={activity.data} />
            <Counts title="Data signals" items={DATA_COUNTS} activity={activity.data} />
            <Counts title="Platform signals" items={PLATFORM_COUNTS} activity={activity.data} />
          </div>
          <div className="grid gap-3 lg:grid-cols-2">
            <Breakdown
              title="Rate limits tripped by route"
              header="Route"
              counts={activity.data.rate_limited_by_route}
              labels={ROUTE_LABEL}
            />
            <Breakdown
              title="Probes by class"
              header="Class"
              counts={activity.data.probes_by_class}
              labels={PROBE_LABEL}
            />
          </div>
        </>
      )}

      <section aria-label="Events" className="space-y-3">
        <h2 className="text-lg font-semibold">Events</h2>
        <div className="grid gap-3 sm:grid-cols-3">
          <Filter
            label="Kind"
            id="secops-events-kind"
            value={kind}
            onChange={refilter(setKind)}
            options={[ANY, ...KINDS.map((option): [string, string] => [option, option])]}
          />
          <Filter
            label="Category"
            id="secops-events-category"
            value={category}
            onChange={refilter(setCategory)}
            options={[ANY, ...CATEGORIES.map((option): [string, string] => [option, option])]}
          />
          <Filter
            label="Route"
            id="secops-events-route"
            value={route}
            onChange={refilter(setRoute)}
            options={[ANY, ...Object.entries(ROUTE_LABEL)]}
          />
        </div>
        {events.error ? (
          <LoadFailure what="the events" error={events.error} onRetry={events.reload} />
        ) : (
          <Card>
            {events.loading ? (
              <Spinner />
            ) : (
              <DataTable
                rows={rows}
                columns={EVENT_COLUMNS}
                rowKey={(event) => String(event.position)}
                caption="Security events"
                empty="No events match these filters."
              />
            )}
            <div className="mt-3 flex justify-end gap-2">
              <PagerButton
                unavailable={events.loading || offset === 0}
                onPage={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
              >
                Newer
              </PagerButton>
              <PagerButton
                unavailable={events.loading || nextOffset === null}
                onPage={() => nextOffset !== null && setOffset(nextOffset)}
              >
                Older
              </PagerButton>
            </div>
          </Card>
        )}
      </section>
    </div>
  );
}
