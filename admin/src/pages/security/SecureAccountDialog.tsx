import { useState } from "react";
import { useStepUp } from "@/components/OperatorStepUp";
import { Button, Modal } from "@/components/ui";
import { secopsApi, type SecopsPlantedEndedOut, type SecureAccountResult } from "@/lib/secopsApi";
import { formatDateTime } from "@/lib/format";
import { refusalMessage } from "@/lib/secopsLabels";
import type { NoticeOutcome } from "@/lib/secopsTypes";

/** Never claims an email arrived: `sent` only means a relay took it. */
export const NOTICE_COPY: Record<NoticeOutcome, string> = {
  sent: "The notice was handed to the mail service. That doesn't prove it arrived.",
  failed: "The notice could not be sent. Contact the person another way.",
  not_configured: "Mail isn't set up here, so no notice went out. Contact the person another way.",
  uncertain: "We can't tell whether the notice went out. Contact the person another way.",
  pending: "The notice is still sending, and nothing has confirmed it yet.",
};

export const REISSUED_PHRASE_NOTE =
  "Securing does not end a reissued recovery phrase. An owner of the family should change its keys in the app, under Security.";

export const CHANGES_STAY =
  "Break-glass grants that other admins set up stay as this account left them. You'll see a list, and the admins of each family get a notice to check them.";

export interface SecureAccountDialogProps {
  open: boolean;
  userId: string;
  alertId?: string;
  onClose: () => void;
  onDone: () => void;
}

export const plural = (count: number, noun: string) => `${count} ${noun}${count === 1 ? "" : "s"}`;

const PLANTED_LINES: [Exclude<keyof SecopsPlantedEndedOut, "failed" | "emergency_changes">, string, string][] = [
  ["document_links", "document share link", "ended"],
  ["report_links", "report share link", "ended"],
  ["intake_links", "intake link", "ended"],
  ["connection_codes", "connection code", "ended"],
  ["claim_grants", "claim grant", "ended"],
  ["emergency_grants", "break-glass grant", "switched off"],
  ["emergency_requests", "break-glass request", "cancelled"],
  ["invitations", "invitation", "cancelled"],
  ["schedules_paused", "report schedule", "paused"],
];

export const PLANTED_NONE = "Nothing else this account set up was still live.";
export const PLANTED_FAILED =
  "Some of what this account set up could not be ended, so it may still work. Check the person's share links, " +
  "intake links, connection codes, claim grants, break-glass grants and requests, invitations and report schedules.";

/** Ids only: an operator never learns whom a grant covers. */
export const CHANGES_INTRO =
  "This account also changed break-glass grants that other admins set up. They stay as it left them. " +
  "The admins of each family got a notice to check them:";
export const CHANGES_UNKNOWN =
  "We couldn't list the break-glass grants of other admins that this account changed, so nobody got a notice. " +
  "Secure the account again to get the list.";
const CHANGE_STATE = { on: "switched on", off: "switched off", deleted: "deleted" };

function EmergencyChanges({ changes }: { changes: SecopsPlantedEndedOut["emergency_changes"] }) {
  if (changes === null) return <p className="mt-3 text-sm text-destructive">{CHANGES_UNKNOWN}</p>;
  if (changes.length === 0) return null;
  return (
    <>
      <p className="mt-3 text-sm">{CHANGES_INTRO}</p>
      <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">
        {changes.map((change) => (
          <li key={change.grant_id} className="break-words">
            {`Family ${change.family_id}, grant ${change.grant_id}: ${CHANGE_STATE[change.state]}, last changed ${formatDateTime(change.changed_at)}.`}
          </li>
        ))}
      </ul>
    </>
  );
}

function resultLines(result: SecureAccountResult): string[] {
  const planted = PLANTED_LINES.filter(([key]) => result.planted[key] > 0).map(
    ([key, noun, verb]) => `${plural(result.planted[key], noun)} ${verb}.`,
  );
  if (planted.length === 0 && !result.planted.failed) planted.push(PLANTED_NONE);
  return [
    result.sessions_revoked ? "Every session was ended." : "Sessions were not ended.",
    `${plural(result.tokens_revoked, "API token")} revoked.`,
    `${plural(result.passkeys_removed, "passkey")} removed.`,
    result.password_invalidated ? "The password no longer works." : "The password was not changed.",
    ...planted,
  ];
}

export function SecureAccountDialog(props: SecureAccountDialogProps) {
  return props.open ? <SecureAccountForm {...props} /> : null;
}

function SecureAccountForm({ userId, alertId, onClose, onDone }: SecureAccountDialogProps) {
  const stepUp = useStepUp();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<SecureAccountResult | null>(null);

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      // The receipt pays for this account only; the alert is evidence, and must name it.
      const done = await stepUp("security_response", userId, "secure this account", (receipt) =>
        secopsApi.secureAccount({ target: userId, alert_id: alertId ?? null, user_id: userId }, receipt),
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
      <Modal title="Account secured" onClose={finish}>
        <ul className="space-y-1 text-sm">
          {resultLines(result).map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
        {result.planted.failed && <p className="mt-3 text-sm text-destructive">{PLANTED_FAILED}</p>}
        <EmergencyChanges changes={result.planted.emergency_changes} />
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
    <Modal title="Secure this account" onClose={dismiss}>
      <p className="text-sm">
        This ends every session, revokes every API token, removes every passkey and stops the password working.
        The person gets back in with a mailbox reset.
      </p>
      <p className="mt-3 text-sm">
        It also ends the share links, intake links, connection codes, claim grants and break-glass grants this account
        set up, cancels the invitations and break-glass requests it sent and pauses its report schedules.
      </p>
      <ul className="mt-3 list-disc space-y-1 pl-5 text-sm">
        <li>Unsent entries on this person's phones will be lost, because their devices are signed out.</li>
        <li>Their two-factor setup stays. If an attacker enrolled it, the person will need support.</li>
        <li>{REISSUED_PHRASE_NOTE}</li>
        <li>{CHANGES_STAY}</li>
      </ul>
      {error && <p role="alert" className="mt-3 text-sm text-destructive">{error}</p>}
      <div className="mt-4 flex justify-end gap-2">
        <Button variant="outline" disabled={busy} onClick={onClose}>Cancel</Button>
        <Button variant="destructive" disabled={busy} onClick={submit}>Secure account</Button>
      </div>
    </Modal>
  );
}
