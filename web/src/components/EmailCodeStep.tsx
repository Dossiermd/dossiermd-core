import { useEffect, useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { useAuthRetry } from "@/lib/useAuthRetry";
import {
  codeErrorMessage,
  codeSentCopy,
  isCompleteCode,
  normalizeCode,
  RESEND_COPY,
} from "@/lib/emailVerification";

export function EmailCodeStep({
  email,
  onSubmit,
  onResend,
  onBack,
  backLabel = "Use a different email",
  submitLabel = "Continue",
  sentCopy = codeSentCopy(email),
  submitErrorCopy = "Could not create your account.",
  resendSuccessCopy = "Sent.",
  resendErrorCopy = "Could not create your account.",
}: {
  email: string;
  onSubmit: (code: string) => Promise<void>;
  onResend: () => Promise<void>;
  onBack?: () => void;
  backLabel?: string;
  submitLabel?: string;
  sentCopy?: string;
  submitErrorCopy?: string;
  resendSuccessCopy?: string;
  resendErrorCopy?: string;
}) {
  const id = useId();
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [cooldown, setCooldown] = useState(false);
  const [sent, setSent] = useState(false);
  const retry = useAuthRetry(email);

  useEffect(() => {
    if (!cooldown) return;
    const timer = setTimeout(() => setCooldown(false), 30_000);
    return () => clearTimeout(timer);
  }, [cooldown]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || !retry.canRetry("confirm") || !isCompleteCode(value)) return;
    setBusy(true);
    setError(null);
    try {
      await onSubmit(normalizeCode(value));
      retry.clear("confirm");
    } catch (err) {
      if (!retry.record("confirm", err)) setError(codeErrorMessage(err) ?? submitErrorCopy);
    } finally {
      setBusy(false);
    }
  };

  const resend = async () => {
    if (busy || cooldown || !retry.canRetry("resend")) return;
    setBusy(true);
    setCooldown(true);
    setSent(false);
    setError(null);
    try {
      await onResend();
      retry.clear("resend");
      setSent(true);
    } catch (err) {
      if (!retry.record("resend", err)) setError(codeErrorMessage(err) ?? resendErrorCopy);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-4">
      <p className="text-sm text-muted-foreground">{sentCopy}</p>
      <Field label="Code" htmlFor={id}>
        <Input
          id={id}
          inputMode="numeric"
          autoComplete="one-time-code"
          maxLength={11}
          aria-label="6-digit code"
          value={value}
          onChange={(e) => setValue(e.target.value)}
        />
      </Field>
      <FormError message={error} />
      <FormError message={retry.message("confirm")} />
      <FormError message={retry.message("resend")} />
      <Button type="submit" className="w-full" disabled={busy || !retry.canRetry("confirm") || !isCompleteCode(value)} aria-busy={busy}>
        {busy && <Spinner decorative className="size-4 text-primary-foreground" />}
        {retry.label("confirm", submitLabel)}
      </Button>
      <Button type="button" variant="link" disabled={busy || cooldown || !retry.canRetry("resend")} onClick={resend}>
        {retry.label("resend", RESEND_COPY)}
      </Button>
      {sent && <p className="text-sm text-muted-foreground" role="status">{resendSuccessCopy}</p>}
      {onBack && (
        <Button type="button" variant="link" disabled={busy} onClick={onBack}>
          {backLabel}
        </Button>
      )}
    </form>
  );
}
