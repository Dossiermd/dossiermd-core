import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound, Link2, Lock, Share2, Trash2 } from "lucide-react";
import { useCallback, useRef, useState } from "react";
import { RecipientEmailField } from "@/components/RecipientEmailField";
import { rememberShareRecipient } from "@/lib/shareRecipients";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { CopyRow, copyQuiet } from "@/components/ui/copy-row";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { Badge } from "@/components/ui/badge";
import { Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { ScanPendingDescription } from "@/components/FileScanBadge";
import { api, ApiError } from "@/lib/api";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { isFileServable, SHARE_WAIT_ERROR } from "@/lib/fileScan";
import type { DocumentCollection, DocumentMeta, ShareLink } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { SHARE_PASSWORD_EMAIL_NOTE } from "@/lib/sharePasswords";
import { outwardFailureMessage, sealDocumentLink, type SealableFile } from "@/lib/outwardFlows";
import { COLLECTION_CHANGED, FILES_CHECKING, FILES_LIST_FAILED, FILES_NONE, filesHeading, PREPARING } from "@/lib/outwardSharing";
import { useSealsOutward } from "@/lib/useOutwardRefresh";
import { outcomeUnknown } from "@/lib/writeOutcome";
import { ShareSheetButton } from "@/components/ShareSheetButton";

const EXPIRY_OPTIONS = [
  { value: 1, label: "1 day" },
  { value: 7, label: "7 days" },
  { value: 14, label: "14 days" },
  { value: 30, label: "30 days" },
  { value: 90, label: "90 days" },
];

/**
 * Mint/manage temporary public view links for a single document OR a whole
 * collection (served as a .zip) — one component, uniform across file types. Links are
 * password-protected by default (double protection) and can be emailed to a recipient.
 */
export function ShareLinkDialog({
  familyId,
  doc,
  collection,
  scanStatus,
}: {
  familyId: string;
  doc?: DocumentMeta;
  collection?: DocumentCollection;
  /** A collection's worst slice status (collections carry none themselves); a doc uses its own. */
  scanStatus?: string | null;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  // Radix hears Escape on the document before the field does, so while the suggestions show,
  // Escape must close them and not the dialog.
  const suggestionsOpen = useRef(false);
  const trackSuggestions = useCallback((o: boolean) => { suggestionsOpen.current = o; }, []);
  const [days, setDays] = useState(14);
  const [email, setEmail] = useState("");
  const [passwordProtect, setPasswordProtect] = useState(true);
  const [shareError, setShareError] = useState<string | null>(null);
  const [created, setCreated] = useState<ShareLink | null>(null);
  // ADR-0061: a device-custody family's link is sealed on this device; its key rides only in
  // the copied URL, so no email. A lost answer may have made the link live, so
  // Create stays off until the person refreshes the list (no automatic second link).
  const sealed = useSealsOutward(familyId);
  const [mintUnconfirmed, setMintUnconfirmed] = useState(false);

  const isCollection = !!collection;
  const targetId = (doc?.id ?? collection?.id)!;
  // A busy security-check lane answers 503 + Retry-After; the wait is per action,
  // keyed to this family/target, and only an explicit tap after it retries (never automatic).
  const admission = useAuthRetry(`share-link|${familyId}|${targetId}`);
  const targetName = doc?.display_name ?? doc?.filename ?? collection?.name ?? "";

  const reset = () => {
    setEmail("");
    setPasswordProtect(true);
    setCreated(null);
    setShareError(null);
    setMintUnconfirmed(false);
  };

  const links = useQuery({
    queryKey: ["share-links", familyId, targetId],
    queryFn: () =>
      isCollection
        ? api.listCollectionShareLinks(familyId, targetId)
        : api.listShareLinks(familyId, targetId),
    enabled: open,
  });

  // ADR-0061: a sealed collection link carries exactly the files this dialog SHOWS. The list
  // below is what the person confirms; Share re-reads it first and, if it changed, shows the new
  // list and asks for another press before anything is prepared (the server never picks).
  const collectionFiles = useQuery({
    queryKey: ["share-collection-files", familyId, targetId],
    queryFn: async () => servableFiles((await api.getCollection(familyId, targetId)).documents),
    enabled: open && sealed && isCollection,
  });
  const [listChanged, setListChanged] = useState(false);

  // prepare → seal each file on this device → upload → activate. `shown` is the snapshot the
  // dialog rendered when Share was pressed; the prepare answer must name exactly those
  // (`checkPreparedTargets`), or nothing is read or sealed.
  const sealedCreate = async (shown: readonly DocumentMeta[]): Promise<ShareLink> => {
    const byId = new Map(shown.map((d) => [d.id.toLowerCase(), d] as const));
    if (isCollection) {
      const fresh = servableFiles((await api.getCollection(familyId, targetId)).documents);
      if (!sameFiles(fresh, shown)) {
        qc.setQueryData(["share-collection-files", familyId, targetId], fresh);
        throw new CollectionChanged();
      }
    }
    const readFile = async (documentId: string): Promise<SealableFile> => {
      const meta = byId.get(documentId.toLowerCase());
      // The person's own scan-gated download: a file the server would not serve is not sealed.
      const blob = await api.downloadDocument(familyId, documentId);
      return {
        bytes: new Uint8Array(await blob.arrayBuffer()),
        contentType: blob.type || meta?.content_type || "application/octet-stream",
        filename: meta?.filename ?? null,
      };
    };
    const r = await withSharingAuth(familyId, (stepUp) => sealDocumentLink({
      familyId,
      target: isCollection ? { collectionId: targetId, documentIds: shown.map((d) => d.id) } : { documentId: targetId },
      expiresInDays: days,
      password: passwordProtect,
      readFile,
      memberId: doc?.member_id ?? collection?.member_id,
      stepUp,
    }));
    return {
      id: r.linkId,
      token: null,
      url: r.url,
      password: r.password,
      password_protected: r.password !== null,
      emailed: false,
      expires_at: r.expiresAt,
      created_at: r.asOf,
      last_accessed_at: null,
      access_count: 0,
    } as ShareLink;
  };

  const create = useMutation({
    mutationFn: (shown: readonly DocumentMeta[] | null) => {
      setShareError(null);
      setListChanged(false);
      const body = {
        expires_in_days: days,
        password_protect: passwordProtect,
        recipient_email: email.trim() || null,
      };
      if (sealed) {
        return sealedCreate(shown ?? (doc ? [doc] : []));
      }
      return withSharingAuth(familyId, (stepUp) => isCollection
        ? api.createCollectionShareLink(familyId, targetId, body, { stepUp })
        : api.createShareLink(familyId, targetId, body, { stepUp }));
    },
    onSuccess: (link) => {
      admission.clear("create");
      qc.invalidateQueries({ queryKey: ["share-links", familyId, targetId] });
      rememberShareRecipient(email);
      setCreated(link);
      if (link.url) void copyQuiet(link.url);
      toast.success(link.emailed ? "Link created & emailed" : "Share link created");
    },
    onError: (err) => {
      setCreated(null);
      if (err instanceof CollectionChanged) {
        setListChanged(true);
        return;
      }
      if (admission.record("create", err)) {
        setShareError(null);
        return;
      }
      if (sealed && outcomeUnknown(err)) {
        setShareError("We couldn't confirm the link was created. Refresh the list below to check before trying again.");
        setMintUnconfirmed(true);
        void qc.invalidateQueries({ queryKey: ["share-links", familyId, targetId] });
        return;
      }
      setShareError(outwardFailureMessage(err) ?? (err instanceof ApiError ? err.message : "Could not create link."));
      void qc.invalidateQueries({ queryKey: ["share-links", familyId, targetId] });
    },
  });

  const revoke = useMutation({
    mutationFn: (id: string) => api.revokeShareLink(familyId, id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["share-links", familyId, targetId] });
      toast.success("Link revoked");
    },
    onError: () => toast.error("Could not revoke link."),
  });

  const fmt = (iso: string) => formatDate(iso);

  // Background virus check: nothing is shared before it passes (hidden once removed).
  const scan = doc?.scan_status ?? scanStatus;
  // A missing original (metadata-only archive import) is never shared, and never "pending".
  if (doc?.file_available === false) return null;
  if (scan !== "pending" && !isFileServable(scan)) return null;
  if (scan === "pending") {
    const hintId = `share-wait-${targetId}`;
    return (
      <>
        <Button
          variant="ghost"
          size="icon"
          disabled
          aria-label={`Share ${targetName}`}
          aria-describedby={hintId}
          title={SHARE_WAIT_ERROR}
        >
          <Share2 />
        </Button>
        <ScanPendingDescription id={hintId} />
      </>
    );
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        setOpen(o);
        if (!o) reset();
      }}
    >
      <DialogTrigger asChild>
        <Button variant="ghost" size="icon" aria-label={`Share ${targetName}`}>
          <Share2 />
        </Button>
      </DialogTrigger>
      <DialogContent onEscapeKeyDown={(event) => { if (suggestionsOpen.current) event.preventDefault(); }}>
        <DialogHeader>
          <DialogTitle className="flex min-w-0 items-baseline gap-1">
            <span className="shrink-0">Share</span>
            <span className="min-w-0 flex-1 truncate" title={targetName}>
              {targetName}
            </span>
          </DialogTitle>
          <DialogDescription>
            Create a temporary link a physician can open — no account needed. Anyone with the link
            (and password) can {isCollection ? "download this whole study (as a .zip)" : "view this one file"} until
            it expires; revoke it anytime.
          </DialogDescription>
        </DialogHeader>

        <div className="mt-4 space-y-4">
          {shareError && <p role="alert" className="text-sm text-destructive">{shareError}</p>}
          {admission.message("create") && (
            <p role="status" className="text-sm text-muted-foreground">{admission.message("create")}</p>
          )}
          {created ? (
            <div className="space-y-3 rounded-md border bg-card p-3">
              <p className="text-sm font-medium">
                {created.emailed ? "Link created and emailed." : "Link created."}
              </p>
              {created.url && <CopyRow label="Link" value={created.url} wrap />}
              {sealed && created.url && <ShareSheetButton url={created.url} />}
              {created.password && <CopyRow label="Password" value={created.password} mono />}
              <p className="text-xs text-muted-foreground">
                {created.password
                  ? created.emailed
                    ? SHARE_PASSWORD_EMAIL_NOTE
                    : "Copy the link and password now — the password is shown only once. Share them with the recipient."
                  : "Copy the link now — it isn't shown again."}
              </p>
              <Button variant="outline" onClick={reset} className="w-full">
                Create another
              </Button>
            </div>
          ) : (
            <div className="space-y-3">
              <Field label="Link expires after" htmlFor="sl-days">
                <Select id="sl-days" value={String(days)} onChange={(e) => setDays(Number(e.target.value))}>
                  {EXPIRY_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </Select>
              </Field>

              {!sealed && <Field
                label="Email to recipient (optional)"
                htmlFor="sl-email"
                hint="We'll email them the link — pick a care-team contact or type an address"
              >
                <RecipientEmailField
                  onSuggestionsOpenChange={trackSuggestions}
                  familyId={familyId}
                  value={email}
                  onChange={setEmail}
                  id="sl-email"
                />
              </Field>}

              <label className="flex items-start gap-3 rounded-md border p-3">
                <Switch checked={passwordProtect} onCheckedChange={setPasswordProtect} className="mt-0.5" />
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-1.5 text-sm font-medium">
                    <Lock className="size-3.5" /> Password protect (recommended)
                  </span>
                  <span className="mt-0.5 block text-xs text-muted-foreground">
                    Generates a one-time password the recipient must enter to open the link — a
                    second layer beyond the unguessable URL.
                  </span>
                </span>
              </label>

              {sealed && isCollection && (
                <div className="rounded-md border p-3 text-sm" data-testid="sealed-collection-files">
                  {listChanged && (
                    <p role="alert" className="mb-2 text-destructive">{COLLECTION_CHANGED}</p>
                  )}
                  {collectionFiles.isError ? (
                    <p className="text-destructive">{FILES_LIST_FAILED}</p>
                  ) : !collectionFiles.data ? (
                    <p role="status" className="text-muted-foreground">{FILES_CHECKING}</p>
                  ) : collectionFiles.data.length === 0 ? (
                    <p className="text-muted-foreground">{FILES_NONE}</p>
                  ) : (
                    <>
                      <p className="font-medium">{filesHeading(collectionFiles.data.length)}</p>
                      <ul className="mt-1 max-h-32 list-disc overflow-y-auto pl-5 text-xs text-muted-foreground">
                        {collectionFiles.data.map((d) => (
                          <li key={d.id} className="break-all">{d.display_name ?? d.filename}</li>
                        ))}
                      </ul>
                    </>
                  )}
                </div>
              )}
              {sealed && create.isPending && (
                <p role="status" className="text-sm text-muted-foreground">{PREPARING}</p>
              )}
              {mintUnconfirmed && (
                <Button
                  variant="outline"
                  className="h-auto w-full whitespace-normal"
                  disabled={links.isFetching}
                  onClick={async () => {
                    const result = await links.refetch();
                    if (result.isSuccess) {
                      setMintUnconfirmed(false);
                      setShareError(null);
                    }
                  }}
                >
                  Refresh links
                </Button>
              )}
              <Button
                className="w-full"
                onClick={() => create.mutate(sealed && isCollection ? (collectionFiles.data ?? null) : null)}
                disabled={
                  create.isPending ||
                  mintUnconfirmed ||
                  !admission.canRetry("create") ||
                  (sealed && isCollection && !collectionFiles.data?.length)
                }
              >
                {create.isPending ? <Spinner className="size-4 text-primary-foreground" /> : <Link2 />}
                {admission.label("create", "Create link")}
              </Button>
            </div>
          )}

          <div className="space-y-2">
            {links.data && links.data.length > 0 ? (
              <>
                <p className="px-1 text-xs text-muted-foreground">
                  For security, a link's URL &amp; password are only shown once when you create it —
                  revoke and create a new one if you've lost them.
                </p>
                {links.data.map((l) => (
                  <div key={l.id} className="rounded-md border bg-card p-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <p className="min-w-0 flex-1 text-xs text-muted-foreground">
                        Expires {fmt(l.expires_at)} · viewed {l.access_count}×
                        {l.last_accessed_at ? ` · last ${fmt(l.last_accessed_at)}` : ""}
                      </p>
                      {l.password_protected && (
                        <Badge variant="outline" className="shrink-0 gap-1 font-normal">
                          <KeyRound className="size-3" /> Password
                        </Badge>
                      )}
                      {/* Only the link's creator or an owner/admin may revoke it. */}
                      {l.can_revoke !== false && (
                        <Button
                          variant="ghost"
                          size="icon"
                          className="size-8 shrink-0"
                          aria-label="Revoke link"
                          onClick={() => revoke.mutate(l.id)}
                        >
                          <Trash2 />
                        </Button>
                      )}
                    </div>
                  </div>
                ))}
              </>
            ) : (
              <p className="py-2 text-center text-xs text-muted-foreground">No active links.</p>
            )}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

/** Thrown when the study's files differ from the list shown: nothing has been prepared. */
class CollectionChanged extends Error {
  constructor() {
    super(COLLECTION_CHANGED);
    this.name = "CollectionChanged";
  }
}

/** The files a sealed collection link can carry: present and servable (scan-gated). */
function servableFiles(documents: readonly DocumentMeta[]): DocumentMeta[] {
  return documents.filter((d) => d.file_available !== false && isFileServable(d.scan_status));
}

function sameFiles(a: readonly DocumentMeta[], b: readonly DocumentMeta[]): boolean {
  if (a.length !== b.length) return false;
  const key = (d: DocumentMeta) => `${d.id.toLowerCase()}|${d.display_name ?? ""}|${d.filename}`;
  const set = new Set(b.map(key));
  return a.every((d) => set.has(key(d)));
}
