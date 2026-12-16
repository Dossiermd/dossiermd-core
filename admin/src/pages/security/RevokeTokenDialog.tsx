import { useState } from "react";
import { useStepUp } from "@/components/OperatorStepUp";
import { Button, Modal } from "@/components/ui";
import { secopsApi } from "@/lib/secopsApi";
import { formatLocal, formatUtc, refusalMessage } from "@/lib/secopsLabels";
import type { SecopsRevokeTokenOut } from "@/lib/secopsTypes";
import { NOTICE_COPY } from "./SecureAccountDialog";

export interface RevokeTokenDialogProps {
  open: boolean;
  tokenId: string;
  alertId?: string;
  onClose: () => void;
  onDone: () => void;
}

export function RevokeTokenDialog(props: RevokeTokenDialogProps) {
  return props.open ? <RevokeTokenForm {...props} /> : null;
}

function RevokeTokenForm({ tokenId, alertId, onClose, onDone }: RevokeTokenDialogProps) {
  const stepUp = useStepUp();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<SecopsRevokeTokenOut | null>(null);

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      // The receipt pays for this token only; the alert is evidence, and must name it or its owner.
      const done = await stepUp("security_response", tokenId, "revoke this token", (receipt) =>
        secopsApi.revokeToken({ target: tokenId, alert_id: alertId ?? null, token_id: tokenId }, receipt),
      );
      if (done !== undefined) setResult(done);
    } catch (e) {
      setError(refusalMessage(e));
    } finally {
      setBusy(false);
    }
  }

  if (result) {
    const finish = () => {
      onDone();
      onClose();
    };
    return (
      <Modal title="Token revoked" onClose={finish}>
        <p className="text-sm">
          Revoked at {formatUtc(result.revoked_at)} ({formatLocal(result.revoked_at)}).
        </p>
        <p className="mt-3 text-sm">{NOTICE_COPY[result.notice]}</p>
        <div className="mt-4 flex justify-end">
          <Button onClick={finish}>Done</Button>
        </div>
      </Modal>
    );
  }

  // A step-up that finishes after the form unmounts would lose the action's result.
  const dismiss = busy ? () => undefined : onClose;
  return (
    <Modal title="Revoke this token" onClose={dismiss}>
      <p className="text-sm">
        Apps using this token stop working. The person's other tokens and their sign-in stay as they are.
      </p>
      {error && <p role="alert" className="mt-3 text-sm text-destructive">{error}</p>}
      <div className="mt-4 flex justify-end gap-2">
        <Button variant="outline" disabled={busy} onClick={onClose}>Cancel</Button>
        <Button variant="destructive" disabled={busy} onClick={submit}>Revoke token</Button>
      </div>
    </Modal>
  );
}
