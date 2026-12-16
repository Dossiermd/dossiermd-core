import { useState } from "react";
import { useStepUp } from "@/components/OperatorStepUp";
import { toast } from "@/components/Toast";
import { Button, Field, Input, Modal, Select, Spinner } from "@/components/ui";
import { secopsApi } from "@/lib/secopsApi";
import { DURATION_LABEL, formatLocal, formatUtc, refusalMessage } from "@/lib/secopsLabels";
import type { BlockDuration, BlockLevel, SecopsBlockPreviewOut } from "@/lib/secopsTypes";
import { useLoad } from "@/lib/useLoad";
import { LoadFailure } from "./OverviewTab";

export interface BlockDialogProps {
  open: boolean;
  level: BlockLevel;
  networkKey: string;
  alertId?: string;
  /** Where the duration starts, e.g. an agent's proposal. The operator can still change it. */
  defaultDuration?: BlockDuration;
  onClose: () => void;
  onDone: () => void;
}

const DURATIONS = (Object.keys(DURATION_LABEL) as BlockDuration[]).map((value) => ({
  value,
  label: DURATION_LABEL[value],
}));
export const LEVEL_LABEL: Record<BlockLevel, string> = {
  network: "One IPv4 address or IPv6 /64",
  coarse: "An IPv4 /24 or IPv6 /48",
};

function coverageWarning(preview: SecopsBlockPreviewOut): string {
  if (preview.coverage_days === 0) {
    return "No data yet: no event has carried this key at this level, so this block may refuse nobody.";
  }
  if (preview.accounts_seen_lower_bound === null) {
    return "No data yet: the account count is unavailable, so nobody can say who this block would hit.";
  }
  const days = preview.coverage_days === 1 ? "1 day" : `${preview.coverage_days} days`;
  return `No data yet: only ${days} of data so far, short of a full week.`;
}

export function BlockDialog(props: BlockDialogProps) {
  return props.open ? <BlockForm {...props} /> : null;
}

function BlockForm({ level, networkKey, alertId, defaultDuration, onClose, onDone }: BlockDialogProps) {
  const stepUp = useStepUp();
  const preview = useLoad(() => secopsApi.blockPreview(level, networkKey), [level, networkKey]);
  const [target] = useState(() => alertId ?? crypto.randomUUID());
  const [duration, setDuration] = useState<BlockDuration>(defaultDuration ?? "1h");
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const phrase = preview.data?.confirmation_phrase ?? null;

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      const body = {
        target,
        alert_id: alertId ?? null,
        level,
        network_key: networkKey,
        duration,
        confirmation: phrase === null ? null : typed,
      };
      const done = await stepUp("security_response", target, "block this network", (receipt) =>
        secopsApi.createBlock(body, receipt),
      );
      if (done === undefined) return;
      toast(`Blocked until ${formatUtc(done.expires_at)} (${formatLocal(done.expires_at)}).`);
      onDone();
      onClose();
    } catch (e) {
      setError(refusalMessage(e));
      // Coverage changed since the preview, so the phrase field has to appear.
      if (e instanceof Error && e.message === "coverage_confirmation_required") preview.reload();
    } finally {
      setBusy(false);
    }
  }

  // A step-up that finishes after the form unmounts would lose the action's result.
  const dismiss = busy ? () => undefined : onClose;
  return (
    <Modal title="Block network" onClose={dismiss}>
      {preview.error ? (
        <LoadFailure what="this network's preview" error={preview.error} onRetry={preview.reload} />
      ) : !preview.data ? (
        <Spinner />
      ) : (
        <div className="space-y-3">
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            <dt className="text-muted-foreground">Network</dt>
            <dd className="font-mono">{preview.data.label}</dd>
            <dt className="text-muted-foreground">Covers</dt>
            <dd>{LEVEL_LABEL[level]}</dd>
            <dt className="text-muted-foreground">Accounts seen on sign-in or refresh</dt>
            <dd>{preview.data.accounts_seen_lower_bound ?? "Unknown"}</dd>
          </dl>
          <ul className="list-disc space-y-1 pl-5 text-sm">
            <li>This count is a lower bound.</li>
            <li>An IPv6 /64 is easy to step around.</li>
            <li>This key belongs to this level, so it can't be used for a block at the other level.</li>
            <li>On an install that can't verify client addresses, a block refuses nobody. Check the client identity posture.</li>
          </ul>
          {!preview.data.coverage_complete && (
            <p className="rounded-md border border-destructive/40 bg-destructive/5 p-3 text-sm">
              {coverageWarning(preview.data)}
            </p>
          )}
          <Field label="Duration">
            <Select value={duration} onChange={(e) => setDuration(e.target.value as BlockDuration)}>
              {DURATIONS.map((d) => (
                <option key={d.value} value={d.value}>{d.label}</option>
              ))}
            </Select>
          </Field>
          {phrase !== null && (
            <Field label={`Type "${phrase}" to confirm`}>
              <Input value={typed} autoComplete="off" onChange={(e) => setTyped(e.target.value)} />
            </Field>
          )}
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
          <div className="flex justify-end gap-2">
            <Button variant="outline" disabled={busy} onClick={onClose}>Cancel</Button>
            <Button
              variant="destructive"
              disabled={busy || (phrase !== null && typed !== phrase)}
              onClick={submit}
            >
              Block network
            </Button>
          </div>
        </div>
      )}
    </Modal>
  );
}
