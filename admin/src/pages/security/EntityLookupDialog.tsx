import { useState } from "react";
import { useStepUp } from "@/components/OperatorStepUp";
import { Button, Field, Input, Modal, Select } from "@/components/ui";
import { secopsApi } from "@/lib/secopsApi";
import { refusalMessage } from "@/lib/secopsLabels";
import type { LookupReason, SecopsEntityOut } from "@/lib/secopsTypes";

export interface EntityLookupDialogProps {
  open: boolean;
  onClose: () => void;
  onResult: (entity: SecopsEntityOut) => void;
}

type LookupKind = "email" | "ip";

const REASONS: { value: LookupReason; label: string }[] = [
  { value: "user_report", label: "The person reported a problem" },
  { value: "incident", label: "An open incident" },
  { value: "support_ticket", label: "A request for help" },
  { value: "legal_request", label: "A legal request" },
];
const MIN_VALUE = 3;
const MAX_VALUE = 320;

export function EntityLookupDialog(props: EntityLookupDialogProps) {
  return props.open ? <LookupForm {...props} /> : null;
}

function LookupForm({ onClose, onResult }: EntityLookupDialogProps) {
  const stepUp = useStepUp();
  const [kind, setKind] = useState<LookupKind>("email");
  const [value, setValue] = useState("");
  const [reason, setReason] = useState<LookupReason | "">("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const trimmed = value.trim();

  async function submit() {
    if (!reason) return;
    setBusy(true);
    setError(null);
    try {
      const target = crypto.randomUUID();
      const done = await stepUp("security_response", target, "look this up", (receipt) =>
        secopsApi.lookupEntity({ target, kind, value: trimmed, reason }, receipt),
      );
      if (done !== undefined) onResult(done);
    } catch (e) {
      setError(refusalMessage(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title="Look up account or network" onClose={onClose}>
      <div className="space-y-3">
        <p className="text-sm">Lookups are audited, with the reason you choose.</p>
        <Field label="Look up by">
          <Select value={kind} onChange={(e) => setKind(e.target.value as LookupKind)}>
            <option value="email">Email address</option>
            <option value="ip">IP address</option>
          </Select>
        </Field>
        <Field label={kind === "email" ? "Email address" : "IP address"}>
          <Input
            value={value}
            maxLength={MAX_VALUE}
            autoComplete="off"
            onChange={(e) => setValue(e.target.value)}
          />
        </Field>
        <Field label="Reason">
          <Select value={reason} onChange={(e) => setReason(e.target.value as LookupReason | "")}>
            <option value="">Choose a reason</option>
            {REASONS.map((r) => (
              <option key={r.value} value={r.value}>{r.label}</option>
            ))}
          </Select>
        </Field>
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button disabled={busy || !reason || trimmed.length < MIN_VALUE} onClick={submit}>Look up</Button>
        </div>
      </div>
    </Modal>
  );
}
