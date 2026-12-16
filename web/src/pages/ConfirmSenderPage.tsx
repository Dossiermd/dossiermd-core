import { useState } from "react";
import { AuthLayout } from "@/components/AuthLayout";
import { CapabilityStatus } from "@/components/CapabilityStatus";
import { Button } from "@/components/ui/button";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import { isCapabilityUnavailable } from "@/lib/capabilityTransport";
import { useCapability } from "@/lib/useCapability";

const EXPIRED = "This link has expired or was already used.";

/** Public capability link. Opening it changes nothing; only the explicit click
 *  confirms, and its single-use POST is never replayed automatically. */
export function ConfirmSenderPage() {
  const cap = useCapability("sender_confirmation");
  const [state, setState] = useState<"idle" | "loading" | "confirmed" | "expired" | "unavailable">("idle");

  const confirm = () => {
    setState("loading");
    void cap
      .withHandle((handle) => api.verifyTrustedSender(handle))
      .then((r) => setState(r.confirmed ? "confirmed" : "expired"))
      .catch((error: unknown) => setState(isCapabilityUnavailable(error) ? "expired" : "unavailable"));
  };

  if (state === "confirmed") {
    return (
      <AuthLayout
        title="Address confirmed"
        subtitle="Email from this address will now be read straight away."
      >
        {null}
      </AuthLayout>
    );
  }
  if (state === "expired") {
    return (
      <AuthLayout title={EXPIRED} subtitle="">
        {null}
      </AuthLayout>
    );
  }
  if (cap.status !== "ready") {
    return (
      <AuthLayout title="Email in" subtitle="">
        <CapabilityStatus cap={cap} unavailable={<p className="text-sm text-muted-foreground">{EXPIRED}</p>} />
      </AuthLayout>
    );
  }
  if (state === "unavailable") {
    return (
      <AuthLayout title="Email in" subtitle="">
        <LoadError title="Couldn't confirm your address." onRetry={confirm} />
      </AuthLayout>
    );
  }
  return (
    <AuthLayout title="Confirm this address" subtitle="Email from it will be read straight away.">
      <Button className="w-full" onClick={confirm} disabled={state === "loading"}>
        {state === "loading" && <Spinner className="size-4 text-primary-foreground" />}
        Confirm address
      </Button>
    </AuthLayout>
  );
}
