import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link2, Network, QrCode } from "lucide-react";
import QRCode from "qrcode";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { ConnectedFamilyCard } from "@/components/ConnectedFamilyCard";
import { BreakGlassPanel } from "@/components/BreakGlassPanel";
import { ConnectionCard } from "@/components/ConnectionCard";
import { PeopleLoadError } from "@/components/PeopleLoadError";
import { ConnectionScopeNotice } from "@/components/ConnectionScopeNotice";
import { PageHeader } from "@/components/PageHeader";
import { ScanQrDialog } from "@/components/ScanQrDialog";
import { UnitSwitcher } from "@/components/UnitSwitcher";
import { Button } from "@/components/ui/button";
import { CopyRow } from "@/components/ui/copy-row";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Card } from "@/components/ui/card";
import { EmptyState, LoadError, LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { SectionCard, SectionLabel } from "@/components/ui/section";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { useFeatureFlags } from "@/lib/featureFlags";
import { CONNECTION_COPY, pairingQrValue, parsePairingCode } from "@/lib/pairing";
import { useUnitRole } from "@/lib/roles";
import { formatDateTime } from "@/lib/utils";
import type { Schemas } from "@/lib/schema";
import { outcomeUnknown, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import { useAuth } from "@/providers/AuthProvider";
import type { Connection } from "@/lib/types";
import { useUnit } from "@/providers/UnitProvider";

// TWIN: Android ui/ConnectionsScreen.kt ↔ iOS Screens/ConnectionsScreen.swift.
// Only the API's typed admission response proves that a write was refused before dispatch.
function connectionAdmissionRefused(err: unknown): boolean {
  if (!(err instanceof ApiError) || err.status !== 503 || !err.isApiResponse) return false;
  const detail = err.detail as { code?: unknown; message?: unknown } | undefined;
  return typeof detail?.message === "string" && typeof detail.code === "string" &&
    ["security_store_unavailable", "resource_busy", "kdf_busy"].includes(detail.code);
}

/** A QR encoding this unit's pairing code, for the other family to scan in-app. */
function PairingQr({ code }: { code: string }) {
  const [src, setSrc] = useState<string>("");
  useEffect(() => {
    let current = true;
    setSrc("");
    QRCode.toDataURL(pairingQrValue(code), { margin: 1, width: 200 })
      .then((value) => { if (current) setSrc(value); })
      .catch(() => { if (current) setSrc(""); });
    return () => { current = false; };
  }, [code]);
  if (!src) return null;
  return (
    <img
      src={src}
      alt="Your family's pairing QR code"
      className="mx-auto mt-3 size-44 rounded-lg bg-white p-2"
    />
  );
}

export function ConnectionsPage() {
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const { canManage, role } = useUnitRole();
  const [boundary, setBoundary] = useState(0);
  useEffect(() => {
    const clear = () => setBoundary((n) => n + 1);
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);
  if (!user) return <LoadingScreen />;
  // Teardown retires pending operations too; a metadata refetch never changes this key.
  return <ConnectionsContent key={`${sessionEpoch()}|${user?.id}|${activeUnit?.id}|${role}|${canManage}|${boundary}`} />;
}

function ConnectionsContent() {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const { canManage } = useUnitRole();
  const flag = useFeatureFlags();
  const qc = useQueryClient();
  const familyId = activeUnit?.id;
  const entryRef = useRef<HTMLInputElement>(null);
  const [code, setCode] = useState("");
  const [issued, setIssued] = useState<Schemas["ConnectionCodeIssued"] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [unknownMint, setUnknownMint] = useState(false);
  const [needsStatus, setNeedsStatus] = useState(false);
  const [confirm, setConfirm] = useState<"replace" | "stop" | null>(null);
  const generation = useRef(0);
  const live = useRef(true);
  const epoch = useRef(sessionEpoch());
  const working = useRef(false);
  const current = (op: number) => live.current && op === generation.current && epoch.current === sessionEpoch();
  useEffect(() => {
    live.current = true;
    const clear = () => { live.current = false; generation.current++; setIssued(null); setCode(""); setShowQr(false); setConfirm(null); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => { live.current = false; generation.current++; window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear); };
  }, []);
  useEffect(() => {
    if (!issued) return;
    let timer: ReturnType<typeof setTimeout>;
    const expire = () => {
      const delay = new Date(issued.expires_at).getTime() - Date.now();
      if (delay <= 0) {
        // A replacement that arrived meanwhile stays.
        setIssued(shown => (shown === issued ? null : shown)); setShowQr(false);
      }
      else timer = setTimeout(expire, Math.min(delay, 2_147_483_647));
    };
    expire();
    return () => clearTimeout(timer);
  }, [issued]);
  const status = useQuery({
    queryKey: ["connection-code", familyId],
    queryFn: () => api.connectionCodeStatus(familyId!),
    enabled: !!familyId && canManage,
  });
  const [showQr, setShowQr] = useState(false);
  const refreshStatus = async (op = generation.current) => {
    const result = await status.refetch();
    if (current(op) && result.isSuccess) setNeedsStatus(false);
  };

  const connections = useQuery({
    queryKey: ["connections", familyId],
    queryFn: () => api.listConnections(familyId!),
    enabled: !!familyId,
  });
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });

  const invalidate = () => qc.invalidateQueries({ queryKey: ["connections", familyId] });

  // Incoming requests awaiting your decision get their own card; everything else
  // (accepted links + your outgoing requests) lists under "Your connections".
  const requests = (connections.data ?? []).filter(
    (c) => c.direction === "incoming" && c.status === "pending",
  );
  const others = (connections.data ?? []).filter(
    (c) => !(c.direction === "incoming" && c.status === "pending"),
  );

  const failureMessage = (err: unknown) => err instanceof ApiError
    ? err.status === 410 ? CONNECTION_COPY.upgrade : err.status === 404 ? CONNECTION_COPY.invalid : err.message
    : "Could not save this change.";

  // Neither issued authority nor entered authority passes through a query/mutation cache.
  const codeAction = async (action: "mint" | "stop") => {
    if (!familyId || !canManage || needsStatus || working.current || !current(generation.current)) return;
    working.current = true;
    const op = ++generation.current;
    setBusy(true); setError(null);
    try {
      if (action === "stop") {
        await api.deleteConnectionCode(familyId);
        if (!current(op)) return;
        setIssued(null); setShowQr(false); setUnknownMint(false);
      } else {
        const value = await withSharingAuth(familyId, (stepUp) => api.createConnectionCode(familyId, { stepUp }));
        if (!current(op)) return;
        setIssued(value); setShowQr(false); setUnknownMint(false);
      }
      setConfirm(null);
      void status.refetch();
    } catch (err) {
      if (!current(op)) return;
      if (outcomeUnknown(err) && !connectionAdmissionRefused(err)) {
        setIssued(null); setShowQr(false); setUnknownMint(action === "mint"); setConfirm(null);
        setError(UNCONFIRMED_WRITE_MESSAGE); setNeedsStatus(true);
        await refreshStatus(op);
      } else setError(failureMessage(err));
    } finally {
      if (current(op)) { setBusy(false); working.current = false; }
    }
  };
  const sendRequest = async (raw: string) => {
    const target = parsePairingCode(raw);
    if (!target) { setError(CONNECTION_COPY.invalid); return; }
    if (!familyId || !canManage || working.current || !current(generation.current)) return;
    working.current = true;
    const op = ++generation.current;
    setBusy(true); setError(null);
    try {
      await withSharingAuth(familyId, (stepUp) => api.requestConnection(familyId, target, undefined, { stepUp }));
      if (!current(op)) return;
      void invalidate(); setCode(""); toast.success("Connection request sent");
    } catch (err) {
      if (current(op)) setError(outcomeUnknown(err) && !connectionAdmissionRefused(err) ? UNCONFIRMED_WRITE_MESSAGE : failureMessage(err));
    } finally {
      if (current(op)) { setBusy(false); working.current = false; }
    }
  };
  if (!activeUnit) return <LoadingScreen />;

  return (
    <div className="">
      <PageHeader title="Connections" actions={<UnitSwitcher />} />

      <div className="grid gap-4 [grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr))]">
        {canManage && <Card className="border-primary/25 bg-accent p-[18px]">
          <SectionLabel tone="teal">Your connection code</SectionLabel>
          <p className="mb-3 mt-1 text-sm text-muted-foreground">{CONNECTION_COPY.share}</p>
          {status.isError && <LoadError variant="inline" title="Couldn't check your connection code" onRetry={() => void refreshStatus()} />}
          {issued ? <>
            <CopyRow key={issued.code} label="code" value={issued.code} mono />
            <p className="text-sm">{CONNECTION_COPY.expires.replace("{date/time}", formatDateTime(issued.expires_at))}</p>
            <Button type="button" variant="ghost" onClick={() => setShowQr(v => !v)} aria-expanded={showQr}>
              <QrCode /> {showQr ? "Hide QR" : "Show QR to scan"}
            </Button>
            {showQr && <PairingQr key={issued.code} code={issued.code} />}
          </> : <p className="mb-3 text-sm" role={unknownMint ? "status" : undefined}>
            {unknownMint ? CONNECTION_COPY.unknownMint : status.data?.exists ? CONNECTION_COPY.revisit : null}
          </p>}
          <div className="flex flex-wrap gap-2">
            <Button disabled={busy || needsStatus || !status.data} onClick={() => {
              if (issued || status.data?.exists || unknownMint) setConfirm("replace");
              else void codeAction("mint");
            }}>{issued || status.data?.exists || unknownMint ? CONNECTION_COPY.replace : CONNECTION_COPY.create}</Button>
            {(issued || status.data?.exists || unknownMint) && <Button variant="outline" disabled={busy || needsStatus} onClick={() => setConfirm("stop")}>{CONNECTION_COPY.stop}</Button>}
          </div>
          <ConfirmDialog open={confirm !== null} onOpenChange={open => { if (!busy && !open) setConfirm(null); }}
            title={confirm === "stop" ? CONNECTION_COPY.stop : CONNECTION_COPY.replace}
            description={confirm === "stop" ? CONNECTION_COPY.stopEffect : CONNECTION_COPY.replaceEffect}
            confirmLabel={confirm === "stop" ? CONNECTION_COPY.stop : CONNECTION_COPY.replace}
            loading={busy} onConfirm={() => void codeAction(confirm === "stop" ? "stop" : "mint")} >
            {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
          </ConfirmDialog>
        </Card>}

        {/* Connect with a relative's family */}
        <SectionCard label="Connect with a family">
          <p className="mb-3 text-[12px] font-medium leading-relaxed text-muted-foreground">
            Scan their QR, or paste a relative’s connection code, to send a request.
          </p>
          <p className="mb-3 text-sm text-muted-foreground">{CONNECTION_COPY.scanAlternative}</p>
          {/* What connecting exposes, on screen before either way of sending (paste or QR scan —
              a scan sends straight away) and shown to every role. */}
          <ConnectionScopeNotice stage="connect" className="mb-3" />
          {/* Requesting a connection is a family-level action (admin/owner only). */}
          {canManage ? (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void sendRequest(code);
              }}
              className="space-y-3"
            >
              <Field label="Connection code" htmlFor="conn-code">
                <Input
                  id="conn-code"
                  ref={entryRef}
                  required
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                  placeholder="Paste code…"
                />
              </Field>
              <div className="flex gap-2">
                <Button type="submit" disabled={busy} className="flex-1">
                  <Link2 /> Send request
                </Button>
                <ScanQrDialog onManual={() => entryRef.current?.focus()} onResult={(raw) => void sendRequest(raw)} />
              </div>
            </form>
          ) : (
            <p className="text-xs text-muted-foreground">
              Only a family admin can send connection requests.
            </p>
          )}
        </SectionCard>
      </div>

      {error && !confirm && <p role="alert" className="mt-3 text-sm text-destructive">{error}</p>}

      {(requests.length > 0 || others.length > 0) && <PeopleLoadError members={members} className="mt-6" />}

      {requests.length > 0 && (
        <section className="mt-6">
          <SectionLabel className="mb-3">Requests to you</SectionLabel>
          {/* minmax(0,1fr): a long family name must not widen the single column past a phone. */}
          <div className="grid grid-cols-[minmax(0,1fr)] gap-3">
            {requests.map((c: Connection) => (
              <ConnectionCard
                key={c.id}
                connection={c}
                familyId={familyId!}
                members={members.data}
              />
            ))}
          </div>
        </section>
      )}

      <section className="mt-6">
        <SectionLabel className="mb-3">Your connections</SectionLabel>
        {/* A failed background refresh (realtime event, reconnect resync) keeps the cards that
            loaded earlier: unmounting them would drop an unopened one-time emergency link,
            which a BreakGlassPanel holds only in memory. With no card to keep (nothing cached,
            or a cached empty list), the panel below replaces the empty state instead. */}
        {connections.isError && others.length > 0 && (
          <LoadError
            variant="inline"
            className="mb-3"
            title="Couldn't load your connections"
            description="We couldn't fetch your connections or any requests waiting for you just now."
            onRetry={() => void connections.refetch()}
            retrying={connections.isFetching}
          />
        )}
        {connections.isLoading ? (
          <PageSkeleton kind="cards" rows={3} />
        ) : connections.isError && others.length === 0 ? (
          // Never "No connections yet": the read failed, and it also carries the requests to you.
          <LoadError
            icon={<Network />}
            title="Couldn't load your connections"
            description="We couldn't fetch your connections or any requests waiting for you just now."
            onRetry={() => void connections.refetch()}
            retrying={connections.isFetching}
          />
        ) : others.length > 0 ? (
          <div className="grid grid-cols-[minmax(0,1fr)] gap-3">
            {others.map((c: Connection) => (
              <div key={c.id}>
                <ConnectionCard
                  connection={c}
                  familyId={familyId!}
                  members={members.data}
                />
                {flag("break_glass") && (
                  <BreakGlassPanel
                    connection={c}
                    familyId={familyId!}
                    members={members.data}
                  />
                )}
              </div>
            ))}
          </div>
        ) : connections.isSuccess ? (
          <EmptyState
            icon={<Network />}
            title="No connections yet"
            description="Share your code with a relative, or paste theirs above to connect."
          />
        ) : null}
      </section>

      {/* The covered login (any role) sees requests about themself; admins see all. */}
      {flag("break_glass") && familyId && (
        <IncomingBreakGlassCard familyId={familyId} />
      )}

      <section className="mt-6">{familyId && <ConnectedFamilyCard familyId={familyId} />}</section>
    </div>
  );
}

/** What a failed Decline says: a veto that did not land means the request is still running toward
 *  its release. TWIN (byte-identical copy): iOS `DECLINE_FAILED_MESSAGE` in
 *  ios/DossierMD/Screens/BreakGlassPanel.swift, Android BreakGlassPanel.kt. */
const DECLINE_FAILED_MESSAGE = "Couldn't decline — the request is still pending.";

/** What a Decline that came too late says: the grantee had already retrieved the report, so the
 *  veto changed nothing. TWIN (byte-identical copy): iOS `DECLINE_TOO_LATE_MESSAGE`, Android. */
const DECLINE_TOO_LATE_MESSAGE = "This request was already released — it could not be declined.";

/** A veto the server answered with `released`: nothing was declined, and nothing is left to retry. */
class DeclineTooLate extends Error {
  constructor() {
    super(DECLINE_TOO_LATE_MESSAGE);
  }
}

/** Owner-side card: pending emergency-access requests you can still veto during the window. */
export function IncomingBreakGlassCard({ familyId }: { familyId: string }) {
  useFormatPreferences();
  const qc = useQueryClient();
  // A viewer may see a request about themself but the server refuses their veto.
  const { canEdit: canDecline } = useUnitRole();
  // Requests whose Decline answered `released`: the row says so even while the re-read that would
  // show it released has failed.
  const [tooLate, setTooLate] = useState<ReadonlySet<string>>(() => new Set());
  // Requests a Decline was sent for and the server has not confirmed: added when it is sent,
  // removed only on `vetoed`/`cancelled`. So a Decline that failed in ANY way — a `released`
  // answer, a lost answer, a 5xx — keeps its row, saying it is still pending, and keeps a row the
  // release then overtakes: the card lists pending requests only, so the re-read would otherwise
  // drop it exactly as a Decline that worked does. Twin of Android `declineUnconfirmed` /
  // `incomingBreakGlassRows` (ui/BreakGlassPanel.kt) and iOS `declineErrors` /
  // `incomingBreakGlassRows` (Screens/BreakGlassPanel.swift).
  const [declineUnconfirmed, setDeclineUnconfirmed] = useState<ReadonlySet<string>>(
    () => new Set(),
  );
  const requests = useQuery({
    queryKey: ["break-glass-requests", familyId],
    queryFn: () => api.listBreakGlassRequests(familyId),
    enabled: !!familyId,
    // Always, not only while a request is pending (twin of Android IncomingBreakGlassCard): a
    // poll derived from the rows stopped for good once a read failed with nothing on screen, and
    // it never picked up a request that ARRIVES while this page is open — the realtime event
    // ("break-glass") does not match this query's key. Doing nothing releases the report.
    refetchInterval: 30_000,
  });
  // A 200 is not a decline: the server's veto is a no-op on a request that is no longer pending
  // and answers with its stored status — `released` when the grantee already retrieved the
  // report. Only `vetoed`, or `cancelled` (its grant was withdrawn first), means nothing will be
  // released. Twin of iOS `declineBreakGlass`.
  const veto = useMutation({
    mutationFn: async (id: string) => {
      const out = await api.vetoBreakGlassRequest(familyId, id);
      if (out.status === "vetoed" || out.status === "cancelled") return out;
      if (out.status === "released") throw new DeclineTooLate();
      throw new Error(DECLINE_FAILED_MESSAGE);
    },
    onMutate: (id) => setDeclineUnconfirmed((prev) => new Set(prev).add(id)),
    onSuccess: (_out, id) => {
      setDeclineUnconfirmed((prev) => {
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
      toast.success("Request declined");
    },
    // One line for every failure but `released`, as Android and iOS: the veto is idempotent on
    // the server, so trying again is safe even when the answer that was lost was a success.
    onError: (err, id) => {
      if (err instanceof DeclineTooLate) {
        setTooLate((prev) => new Set(prev).add(id));
        toast.error(DECLINE_TOO_LATE_MESSAGE);
      } else {
        toast.error(DECLINE_FAILED_MESSAGE);
      }
    },
    // Re-read after every Decline, answered or not: only the server's list says whether it is
    // still pending.
    onSettled: () => qc.invalidateQueries({ queryKey: ["break-glass-requests", familyId] }),
  });

  const rows = (requests.data ?? []).filter(
    (r) => r.status === "pending" || (r.status === "released" && declineUnconfirmed.has(r.id)),
  );
  // A failed read is never "nothing to decline": each row says "Releases <deadline> unless you
  // decline", so hiding the card on a failure hid the only Decline control while its window ran
  // on. With nothing cached, a retry puts the query back to pending with no error (offline it is
  // paused), so "no data yet and a read has failed" still counts as failed until a read succeeds.
  const requestsFailed = requests.isError || (!requests.data && requests.errorUpdateCount > 0);
  if (!requestsFailed && rows.length === 0) return null;

  return (
    <section className="mt-6">
      <SectionLabel className="mb-3">Emergency access requests</SectionLabel>
      <div className="grid gap-2">
        {/* A failed POLL keeps the rows it last saw — and their Decline — under the error. The
            copy is Android's and iOS's (BreakGlassPanel.kt / .swift), word for word. */}
        {requestsFailed && (
          <LoadError
            variant="inline"
            title="Couldn't check for emergency-access requests."
            description="If one is open, its veto window is still running."
            onRetry={() => void requests.refetch()}
            retrying={requests.isFetching}
          />
        )}
        {rows.map((r) => {
          // The Decline came too late: the re-read says released, or — while that re-read failed
          // and the row is still the pending one it last saw — the veto's own answer did. Nothing
          // is left to decline, so no Decline button.
          const late = r.status === "released" || tooLate.has(r.id);
          // A Decline the server never confirmed, and not one in flight: it stays on the row,
          // not only in a toast that has gone — at the deadline the report releases.
          const unconfirmed =
            !late &&
            declineUnconfirmed.has(r.id) &&
            !(veto.isPending && veto.variables === r.id);
          return (
            <div
              key={r.id}
              className="flex items-center justify-between gap-3 rounded-lg border border-amber-500/40 bg-amber-500/5 px-3 py-2.5"
            >
              <div className="text-sm">
                <p className="font-medium text-ink-1">
                  {r.requester_family_name ?? "A connected family"} requested emergency access to{" "}
                  {r.member_name}
                </p>
                <p className="text-xs text-muted-foreground">
                  {r.include_private ? "Includes private items. " : ""}
                  {late
                    ? `Released${r.released_at ? ` ${formatDateTime(r.released_at)}` : ""}.`
                    : `Releases ${formatDateTime(r.veto_deadline)} unless you decline.`}
                  {r.reason ? ` — "${r.reason}"` : ""}
                </p>
                {late && <p role="alert" className="mt-1 text-xs text-destructive">{DECLINE_TOO_LATE_MESSAGE}</p>}
                {unconfirmed && canDecline && (
                  <div className="mt-1 flex flex-wrap items-center gap-x-2 text-xs">
                    <p role="alert" className="text-destructive">{DECLINE_FAILED_MESSAGE}</p>
                    <button
                      type="button"
                      className="font-medium text-primary underline-offset-2 hover:underline"
                      onClick={() => veto.mutate(r.id)}
                      disabled={veto.isPending}
                      aria-label={`Try again: decline the request for ${r.member_name ?? "this person"}`}
                    >
                      Try again
                    </button>
                  </div>
                )}
              </div>
              {!late && canDecline && (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => veto.mutate(r.id)}
                  disabled={veto.isPending}
                >
                  Decline
                </Button>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}
