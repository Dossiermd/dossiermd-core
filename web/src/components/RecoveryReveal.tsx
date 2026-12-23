import { Check, Copy, KeyRound, ShieldAlert } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { eeWeb } from "#extension/web";
import { Button } from "@/components/ui/button";
import { useClipboard } from "@/lib/clipboard";
import type { Schemas } from "@/lib/schema";
import type { OpaqueSignupResult } from "@/lib/api";
import { useAuth } from "@/providers/AuthProvider";
import { browserSession } from "@/lib/browserSession";

export function useRegistrationRecovery(destination = "/") {
  const navigate = useNavigate();
  const { refreshUser } = useAuth();
  const [recoveryCode, setRecoveryCode] = useState<string | null>(null);
  const [keysNotStored, setKeysNotStored] = useState(false);

  const completeRegistration = (res: OpaqueSignupResult | Schemas["BrowserSignupLinkOut"]) => {
    setKeysNotStored("keys_not_stored" in res && res.keys_not_stored === true);
    setRecoveryCode(res.recovery_code!);
  };

  const onContinue = async () => {
    browserSession.acknowledgeRecovery();
    await refreshUser();
    navigate(destination, { replace: true });
  };

  return { recoveryCode, keysNotStored, completeRegistration, onContinue };
}

/**
 * Surfaces a one-time recovery code in plain language. The crypto underneath is
 * never mentioned — the user just learns "save this, it's how you get back in."
 */
export function RecoveryReveal({
  code,
  onContinue,
  continueLabel = "Continue to DossierMD",
}: {
  code: string;
  onContinue: () => void;
  // The confirm-button label. Defaults to the registration copy; reissue passes "Done".
  continueLabel?: string;
}) {
  const [acknowledged, setAcknowledged] = useState(false);
  // "Copied" only after the browser really copied; otherwise say so (the words are on screen).
  // useClipboard clears its flip-back timer on unmount: the page usually moves on within 2 s.
  const { copied: copiedText, failed: failedText, copy: copyText } = useClipboard();
  const copied = copiedText === code;
  const failed = failedText === code;

  const words = code.split(/\s+/).filter(Boolean);

  return (
    <div className="space-y-5">
      <div className="flex items-start gap-3 rounded-lg border border-ochre/40 bg-ochre-tint p-4">
        <ShieldAlert className="mt-0.5 size-5 shrink-0 text-ochre" />
        <div className="text-sm">
          <p className="font-semibold text-foreground">Save your recovery phrase</p>
          <p className="mt-1 text-muted-foreground">
            Write these {words.length} words down in order. If you forget your password and have no
            other signed-in device, you need this phrase to reset it and keep your records.
            {!eeWeb.managedService && " It also restores your data from a backup or onto a new server."} We
            can’t see it or recover it for you, and we won’t show it again.
          </p>
        </div>
      </div>

      <div className="rounded-lg border bg-muted p-4">
        <div className="mb-3 flex items-center gap-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">
          <KeyRound className="size-3.5" /> Recovery phrase
        </div>
        <ol className="grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-3">
          {words.map((word, i) => (
            <li key={i} className="flex items-baseline gap-2 font-mono text-sm">
              <span className="w-5 shrink-0 text-right text-xs text-muted-foreground">{i + 1}.</span>
              <span className="font-medium">{word}</span>
            </li>
          ))}
        </ol>
        <Button variant="outline" size="sm" className="mt-4" onClick={() => void copyText(code)}>
          {copied ? <Check className="text-success" /> : <Copy />}
          {copied ? "Copied" : "Copy phrase"}
        </Button>
        {/* Success is announced here too: the button's label change isn't reliably read out. */}
        <p role="status" className={failed ? "mt-2 text-xs text-muted-foreground" : "sr-only"}>
          {failed
            ? "Couldn't copy — write the words down from the list above."
            : copied
              ? "Recovery phrase copied"
              : ""}
        </p>
      </div>

      <label className="flex items-start gap-3 text-sm">
        <input
          type="checkbox"
          checked={acknowledged}
          onChange={(e) => setAcknowledged(e.target.checked)}
          className="mt-0.5 size-4 rounded border-input text-primary focus-visible:ring-2 focus-visible:ring-ring"
        />
        <span>I’ve saved my recovery phrase somewhere safe.</span>
      </label>

      <Button className="w-full" disabled={!acknowledged} onClick={onContinue}>
        {continueLabel}
      </Button>
    </div>
  );
}
