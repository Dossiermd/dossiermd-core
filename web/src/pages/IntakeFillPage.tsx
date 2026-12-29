import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, ClipboardList, Lock } from "lucide-react";
import { useEffect, useState } from "react";
import { FormWriteError } from "@/components/FormWriteError";
import { LocalWriteRefusal, useFormWrite, type CapabilityWriteOwner } from "@/lib/useFormWrite";
import { IntakeWizard } from "@/components/IntakeWizard";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { LoadingScreen } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { ForegroundRetryNotice } from "@/components/ForegroundRetryNotice";
import { foregroundRetryFromError } from "@/lib/foregroundAdmission";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import type { Schemas } from "@/lib/schema";
import { formatDate } from "@/lib/utils";
import { CapabilityStatus } from "@/components/CapabilityStatus";
import { isCapabilityUnavailable } from "@/lib/capabilityTransport";
import { INTAKE_LINK_UNAVAILABLE_MESSAGE, intakeErrorMessage } from "@/lib/intakeMessages";
import { useCapability, type Capability } from "@/lib/useCapability";
import { BrandMark } from "@dossiermd/shared/brand/BrandMark";

/**
 * PUBLIC, NO-AUTH health-history intake filler, opened from its link (`/intake#token=…`; the
 * retired `/intake?token=` and `/intake/<token>` are cleared and refused). Every
 * request is a POST carrying the in-memory handle. Probes the meta for who/what + whether a password is
 * needed, gates on it, loads the Tier-0 catalog (NO existing chart data), renders the shared
 * `IntakeWizard`, and POSTs one payload that lands in the family's review queue. No app
 * shell, no auth. Handles expired/revoked (404) and password (401) gracefully.
 */
export function IntakeFillPage() {
  const cap = useCapability("intake");

  const qc = useQueryClient();
  const [generation, setGeneration] = useState(0);
  useEffect(() => {
    const clear = () => {
      qc.removeQueries({ predicate: (q) => ["intake-share-meta", "intake-share-form"].includes(String(q.queryKey[0])) });
      setGeneration((value) => value + 1);
    };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, [qc]);
  if (cap.status !== "ready") return <Shell><CapabilityStatus cap={cap} unavailable={<Unavailable />} /></Shell>;
  return <IntakeFill key={`${cap.generation}:${generation}`} cap={cap} />;
}

const PUBLIC_RECOVERY = "Your details stay here while this page is open. Ask the sender to check pending submissions before starting again if you leave or reload.";
/** Every unavailable answer — unknown, expired, revoked or used up — is the same 404. */
const linkGone = (error: unknown) => isCapabilityUnavailable(error) || (error instanceof ApiError && error.status === 404);
function IntakeFill({ cap }: { cap: Capability }) {
  const qc = useQueryClient();
  const [scopeId] = useState(() => crypto.randomUUID());
  useEffect(() => () => {
    qc.removeQueries({ predicate: (q) => q.queryKey[1] === scopeId });
  }, [qc, scopeId]);

  const [password, setPassword] = useState("");
  const [attempted, setAttempted] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  // The link answered 404 at submit: it is gone, so the form can only be kept to read.
  const [gone, setGone] = useState(false);

  const meta = useQuery({
    queryKey: ["intake-share-meta", scopeId],
    queryFn: () => cap.withHandle((handle) => api.intakeShareMeta(handle)),
    retry: false,
    // A refused read never retries on focus/reconnect — only the explicit button.
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const needsPassword = meta.data?.requires_password ?? false;

  // The catalog to render. An attempt flag (never the password) is part of the key, so a fresh attempt
  // refetches rather than reusing a cached 401.
  const form = useQuery({
    queryKey: ["intake-share-form", scopeId, attempted],
    queryFn: () => cap.withHandle((handle) => api.intakeShareForm(handle, needsPassword ? password : undefined)),
    enabled: meta.isSuccess && (!needsPassword || attempted),
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });

  const write = useFormWrite<{ password?: string; answers: Schemas["IntakeAnswers"] }, Schemas["IntakePublicSubmitResult"], CapabilityWriteOwner>({
    owner: { realm: "capability", epoch: 0, scopeId, endpoint: "/capabilities/intake/submit" },
    send: async (snapshot) => {
      try {
        return { outcome: "confirmed", result: await cap.withHandle((handle) => api.submitSharedIntake(
          handle, snapshot.body.answers, snapshot.body.password, { idempotencyKey: snapshot.key },
        )) };
      } catch (error) {
        if (linkGone(error)) setGone(true);
        // A full review queue (409) or refused answers (400) stored nothing and did not charge the
        // link: keep every answer editable and say the fixed sentence. Never retried on its own.
        const refusal = error instanceof ApiError && error.isApiResponse && (error.status === 409 || error.status === 400)
          ? intakeErrorMessage(error.status, error.detail) : null;
        throw refusal ? new LocalWriteRefusal(refusal) : error;
      }
    },
    onAcknowledged: () => setSubmitted(true),
    reviewCopy: {
      spent: "This attempt can't be retried. Ask the sender to check pending submissions and reopen or request a fresh link.",
      expired: "This attempt is too old to retry safely. Ask the sender to check pending submissions before starting again.",
    },
  });
  useEffect(() => {
    if (!write.snapshot) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [write.snapshot]);

  if (meta.isLoading) return <LoadingScreen />;
  if (meta.isError) {
    const busy = foregroundRetryFromError(meta.error);
    if (busy) {
      return (
        <Shell>
          <ForegroundRetryNotice key={busy.wait.deadlineEpochSeconds} retry={busy} onRetry={() => void meta.refetch()} />
        </Shell>
      );
    }
    return <Shell>{linkGone(meta.error) ? <Unavailable /> : <Errored />}</Shell>;
  }

  const who = meta.data!;
  // A busy verifier keeps the entered password; Try again refetches the form once
  // (re-setting the same `attempted` flag would not).
  const formBusy = !form.data && !form.isFetching ? foregroundRetryFromError(form.error) : undefined;
  if (formBusy) {
    return (
      <Shell expiresAt={who.expires_at}>
        <ForegroundRetryNotice key={formBusy.wait.deadlineEpochSeconds} retry={formBusy} onRetry={() => void form.refetch()} />
      </Shell>
    );
  }
  if (submitted) return <Shell expiresAt={who.expires_at}>{<ThankYou person={who.person_name} family={who.family_name} />}</Shell>;

  // A link that stops answering before the form loaded is unavailable — never an eternal password gate.
  if (!form.data && form.isError && linkGone(form.error)) return <Shell expiresAt={who.expires_at}><Unavailable /></Shell>;
  const wrongPassword = form.isError && form.error instanceof ApiError && form.error.status === 401;
  if (needsPassword && !form.data) {
    return (
      <Shell expiresAt={who.expires_at}>
        <PasswordGate
          value={password}
          person={who.person_name}
          onChange={(value) => { setPassword(value); setAttempted(false); }}
          onSubmit={() => setAttempted(true)}
          loading={attempted && form.isFetching}
          error={wrongPassword ? "That password didn't work. Please try again." : undefined}
        />
      </Shell>
    );
  }

  if (!form.data) return form.isError ? <Shell>{<Errored />}</Shell> : <LoadingScreen />;

  return (
    <Shell wide expiresAt={who.expires_at}>
      <div className="space-y-4" role="region" aria-label="Health history form" aria-describedby={write.error ? "public-intake-error" : undefined}>
        <div className="flex items-start gap-3">
          <span className="flex size-10 shrink-0 items-center justify-center rounded-full bg-accent text-primary [&_svg]:size-5">
            <ClipboardList aria-hidden />
          </span>
          <div>
            <h1 className="font-serif text-2xl font-semibold">Health history</h1>
            <p className="text-sm text-muted-foreground">
              For {who.person_name} · shared by {who.family_name}
            </p>
          </div>
        </div>
        <p className="text-sm text-muted-foreground">
          Fill in what you know — every question is optional. Your answers are sent to{" "}
          {who.family_name} to review before anything is added.
        </p>
        {gone && <Unavailable />}
        <IntakeWizard
          catalog={form.data}
          submitting={write.busy}
          editsLocked={write.editsLocked || gone}
          submitLabel="Submit"
          reviewNote={`Your answers will be sent to ${who.family_name} to review — nothing is added automatically.`}
          onSubmit={(answers) => {
            const body = { password: needsPassword ? password : undefined, answers };
            write.correct(body); void write.submit(body);
          }}
        />
        <FormWriteError id="public-intake-error" write={write} onRetry={write.retry} recoveryHint={PUBLIC_RECOVERY} />
      </div>
    </Shell>
  );
}

function ThankYou({ person, family }: { person: string; family: string }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <CheckCircle2 className="size-5 text-success" /> Thank you
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 text-sm text-muted-foreground">
        <p>
          Your health history for {person} has been sent to {family}. They'll review it before it's
          added to the records.
        </p>
        <p>You can close this page now.</p>
      </CardContent>
    </Card>
  );
}

function PasswordGate({
  value,
  person,
  onChange,
  onSubmit,
  loading,
  error,
}: {
  value: string;
  person: string;
  onChange: (v: string) => void;
  onSubmit: () => void;
  loading: boolean;
  error?: string;
}) {
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Lock className="size-5" /> Password required
        </CardTitle>
      </CardHeader>
      <CardContent>
        <p className="mb-3 text-sm text-muted-foreground">
          This health-history form for {person} is password-protected. Enter the password the sender
          shared with you.
        </p>
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (value.trim()) onSubmit();
          }}
        >
          {/* eslint-disable-next-line jsx-a11y/no-autofocus */}
          <Input
            type="password"
            autoFocus
            value={value}
            onChange={(e) => onChange(e.target.value)}
            placeholder="Password"
            aria-label="Form password"
          />
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
          <Button type="submit" className="w-full" disabled={!value.trim() || loading}>
            Open form
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}

function Shell({
  children,
  wide,
  expiresAt,
}: {
  children: React.ReactNode;
  wide?: boolean;
  expiresAt?: string;
}) {
  useFormatPreferences();
  return (
    <div className="min-h-screen bg-background">
      <main className={`mx-auto px-4 py-8 sm:px-6 ${wide ? "max-w-2xl" : "max-w-lg"}`}>
        <div className="mb-5 flex items-center gap-2.5">
          <BrandMark boxed size={30} />
          <span className="font-semibold tracking-tight">
            Dossier<span className="text-primary">MD</span>
          </span>
          <span className="ml-auto inline-flex items-center gap-1.5 rounded-full bg-sage-tint px-3 py-1 text-[11px] font-semibold text-sage">
            <Lock className="size-3.5" /> Secure form
            {expiresAt ? ` · expires ${formatDate(expiresAt)}` : ""}
          </span>
        </div>
        {children}
      </main>
    </div>
  );
}

function Unavailable() {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Link unavailable</CardTitle>
      </CardHeader>
      <CardContent className="text-sm text-muted-foreground">{INTAKE_LINK_UNAVAILABLE_MESSAGE}</CardContent>
    </Card>
  );
}

function Errored() {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Couldn&rsquo;t load this form</CardTitle>
      </CardHeader>
      <CardContent className="text-sm text-muted-foreground">
        Check your connection and try refreshing the page, or try again in a few minutes.
      </CardContent>
    </Card>
  );
}
