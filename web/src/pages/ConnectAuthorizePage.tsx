import { useQuery } from "@tanstack/react-query";
import { Bot } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { AuthLayout } from "@/components/AuthLayout";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { LoadError, Spinner } from "@/components/ui/feedback";
import {
  AI_ASSISTANTS_TITLE, AI_ASSISTANTS_UNAVAILABLE, CONSENT_ACCESS_LABEL, CONSENT_APPROVE, CONSENT_CHOOSE_FAMILY,
  CONSENT_DENY, CONSENT_EXPIRED, CONSENT_FAILED, CONSENT_FAMILY_LABEL, CONSENT_LOAD_ERROR, consentClientHostLine,
  consentDestinationLine, consentExistingLine, consentTitle, consentWarning, isAllowedRedirect, type McpScope,
} from "@/lib/aiAssistants";
import { McpAccessChoice } from "@/components/McpAccessChoice";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { outcomeUnknown } from "@/lib/writeOutcome";

const NIL_FAMILY = "00000000-0000-0000-0000-000000000000";
const HANDLE = /^[A-Za-z0-9_-]{1,128}$/;

function expired(err: unknown): boolean {
  return err instanceof ApiError && err.status === 404 && err.isApiResponse;
}

/**
 * The hosted-assistant consent page. The backend's OAuth authorize step
 * sends the browser here with `?request=<handle>`; a signed-out visitor signs in and returns with
 * the handle (a registered return destination). Approve runs the sharing step-up, and both
 * answers leave with `window.location.assign`, since CSP `form-action` blocks a form post to a
 * foreign host. A missing or spent handle never redirects anywhere.
 */
export function ConnectAuthorizePage() {
  const [params] = useSearchParams();
  const values = params.getAll("request");
  const handle = values.length === 1 && HANDLE.test(values[0]) ? values[0] : null;
  const [boundary, setBoundary] = useState(0);
  useEffect(() => {
    const clear = () => setBoundary((n) => n + 1);
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);
  return <ConsentContent key={`${sessionEpoch()}|${handle}|${boundary}`} handle={handle} />;
}

function ConsentContent({ handle }: { handle: string | null }) {
  const request = useQuery({
    queryKey: ["mcp-authorize", handle],
    queryFn: () => api.mcpAuthorizeRequest(handle!),
    enabled: handle !== null,
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const [familyId, setFamilyId] = useState<string | null>(null);
  const [scope, setScope] = useState<McpScope>("read");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [gone, setGone] = useState(false);
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);

  const data = request.data;
  const families = data?.families ?? [];
  // one family is the choice; with several, nothing is chosen until the patient picks one.
  const family = families.length === 1 ? families[0] : families.find((f) => f.id === familyId) ?? null;
  const writeOffered = data?.scope_requested === "write" && family?.can_write === true;
  const chosenScope: McpScope = writeOffered ? scope : "read";

  const decide = async (approve: boolean) => {
    if (!handle || !data || busy) return;
    // Allow with no family chosen is never a deny.
    if (approve && !family) return;
    setBusy(true); setError(null);
    try {
      const result = approve && family
        ? await withSharingAuth(family.id, (stepUp) =>
          api.decideMcpAuthorization(handle, { family_id: family.id, scope: chosenScope, approve: true }, { stepUp }))
        : await api.denyMcpAuthorization(handle, family?.id ?? families[0]?.id ?? NIL_FAMILY);
      if (!live.current) return;
      // defence in depth; the server already validated the redirect URI at registration.
      if (!isAllowedRedirect(result.redirect_to)) {
        setError(CONSENT_FAILED);
        setBusy(false);
        return;
      }
      window.location.assign(result.redirect_to);
    } catch (err) {
      if (!live.current) return;
      if (expired(err)) setGone(true);
      else if (outcomeUnknown(err)) setError(CONSENT_FAILED);
      else if (err instanceof ApiError && err.message.trim()) setError(err.message);
      else setError(CONSENT_FAILED);
      setBusy(false);
    }
  };

  const title = data ? consentTitle(data.client_name) : AI_ASSISTANTS_TITLE;
  let body;
  if (handle === null || gone || expired(request.error)) {
    body = <p role="alert" className="text-sm">{CONSENT_EXPIRED}</p>;
  } else if (request.isLoading) {
    body = <Spinner className="mx-auto size-5" />;
  } else if (!data) {
    body = <LoadError variant="inline" title={CONSENT_LOAD_ERROR} onRetry={() => void request.refetch()} retrying={request.isFetching} />;
  } else {
    body = (
      <div className="space-y-4">
        {/* The destination leads, because the client's name is self-declared. */}
        <p data-testid="consent-destination" className="text-base font-semibold">{consentDestinationLine(data.redirect_host)}</p>
        {data.client_host && <p className="text-sm text-muted-foreground">{consentClientHostLine(data.client_host)}</p>}
        {families.length === 0 ? (
          <p className="text-sm">{AI_ASSISTANTS_UNAVAILABLE}</p>
        ) : families.length > 1 ? (
          <label className="block space-y-1 text-sm">
            <span className="font-medium">{CONSENT_FAMILY_LABEL}</span>
            <select
              className="h-9 w-full rounded-md border border-input bg-transparent px-3 text-sm"
              value={family?.id ?? ""}
              onChange={(e) => setFamilyId(e.target.value || null)}
            >
              <option value="">{CONSENT_CHOOSE_FAMILY}</option>
              {families.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
            </select>
          </label>
        ) : (
          <p className="text-sm"><span className="font-medium">{CONSENT_FAMILY_LABEL}:</span> {families[0].name}</p>
        )}
        {family && (
          <McpAccessChoice name="mcp-consent-access" legend={CONSENT_ACCESS_LABEL} scope={chosenScope} onChange={setScope}
            writeOffered={writeOffered} viewerNote={data.scope_requested === "write" && !family.can_write} />
        )}
        {family && (
          <p role="note" className="rounded-md border border-border bg-muted p-3 text-sm">
            {consentWarning(data.client_name, family.name, data.redirect_host, chosenScope === "write")}
          </p>
        )}
        {family && family.existing_connections > 0 && (
          <p data-testid="consent-existing" className="text-sm">
            {consentExistingLine(data.redirect_host, family.name, family.existing_connections)}
          </p>
        )}
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        <div className="flex flex-wrap gap-2">
          <Button onClick={() => void decide(true)} disabled={busy || !family}>
            {busy && <Spinner className="size-4 text-primary-foreground" />}
            {CONSENT_APPROVE}
          </Button>
          <Button variant="outline" onClick={() => void decide(false)} disabled={busy}>{CONSENT_DENY}</Button>
        </div>
      </div>
    );
  }

  return (
    <AuthLayout title={title} subtitle="DossierMD" icon={<Bot aria-hidden />}>
      <Card><CardContent className="p-5">{body}</CardContent></Card>
    </AuthLayout>
  );
}
