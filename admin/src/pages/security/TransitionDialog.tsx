import { useState } from "react";
import { useStepUp } from "@/components/OperatorStepUp";
import { Button, Field, Input, Modal, Select, Spinner } from "@/components/ui";
import { secopsApi } from "@/lib/secopsApi";
import {
  ACTION_LABEL,
  CHECK_LABEL,
  DISPOSITION_LABEL,
  formatLocal,
  formatUtc,
  refusalMessage,
} from "@/lib/secopsLabels";
import type {
  ActionTaken,
  AlertState,
  BreachAssessment,
  CheckPerformed,
  Disposition,
  EntityType,
  SecopsAlertDetailOut,
  SecopsAlertTransitionRequest,
} from "@/lib/secopsTypes";
import type { OperatorAssignee } from "@/lib/types";
import { useLoad } from "@/lib/useLoad";
import { LoadFailure } from "./OverviewTab";

// `annotate` is the operator agent's (records checks only); the console offers it to no one.
export type TransitionAction = Exclude<SecopsAlertTransitionRequest["action"], "annotate">;

export interface TransitionDialogProps {
  open: boolean;
  alert: SecopsAlertDetailOut;
  action: TransitionAction;
  /** Names only. The Assign form offers `secopsApi.assignees()`, who the server accepts. */
  agents: OperatorAssignee[];
  onClose: () => void;
  onDone: () => void;
  /** The server refused from a newer row: reload `alert`, leaving this form and its answers open. */
  onStale: () => void;
}

// Every read of an entity is an audited view, and `insider.entity_browse` counts them, so a type
// with no panel to show is never read.
export const PANEL_TYPES: EntityType[] = ["account", "network", "coarse", "token"];

export const OFFERED: Record<AlertState, TransitionAction[]> = {
  open: ["acknowledge", "assign", "resolve"],
  acknowledged: ["assign", "resolve"],
  suppressed: ["assign", "resolve"],
  resolved: ["reopen"],
};

const SUBMIT_LABEL: Record<TransitionAction, string> = {
  acknowledge: "Acknowledge",
  assign: "Assign",
  resolve: "Close alert",
  reopen: "Reopen",
};
const TITLE: Record<TransitionAction, string> = {
  acknowledge: "Acknowledge alert",
  assign: "Assign alert",
  resolve: "Close alert",
  reopen: "Reopen alert",
};
export const BREACH_LABEL: Record<BreachAssessment, string> = {
  not_a_breach: "Not a breach",
  suspected: "Suspected breach",
  confirmed: "Confirmed breach",
};
const EXTERNAL_REF = /^[A-Z][A-Z0-9]{1,15}-[0-9]{1,10}$/;
const STALE_REFUSALS = [
  "operator_step_up_required",
  "invalid_transition",
  "disposition_required",
  "breach_assessment_required",
];

const keysOf = <T extends string>(labels: Record<T, string>) => Object.keys(labels) as T[];
const atTime = (iso: string) => `${formatUtc(iso)} (${formatLocal(iso)})`;

// The server treats an empty field as "leave it", so the handover only grows: a recorded box is
// locked and sent again, because unticking the last one would look saved and change nothing.
function CheckGroup<T extends string>({
  legend,
  labels,
  recorded,
  added,
  onChange,
}: {
  legend: string;
  labels: Record<T, string>;
  recorded: T[];
  added: T[];
  onChange: (next: T[]) => void;
}) {
  const toggle = (key: T) => onChange(added.includes(key) ? added.filter((k) => k !== key) : [...added, key]);
  return (
    <fieldset className="space-y-1">
      <legend className="text-sm font-medium">{legend}</legend>
      {keysOf(labels).map((key) => (
        <label key={key} className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={recorded.includes(key) || added.includes(key)}
            disabled={recorded.includes(key)}
            onChange={() => toggle(key)}
          />
          {labels[key]}
        </label>
      ))}
    </fieldset>
  );
}

export function TransitionDialog(props: TransitionDialogProps) {
  return props.open ? <TransitionForm {...props} /> : null;
}

function TransitionForm({ alert, action, agents, onClose, onDone, onStale }: TransitionDialogProps) {
  const stepUp = useStepUp();
  const assignable = useLoad(async () => (action === "assign" ? secopsApi.assignees() : []), [action]);
  const [assignee, setAssignee] = useState(alert.assignee_admin_id ?? "");
  const [disposition, setDisposition] = useState<Disposition | "">("");
  const [breachChoice, setBreach] = useState<BreachAssessment | "">("");
  const [checks, setChecks] = useState<CheckPerformed[]>([]);
  const [actions, setActions] = useState<ActionTaken[]>([]);
  const [typedRef, setExternalRef] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [deadline, setDeadline] = useState<string | null>(null);

  const finish = () => {
    onDone();
    onClose();
  };
  const breach = breachChoice || alert.breach_assessment || "";
  const externalRef = typedRef ?? alert.external_ref ?? "";
  const closing = action === "resolve";
  const highStakes = alert.severity === "high" || alert.severity === "critical";
  // Reopening reaches the entity again, so it costs what a lookup costs. The server asks by type
  // alone, so an erased key needs a receipt too.
  const reopensPanel = action === "reopen" && PANEL_TYPES.includes(alert.entity_type);
  const stepUpAction = closing && highStakes ? "close this alert" : reopensPanel ? "reopen this alert" : null;
  const breachRequired =
    closing && alert.severity === "critical" && (alert.category === "exfil" || alert.category === "database");
  const breachOpen = breach === "suspected" || breach === "confirmed";
  const refBad = externalRef !== "" && !EXTERNAL_REF.test(externalRef);
  const refCleared = alert.external_ref !== null && externalRef === "";
  const blocked =
    refBad ||
    refCleared ||
    !OFFERED[alert.state].includes(action) ||
    (closing && highStakes && !disposition) ||
    (breachRequired && !breach) ||
    (action === "assign" && (!assignable.data || assignable.error !== null));
  // The server refuses to hand an operator an alert about them.
  const offered = (assignable.data ?? []).filter(
    (agent) => alert.entity_type !== "operator" || agent.id !== alert.entity_key,
  );
  // A demoted assignee holds the alert until someone reassigns it, so their row stays.
  const holder = offered.some((a) => a.id === alert.assignee_admin_id) ? null : alert.assignee_admin_id;

  function body(): SecopsAlertTransitionRequest {
    if (action === "reopen") return { action };
    return {
      action,
      actions_taken: [...new Set([...alert.actions_taken, ...actions])],
      checks_performed: [...new Set([...alert.checks_performed, ...checks])],
      external_ref: externalRef || null,
      ...(action === "assign" && { assignee_admin_id: assignee || null }),
      ...(closing && { disposition: disposition || null, breach_assessment: breach || null }),
    };
  }

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      const request = body();
      const done = stepUpAction
        ? await stepUp("security_response", alert.id, stepUpAction, (receipt) =>
            secopsApi.transitionAlert(alert.id, request, receipt),
          )
        : await secopsApi.transitionAlert(alert.id, request);
      if (done === undefined) return;
      if (closing && done.breach_deadline_at) setDeadline(done.breach_deadline_at);
      else finish();
    } catch (e) {
      setError(refusalMessage(e));
      if (e instanceof Error && STALE_REFUSALS.includes(e.message)) onStale();
      if (e instanceof Error && e.message === "invalid_assignee") {
        assignable.reload();
        setAssignee(alert.assignee_admin_id ?? "");
      }
    } finally {
      setBusy(false);
    }
  }

  if (deadline) {
    return (
      <Modal title="Alert closed" onClose={finish}>
        <p className="text-sm">The 72-hour deadline ends at {atTime(deadline)}.</p>
        <div className="mt-4 flex justify-end">
          <Button onClick={finish}>Done</Button>
        </div>
      </Modal>
    );
  }

  // A step-up that finishes after the form unmounts would lose the deadline and the refresh.
  const dismiss = busy ? () => undefined : onClose;
  return (
    <Modal title={TITLE[action]} onClose={dismiss}>
      <div className="space-y-3">
        {action === "reopen" && <p className="text-sm">This alert goes back to the open queue.</p>}
        {action === "assign" &&
          (assignable.error ? (
            <LoadFailure what="who can be assigned" error={assignable.error} onRetry={assignable.reload} />
          ) : !assignable.data ? (
            <Spinner />
          ) : (
            <Field label="Assign to">
              <Select value={assignee} onChange={(e) => setAssignee(e.target.value)}>
                <option value="">Unassigned</option>
                {holder !== null && (
                  <option value={holder}>
                    {agents.find((agent) => agent.id === holder)?.display_name ?? "Current assignee"}
                  </option>
                )}
                {offered.map((agent) => (
                  <option key={agent.id} value={agent.id}>{agent.display_name}</option>
                ))}
              </Select>
            </Field>
          ))}
        {closing && (
          <>
            <Field label="Disposition">
              <Select value={disposition} onChange={(e) => setDisposition(e.target.value as Disposition | "")}>
                <option value="">{highStakes ? "Choose a disposition" : "None"}</option>
                {keysOf(DISPOSITION_LABEL).map((key) => (
                  <option key={key} value={key}>{DISPOSITION_LABEL[key]}</option>
                ))}
              </Select>
            </Field>
            <Field label="Breach assessment">
              <Select value={breach} onChange={(e) => setBreach(e.target.value as BreachAssessment | "")}>
                {!alert.breach_assessment && (
                  <option value="">{breachRequired ? "Choose an assessment" : "None"}</option>
                )}
                {keysOf(BREACH_LABEL).map((key) => (
                  <option key={key} value={key}>{BREACH_LABEL[key]}</option>
                ))}
              </Select>
            </Field>
            {breachOpen && (
              <p className="rounded-md border border-destructive/40 bg-destructive/5 p-3 text-sm">
                {alert.breach_deadline_at
                  ? `The 72-hour deadline ends at ${atTime(alert.breach_deadline_at)}.`
                  : "Closing starts the 72-hour countdown from the first moment of awareness."}
              </p>
            )}
          </>
        )}
        {action !== "reopen" && (
          <>
            <CheckGroup
              legend="Checks performed"
              labels={CHECK_LABEL}
              recorded={alert.checks_performed}
              added={checks}
              onChange={setChecks}
            />
            <CheckGroup
              legend="Actions taken"
              labels={ACTION_LABEL}
              recorded={alert.actions_taken}
              added={actions}
              onChange={setActions}
            />
            {alert.checks_performed.length + alert.actions_taken.length > 0 && (
              <p className="text-sm text-muted-foreground">Recorded checks and actions stay on this alert.</p>
            )}
            <Field label="Ticket reference">
              <Input
                value={externalRef}
                autoComplete="off"
                onChange={(e) => setExternalRef(e.target.value)}
              />
            </Field>
            {refBad && <p className="text-sm text-destructive">Use a ticket ID like SEC-1234.</p>}
            {refCleared && <p className="text-sm text-destructive">A recorded ticket can be replaced, not removed.</p>}
          </>
        )}
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        <div className="flex justify-end gap-2">
          <Button variant="outline" disabled={busy} onClick={onClose}>Cancel</Button>
          <Button disabled={busy || blocked} onClick={submit}>{SUBMIT_LABEL[action]}</Button>
        </div>
      </div>
    </Modal>
  );
}
