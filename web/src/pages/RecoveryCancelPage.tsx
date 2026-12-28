import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { AuthLayout } from "@/components/AuthLayout";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";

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

  const [state, setState] = useState<"idle" | "submitting" | "done" | "error">("idle");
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
        setState("done");
        return;
      }
      if (res.status === 429) {
        setError("Too many attempts. Wait a moment and try again.");
      } else {
        let message = "Could not process this cancellation link.";
        try {
          const data = (await res.json()) as { detail?: unknown };
          if (typeof data?.detail === "string" && data.detail.trim()) {
            message = data.detail;
          }
        } catch {
          /* keep default message */
        }
        setError(message);
      }
      setState("error");
    } catch {
      setError("Could not reach the recovery service. Check your connection and try again.");
      setState("error");
    }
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

  if (state === "done") {
    return (
      <AuthLayout
        title={isBreakglass ? "Emergency access vetoed" : "Recovery request cancelled"}
        subtitle={
          isBreakglass
            ? "The emergency-access request has been stopped. If your keys hadn't been released yet, they won't be."
            : "The recovery request has been cancelled. If your keys hadn't been released yet, they won't be."
        }
      >
        <Card>
          <CardContent className="pt-5 space-y-4 text-sm text-muted-foreground">
            <p role="status">
              If you did not start this request, sign in and change your password as soon as
              possible.
            </p>
            <Link to="/login" className="block text-center text-sm font-medium text-primary hover:underline">
              Go to sign in
            </Link>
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
              ? "Confirm to stop this emergency-access request. If your keys haven't been released yet, they won't be."
              : "Confirm to cancel this recovery request. If your keys haven't been released yet, they won't be."}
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
