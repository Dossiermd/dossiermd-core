import { OwnerCodeFields } from "@/components/OwnerCodeFields";
import { useReauthOwner } from "@/lib/useOwnerAdmission";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { ApiReferenceLink } from "@dossiermd/shared/ui/api-reference-link";
import { API_REFERENCE_CONFIG } from "@/lib/apiReference";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Copy, KeyRound, Plus } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/PageHeader";
import { CurrentPasswordFields } from "@/components/CurrentPasswordFields";
import { REAUTH_PASSKEY_NOTE, reauthErrorMessage } from "@/components/ReauthFields";
import { PASSKEY_REQUIRED } from "@/lib/authMessages";
import { useReauthPasskey } from "@/lib/useReauthPasskey";
import { ApiUsageChart } from "@/components/ApiUsageChart";
import { API_USAGE_NOTE, API_USAGE_REFRESH_MS } from "@/lib/apiUsage";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Disclosure } from "@/components/ui/disclosure";
import { Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { CardNote, SectionCard } from "@/components/ui/section";
import { api, ApiError, isApiTokenExpired, sessionIdentity } from "@/lib/api";
import { useClipboard } from "@/lib/clipboard";
import type { Schemas } from "@/lib/schema";
import { formatDate, formatDateTime } from "@/lib/utils";
import { outcomeUnknown, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import { authRetryFromError } from "@/lib/authMessages";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { useOperatorFlag } from "@/lib/featureFlags";
import { useUnit } from "@/providers/UnitProvider";

type ApiToken = Schemas["ApiTokenOut"];

/**
 * Developer — API keys for the public /api/v1. This page is
 * deliberately OFF the main nav (a pointer card at the bottom of Settings reaches it):
 * most people never need it, and the copy leads with "you can ignore this". The mint
 * flow is progressive-disclosure — "Read only" is the recommended default; specific
 * scopes and expiry sit under Advanced. The raw key is shown exactly once.
 */

/** "Read only" / "Read & write" / "Custom (n)" — one summary rule for list rows. */
function accessSummary(t: ApiToken): string {
  const writes = t.scopes.filter((s) => s.endsWith(":write")).length;
  if (t.read_only || writes === 0) return "Read only";
  const reads = t.scopes.filter((s) => s.endsWith(":read")).length;
  const total = reads + writes;
  return total >= 8 ? "Read & write" : `Custom (${t.scopes.length} permissions)`;
}

function TokenReveal({ token, onDone }: { token: string; onDone: () => void }) {
  const { copied, copy } = useClipboard();
  return (
    <div className="space-y-3">
      <p className="text-sm">
        Your new API key. <strong>Copy it now — for your security it is never shown
        again.</strong> Treat it like a password.
      </p>
      <div className="flex items-center gap-2">
        <code className="min-w-0 flex-1 select-all break-all rounded-md border border-border bg-muted px-3 py-2 text-xs">
          {token}
        </code>
        <Button
          variant="outline"
          size="sm"
          aria-label="Copy API key"
          onClick={async () => {
            if (await copy(token)) {
              toast.success("API key copied");
            } else {
              toast.error("Could not copy the API key. Select and copy it manually.");
            }
          }}
        >
          {copied === token ? <Check className="size-4" /> : <Copy className="size-4" />}
        </Button>
      </div>
      <Button onClick={onDone}>Done — I've saved it</Button>
    </div>
  );
}

function CreateKeyDialog() {
  const retry = useAuthRetry();
  const queryClient = useQueryClient();
  const { activeUnit } = useUnit();
  const [open, setOpen] = useState(false);
  const owner = useReauthOwner(open);
  const [name, setName] = useState("");
  const [access, setAccess] = useState<"read" | "write" | "custom">("read");
  const [customScopes, setCustomScopes] = useState<Set<string>>(new Set());
  const [expiresIn, setExpiresIn] = useState<string>("90d");
  const [minted, setMinted] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [factorRequired, setFactorRequired] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const submitting = useRef(false);
  // The request without its password, and the typed password beside it: the confirmation fields
  // are built at send time by the canonical helper (the password, or its proof).
  const submitted = useRef<{ body: Omit<Schemas["ApiTokenCreate"], "current_password">; typed: string } | null>(null);
  const passwordInput = useRef<HTMLInputElement>(null);

  const scopes = useQuery({ queryKey: ["api-scopes"], queryFn: api.apiScopes, enabled: open });
  const status = useQuery({ queryKey: ["2fa-status"], queryFn: () => api.twofaStatus(), enabled: open && !minted });
  const requiresCode = factorRequired || status.data?.enabled === true;
  // A passkey-only account mints a key with its passkey as well as the password.
  const passkeyReauth = useReauthPasskey(status.data?.enabled, activeUnit?.id);

  const create = useMutation({
    onMutate: () => retry.record,
    gcTime: 0,
    retry: false,
    // The mutation retains only this cleared ref, never credentials in variables or closures.
    mutationFn: async () => {
      const { body, typed } = submitted.current!;
      const result = await api.createApiToken({
        ...body,
        ...await passkeyReauth.reauth("current_password", typed),
      });
      if (!result.token) throw new Error("The server did not return the new API key.");
      return result;
    },
    onSuccess: (t) => {
      retry.clear("create");
      queryClient.invalidateQueries({ queryKey: ["api-tokens"] });
      setMinted(t.token ?? null);
      setPassword("");
      setCode("");
    },
    onError: (err, _variables, recordRetry) => {
      if (recordRetry?.("create", err)) return;
      let message = outcomeUnknown(err) ? UNCONFIRMED_WRITE_MESSAGE : "Could not create the API key.";
      if (passkeyReauth.learn(err)) {
        message = PASSKEY_REQUIRED;
      } else if (!(err instanceof ApiError) && reauthErrorMessage(err)) {
        message = reauthErrorMessage(err)!;
      } else if (err instanceof ApiError && err.status < 500 && err.isApiResponse) {
        const detail = err.message.toLowerCase();
        if (err.status === 400 && ["current password is incorrect", "current password incorrect"].includes(detail)) {
          message = "That password didn't match.";
        } else if (err.status === 400 && ["two-factor code is required", "two-factor code required"].includes(detail)) {
          message = "Enter the 6-digit code from your app or a recovery code.";
          setFactorRequired(true);
          void status.refetch();
        } else if (err.status === 400 && detail === "invalid two-factor code") {
          message = "Invalid code. Try again.";
          setFactorRequired(true);
          void status.refetch();
        } else if (err.status === 422 && err.isApiResponse) {
          // TWIN: Android/iOS ApiKeysScreen's key-create validation copy.
          message = "Check the name and options, then try again.";
        } else {
          message = err.isApiResponse && err.message.trim() ? err.message : message;
        }
      }
      if (outcomeUnknown(err)) void queryClient.invalidateQueries({ queryKey: ["api-tokens"] });
      setCreateError(message);
    },
    onSettled: (_data, error) => {
      submitted.current = null;
      if (!authRetryFromError(error)) {
        setPassword("");
        setCode("");
      }
      submitting.current = false;
    },
  });

  useEffect(() => {
    if (createError && !create.isPending) passwordInput.current?.focus();
  }, [createError, create.isPending]);

  const reset = () => {
    owner.clear();
    retry.clear();
    setName("");
    setAccess("read");
    setCustomScopes(new Set());
    setExpiresIn("90d");
    setMinted(null);
    setPassword("");
    setCode("");
    setFactorRequired(false);
    setCreateError(null);
    submitted.current = null;
    create.reset();
  };
  const close = () => {
    setOpen(false);
    reset();
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (submitting.current || minted) return;
        if (o) setOpen(true);
        else close();
      }}
    >
      <DialogTrigger asChild>
        <Button>
          <Plus className="size-4" /> Create API key
        </Button>
      </DialogTrigger>
      <DialogContent className="sm:max-w-lg" hideClose={!!minted}>
        <DialogHeader>
          <DialogTitle>{minted ? "Your new API key" : "Create an API key"}</DialogTitle>
          {!minted && (
            <DialogDescription>
              A key lets a script or another app access this family's data. Start read-only
              unless the tool needs to add data.
            </DialogDescription>
          )}
        </DialogHeader>
        {minted ? (
          <TokenReveal token={minted} onDone={close} />
        ) : (
          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (submitting.current || (owner.busy || !owner.ready && !retry.canRetry("create")) || !activeUnit || !password || !name.trim() || !status.data || status.isFetching || status.isError || (requiresCode && code.trim().length < 4)) return;
              if (access === "custom" && customScopes.size === 0) {
                toast.error("Pick at least one permission, or choose Read only.");
                return;
              }
              submitted.current = { typed: password, body: {
                ...owner.take(),
                name: name.trim(),
                family_id: activeUnit.id,
                scopes: access === "custom" ? [...customScopes] : [access],
                read_only: access === "read",
                expires_in: expiresIn === "never" ? null : expiresIn,
                ...(requiresCode ? { totp_code: code.trim() } : {}),
              } };
              submitting.current = true;
              setCreateError(null);
              create.mutate();
            }}
          >
            <Field
              label="Name"
              htmlFor="key-name"
              hint="What will use this key — e.g. “Weight-tracking script”."
            >
              <Input
                id="key-name"
                required
                maxLength={120}
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </Field>
            <Field label="Access" htmlFor="key-access">
              <div className="space-y-1.5" role="radiogroup" aria-label="Access">
                {(
                  [
                    ["read", "Read only", "Can look at data, can never change it. Recommended."],
                    ["write", "Read & write", "Can also log readings, doses and events."],
                    ["custom", "Custom…", "Pick exactly which permissions the key gets."],
                  ] as const
                ).map(([value, label, hint]) => (
                  <label key={value} className="flex cursor-pointer items-start gap-2 text-sm">
                    <input
                      type="radio"
                      name="key-access"
                      className="mt-1"
                      checked={access === value}
                      onChange={() => setAccess(value)}
                    />
                    <span>
                      <span className="font-medium">{label}</span>{" "}
                      <span className="text-muted-foreground">— {hint}</span>
                    </span>
                  </label>
                ))}
              </div>
            </Field>
            {access === "custom" && (
              <div className="max-h-48 space-y-1 overflow-y-auto rounded-md border border-border p-3">
                {scopes.isLoading && <Spinner className="size-4" />}
                {(scopes.data ?? []).map((s) => (
                  <label key={s.key} className="flex cursor-pointer items-start gap-2 text-sm">
                    <input
                      type="checkbox"
                      className="mt-1"
                      checked={customScopes.has(s.key)}
                      onChange={(e) => {
                        const next = new Set(customScopes);
                        if (e.target.checked) next.add(s.key);
                        else next.delete(s.key);
                        setCustomScopes(next);
                      }}
                    />
                    <span>
                      <code className="text-xs">{s.key}</code>{" "}
                      <span className="text-muted-foreground">— {s.description}</span>
                    </span>
                  </label>
                ))}
              </div>
            )}
            <Disclosure label="Advanced options">
              <Field
                label="Expires"
                htmlFor="key-expiry"
                hint="Expired keys stop working automatically — a safety net for keys you forget about."
              >
                <select
                  id="key-expiry"
                  className="h-9 w-full rounded-md border border-input bg-transparent px-3 text-sm"
                  value={expiresIn}
                  onChange={(e) => setExpiresIn(e.target.value)}
                >
                  <option value="30d">After 30 days</option>
                  <option value="90d">After 90 days (recommended)</option>
                  <option value="365d">After a year</option>
                  <option value="never">Never</option>
                </select>
              </Field>
            </Disclosure>
            <OwnerCodeFields owner={owner} disabled={create.isPending} />
            <CurrentPasswordFields
              id="key-confirm"
              password={password}
              onPasswordChange={setPassword}
              twoFactorEnabled={requiresCode}
              code={code}
              onCodeChange={setCode}
              passwordRef={passwordInput}
              errorId={createError || retry.message("create") ? "key-create-error" : undefined}
              disabled={create.isPending}
            />
            {passkeyReauth.needed && <p className="text-sm text-muted-foreground">{REAUTH_PASSKEY_NOTE}</p>}
            {status.isError && (
              <div className="space-y-2">
                <p role="alert" className="text-sm text-muted-foreground">Two-factor status couldn't be checked. Connect to the internet and try again.</p>
                <Button type="button" variant="outline" onClick={() => void status.refetch()} disabled={status.isFetching}>Retry</Button>
              </div>
            )}
            {(retry.message("create") || createError) && <p id="key-create-error" role="alert" className="text-sm text-destructive">{retry.message("create") ?? createError}</p>}
            <Button type="submit" disabled={create.isPending || (owner.busy || !owner.ready && !retry.canRetry("create")) || !activeUnit || !name.trim() || !password || status.isFetching || status.isError || !status.data || (requiresCode && code.trim().length < 4)}>
              {create.isPending && <Spinner className="size-4 text-primary-foreground" />}
              {retry.label("create", "Create key")}
            </Button>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

function sessionRejected(error: unknown): boolean {
  return error instanceof ApiError && error.isApiResponse && [401, 403].includes(error.status);
}

function KeyUsage({ tokenId, identity, onRejected, onRetry }: {
  tokenId: string; identity: string; onRejected: () => void; onRetry: () => void;
}) {
  const usage = useQuery({
    queryKey: ["api-token-usage", tokenId, identity],
    queryFn: async () => {
      try { return await api.apiTokenUsage(tokenId, 30); }
      catch (error) { if (sessionRejected(error)) onRejected(); throw error; }
    },
    refetchOnWindowFocus: false,
  });
  if (usage.isLoading) return <Spinner className="size-4" />;
  return <div className="space-y-2">
    {usage.isError && <div role="alert">
      <p className="text-sm text-muted-foreground">{usage.data ? "Couldn't refresh usage. Showing the last successful usage." : "Couldn't load usage."}</p>
      <Button variant="outline" size="sm" onClick={onRetry}>Retry usage</Button>
    </div>}
    {usage.data && <ApiUsageChart points={usage.data.points} />}
    <p className="text-xs text-muted-foreground">{API_USAGE_NOTE}</p>
  </div>;
}

function KeyRow({ token, identity, open, onOpenChange, onRejected, onRefresh }: {
  token: ApiToken; identity: string; open: boolean; onOpenChange: (open: boolean) => void;
  onRejected: () => void; onRefresh: () => void;
}) {
  useFormatPreferences();
  const retry = useAuthRetry();
  const queryClient = useQueryClient();
  const [confirmRevoke, setConfirmRevoke] = useState(false);
  const revoked = token.revoked_at != null;
  const expired = isApiTokenExpired(token);

  const revoke = useMutation({
    onMutate: () => retry.record,
    mutationFn: () => api.revokeApiToken(token.id),
    onSuccess: () => {
      retry.clear("revoke");
      toast.success("API key revoked — it stops working immediately");
      queryClient.invalidateQueries({ queryKey: ["api-tokens"] });
    },
    onError: (err, _variables, recordRetry) => { if (!recordRetry?.("revoke", err)) toast.error(err instanceof ApiError ? err.message : "Could not revoke the key."); },
  });

  return (
    <li className={`py-3 ${revoked ? "opacity-60" : ""}`}>
      <div className="flex items-center gap-3">
        <KeyRound className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-medium">
            {token.name}
            {revoked && (
              <span className="ml-2 rounded-full bg-muted px-2 py-0.5 text-xs">Revoked</span>
            )}
            {!revoked && expired && (
              <span className="ml-2 rounded-full bg-muted px-2 py-0.5 text-xs">Expired</span>
            )}
          </p>
          <p className="text-xs text-muted-foreground">
            {[
              `dmk_…${token.last_four}`,
              accessSummary(token),
              `Created ${formatDate(token.created_at)}`,
              token.last_used_at
                ? `Last used ${formatDateTime(token.last_used_at)}`
                : "Never used",
              token.expires_at ? `Expires ${formatDate(token.expires_at)}` : null,
            ]
              .filter(Boolean)
              .join(" · ")}
          </p>
        </div>
        {!revoked && (
          <Button
            variant="outline"
            size="sm"
            onClick={() => setConfirmRevoke(true)}
            disabled={revoke.isPending}
          >
            Revoke
          </Button>
        )}
      </div>
      {!revoked && (
        <div className="mt-2 pl-7">
          <Disclosure label="Usage" open={open} onOpenChange={onOpenChange}>
            <KeyUsage tokenId={token.id} identity={identity} onRejected={onRejected} onRetry={onRefresh} />
          </Disclosure>
        </div>
      )}
      <ConfirmDialog
        open={confirmRevoke}
        onOpenChange={(open) => { if (!open) retry.clear("revoke"); setConfirmRevoke(open); }}
        title={`Revoke “${token.name}”?`}
        description="Anything using this key stops working immediately. This can't be undone — create a new key if you need access again."
        confirmLabel={retry.label("revoke", "Revoke key")}
        destructive
        loading={revoke.isPending}
        confirmDisabled={!retry.canRetry("revoke")}
        onConfirm={() => { if (retry.canRetry("revoke")) revoke.mutate(); }}
      >
        {retry.message("revoke") && <p role="alert" className="text-sm text-destructive">{retry.message("revoke")}</p>}
      </ConfirmDialog>
    </li>
  );
}

export function DeveloperPage() {
  const { activeUnit } = useUnit();
  const identity = `${sessionIdentity()}:${activeUnit?.id}:${activeUnit?.role}`;
  return <DeveloperContent key={identity} identity={identity} />;
}

function DeveloperContent({ identity }: { identity: string }) {
  const operatorFlag = useOperatorFlag();
  const { activeUnit } = useUnit();
  const client = useQueryClient();
  const [expanded, setExpanded] = useState<string[]>([]);
  const [rejected, setRejected] = useState(false);
  const expandedRef = useRef(expanded);
  const pollTimer = useRef<ReturnType<typeof setInterval> | undefined>(undefined);
  const pollGeneration = useRef(0);
  const stopPolling = useCallback(() => {
    pollGeneration.current++;
    clearInterval(pollTimer.current);
    pollTimer.current = undefined;
  }, []);
  const rejectReads = useCallback(() => {
    stopPolling();
    setRejected(true);
  }, [stopPolling]);
  // TWIN: Android ApiKeysScreen ↔ iOS ApiKeysUsageReads. New rows mount their own
  // usage query; create/revoke invalidate the list independently of this shared refresh.
  const inFlight = useRef<Promise<void> | null>(null);
  const tokens = useQuery({
    queryKey: ["api-tokens", identity],
    queryFn: async () => {
      try { return await api.listApiTokens(); }
      catch (error) { if (sessionRejected(error)) rejectReads(); throw error; }
    },
    enabled: !rejected,
    refetchOnWindowFocus: false,
  });
  const active = (tokens.data ?? []).filter((t) => t.revoked_at == null);
  const revoked = (tokens.data ?? []).filter((t) => t.revoked_at != null);
  const refreshUsage = useCallback((): Promise<void> => {
    if (inFlight.current) return inFlight.current;
    if (rejected) return Promise.resolve();
    inFlight.current = Promise.all([
      client.refetchQueries({ queryKey: ["api-tokens", identity], type: "active" }, { cancelRefetch: false }),
      client.refetchQueries({ queryKey: ["api-token-usage"], type: "active", predicate: (q) =>
        q.queryKey[2] === identity && expandedRef.current.includes(String(q.queryKey[1])) }, { cancelRefetch: false }),
    ]).then(() => {}).finally(() => { inFlight.current = null; });
    return inFlight.current;
  }, [client, identity, rejected]);
  const restartPolling = useCallback(() => {
    stopPolling();
    const epoch = pollGeneration.current;
    if (!rejected && document.visibilityState === "visible" && expandedRef.current.length > 0) {
      pollTimer.current = setInterval(() => {
        if (epoch === pollGeneration.current && document.visibilityState === "visible" && expandedRef.current.length > 0) {
          void refreshUsage();
        }
      }, API_USAGE_REFRESH_MS);
    }
  }, [refreshUsage, rejected, stopPolling]);
  const updateExpanded = useCallback((next: string[]) => {
    const wasPolling = expandedRef.current.length > 0;
    // TWIN: Android cancels pending frame publication; Swift invalidates pollGeneration.
    // Retire the deadline and closed query at the event, before React applies the state.
    expandedRef.current = next;
    setExpanded(next);
    if (wasPolling !== (next.length > 0)) restartPolling();
  }, [restartPolling]);
  useLayoutEffect(() => {
    if (!tokens.data) return;
    const next = expandedRef.current.filter((id) => tokens.data.some((t) => t.id === id && !t.revoked_at));
    if (next.length !== expandedRef.current.length) updateExpanded(next);
  }, [tokens.data, updateExpanded]);
  useLayoutEffect(() => {
    const resume = () => {
      if (document.visibilityState === "visible") void refreshUsage();
      restartPolling();
    };
    restartPolling();
    window.addEventListener("focus", resume);
    document.addEventListener("visibilitychange", resume);
    return () => {
      stopPolling();
      window.removeEventListener("focus", resume);
      document.removeEventListener("visibilitychange", resume);
    };
  }, [refreshUsage, restartPolling, stopPolling]);
  const row = (t: ApiToken) => <KeyRow key={t.id} token={t} identity={identity}
    open={expanded.includes(t.id)} onOpenChange={(open) => updateExpanded(open ? [...new Set([...expandedRef.current, t.id])] : expandedRef.current.filter((id) => id !== t.id))}
    onRejected={rejectReads} onRefresh={() => void refreshUsage()} />;

  return (
    <div className="mx-auto max-w-[860px]">
      <PageHeader title="Developer" />
      <div className="space-y-4">
        <SectionCard label="What is this?">
          <CardNote>
            API keys let your own scripts or other software read (or add to) this family's
            data — for example exporting readings to a spreadsheet, or pushing weights from
            a smart scale. <strong>If you don't use tools like that, you don't need
            anything on this page.</strong> Keys only ever grant the access you choose,
            and you can revoke one at any time.
          </CardNote>
          <p className="text-sm">
            <ApiReferenceLink {...API_REFERENCE_CONFIG} />{" "}
            <span className="text-muted-foreground">
              · the in-app help has a quickstart under Help → “Using the DossierMD API”.
            </span>
          </p>
        </SectionCard>

        <SectionCard label="Your API keys">
          {(active.length > 0 || revoked.length > 0 || tokens.isError) && (
            <Button variant="outline" size="sm" className="mb-3" onClick={() => void refreshUsage()}>Refresh usage</Button>
          )}
          {tokens.isError && <p role="alert" className="mb-3 text-sm">{tokens.data && !rejected ? "Couldn't refresh API keys. Showing the last successful list." : "Couldn't load API keys."}</p>}
          {rejected ? <p role="alert">Access to API keys was rejected.</p> : tokens.isLoading ? (
            <Spinner className="size-4" />
          ) : active.length === 0 ? (
            <p className="mb-3 text-sm text-muted-foreground">
              You don't have any API keys. That's normal — create one only if a script or
              app asks for one.
            </p>
          ) : (
            <ul className="mb-3 divide-y divide-border">
              {active.map(row)}
            </ul>
          )}
          {operatorFlag("public_api") && activeUnit && <CreateKeyDialog key={`${sessionIdentity()}:${activeUnit.id}`} />}
          {!rejected && revoked.length > 0 && (
            <div className="mt-4">
              <Disclosure label={`Revoked keys (${revoked.length})`}>
                <ul className="divide-y divide-border">
                  {revoked.map(row)}
                </ul>
              </Disclosure>
            </div>
          )}
        </SectionCard>
      </div>
    </div>
  );
}
