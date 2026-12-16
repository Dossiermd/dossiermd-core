import { useState } from "react";
import { DataTable, type DataTableColumn } from "@/components/DataTable";
import { useStepUp } from "@/components/OperatorStepUp";
import { toast } from "@/components/Toast";
import { Badge, Button, Card, Spinner } from "@/components/ui";
import { secopsApi } from "@/lib/secopsApi";
import { refusalMessage, SENSOR_LABEL, SENSOR_TONE, windowLabel } from "@/lib/secopsLabels";
import type {
  EntityType,
  SecopsFeedOut,
  SecopsMuteOut,
  SecopsRuleOut,
  SecopsSensorOut,
} from "@/lib/secopsTypes";
import { useLoad } from "@/lib/useLoad";
import { useRoleAtLeast } from "@/providers/AuthProvider";
import { SeverityBadge } from "./EntityPanel";
import { MUTE_REASON_LABEL, MuteDialog } from "./MuteDialog";
import { LoadFailure, Section, Stamp } from "./OverviewTab";

const FEED_LABEL: Record<SecopsFeedOut["id"], string> = {
  feodo: "Feodo Tracker",
  drop: "Spamhaus DROP",
  tor: "Tor exit list",
};
const MUTE_SCOPE_LABEL: Record<EntityType, string> = {
  account: "One account",
  subject: "One sign-in subject",
  network: "One network",
  coarse: "One wider network",
  token: "One API token",
  family: "One family",
  operator: "One operator",
  instance: "This instance",
};

// An entity's short form, as views.entity_label shows it on an alert. The full key stays off the page.
function muteScope({ entity_type: type, entity_key: key }: SecopsMuteOut): string {
  if (!type || !key) return "Whole rule";
  if (type === "instance") return key === "instance" ? MUTE_SCOPE_LABEL[type] : `Namespace ${key}`;
  const short = key.slice(0, 8);
  return `${MUTE_SCOPE_LABEL[type]} ${type === "network" || type === "coarse" ? `net-${short}` : short}`;
}

function thresholdLabel(rule: SecopsRuleOut): string {
  const measure = `${rule.threshold} in ${windowLabel(rule.window_seconds)}`;
  return rule.shape === "custom" ? `Custom: ${measure}` : measure;
}

const SENSOR_COLUMNS: DataTableColumn<SecopsSensorOut>[] = [
  { key: "sensor", header: "Sensor", render: (sensor) => sensor.label },
  {
    key: "state",
    header: "State",
    render: (sensor) => <Badge tone={SENSOR_TONE[sensor.state]}>{SENSOR_LABEL[sensor.state]}</Badge>,
  },
  { key: "since", header: "Since", render: (sensor) => (sensor.since ? <Stamp iso={sensor.since} /> : "—") },
  { key: "blind", header: "Can't see", render: (sensor) => sensor.cannot_see },
];

const FEED_COLUMNS: DataTableColumn<SecopsFeedOut>[] = [
  { key: "feed", header: "Feed", render: (feed) => FEED_LABEL[feed.id] },
  {
    key: "state",
    header: "State",
    render: (feed) => <Badge tone={feed.enabled ? "success" : "muted"}>{feed.enabled ? "On" : "Off"}</Badge>,
  },
  { key: "fetched", header: "Last fetched", render: (feed) => (feed.fetched_at ? <Stamp iso={feed.fetched_at} /> : "Never") },
  { key: "count", header: "Entries", align: "right", render: (feed) => feed.count },
  { key: "licence", header: "Licence", render: (feed) => feed.licence },
];

export function DetectionTab() {
  const rules = useLoad(() => secopsApi.rules());
  const sensors = useLoad(() => secopsApi.sensors());
  const isSuper = useRoleAtLeast("super_admin");
  const stepUp = useStepUp();
  const [muting, setMuting] = useState<SecopsRuleOut | null>(null);
  const [ending, setEnding] = useState<string | null>(null);
  const [endError, setEndError] = useState<string | null>(null);

  async function endMute(mute: SecopsMuteOut, what: string) {
    setEnding(mute.id);
    setEndError(null);
    try {
      const done = await stepUp("security_response", mute.id, `end the mute on ${what}`, (receipt) =>
        secopsApi.endMute(mute.id, receipt),
      );
      if (done === undefined) return;
      toast("Mute ended.");
      rules.reload();
    } catch (e) {
      setEndError(refusalMessage(e));
      if (e instanceof Error && e.message === "mute_not_found") rules.reload();
    } finally {
      setEnding(null);
    }
  }

  const muteState = (rule: SecopsRuleOut) => (
    <div className="space-y-2">
      {rule.mutes.map((mute) => (
        <div key={mute.id} className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span>
              {muteScope(mute)}: {MUTE_REASON_LABEL[mute.reason]}
            </span>
            {!mute.enforced && <Badge tone="warning">Not enforced</Badge>}
          </div>
          <div className="text-muted-foreground">
            Until <Stamp iso={mute.expires_at} />
          </div>
          {isSuper && (
            <Button
              variant="outline"
              disabled={ending === mute.id}
              aria-label={`End mute on ${rule.title}: ${muteScope(mute)}`}
              onClick={() => endMute(mute, `${rule.title}: ${muteScope(mute)}`)}
            >
              End mute
            </Button>
          )}
        </div>
      ))}
      {rule.unmutable ? (
        <span className="text-muted-foreground">Can't be muted</span>
      ) : (
        <>
          {rule.mutes.length === 0 && <span className="block text-muted-foreground">Not muted</span>}
          {isSuper && (
            <Button variant="outline" aria-label={`Mute ${rule.title}`} onClick={() => setMuting(rule)}>
              Mute
            </Button>
          )}
        </>
      )}
    </div>
  );

  const ruleColumns: DataTableColumn<SecopsRuleOut>[] = [
    { key: "severity", header: "Severity", render: (rule) => <SeverityBadge severity={rule.severity} /> },
    {
      key: "rule",
      header: "Rule",
      render: (rule) => (
        <div className="space-y-1">
          <div>{rule.title}</div>
          {rule.last_failure_at && (
            <div className="text-muted-foreground">
              Last failed <Stamp iso={rule.last_failure_at} />
            </div>
          )}
        </div>
      ),
    },
    {
      key: "mode",
      header: "Mode",
      render: (rule) => (
        <div className="space-y-1">
          <Badge tone={rule.mode === "shadow" ? "primary" : "success"}>{rule.mode === "shadow" ? "Shadow" : "Live"}</Badge>
          {rule.reported_off && (
            <div className="text-muted-foreground">Reported off: this needs enforce session mode</div>
          )}
        </div>
      ),
    },
    { key: "threshold", header: "Threshold", render: thresholdLabel },
    {
      key: "attack",
      header: "ATT&CK",
      render: (rule) => (
        <a className="underline" href={rule.attack_url} target="_blank" rel="noreferrer">
          {rule.attack_id}
        </a>
      ),
    },
    { key: "fires", header: "Fires in 30 days", render: (rule) => `At least ${rule.fires_30d}` },
    { key: "mute", header: "Mute", render: muteState },
  ];

  const anyUnenforced = rules.data?.items.some((rule) => rule.mutes.some((mute) => !mute.enforced));

  return (
    <div className="space-y-8">
      <Section title="Rules">
        {endError && <p role="alert" className="text-sm text-destructive">{endError}</p>}
        {rules.error ? (
          <LoadFailure what="the rules" error={rules.error} onRetry={rules.reload} />
        ) : !rules.data ? (
          <Spinner />
        ) : (
          <Card>
            <DataTable
              rows={rules.data.items}
              columns={ruleColumns}
              rowKey={(rule) => rule.id}
              caption="Detection rules"
              empty="No rules reported."
            />
            <p className="mt-2 text-sm text-muted-foreground">Technique ids follow MITRE ATT&CK {rules.data.attack_version}.</p>
            {anyUnenforced && (
              <p className="mt-2 text-sm text-muted-foreground">
                A mute marked Not enforced silences nothing, because its signature no longer verifies.
                That usually follows a secret rotation.
              </p>
            )}
          </Card>
        )}
      </Section>

      {sensors.error ? (
        <LoadFailure what="the threat feeds and sensors" error={sensors.error} onRetry={sensors.reload} />
      ) : !sensors.data ? (
        <Spinner />
      ) : (
        <>
          <Section title="Threat feeds">
            <Card>
              <DataTable
                rows={sensors.data.feeds}
                columns={FEED_COLUMNS}
                rowKey={(feed) => feed.id}
                caption="Threat feeds"
                empty="No threat feeds reported."
              />
            </Card>
          </Section>
          <Section title="Sensors">
            <Card>
              <DataTable
                rows={sensors.data.items}
                columns={SENSOR_COLUMNS}
                rowKey={(sensor) => sensor.id}
                caption="Sensors"
                empty="No sensor readings."
              />
            </Card>
          </Section>
        </>
      )}

      {muting && <MuteDialog open rule={muting} onClose={() => setMuting(null)} onDone={rules.reload} />}
    </div>
  );
}
