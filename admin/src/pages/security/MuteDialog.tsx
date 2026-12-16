import { useMemo, useState } from "react";
import { useStepUp } from "@/components/OperatorStepUp";
import { toast } from "@/components/Toast";
import { Button, Field, Input, Modal, Select } from "@/components/ui";
import { secopsApi } from "@/lib/secopsApi";
import { formatLocal, formatUtc, refusalMessage } from "@/lib/secopsLabels";
import type {
  AlertState,
  EntityType,
  MuteReason,
  SecopsAlertListOut,
  SecopsAlertOut,
  SecopsRuleOut,
} from "@/lib/secopsTypes";
import { useLoad } from "@/lib/useLoad";
import { useRoleAtLeast } from "@/providers/AuthProvider";

export interface MuteDialogProps {
  open: boolean;
  rule: SecopsRuleOut;
  onClose: () => void;
  onDone: () => void;
}

export const MUTE_REASON_LABEL: Record<MuteReason, string> = {
  known_test: "A known test",
  noisy_rule: "A noisy rule",
  planned_maintenance: "Planned maintenance",
  false_positive_pattern: "A false positive pattern",
};

const MAX_DAYS = 30;
const DEFAULT_DAYS = "7";
const ALERT_LIMIT = 200;
// 2000 rows a state, four rules at the 500-row active cap. Past that the dialog says the list is short.
const MAX_ALERT_PAGES = 10;
const UNRESOLVED: AlertState[] = ["open", "acknowledged"];
const WHOLE_RULE = "";
const UUID_KEY = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const HASH_KEY = /^[0-9a-f]{64}$/;
const NAMESPACE_KEY = /^(family|totp|inbound_address|other)$/;
// The key forms which SecopsMuteRequest enforces: a summary row, an erased key and a cleared
// key match none of them. A literal `instance` key stays out because the whole rule already covers
// it; `exfil.key_sweep` keys each alert by namespace, so one sweep can be muted without the others.
const MUTE_KEY_FORM: Partial<Record<EntityType, RegExp>> = {
  account: UUID_KEY,
  operator: UUID_KEY,
  subject: HASH_KEY,
  network: HASH_KEY,
  coarse: HASH_KEY,
  token: HASH_KEY,
  family: HASH_KEY,
  instance: NAMESPACE_KEY,
};

async function alertPages(state: AlertState, rule: SecopsRuleOut) {
  const items: SecopsAlertOut[] = [];
  let offset: number | null = 0;
  for (let page = 0; page < MAX_ALERT_PAGES && offset !== null; page++) {
    const list: SecopsAlertListOut = await secopsApi.alerts({ state, category: rule.category, limit: ALERT_LIMIT, offset });
    items.push(...list.items);
    offset = list.next_offset;
  }
  return { items, cutShort: offset !== null };
}

// `/alerts` has no rule filter, and a rule's alerts are the only place an operator sees a key.
async function muteableAlerts(rule: SecopsRuleOut) {
  const lists = await Promise.all(UNRESOLVED.map((state) => alertPages(state, rule)));
  const matching = lists
    .flatMap((list) => list.items)
    .filter((alert) => alert.rule_id === rule.id && MUTE_KEY_FORM[alert.entity_type]?.test(alert.entity_key));
  // Offset paging over a live list can show one row on two pages.
  const items = [...new Map(matching.map((alert) => [alert.id, alert])).values()];
  return { items, cutShort: lists.some((list) => list.cutShort) };
}

export function MuteDialog(props: MuteDialogProps) {
  const isSuper = useRoleAtLeast("super_admin");
  return props.open && isSuper && !props.rule.unmutable ? <MuteForm {...props} /> : null;
}

function MuteForm({ rule, onClose, onDone }: MuteDialogProps) {
  const stepUp = useStepUp();
  const alerts = useLoad(() => muteableAlerts(rule), [rule.id, rule.category]);
  const [scope, setScope] = useState(WHOLE_RULE);
  const [days, setDays] = useState(DEFAULT_DAYS);
  const [reason, setReason] = useState<MuteReason | "">("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const count = /^\d{1,2}$/.test(days) ? Number(days) : 0;
  const daysValid = count >= 1 && count <= MAX_DAYS;
  const entity = alerts.data?.items.find((alert) => alert.id === scope) ?? null;
  // The target becomes the mute id, and a repeated id answers with the row already stored. A retry
  // after a lost response wants that; an edited form would silently keep the first attempt's terms.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const target = useMemo(() => crypto.randomUUID(), [scope, days, reason]);

  async function submit() {
    if (!reason) return;
    setBusy(true);
    setError(null);
    try {
      const body = {
        target,
        rule_id: rule.id,
        entity_type: entity?.entity_type ?? null,
        entity_key: entity?.entity_key ?? null,
        days: count,
        reason,
      };
      const done = await stepUp("security_response", target, "mute this rule", (receipt) =>
        secopsApi.createMute(body, receipt),
      );
      if (done === undefined) return;
      toast(`Muted until ${formatUtc(done.expires_at)} (${formatLocal(done.expires_at)}).`);
      onDone();
      onClose();
    } catch (e) {
      setError(refusalMessage(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title={`Mute ${rule.title}`} onClose={onClose}>
      <div className="space-y-3">
        <ul className="list-disc space-y-1 pl-5 text-sm">
          <li>New fires go to Suppressed until the mute ends. Alerts already open stay open.</li>
          {(rule.severity === "high" || rule.severity === "critical") && (
            <li>Muting a high or critical rule raises its own alert.</li>
          )}
        </ul>
        <Field label="What to mute">
          <Select value={scope} onChange={(e) => setScope(e.target.value)}>
            <option value={WHOLE_RULE}>The whole rule</option>
            {alerts.data?.items.map((alert) => (
              <option key={alert.id} value={alert.id}>{alert.entity_label}</option>
            ))}
          </Select>
        </Field>
        {alerts.error && (
          <p className="text-sm text-muted-foreground">
            This rule's alerts are unavailable, so only the whole rule can be muted.
          </p>
        )}
        {alerts.data?.cutShort && (
          <p className="text-sm text-muted-foreground">
            Only some of this rule's alerts are listed, so the entity you want may be missing.
          </p>
        )}
        <Field label="Days" hint={`1 to ${MAX_DAYS} days.`}>
          <Input
            type="number"
            min={1}
            max={MAX_DAYS}
            step={1}
            value={days}
            onChange={(e) => setDays(e.target.value)}
          />
        </Field>
        <Field label="Reason">
          <Select value={reason} onChange={(e) => setReason(e.target.value as MuteReason | "")}>
            <option value="">Choose a reason</option>
            {(Object.keys(MUTE_REASON_LABEL) as MuteReason[]).map((key) => (
              <option key={key} value={key}>{MUTE_REASON_LABEL[key]}</option>
            ))}
          </Select>
        </Field>
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        <div className="flex justify-end gap-2">
          <Button variant="outline" disabled={busy} onClick={onClose}>Cancel</Button>
          <Button disabled={busy || !daysValid || !reason} onClick={submit}>Mute</Button>
        </div>
      </div>
    </Modal>
  );
}
