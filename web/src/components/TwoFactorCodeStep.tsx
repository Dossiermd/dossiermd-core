import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { FormError } from "@/components/ui/form-error";
import { Field } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/feedback";
import { ApiError, signinAbandoned } from "@/lib/api";

export const SIGNIN_ATTEMPT_ENDED = "This sign-in attempt is no longer valid. Sign in again.";

/** Twin of Android ui/MainViewModel.kt `twofaSignInFailure` ↔ iOS App/MainViewModel.swift `twofaSignInFailure`. */
export function twoFactorRestartMessage(err: unknown): string | null {
  if (signinAbandoned(err)) return err.message;
  if (!(err instanceof ApiError) || err.status !== 401) return null;
  return err.message === "invalid challenge" || err.message.endsWith("sign in again")
    ? SIGNIN_ATTEMPT_ENDED : null;
}

/** The authenticator/recovery-code step shared by sign-in and invite acceptance. */
export function TwoFactorCodeStep({ busy, error, onVerify, onBack, retryDisabled = false, verifyLabel = "Verify" }: {
  busy: boolean;
  error: string | null;
  onVerify: (code: string) => void;
  onBack: () => void;
  retryDisabled?: boolean;
  verifyLabel?: string;
}) {
  const id = useId();
  const [code, setCode] = useState("");
  return (
    <form onSubmit={(e) => { e.preventDefault(); if (!busy && !retryDisabled) onVerify(code.trim()); }} className="space-y-4">
      <p className="text-sm text-muted-foreground">
        Enter the 6-digit code from your authenticator app (or a recovery code).
      </p>
      <Field label="Authentication code" htmlFor={id}>
        <Input
          id={id}
          inputMode="numeric"
          autoComplete="one-time-code"
          // eslint-disable-next-line jsx-a11y/no-autofocus
          autoFocus
          required
          disabled={busy}
          value={code}
          onChange={(e) => setCode(e.target.value)}
        />
      </Field>
      <FormError message={error} />
      <Button type="submit" className="w-full" disabled={busy || retryDisabled} aria-busy={busy}>
        {busy && <Spinner decorative className="size-4 text-primary-foreground" />}
        {verifyLabel}
      </Button>
      <button type="button" disabled={busy}
        className="block w-full text-center text-sm text-muted-foreground hover:text-foreground"
        onClick={onBack}>
        Back
      </button>
    </form>
  );
}
