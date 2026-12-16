import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { AuthLayout } from "@/components/AuthLayout";
import { NewPasswordField } from "@/components/NewPasswordField";
import { passwordResetError, PasswordResetOutcome } from "@/components/PasswordResetOutcome";
import { RESET_NEW_LINK } from "@/components/OpaqueResetFlow";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { ApiError, clearTokens } from "@/lib/api";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { newPasswordLengthError, RECOVERY_PHRASE_MISMATCH } from "@/lib/opaqueAccount";
import {
  pendingReleaseAt,
  RECOVERY_ESCROW_COPY as COPY,
  recoveryEscrowPhase,
  recoveryEscrowRefusal,
  remainingSeconds,
  timeRemainingLabel,
  withRelease,
} from "@/lib/recoveryEscrow";
import {
  checkRecoveryEscrow,
  finishRecoveryEscrow,
  forgetRecoveryRequest,
  hasUnconfirmedRecoveryStart,
  loadRecoveryRequest,
  type RecoveryRequest,
} from "@/lib/recoveryEscrowDevice";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { formatDateTime } from "@/lib/utils";

type View =
  | { state: "loading" }
  | { state: "none"; unconfirmed: boolean }
  | { state: "request"; request: RecoveryRequest }
  | { state: "closed" }
  | { state: "done" };

/** How often the waiting screen re-reads the clock (the label counts minutes at its finest). */
const TICK_MS = 30_000;

function escrowError(err: unknown): string {
  if (err instanceof ApiError) {
    const refusal = recoveryEscrowRefusal(err.status, err.detail);
    if (refusal) return refusal.message;
    return passwordResetError(err, true);
  }
  // The released key failed the family's check: no phrase was typed, so not the phrase's copy.
  if (err instanceof Error && err.message === RECOVERY_PHRASE_MISMATCH) return COPY.error_key_mismatch;
  if (err instanceof Error && err.name !== "NetworkError") return err.message;
  return passwordResetError(err, true);
}

/**
 * The 72-hour recovery on the device that started it (`/recovery`; rules and copy:
 * `lib/recoveryEscrow.ts`, the device record: `lib/recoveryEscrowDevice.ts`). It reads the
 * request kept in this browser, so it survives a reload: waiting until the release time, then a
 * new password to finish. It never shows a request it does not hold, and only the server decides
 * that the wait is over (a release before it answers 425 and the screen keeps waiting).
 */
export function RecoveryEscrowPage() {
  useFormatPreferences();
  const [view, setView] = useState<View>({ state: "loading" });
  const [now, setNow] = useState(() => Date.now());
  const [password, setPassword] = useState("");
  const [passwordError, setPasswordError] = useState<string>();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [forgetOpen, setForgetOpen] = useState(false);
  const retry = useAuthRetry("recovery-escrow");

  useEffect(() => {
    let live = true;
    void Promise.all([loadRecoveryRequest(), hasUnconfirmedRecoveryStart()]).then(([request, unconfirmed]) => {
      if (live) setView(request ? { state: "request", request } : { state: "none", unconfirmed });
    });
    return () => { live = false; };
  }, []);

  const waiting = view.state === "request" && recoveryEscrowPhase(view.request.releaseAt, now) === "waiting";
  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(() => setNow(Date.now()), TICK_MS);
    return () => clearInterval(timer);
  }, [waiting]);

  const setReleaseAt = useCallback((releaseAt: number) => {
    setNow(Date.now());
    setView((v) => (v.state === "request" ? { state: "request", request: { ...v.request, releaseAt } } : v));
  }, []);

  const check = async () => {
    if (view.state !== "request" || busy || !retry.canRetry("check")) return;
    setBusy(true);
    setError(null);
    try {
      const answer = await checkRecoveryEscrow(view.request);
      retry.clear("check");
      if (answer.state === "closed") setView({ state: "closed" });
      else if (answer.state === "waiting") setReleaseAt(answer.releaseAt);
      // Released early (this device's clock was behind): the release time has passed.
      else setReleaseAt(Math.floor(Date.now() / 1000));
    } catch (err) {
      if (!retry.record("check", err)) setError(escrowError(err));
    } finally {
      setBusy(false);
    }
  };

  const finish = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || !retry.canRetry("finish")) return;
    const short = newPasswordLengthError(password);
    if (short) { setPasswordError(short); return; }
    setBusy(true);
    setError(null);
    setPasswordError(undefined);
    try {
      await finishRecoveryEscrow({ newPassword: password });
      retry.clear("finish");
      setPassword("");
      // Every session of the account ended, this browser's included.
      clearTokens();
      setView({ state: "done" });
    } catch (err) {
      if (retry.record("finish", err)) return;
      const refusal = err instanceof ApiError ? recoveryEscrowRefusal(err.status, err.detail) : null;
      if (refusal?.outcome === "closed") { setPassword(""); setView({ state: "closed" }); return; }
      if (refusal?.outcome === "wait") {
        const at = pendingReleaseAt((err as ApiError).detail);
        if (at !== null) setReleaseAt(at);
      }
      setError(escrowError(err));
    } finally {
      setBusy(false);
    }
  };

  const forget = async () => {
    await forgetRecoveryRequest();
    setForgetOpen(false);
    setPassword("");
    setError(null);
    setView({ state: "none", unconfirmed: await hasUnconfirmedRecoveryStart() });
  };

  if (view.state === "done") return <PasswordResetOutcome heldUntil={null} />;

  const footer = <Link to="/login" className="font-medium text-primary hover:underline">Back to sign in</Link>;

  if (view.state === "loading") {
    return (
      <AuthLayout title={COPY.page_title} subtitle="" footer={footer}>
        <Spinner className="size-5" />
      </AuthLayout>
    );
  }

  if (view.state === "none" || view.state === "closed") {
    const none = view.state === "none";
    return (
      <AuthLayout title={none ? COPY.none_title : COPY.closed_title} subtitle={none ? COPY.none_body : COPY.closed_body} footer={footer}>
        <div data-testid={none ? "recovery.none" : "recovery.closed"} className="space-y-2 text-sm text-muted-foreground">
          {view.state === "none" && view.unconfirmed && <p data-testid="recovery.unconfirmed">{COPY.start_unconfirmed}</p>}
          <p>
            <Link to="/forgot" className="font-medium text-primary hover:underline">{RESET_NEW_LINK}</Link>
          </p>
          <p>
            <Link to="/help/recovery-and-access" className="font-medium text-primary hover:underline">{COPY.help_link}</Link>
          </p>
        </div>
      </AuthLayout>
    );
  }

  const { request } = view;
  const release = formatDateTime(new Date(request.releaseAt * 1000).toISOString());
  const forgetControls = (
    <>
      <Button type="button" variant="ghost" disabled={busy} onClick={() => setForgetOpen(true)}>{COPY.forget_button}</Button>
      <ConfirmDialog
        open={forgetOpen}
        onOpenChange={setForgetOpen}
        title={COPY.forget_button}
        description={COPY.forget_confirm}
        confirmLabel={COPY.forget_confirm_button}
        destructive
        onConfirm={() => void forget()}
      />
    </>
  );

  if (waiting) {
    return (
      <AuthLayout title={COPY.waiting_title} subtitle={withRelease(COPY.waiting_body, release)} footer={footer}>
        <Card data-testid="recovery.waiting">
          <CardContent className="space-y-4 pt-5 text-sm text-muted-foreground">
            <p className="text-base font-medium text-foreground" role="status">
              {timeRemainingLabel(remainingSeconds(request.releaseAt, now))}
            </p>
            <p>{COPY.waiting_keep_browser}</p>
            <p>{COPY.waiting_cancel_note}</p>
            <FormError message={retry.message("check") ?? error} />
            <div className="flex flex-wrap gap-2">
              <Button type="button" variant="outline" disabled={busy || !retry.canRetry("check")} onClick={() => void check()}>
                {busy && <Spinner className="size-4" />}
                {retry.label("check", COPY.check_button)}
              </Button>
              {forgetControls}
            </div>
          </CardContent>
        </Card>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout title={COPY.ready_title} subtitle={COPY.ready_body} footer={footer}>
      <Card data-testid="recovery.ready">
        <CardContent className="pt-5">
          <form onSubmit={finish} className="space-y-4">
            <NewPasswordField id="recovery-pass" label="New password" value={password} autoFocus
              onChange={(e) => { setPassword(e.target.value); setPasswordError(undefined); }} error={passwordError} />
            <p className="text-sm text-muted-foreground">Your new password is used on this device only. It is not sent to us.</p>
            <p className="text-sm text-muted-foreground">{COPY.ready_effect}</p>
            <p className="text-sm text-muted-foreground">{COPY.ready_retry_note}</p>
            <FormError message={retry.message("finish") ?? error} />
            <Button type="submit" className="w-full" disabled={busy || !retry.canRetry("finish")}>
              {busy && <Spinner className="size-4 text-primary-foreground" />}
              {retry.label("finish", COPY.finish_button)}
            </Button>
            {forgetControls}
          </form>
        </CardContent>
      </Card>
    </AuthLayout>
  );
}
