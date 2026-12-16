import { useState } from "react";
import { DataTable } from "@/components/DataTable";
import { Badge, Button, Card, Field, Select, Spinner } from "@/components/ui";
import { secopsApi } from "@/lib/secopsApi";
import { SEVERITY_LABEL, STATE_LABEL } from "@/lib/secopsLabels";
import type { AlertState, RuleCategory, SecopsAlertOut, Severity } from "@/lib/secopsTypes";
import type { OperatorAssignee } from "@/lib/types";
import { useLoad } from "@/lib/useLoad";
import { AlertDrawer } from "./AlertDrawer";
import { EntityLookup } from "./EntityLookup";
import { SeverityBadge } from "./EntityPanel";
import { LoadFailure, Stamp } from "./OverviewTab";

const PAGE_SIZE = 50;
const SEVERITIES: Severity[] = ["critical", "high", "medium", "low"];
const CATEGORY_LABEL: Record<RuleCategory, string> = {
  ato: "Account takeover",
  exfil: "Data exfiltration",
  database: "Database",
  operator: "Operator",
  platform: "Platform",
};
const UNRESOLVED = "unresolved";

interface QueueProps {
  state?: AlertState;
  titled?: boolean;
  severity?: Severity;
  category?: RuleCategory;
  assignee?: string;
  agents: OperatorAssignee[];
  refresh: number;
  onOpen: (id: string) => void;
}

function AlertQueue({ state, titled, severity, category, assignee, agents, refresh, onOpen }: QueueProps) {
  const [offset, setOffset] = useState(0);
  const alerts = useLoad(
    () => secopsApi.alerts({ state, severity, category, assignee, limit: PAGE_SIZE, offset }),
    [state, severity, category, assignee, offset, refresh],
  );
  const noun = state ? `${state} alerts` : "alerts";
  const caption = state ? `${STATE_LABEL[state]} alerts` : "Security alerts";
  const assigneeName = (row: SecopsAlertOut) => {
    if (!row.assignee_admin_id) return "Unassigned";
    return agents.find((a) => a.id === row.assignee_admin_id)?.display_name ?? "Another operator";
  };

  if (alerts.error) return <LoadFailure what={`the ${noun}`} error={alerts.error} onRetry={alerts.reload} />;
  if (!alerts.data) return <Spinner />;
  const { items, next_offset: nextOffset } = alerts.data;
  return (
    <Card className="space-y-4">
      {titled && <h2 className="font-semibold">{caption}</h2>}
      <DataTable
        caption={caption}
        empty={`No ${noun} match these filters.`}
        rows={items}
        rowKey={(row) => row.id}
        onRowClick={(row) => onOpen(row.id)}
        columns={[
          // First, because DataTable makes the first cell the row's button, and the title names it.
          {
            key: "title",
            header: "Alert",
            render: (row) => (
              <span className="flex flex-wrap items-center gap-2">
                <span>{row.title}</span>
                {row.mode === "shadow" && <Badge tone="primary">Shadow</Badge>}
              </span>
            ),
          },
          {
            key: "severity",
            header: "Severity",
            render: (row) => <SeverityBadge severity={row.severity} />,
          },
          { key: "entity", header: "Entity", render: (row) => row.entity_label },
          { key: "state", header: "State", render: (row) => STATE_LABEL[row.state] },
          { key: "assignee", header: "Assignee", render: assigneeName },
          { key: "last", header: "Last seen", render: (row) => <Stamp iso={row.last_seen_at} /> },
          { key: "count", header: "Occurrences", render: (row) => row.occurrences, align: "right" },
        ]}
      />
      {(offset > 0 || nextOffset !== null) && (
        <div className="flex justify-end gap-2">
          <Button variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>
            Previous page
          </Button>
          <Button variant="outline" disabled={nextOffset === null} onClick={() => setOffset(nextOffset ?? offset)}>
            Next page
          </Button>
        </div>
      )}
    </Card>
  );
}

export function AlertsTab() {
  // The queue starts on what still needs someone, which is open and acknowledged: the banner counts
  // both, and a high or critical alert never closes by itself. `/alerts` filters on one state, and
  // only the server can page across two, so each gets its own queue.
  const [state, setState] = useState<AlertState | typeof UNRESOLVED | "">(UNRESOLVED);
  const [severity, setSeverity] = useState<Severity | "">("");
  const [category, setCategory] = useState<RuleCategory | "">("");
  const [assignee, setAssignee] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [selected, setSelected] = useState<string | null>(null);

  const agents = useLoad(() => secopsApi.assignees());
  const agentList = agents.data ?? [];
  const queue = {
    severity: severity || undefined,
    category: category || undefined,
    assignee: assignee || undefined,
    agents: agentList,
    refresh,
    onOpen: setSelected,
  };
  // A new filter starts its queue again from the first page.
  const filterKey = [severity, category, assignee].join("|");

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap justify-end gap-2">
        <Button variant="outline" onClick={() => setRefresh((n) => n + 1)}>Refresh</Button>
        <EntityLookup />
      </div>
      <Card className="space-y-4">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Field label="State">
            <Select value={state} onChange={(e) => setState(e.target.value as typeof state)}>
              <option value={UNRESOLVED}>Unresolved</option>
              <option value="">Any state</option>
              {(Object.keys(STATE_LABEL) as AlertState[]).map((key) => (
                <option key={key} value={key}>{STATE_LABEL[key]}</option>
              ))}
            </Select>
          </Field>
          <Field label="Severity">
            <Select value={severity} onChange={(e) => setSeverity(e.target.value as Severity | "")}>
              <option value="">Any severity</option>
              {SEVERITIES.map((key) => (
                <option key={key} value={key}>{SEVERITY_LABEL[key]}</option>
              ))}
            </Select>
          </Field>
          <Field label="Category">
            <Select value={category} onChange={(e) => setCategory(e.target.value as RuleCategory | "")}>
              <option value="">Any category</option>
              {(Object.keys(CATEGORY_LABEL) as RuleCategory[]).map((key) => (
                <option key={key} value={key}>{CATEGORY_LABEL[key]}</option>
              ))}
            </Select>
          </Field>
          <Field label="Assignee">
            <Select value={assignee} onChange={(e) => setAssignee(e.target.value)}>
              <option value="">Any assignee</option>
              {agentList.map((agent) => (
                <option key={agent.id} value={agent.id}>{agent.display_name}</option>
              ))}
            </Select>
          </Field>
        </div>
        {agents.error && <p className="text-sm text-muted-foreground">Operator names are unavailable.</p>}
      </Card>

      {state === UNRESOLVED ? (
        <>
          <AlertQueue key={`open|${filterKey}`} state="open" titled {...queue} />
          <AlertQueue key={`acknowledged|${filterKey}`} state="acknowledged" titled {...queue} />
        </>
      ) : (
        <AlertQueue key={`${state}|${filterKey}`} state={state || undefined} {...queue} />
      )}

      {selected && (
        <AlertDrawer
          key={selected}
          alertId={selected}
          agents={agentList}
          onClose={() => setSelected(null)}
          onChanged={() => setRefresh((n) => n + 1)}
        />
      )}
    </div>
  );
}
