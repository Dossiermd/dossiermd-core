/**
 * The ONE operator passkey prompt: sign-in and enrollment and fresh step-up
 * all reuse it. It only asks; the caller runs the ceremony (operatorFactors codec +
 * the authenticator) from `onAccept`, so every authenticator call follows an explicit user
 * gesture. It makes no network, storage or navigator call itself.
 */
import { useId } from "react";
import { Button, Modal } from "./ui";

export function OperatorFactorPrompt({
  title,
  description,
  actionLabel,
  busy = false,
  error = null,
  onAccept,
  onCancel,
}: {
  title: string;
  description: string;
  actionLabel: string;
  /** A ceremony is in flight: a second gesture must not start another one. */
  busy?: boolean;
  error?: string | null;
  onAccept: () => void;
  onCancel: () => void;
}) {
  // The console Modal owns focus: initial focus, trap, Escape -> onCancel, focus restore.
  const descriptionId = useId();
  return (
    <Modal title={title} onClose={onCancel} describedBy={descriptionId}>
      <p id={descriptionId} className="text-sm text-muted-foreground">
        {description}
      </p>
      {error && (
        <p role="alert" className="mt-3 text-sm text-destructive">
          {error}
        </p>
      )}
      <div className="mt-5 flex justify-end gap-2">
        <Button variant="outline" onClick={onCancel}>
          Cancel
        </Button>
        <Button onClick={onAccept} disabled={busy} aria-busy={busy || undefined}>
          {actionLabel}
        </Button>
      </div>
    </Modal>
  );
}
