import { type ReactNode, useEffect, useState } from "react";
import { DataTable } from "@/components/DataTable";
import { Drawer } from "@/components/Drawer";
import { Badge, Button, Spinner } from "@/components/ui";
import { secopsApi } from "@/lib/secopsApi";
import {
  ACTION_LABEL,
  CHECK_LABEL,
  DISPOSITION_LABEL,
  STATE_LABEL,
  windowLabel,
} from "@/lib/secopsLabels";
import type { EntityType, NotifyState, SecopsAlertDetailOut, SecopsEntityOut } from "@/lib/secopsTypes";
import type { OperatorAssignee } from "@/lib/types";
import { useLoad } from "@/lib/useLoad";
import { EntityPanel, Facts, SeverityBadge, type SuggestedAction } from "./EntityPanel";
import { LoadFailure, Stamp } from "./OverviewTab";
import { BREACH_LABEL, OFFERED, PANEL_TYPES, TransitionDialog, type TransitionAction } from "./TransitionDialog";

export interface AlertDrawerProps {
  alertId: string;
  agents: OperatorAssignee[];
  /** A suggested action for this alert: its dialog opens on the entity panel. */
  suggested?: SuggestedAction;
  onClose: () => void;
  onChanged: () => void;
}

const NOTIFY_COPY: Record<NotifyState, string> = {
  none: "No notification for this alert",
  pending: "Waiting to send",
  sent: "Sent",
  uncertain: "Unconfirmed: it may not have gone out",
  undelivered: "Not delivered",
};
const ACTION_BUTTON: Record<TransitionAction, string> = {
  acknowledge: "Acknowledge",
  assign: "Assign",
  resolve: "Close alert",
  reopen: "Reopen",
};
// The server never lists these on an alert: the entity panel is the audited path to them.
const PERSON_TYPES: EntityType[] = ["account", "subject", "token", "operator"];
const PERSON_EVENTS = "Events naming one person are not listed on an alert.";
const PANEL_POINTER = "The account panel below shows their sign-ins and credential changes, and opening it is recorded.";
const HOUR_MS = 3_600_000;
const MINUTE_MS = 60_000;

function BreachCountdown({ deadline }: { deadline: string }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), MINUTE_MS);
    return () => clearInterval(timer);
  }, []);
  const left = new Date(deadline).getTime() - now;
  const span = Math.abs(left);
  const text = `${Math.floor(span / HOUR_MS)}h ${Math.floor((span % HOUR_MS) / MINUTE_MS)}m`;
  return (
    <div className="rounded-md border border-destructive/40 bg-destructive/5 p-3 text-sm">
      <p className="font-medium">72-hour deadline</p>
      <p>{left >= 0 ? `${text} left` : `Overdue by ${text}`}</p>
      <Stamp iso={deadline} />
    </div>
  );
}

function AlertEntity({
  alertId,
  entity,
  suggested,
}: {
  alertId: string;
  entity: ReturnType<typeof useLoad<SecopsEntityOut | null>>;
  suggested?: SuggestedAction;
}) {
  if (entity.error) return <LoadFailure what="this entity" error={entity.error} onRetry={entity.reload} />;
  if (!entity.data) return <Spinner />;
  return <EntityPanel entity={entity.data} alertId={alertId} suggested={suggested} onChanged={entity.reload} />;
}

function Recorded<T extends string>({ keys, labels }: { keys: T[]; labels: Record<T, string> }) {
  return (
    <ul>
      {keys.map((key) => (
        <li key={key}>{labels[key]}</li>
      ))}
    </ul>
  );
}

function hasPanel(alert: SecopsAlertDetailOut): boolean {
  const tombstone = alert.entity_key === "cleared" || alert.entity_key.startsWith("erased:");
  return !tombstone && PANEL_TYPES.includes(alert.entity_type);
}

function AlertDetail({
  alert,
  agents,
  suggested,
  onChanged,
}: {
  alert: SecopsAlertDetailOut;
  agents: OperatorAssignee[];
  suggested?: SuggestedAction;
  onChanged: () => void;
}) {
  const [action, setAction] = useState<TransitionAction | null>(null);
  const assignee = agents.find((agent) => agent.id === alert.assignee_admin_id);
  const { evidence } = alert;
  const reachable = alert.state === "open" || alert.state === "acknowledged";
  const panelShown = hasPanel(alert) && reachable;
  // Read here, so the events table points to an account panel only once one actually loaded.
  const entity = useLoad(
    () => (panelShown ? secopsApi.entity(alert.entity_type, alert.entity_key, alert.id) : Promise.resolve(null)),
    [panelShown, alert.id, alert.entity_type, alert.entity_key],
  );
  const accountShown = panelShown && !entity.error && entity.data?.account != null;
  const noEvents = !PERSON_TYPES.includes(alert.entity_type)
    ? "No recent events."
    : accountShown
      ? `${PERSON_EVENTS} ${PANEL_POINTER}`
      : PERSON_EVENTS;
  const facts: [string, ReactNode][] = [
    ["Entity", alert.entity_label],
    ["Occurrences", alert.occurrences],
    ["First seen", <Stamp key="first" iso={alert.first_seen_at} />],
    ["Last seen", <Stamp key="last" iso={alert.last_seen_at} />],
    ["Assignee", alert.assignee_admin_id ? (assignee?.display_name ?? "Another operator") : "Unassigned"],
    ["Notification", NOTIFY_COPY[alert.notify_state]],
  ];
  if (alert.disposition) facts.push(["Disposition", DISPOSITION_LABEL[alert.disposition]]);
  if (alert.breach_assessment) facts.push(["Breach assessment", BREACH_LABEL[alert.breach_assessment]]);
  if (alert.breach_aware_at) facts.push(["First aware", <Stamp key="aware" iso={alert.breach_aware_at} />]);
  if (alert.resolved_at) {
    facts.push(["Closed", <Stamp key="closed" iso={alert.resolved_at} />]);
    facts.push(["Closed by", alert.resolved_by === "system" ? "Automatic closure" : "An operator"]);
  }
  if (alert.external_ref) facts.push(["Ticket", alert.external_ref]);
  if (alert.checks_performed.length > 0) {
    facts.push(["Checks performed", <Recorded key="checks" keys={alert.checks_performed} labels={CHECK_LABEL} />]);
  }
  if (alert.actions_taken.length > 0) {
    facts.push(["Actions taken", <Recorded key="actions" keys={alert.actions_taken} labels={ACTION_LABEL} />]);
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-2">
        <SeverityBadge severity={alert.severity} />
        <Badge>{STATE_LABEL[alert.state]}</Badge>
        {alert.mode === "shadow" && <Badge tone="primary">Shadow</Badge>}
      </div>

      {alert.breach_deadline_at && <BreachCountdown deadline={alert.breach_deadline_at} />}

      <div className="flex flex-wrap gap-2">
        {OFFERED[alert.state].map((offered) => (
          <Button key={offered} variant="outline" onClick={() => setAction(offered)}>{ACTION_BUTTON[offered]}</Button>
        ))}
      </div>

      <Facts rows={facts} />

      <section className="space-y-2">
        <h3 className="font-semibold">Evidence</h3>
        <p className="text-sm">
          {evidence.observed} observed against a threshold of {evidence.threshold}, in{" "}
          {windowLabel(evidence.window_seconds)}.
        </p>
        <DataTable
          caption="Recent events behind this alert"
          empty={noEvents}
          rows={alert.recent_events}
          rowKey={(row) => JSON.stringify(row)}
          columns={[
            { key: "kind", header: "Event", render: (row) => row.kind },
            { key: "count", header: "Count", render: (row) => row.count, align: "right" },
            { key: "last", header: "Last seen", render: (row) => <Stamp iso={row.last_seen_at} /> },
            { key: "route", header: "Route class", render: (row) => row.route_class ?? "None" },
            { key: "tag", header: "Threat tag", render: (row) => row.threat_tag ?? "None" },
            {
              key: "attrs",
              header: "Details",
              render: (row) => Object.entries(row.attrs).map(([key, value]) => `${key}=${value}`).join(", "),
            },
          ]}
        />
      </section>

      <section className="space-y-2">
        <h3 className="font-semibold">Rule</h3>
        {alert.description ? (
          <p className="text-sm">{alert.description}</p>
        ) : (
          <p className="text-sm text-muted-foreground">This rule is no longer in the catalog.</p>
        )}
        {alert.attack_url && (
          <p className="text-sm">
            MITRE ATT&CK:{" "}
            <a className="underline" href={alert.attack_url} target="_blank" rel="noreferrer">
              {alert.attack_id}
            </a>
          </p>
        )}
      </section>

      {alert.runbook && (
        <section className="space-y-2">
          <h3 className="font-semibold">Runbook</h3>
          <p className="text-sm">{alert.runbook}</p>
        </section>
      )}

      {suggested && !panelShown && (
        <p role="status" className="rounded-md border border-border bg-muted p-3 text-sm">
          {reachable
            ? "This alert names nothing the console can act on, so the suggested action can't be taken here."
            : "This alert is no longer open, so the suggested action can't be taken here."}
          {suggested.unavailable && ` ${suggested.unavailable}`}
        </p>
      )}

      {!hasPanel(alert) ? (
        <p className="text-sm text-muted-foreground">This alert has no account or network to open.</p>
      ) : panelShown ? (
        <AlertEntity alertId={alert.id} entity={entity} suggested={suggested} />
      ) : (
        <p className="text-sm text-muted-foreground">
          Account and network detail shows only while this alert is open or acknowledged. Otherwise, look it up with a
          reason.
        </p>
      )}

      {action && (
        <TransitionDialog
          open
          alert={alert}
          action={action}
          agents={agents}
          onClose={() => setAction(null)}
          onDone={onChanged}
          onStale={onChanged}
        />
      )}
    </div>
  );
}

export function AlertDrawer({ alertId, agents, suggested, onClose, onChanged }: AlertDrawerProps) {
  const alert = useLoad(() => secopsApi.alert(alertId), [alertId]);
  return (
    <Drawer open title={alert.data?.title ?? "Alert"} width="lg" onClose={onClose}>
      {alert.error ? (
        <LoadFailure what="this alert" error={alert.error} onRetry={alert.reload} />
      ) : alert.data ? (
        <AlertDetail
          alert={alert.data}
          agents={agents}
          suggested={suggested}
          onChanged={() => {
            alert.reload();
            onChanged();
          }}
        />
      ) : (
        <Spinner />
      )}
    </Drawer>
  );
}
