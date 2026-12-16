import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { FormError } from "@/components/ui/form-error";
import { Spinner } from "@/components/ui/feedback";
import { SIGNIN_ATTEMPT_ENDED } from "@/components/TwoFactorCodeStep";
import { ApiError, NetworkError, signinAbandoned } from "@/lib/api";
import { PASSKEY_FACTOR_CANCELLED, PASSKEY_FACTOR_UNAVAILABLE } from "@/lib/authMessages";

/** The challenge itself has died: only a fresh password step can continue. */
export function passkeyFactorRestartMessage(err: unknown): string | null {
  if (signinAbandoned(err)) return err.message;
  if (!(err instanceof ApiError) || (err.status !== 400 && err.status !== 401)) return null;
  return err.message === "invalid challenge" || err.message.endsWith("sign in again")
    ? SIGNIN_ATTEMPT_ENDED : null;
}

/** DossierMD's own answer, or what the browser's ceremony ended in. */
export function passkeyFactorMessage(err: unknown): string {
  if (err instanceof ApiError || err instanceof NetworkError) return err.message;
  const name = (err as { name?: unknown } | null)?.name;
  return name === "NotAllowedError" || name === "AbortError" ? PASSKEY_FACTOR_CANCELLED : PASSKEY_FACTOR_UNAVAILABLE;
}

/** The passkey check after a correct password, shared by sign-in and invite acceptance. The
 *  ceremony starts by itself; this is what the person sees around it and how they try again. */
export function PasskeyFactorStep({ busy, error, onRetry, onBack, retryDisabled = false, retryLabel = "Use a passkey" }: {
  busy: boolean;
  error: string | null;
  onRetry: () => void;
  onBack: () => void;
  retryDisabled?: boolean;
  retryLabel?: string;
}) {
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">Confirm it's you with your passkey to finish signing in.</p>
      <FormError message={error} />
      {error === PASSKEY_FACTOR_UNAVAILABLE && <Link to="/forgot" className="text-sm text-primary underline">Reset password</Link>}
      <Button type="button" className="w-full" disabled={busy || retryDisabled} aria-busy={busy} onClick={onRetry}>
        {busy && <Spinner decorative className="size-4 text-primary-foreground" />}
        {retryLabel}
      </Button>
      <button type="button" disabled={busy}
        className="block w-full text-center text-sm text-muted-foreground hover:text-foreground"
        onClick={onBack}>
        Back
      </button>
    </div>
  );
}
