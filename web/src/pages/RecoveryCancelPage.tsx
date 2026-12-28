import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { AuthLayout } from "@/components/AuthLayout";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { RECOVERY_TOO_LATE } from "@/lib/recoveryEscrow";

interface ParsedCancelLink {
  kind: "hold" | "breakglass";
  id: string;
  token: string;
}

export function parseRecoveryCancelFragment(
  hash: string,
  kindParam: string | null,
): ParsedCancelLink | null {
  const cleanHash = hash.startsWith("#") ? hash.slice(1) : hash;
  if (!cleanHash) return null;
  const params = new URLSearchParams(cleanHash);
  const token = params.get("t")?.trim() ?? "";
  if (!token) return null;
  const isBreakglass = kindParam === "breakglass" || (!params.has("h") && params.has("r"));
  const id = (isBreakglass ? params.get("r") : params.get("h"))?.trim() ?? "";
  if (!id) return null;
  return { kind: isBreakglass ? "breakglass" : "hold", id, token };
}

type Outcome = "cancelled" | "already_released" | "superseded" | "unusable";

const SIGN_IN = { to: "/login", label: "Go to sign in" };
const RECOVER = { to: "/recover", label: "Recover with your recovery phrase" };

const HOLD_COPY: Record<Outcome, OutcomeCopy> = {
  cancelled: {
    title: "Recovery request cancelled",
    subtitle: "This request was stopped before any keys were released.",
    body: "If you did not start this request, sign in and change your password as soon as possible.",
    links: [SIGN_IN],
  },
  already_released: {
    ...RECOVERY_TOO_LATE,
    links: [SIGN_IN, RECOVER],
  },
  superseded: {
    title: "This link is for an earlier request",
    subtitle: "A newer recovery request replaced it.",
    body: "To stop the newer one, open the link in the newest warning email. You can also sign in and cancel it on the Security page.",
    links: [SIGN_IN],
  },
  unusable: {
    title: "We couldn't use this link",
    subtitle: "It may be old, incomplete or already finished.",
    body: "This doesn't mean that nothing happened. Try signing in, and check the Security page. If your password no longer works, someone may have changed it. Use your recovery phrase to get back in.",
    links: [SIGN_IN, RECOVER],
  },
};

const BREAKGLASS_COPY: Record<Outcome, OutcomeCopy> = {
  cancelled: {
    title: "Emergency access vetoed",
    subtitle: "This request was stopped before anything was released.",
    body: "If you did not expect this request, sign in and check who has emergency access on the Connections page.",
    links: [SIGN_IN],
  },
  already_released: {
    title: "This emergency access was already released",
    subtitle: "It was too late to stop it.",
    body: "Your emergency contact can probably open the health summary you agreed to share, until its link expires. To end it now, sign in, open Connections, and remove the emergency grant for that family. Anything they've already seen or saved can't be taken back.",
    links: [SIGN_IN],
  },
  superseded: HOLD_COPY.superseded,
  unusable: {
    ...HOLD_COPY.unusable,
    body: "This doesn't mean that nothing happened. Sign in and check the emergency access on the Connections page.",
    links: [SIGN_IN],
  },
};

interface OutcomeCopy {
  title: string;
  subtitle: string;
  body: string;
  links: { to: string; label: string }[];
}

/**
 * Unauthenticated cancel/veto landing page for HSM-mailed recovery warnings.
 *
 * Reads `#h=<hold_id>&t=<token>` (or `#r=<request_id>&t=<token>` for `?kind=breakglass`),
 * clears the fragment from browser history, and posts directly to the recovery HSM's
 * public endpoint (`/recovery-hsm/public/holds/cancel` or `/recovery-hsm/public/breakglass/veto`)
 * without routing through `api` or requiring a session.
 */
export function RecoveryCancelPage() {
  const [searchParams] = useSearchParams();
  const kindParam = searchParams.get("kind");
  const parsedRef = useRef<ParsedCancelLink | null>(null);
  if (parsedRef.current === null && typeof window !== "undefined") {
    parsedRef.current = parseRecoveryCancelFragment(window.location.hash, kindParam);
  }
  const parsed = parsedRef.current;

  const [state, setState] = useState<"idle" | "submitting" | Outcome>("idle");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (typeof window !== "undefined" && window.location.hash) {
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
    }
  }, []);

  const submitCancel = async () => {
    if (!parsed || state === "submitting") return;
    setState("submitting");
    setError(null);
    const endpoint =
      parsed.kind === "breakglass"
        ? "/recovery-hsm/public/breakglass/veto"
        : "/recovery-hsm/public/holds/cancel";
    const body =
      parsed.kind === "breakglass"
        ? { request_id: parsed.id, token: parsed.token }
        : { hold_id: parsed.id, token: parsed.token };
    try {
      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
      });
      if (res.ok) {
        // The service says what the link could still stop: a late one stops no release.
        const { status } = (await res.json()) as { status?: unknown };
        if (status === "cancelled" || status === "vetoed") setState("cancelled");
        else if (status === "already_released" || status === "superseded") setState(status);
        else throw new Error("unknown cancel status");
        return;
      }
      if (res.status >= 400 && res.status < 500 && res.status !== 429) {
        setState("unusable");
        return;
      }
      setError(res.status === 429
        ? "Too many attempts. Wait a moment and try again."
        : "Could not process this cancellation link. Try again.");
    } catch {
      setError("We couldn't confirm that this was cancelled. Check your connection and try again.");
    }
    setState("idle");
  };

  const isBreakglass = parsed?.kind === "breakglass" || kindParam === "breakglass";

  if (!parsed) {
    return (
      <AuthLayout
        title={isBreakglass ? "Invalid emergency-access link" : "Invalid recovery-cancel link"}
        subtitle="This link is missing required cancellation details."
      >
        <Card>
          <CardContent className="pt-5 space-y-4 text-sm text-muted-foreground">
            <p>
              Open the full cancellation link directly from the warning email sent to your address.
              If you did not request recovery, sign in to review your account security.
            </p>
            <Link to="/login" className="block text-center text-sm font-medium text-primary hover:underline">
              Go to sign in
            </Link>
          </CardContent>
        </Card>
      </AuthLayout>
    );
  }

  if (state !== "idle" && state !== "submitting") {
    const copy = (isBreakglass ? BREAKGLASS_COPY : HOLD_COPY)[state];
    return (
      <AuthLayout title={copy.title} subtitle={copy.subtitle}>
        <Card>
          <CardContent className="pt-5 space-y-4 text-sm text-muted-foreground">
            <p role={state === "cancelled" ? "status" : "alert"}>{copy.body}</p>
            {copy.links.map(({ to, label }) => (
              <Link key={to} to={to} className="block text-center text-sm font-medium text-primary hover:underline">
                {label}
              </Link>
            ))}
          </CardContent>
        </Card>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout
      title={isBreakglass ? "Veto emergency access" : "Cancel account recovery"}
      subtitle={
        isBreakglass
          ? "Block this pending emergency-access request immediately. No sign-in required."
          : "Cancel this pending 72-hour recovery hold immediately. No sign-in required."
      }
    >
      <Card>
        <CardContent className="pt-5 space-y-4">
          <p className="text-sm text-muted-foreground">
            {isBreakglass
              ? "Confirm to stop this emergency-access request. We'll tell you if it was already released."
              : "Confirm to cancel this recovery request. We'll tell you if your keys were already released."}
          </p>
          <FormError message={error} />
          <Button
            type="button"
            className="w-full"
            disabled={state === "submitting"}
            onClick={() => void submitCancel()}
          >
            {state === "submitting" && <Spinner decorative className="size-4 text-primary-foreground" />}
            {isBreakglass ? "Veto emergency access" : "Cancel recovery request"}
          </Button>
        </CardContent>
      </Card>
    </AuthLayout>
  );
}
