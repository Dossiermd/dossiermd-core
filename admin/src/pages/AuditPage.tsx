import { useState } from "react";
import { PageHeader } from "@/components/AdminShell";
import { useStepUp } from "@/components/OperatorStepUp";
import { toast } from "@/components/Toast";
import { Badge, Button, Card, EmptyState, Field, Input, Spinner } from "@/components/ui";
import { api, ApiError, type AuditRetention } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { useLoad } from "@/lib/useLoad";
import { useRoleAtLeast } from "@/providers/AuthProvider";

const PAGE = 100;

// High-signal actions an operator commonly filters to (assistant usage first).
const ACTION_FILTERS: { value: string; label: string }[] = [
  { value: "", label: "All actions" },
  { value: "rag_query", label: "Assistant queries (rag_query)" },
  { value: "rag_index", label: "RAG indexing (rag_index)" },
  { value: "key_unwrap", label: "Key unwraps (key_unwrap)" },
  { value: "document_download", label: "Document downloads" },
  { value: "share_link_access", label: "Share-link access" },
  { value: "report_link_access", label: "Report-link access" },
  { value: "instance_setting_set", label: "Instance settings changed" },
];

function RetentionCard() {
  const r = useLoad(() => api.auditRetention());
  // Support and admin keep the read-only display; only a super admin may change it.
  const canChange = useRoleAtLeast("super_admin");
  if (r.loading) return <Spinner />;
  if (r.error || !r.data) return (
    <Card className="mb-4 space-y-3">
      <h3 className="font-semibold">Retention</h3>
      <p role="alert" className="text-sm text-destructive">
        Couldn't load the retention policy.
      </p>
      <Button variant="outline" onClick={r.reload}>Retry</Button>
    </Card>
  );
  const windows = [
    ["Routine actions", r.data.routine_days ?? 90],
    ["Standard actions", r.data.days],
    ["Security actions", r.data.security_days ?? 730],
  ] as const;

  return (
    <Card className="mb-4 space-y-3">
      <h3 className="font-semibold">Retention</h3>
      <dl className="flex flex-wrap gap-6 text-sm">
        {windows.map(([label, days]) => (
          <div key={label}>
            <dt className="font-medium">{label}</dt>
            <dd>{days === 0 ? "Keep indefinitely" : `${days} days`}</dd>
          </div>
        ))}
      </dl>
      <p className="text-sm">
        Security exemption: {r.data.exempt_security ? "On — keep security actions indefinitely" : "Off"}
      </p>
      <p className="text-sm text-muted-foreground">
        Retention changes and manual pruning require a super admin and a fresh passkey
        confirmation for each action.
      </p>
      {canChange && <RetentionControls current={r.data} onChanged={r.reload} />}
    </Card>
  );
}

export const FLOORS_NOTE =
  "0 keeps rows indefinitely. A deployment may set minimum windows: routine 90 days, standard 365 days, security 730 days.";

function RetentionControls({ current, onChanged }: { current: AuditRetention; onChanged: () => void }) {
  const stepUp = useStepUp();
  const [routine, setRoutine] = useState(String(current.routine_days ?? 90));
  const [days, setDays] = useState(String(current.days));
  const [security, setSecurity] = useState(String(current.security_days ?? 730));
  const [busy, setBusy] = useState(false);

  async function save() {
    setBusy(true);
    try {
      const body = {
        routine_days: Number(routine),
        days: Number(days),
        security_days: Number(security),
        exempt_security: current.exempt_security,
      };
      const done = await stepUp("retention_change", "instance", "change audit retention", (receipt) =>
        api.setAuditRetention(body, receipt),
      );
      if (done === undefined) return;
      toast("Retention updated");
      onChanged();
    } catch (e) {
      toast(e instanceof ApiError ? e.message : "Update failed", "error");
    } finally {
      setBusy(false);
    }
  }

  async function prune() {
    if (!window.confirm("Delete audit rows older than the retention windows now?")) return;
    setBusy(true);
    try {
      const done = await stepUp("audit_prune", "instance", "prune the audit log", (receipt) =>
        api.pruneAuditNow(receipt),
      );
      if (done === undefined) return;
      toast(`Pruned ${done.deleted} audit rows`);
    } catch (e) {
      toast(e instanceof ApiError ? e.message : "Prune failed", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-3 border-t border-border pt-3">
      <div className="flex flex-wrap gap-3">
        <Field label="Routine actions (days)" htmlFor="ret-routine">
          <Input id="ret-routine" type="number" min={0} value={routine} onChange={(e) => setRoutine(e.target.value)} />
        </Field>
        <Field label="Standard actions (days)" htmlFor="ret-days">
          <Input id="ret-days" type="number" min={0} value={days} onChange={(e) => setDays(e.target.value)} />
        </Field>
        <Field label="Security actions (days)" htmlFor="ret-security">
          <Input id="ret-security" type="number" min={0} value={security} onChange={(e) => setSecurity(e.target.value)} />
        </Field>
      </div>
      <p className="text-sm text-muted-foreground">{FLOORS_NOTE}</p>
      <div className="flex flex-wrap gap-2">
        <Button onClick={() => void save()} disabled={busy}>
          Save retention
        </Button>
        <Button variant="outline" onClick={() => void prune()} disabled={busy}>
          Prune now
        </Button>
      </div>
    </div>
  );
}

export function AuditPage() {
  const [offset, setOffset] = useState(0);
  const [action, setAction] = useState("");
  const { data, loading, error } = useLoad(
    () => api.listAudit(PAGE, offset, action),
    [offset, action],
  );

  function actorTone(t: string) {
    if (t === "admin") return "primary" as const;
    if (t === "user") return "muted" as const;
    return "success" as const;
  }

  return (
    <>
      <PageHeader
        title="Audit log"
        subtitle="Every privileged action across all families plus system and operator events."
      />
      <RetentionCard />
      <div className="mb-3 flex items-center gap-2">
        <label className="text-sm text-muted-foreground">Filter</label>
        <select
          className="rounded-md border bg-background px-2 py-1.5 text-sm"
          value={action}
          onChange={(e) => {
            setOffset(0);
            setAction(e.target.value);
          }}
        >
          {ACTION_FILTERS.map((a) => (
            <option key={a.value} value={a.value}>
              {a.label}
            </option>
          ))}
        </select>
      </div>
      {loading && <Spinner />}
      {error && <EmptyState title="Couldn't load the audit log" hint={error} />}
      {data && data.length === 0 && <EmptyState title="No audit events on this page" />}
      {data && data.length > 0 && (
        <Card className="divide-y divide-border p-0">
          {data.map((e) => (
            <div key={e.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 p-3 text-sm">
              <Badge tone={actorTone(e.actor_type)}>{e.actor_type}</Badge>
              <span className="font-mono text-xs">{e.action}</span>
              <span className="text-muted-foreground">{e.actor_label}</span>
              {e.resource && (
                <span className="truncate font-mono text-xs text-muted-foreground">
                  → {e.resource}
                </span>
              )}
              <span className="ml-auto whitespace-nowrap text-xs text-muted-foreground">
                {formatDateTime(e.created_at)}
              </span>
            </div>
          ))}
        </Card>
      )}
      <div className="mt-4 flex items-center justify-between">
        <Button
          variant="outline"
          disabled={offset === 0}
          onClick={() => setOffset((o) => Math.max(0, o - PAGE))}
        >
          Newer
        </Button>
        <span className="text-sm text-muted-foreground">
          {offset + 1}–{offset + (data?.length ?? 0)}
        </span>
        <Button
          variant="outline"
          disabled={!data || data.length < PAGE}
          onClick={() => setOffset((o) => o + PAGE)}
        >
          Older
        </Button>
      </div>
    </>
  );
}
