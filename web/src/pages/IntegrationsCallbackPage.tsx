import { AlertCircle } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { buttonVariants } from "@/components/ui/button";
import { LoadingScreen } from "@/components/ui/feedback";
import { SectionCard } from "@/components/ui/section";
import { api, ApiError } from "@/lib/api";
import { integrationCallbackMessage } from "@/lib/integrations";
import { takeResume } from "@/lib/onboardingResume";
import { useAuth } from "@/providers/AuthProvider";

/** OAuth redirect target for the wearable connectors (Withings/Oura/Fitbit/Dexcom).
 *  The provider sends the browser back here with `?code=&state=`; we read the pending
 *  connect (family/provider/member) stashed at authorize time and POST the exchange.
 *  This route is inside the authed shell — the OAuth round-trip keeps the SPA session. */
export function IntegrationsCallbackPage() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const { user } = useAuth();
  const ran = useRef(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (ran.current) return; // StrictMode double-invoke guard — the code is single-use
    ran.current = true;
    const providerError = params.get("error");
    if (providerError) {
      setError(`The provider declined the connection (${providerError}).`);
      return;
    }
    const code = params.get("code");
    const state = params.get("state");
    const raw = sessionStorage.getItem("dm_oauth");
    sessionStorage.removeItem("dm_oauth");
    if (!code || !state || !raw) {
      setError("This connection link is missing its authorization code. Please start again.");
      return;
    }
    let pending: { familyId: string; provider: string; memberId: string };
    try {
      pending = JSON.parse(raw);
    } catch {
      setError("Could not read the pending connection. Please start again.");
      return;
    }
    api
      .completeOauth(pending.familyId, pending.provider, {
        member_id: pending.memberId,
        code,
        state,
      })
      .then((it) => {
        if (it.status === "error") {
          toast.error(it.last_error ?? "Connected, but the first sync failed — try Sync now.");
        } else {
          toast.success(integrationCallbackMessage(it));
        }
        // A connect started from the setup wizard goes back to it (the marker stays for the
        // wizard to consume); any other connect lands on the Integrations page as before.
        const fromWizard = user?.id ? takeResume(user.id)?.step === "device" : false;
        navigate(fromWizard ? "/" : "/integrations", { replace: true });
      })
      .catch((e) => setError(e instanceof ApiError ? e.message : "Could not finish connecting."));
  }, [params, navigate, user?.id]);

  if (error) {
    return (
      <div className="mx-auto max-w-md pt-10">
        <SectionCard>
          <div className="flex items-start gap-3">
            <AlertCircle className="mt-0.5 size-5 shrink-0 text-destructive" />
            <div className="space-y-3">
              <p className="text-sm font-semibold">Connection didn’t complete</p>
              <p className="text-sm text-muted-foreground">{error}</p>
              <Link
                to="/integrations"
                className={buttonVariants({ variant: "outline", size: "sm" })}
              >
                Back to Integrations
              </Link>
            </div>
          </div>
        </SectionCard>
      </div>
    );
  }
  return <LoadingScreen label="Finishing the connection…" />;
}
