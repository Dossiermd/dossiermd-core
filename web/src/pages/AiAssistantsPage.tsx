import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bot, Plus } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyRow } from "@/components/ui/copy-row";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { CardNote, SectionCard } from "@/components/ui/section";
import {
  ACCESS_LABEL, AI_ASSISTANTS_INTRO, AI_ASSISTANTS_LIMITS,
  AI_ASSISTANTS_LOAD_ERROR, AI_ASSISTANTS_TITLE, AI_ASSISTANTS_UNAVAILABLE, BRIDGE_PATH_NOTE,
  CLAUDE_CODE_LABEL, CLAUDE_DESKTOP_LABEL, claudeCodeCommand, claudeDesktopConfig, CONNECT_HOSTED_HEADING,
  CONNECT_HOSTED_STEPS, CONNECT_LOCAL_HEADING, CONNECT_LOCAL_STEPS, CONNECTIONS_HEADING, CREATE_TOKEN,
  CREATE_TOKEN_DESCRIPTION, CREATE_TOKEN_FAILED, CREATE_TOKEN_FAMILY_UNAVAILABLE, CREATE_TOKEN_SUBMIT, DISCONNECT,
  DISCONNECT_FAILED, DISCONNECTED, disconnectDescription, disconnectLabel, disconnectTitle, ENDPOINT_LABEL,
  EXPIRY_LABEL, EXPIRY_OPTIONS, expiresLabel, grantHostLine, grantLabel, HELP_LINK_LABEL, HOW_TO_CONNECT_HEADING,
  lastUsedLabel, NO_CONNECTIONS, OPEN_AI_ASSISTANTS, scopeLabel, signedInLabel, TOKEN_DONE,
  TOKEN_KIND_LABEL, TOKEN_LABEL, TOKEN_NAME_HINT, TOKEN_NAME_LABEL, TOKEN_ONCE_NOTE, TOKEN_ONCE_TITLE,
  VIEWER_READ_ONLY_NOTE, type McpScope,
} from "@/lib/aiAssistants";
import { McpAccessChoice } from "@/components/McpAccessChoice";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { useOperatorFlag } from "@/lib/featureFlags";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useCreateKey } from "@/lib/idempotency";
import { useUnitRole } from "@/lib/roles";
import type { Schemas } from "@/lib/schema";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { formatDate, formatDateTime } from "@/lib/utils";
import { outcomeUnknown, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import { useUnit } from "@/providers/UnitProvider";

type Grant = Schemas["McpGrantOut"];
type Expiry = Schemas["McpTokenCreate"]["expires_in"];

/** Settings → Advanced pointer, beside the Developer one. Hidden while the operator flag is off. */
export function AiAssistantsPointerCard() {
  const operatorFlag = useOperatorFlag();
  if (!operatorFlag("mcp_connector")) return null;
  return (
    <SectionCard label={AI_ASSISTANTS_TITLE}>
      <CardNote>{AI_ASSISTANTS_INTRO}</CardNote>
      <Link to="/ai-assistants" className="text-sm font-medium text-primary underline">
        {OPEN_AI_ASSISTANTS} →
      </Link>
    </SectionCard>
  );
}

/** A refusal the server explained, shown as it said it; anything else gets fixed copy. */
function failureMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError && (err.detail as { code?: unknown } | undefined)?.code === "role_read_only") return VIEWER_READ_ONLY_NOTE;
  if (outcomeUnknown(err)) return UNCONFIRMED_WRITE_MESSAGE;
  return err instanceof ApiError && err.message.trim() ? err.message : fallback;
}

/**
 * Settings → AI assistants: the endpoint to paste into an assistant,
 * the live connections with Disconnect, and connector tokens for local clients. A minted token
 * lives only in this component's memory (never a query cache, storage or URL): the content
 * remounts — dropping it — on a session, family, role or local-PHI boundary, like Connections.
 */
export function AiAssistantsPage() {
  const operatorFlag = useOperatorFlag();
  const { activeUnit } = useUnit();
  const [boundary, setBoundary] = useState(0);
  useEffect(() => {
    const clear = () => setBoundary((n) => n + 1);
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);
  if (!operatorFlag("mcp_connector")) return null;
  const identity = `${sessionEpoch()}|${activeUnit?.id}|${activeUnit?.role}|${boundary}`;
  return <AiAssistantsContent key={identity} identity={identity} />;
}

function AiAssistantsContent({ identity }: { identity: string }) {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const { canEdit } = useUnitRole();
  const overview = useQuery({
    queryKey: ["mcp-overview", identity],
    queryFn: () => api.mcpOverview(),
    refetchOnWindowFocus: false,
  });
  const data = overview.data;

  return (
    <div className="mx-auto max-w-[860px]">
      <PageHeader title={AI_ASSISTANTS_TITLE} />
      <div className="space-y-4">
        <SectionCard label={HOW_TO_CONNECT_HEADING}>
          <CardNote>{AI_ASSISTANTS_INTRO}</CardNote>
          <p className="mb-4 text-sm">{AI_ASSISTANTS_LIMITS}</p>
          {data && <div className="mb-4"><CopyRow label={ENDPOINT_LABEL} value={data.endpoint_url} wrap /></div>}
          <h3 className="text-sm font-semibold">{CONNECT_HOSTED_HEADING}</h3>
          <p className="mb-3 text-sm text-muted-foreground">{CONNECT_HOSTED_STEPS}</p>
          <h3 className="text-sm font-semibold">{CONNECT_LOCAL_HEADING}</h3>
          <p className="mb-3 text-sm text-muted-foreground">{CONNECT_LOCAL_STEPS}</p>
          <Link to="/help/ai-assistants" className="text-sm font-medium text-primary underline">
            {HELP_LINK_LABEL}
          </Link>
        </SectionCard>

        <SectionCard label={CONNECTIONS_HEADING}>
          {overview.isLoading ? (
            <Spinner className="size-4" />
          ) : overview.isError && !data ? (
            <LoadError variant="inline" title={AI_ASSISTANTS_LOAD_ERROR} onRetry={() => void overview.refetch()} retrying={overview.isFetching} />
          ) : data ? (
            <>
              {overview.isError && <LoadError variant="inline" title={AI_ASSISTANTS_LOAD_ERROR} onRetry={() => void overview.refetch()} retrying={overview.isFetching} />}
              {data.grants.length === 0 ? (
                <p className="mb-3 text-sm text-muted-foreground">{NO_CONNECTIONS}</p>
              ) : (
                <ul className="mb-3 divide-y divide-border">
                  {data.grants.map((g) => <GrantRow key={g.id} grant={g} identity={identity} />)}
                </ul>
              )}
              {data.available && activeUnit ? (
                <CreateTokenDialog familyId={activeUnit.id} canWrite={canEdit} endpointUrl={data.endpoint_url} identity={identity} />
              ) : (
                <p className="text-sm text-muted-foreground">{AI_ASSISTANTS_UNAVAILABLE}</p>
              )}
            </>
          ) : null}
        </SectionCard>
      </div>
    </div>
  );
}

function GrantRow({ grant, identity }: { grant: Grant; identity: string }) {
  const qc = useQueryClient();
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);
  const host = grantHostLine(grant);
  const signedIn = grant.kind === "oauth" ? formatDateTime(grant.created_at) : null;
  const details = [
    signedIn ? signedInLabel(signedIn) : TOKEN_KIND_LABEL,
    scopeLabel(grant.scope),
    grant.family_name,
    lastUsedLabel(grant.last_used_at ? formatDateTime(grant.last_used_at) : null),
    grant.expires_at ? expiresLabel(formatDate(grant.expires_at)) : null,
  ].filter(Boolean).join(" · ");
  const revoke = async () => {
    if (busy) return;
    setBusy(true); setError(null);
    try {
      await api.revokeMcpGrant(grant.id);
      if (!live.current) return;
      setConfirm(false);
      toast.success(DISCONNECTED);
    } catch (err) {
      if (live.current) setError(failureMessage(err, DISCONNECT_FAILED));
    } finally {
      if (live.current) setBusy(false);
      void qc.invalidateQueries({ queryKey: ["mcp-overview", identity] });
    }
  };
  return (
    <li className="flex items-center gap-3 py-3">
      <Bot className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      <div className="min-w-0 flex-1">
        <p className="break-words text-sm font-medium">{grantLabel(grant)}</p>
        {host && <p className="text-xs font-medium">{host}</p>}
        <p className="text-xs text-muted-foreground">{details}</p>
      </div>
      <Button variant="outline" size="sm" aria-label={disconnectLabel(grantLabel(grant), signedIn)} onClick={() => { setError(null); setConfirm(true); }} disabled={busy}>
        {DISCONNECT}
      </Button>
      <ConfirmDialog
        open={confirm}
        onOpenChange={(open) => { if (!busy) setConfirm(open); }}
        title={disconnectTitle(grantLabel(grant))}
        description={disconnectDescription(signedIn)}
        confirmLabel={DISCONNECT}
        destructive
        loading={busy}
        onConfirm={() => void revoke()}
      >
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      </ConfirmDialog>
    </li>
  );
}

function CreateTokenDialog({ familyId, canWrite, endpointUrl, identity }: {
  familyId: string; canWrite: boolean; endpointUrl: string; identity: string;
}) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [scope, setScope] = useState<McpScope>("read");
  const [expiresIn, setExpiresIn] = useState<Expiry>("90d");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // One key per open form: a retry after a lost answer replaces the token nobody saw.
  const createKey = useCreateKey();
  // The raw token: component memory only, cleared on Done and on unmount (the content's key).
  const [minted, setMinted] = useState<string | null>(null);
  const claudeCommand = minted ? claudeCodeCommand(endpointUrl, minted) : null;
  const live = useRef(true);
  const generation = useRef(0);
  useEffect(() => () => { live.current = false; generation.current++; }, []);
  const reset = () => {
    generation.current++;
    setName(""); setScope("read"); setExpiresIn("90d"); setError(null); setMinted(null); setBusy(false);
    createKey.reset();
  };
  const create = async () => {
    const trimmed = name.trim();
    if (busy || !trimmed) return;
    const op = ++generation.current;
    const current = () => live.current && op === generation.current;
    setBusy(true); setError(null);
    try {
      const body: Schemas["McpTokenCreate"] = { family_id: familyId, name: trimmed, scope: canWrite ? scope : "read", expires_in: expiresIn };
      const result = await withSharingAuth(familyId, (stepUp) => api.createMcpToken(body, { stepUp, idempotencyKey: createKey.get() }));
      if (!current()) return;
      setMinted(result.token);
    } catch (err) {
      // a 404 means the active family can't connect, even though another family may.
      if (current()) setError(err instanceof ApiError && err.status === 404 && err.isApiResponse
        ? CREATE_TOKEN_FAMILY_UNAVAILABLE : failureMessage(err, CREATE_TOKEN_FAILED));
    } finally {
      if (current()) setBusy(false);
      void qc.invalidateQueries({ queryKey: ["mcp-overview", identity] });
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (busy || minted) return;
        setOpen(o);
        if (!o) reset();
      }}
    >
      <Button onClick={() => setOpen(true)}>
        <Plus className="size-4" aria-hidden /> {CREATE_TOKEN}
      </Button>
      <DialogContent className="sm:max-w-lg" hideClose={!!minted}>
        <DialogHeader>
          <DialogTitle>{minted ? TOKEN_ONCE_TITLE : CREATE_TOKEN}</DialogTitle>
          <DialogDescription>{minted ? TOKEN_ONCE_NOTE : CREATE_TOKEN_DESCRIPTION}</DialogDescription>
        </DialogHeader>
        {minted ? (
          <div className="min-w-0 space-y-4">
            <CopyRow label={TOKEN_LABEL} value={minted} wrap />
            {claudeCommand && <CopyRow label={CLAUDE_CODE_LABEL} value={claudeCommand} wrap />}
            <div>
              <CopyRow label={CLAUDE_DESKTOP_LABEL} value={claudeDesktopConfig(endpointUrl, minted)} wrap />
              <p className="mt-1 text-xs text-muted-foreground">{BRIDGE_PATH_NOTE}</p>
            </div>
            <Button onClick={() => { setOpen(false); reset(); }}>{TOKEN_DONE}</Button>
          </div>
        ) : (
          <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); void create(); }}>
            <Field label={TOKEN_NAME_LABEL} htmlFor="mcp-token-name" hint={TOKEN_NAME_HINT}>
              <Input id="mcp-token-name" required maxLength={120} value={name} onChange={(e) => setName(e.target.value)} />
            </Field>
            <McpAccessChoice name="mcp-token-access" legend={ACCESS_LABEL} scope={scope} onChange={setScope}
              writeOffered={canWrite} viewerNote={!canWrite} />
            <Field label={EXPIRY_LABEL} htmlFor="mcp-token-expiry">
              <select
                id="mcp-token-expiry"
                className="h-9 w-full rounded-md border border-input bg-transparent px-3 text-sm"
                value={expiresIn}
                onChange={(e) => setExpiresIn(e.target.value as Expiry)}
              >
                {EXPIRY_OPTIONS.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
              </select>
            </Field>
            {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
            <Button type="submit" disabled={busy || !name.trim()}>
              {busy && <Spinner className="size-4 text-primary-foreground" />}
              {CREATE_TOKEN_SUBMIT}
            </Button>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
