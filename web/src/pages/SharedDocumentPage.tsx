import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Download, FileText, Lock } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { CapabilityStatus } from "@/components/CapabilityStatus";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { LoadingScreen } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { ForegroundRetryNotice } from "@/components/ForegroundRetryNotice";
import { foregroundRetryFromError } from "@/lib/foregroundAdmission";
import { api, ApiError } from "@/lib/api";
import { SafeFilePreview, type SafePreviewFile } from "@/components/DocumentPreview";
import { classifyBlob, generatedFileSafety, newFileId, safeFileName } from "@/lib/fileSafety";
import { documentName } from "@/lib/documents";
import type { ShareLinkMeta } from "@/lib/types";
import { formatDate, formatDateTime } from "@/lib/utils";
import { isCapabilityUnavailable } from "@/lib/capabilityTransport";
import { capabilityKey, useCapability } from "@/lib/useCapability";
import { BrandMark } from "@dossiermd/shared/brand/BrandMark";
import { asOfLine, ENTER_PASSWORD, LINK_KEY_MISSING, snapshotNote } from "@/lib/outwardSharing";
import { DOCUMENT_LINK_PURPOSES } from "@/lib/outwardOpen";
import { useSealedKeys } from "@/lib/useSealedCopy";
import type { Capability } from "@/lib/useCapability";

type LoadedFile = SafePreviewFile & { inline: boolean; name: string; meta: ShareLinkMeta };

const isGone = (error: unknown) =>
  isCapabilityUnavailable(error) || (error instanceof ApiError && error.status === 404);

/** One file of a collection has stopped, and its link has not. */
class FileStopped extends Error {}

/**
 * Public, NO-AUTH viewer for an opened document or collection link (`/share#token=…`; the
 * former `/s/<token>` is captured the same way). Probes the meta POST for whether a
 * password is needed, gates on it, then POSTs for the bytes with the password header and
 * shows them through a revocable blob URL — never a token-bearing src or href. Inline-safe
 * types (image/PDF/text) preview here; everything else (and collections) download.
 */
export function SharedDocumentPage() {
  const cap = useCapability("document");
  const generation = useRef(0);
  const fileId = useMemo(() => newFileId(), [cap.generation]);
  useEffect(() => { generation.current += 1; setView(null); setPassword(""); return () => { generation.current += 1; }; }, [cap.generation]);
  const [password, setPassword] = useState("");
  const [view, setView] = useState<LoadedFile | null>(null);

  const meta = useQuery({
    queryKey: capabilityKey(cap, "document-meta"),
    queryFn: () => cap.withHandle((handle) => api.getShareMeta(handle)),
    enabled: cap.status === "ready",
    retry: false,
    // A refused read never retries on focus/reconnect — only the explicit button.
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const needsPassword = meta.data?.requires_password ?? false;
  // A link that carried a key fragment is always a sealed copy: if the server says otherwise,
  // nothing (no password, no file read) is sent to it.
  const keyed = cap.status === "ready" && cap.clientKey() !== null;

  const load = useMutation({
    // The variable is only "was a password entered"; the password itself stays out of
    // TanStack's mutation state and is read from this render's closure.
    mutationFn: async (withPassword: boolean) => {
      const owner = generation.current;
      const pw = withPassword ? password : undefined;
      const unlockedMeta = pw ? await cap.withHandle((handle) => api.getShareMeta(handle, pw)) : meta.data!;
      const res = await cap.withHandle((handle) => api.fetchSharedFile(handle, pw));
      const blob = await res.blob();
      const disp = (res.headers.get("content-disposition") ?? "").trim().toLowerCase();
      const type =
        res.headers.get("content-type") ?? unlockedMeta.content_type ?? "application/octet-stream";
      const safety = unlockedMeta.kind === "collection" ? generatedFileSafety("zip") : await classifyBlob(unlockedMeta.filename ?? "", type, blob);
      const safeBlob = blob.slice(0, blob.size, safety.contentType);
      const inline = disp.startsWith("inline") && safety.disposition === "inline";
      const text = inline && safety.previewKind === "text" ? await safeBlob.text() : null;
      return { blob: safeBlob, inline, safety, text, unlockedMeta, owner };
    },
    onSuccess: ({ blob, inline, safety, text, unlockedMeta, owner }) => {
      if (owner !== generation.current) return;
      const url = URL.createObjectURL(blob);
      const name = safeFileName(fileId, safety);
      if (!inline) downloadBlobUrl(url, name);
      setView({ url, downloadUrl: url, downloadName: name, file: blob, kind: safety.previewKind, text, html: null, inline, name, meta: unlockedMeta });
    },
    onError: (err) => {
      if (foregroundRetryFromError(err)) return; // the wait notice explains it
      if (!(err instanceof ApiError && err.status === 401)) {
        toast.error(err instanceof ApiError ? err.message : "Could not open this file.");
      }
    },
  });

  // Auto-load links that don't need a password, once meta is known (never a sealed copy).
  useEffect(() => {
    if (meta.isSuccess && !meta.data?.sealed && !keyed && !needsPassword && !view && !load.isPending && !load.isError) {
      load.mutate(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [meta.isSuccess, needsPassword]);

  // Release the object URL when the view changes / unmounts.
  useEffect(() => {
    const current = view?.url;
    return () => {
      if (current) URL.revokeObjectURL(current);
    };
  }, [view?.url]);

  if (cap.status !== "ready") return <Shell><CapabilityStatus cap={cap} unavailable={<Unavailable />} /></Shell>;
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
    const gone = isGone(meta.error);
    return <Shell>{gone ? <Unavailable /> : <Errored />}</Shell>;
  }

  // ADR-0061: a device-sealed copy is fetched as ciphertext and opened here, in memory.
  if (meta.data?.sealed) return <SealedDocument cap={cap} meta={meta.data} fileId={fileId} />;
  if (keyed) return <Shell><Unavailable /></Shell>;

  // A busy verifier or ZIP build keeps the entered password; one explicit Try again
  // makes one load (the passwordless auto-load never re-fires after a refusal).
  const loadBusy = !view && !load.isPending ? foregroundRetryFromError(load.error) : undefined;
  if (loadBusy) {
    return (
      <Shell expiresAt={meta.data?.expires_at}>
        <ForegroundRetryNotice key={loadBusy.wait.deadlineEpochSeconds} retry={loadBusy} onRetry={() => load.mutate(needsPassword)} />
      </Shell>
    );
  }

  const wrongPassword = load.isError && load.error instanceof ApiError && load.error.status === 401;
  if (needsPassword && !view) {
    return (
      <Shell expiresAt={meta.data?.expires_at}>
        <PasswordGate
          value={password}
          filename={meta.data?.filename ?? undefined}
          onChange={setPassword}
          onSubmit={() => load.mutate(true)}
          loading={load.isPending}
          error={wrongPassword ? "That password didn't work. Please try again." : undefined}
        />
      </Shell>
    );
  }

  if (!view) return load.isError ? <Shell>{<Errored />}</Shell> : <LoadingScreen />;

  return (
    <Shell wide={view.inline} expiresAt={view.meta.expires_at}>
      <FileViewer
        view={view}
        meta={view.meta}
        onRedownload={() => downloadBlobUrl(view.url, view.name)}
      />
    </Shell>
  );
}

/** A device-sealed document or collection: each file is its own envelope, opened in memory and
 *  shown through the canonical inert preview after the file-safety classifier, else offered as
 *  a download. Nothing decrypted is stored; object URLs are revoked when the view changes. */
function SealedDocument({ cap, meta, fileId }: { cap: Capability; meta: ShareLinkMeta; fileId: string }) {
  const keys = useSealedKeys(meta, cap.clientKey);
  const [password, setPassword] = useState("");
  const [index, setIndex] = useState(0);
  const count = meta.kind === "collection" ? Math.max(meta.files ?? 0, 0) : 1;
  const file = useQuery({
    queryKey: capabilityKey(cap, `document-sealed-${index}`, keys.unlock),
    queryFn: async () => {
      const opened = await keys.open(
        (auth) => cap.withHandle((handle) => api.getSealedDocument(handle, index, auth)),
        DOCUMENT_LINK_PURPOSES,
      ).catch(async (error: unknown) => {
        if (count <= 1 || !isGone(error)) throw error;
        // A stopped file and a stopped link answer alike. The link's details only load while
        // some file still opens.
        await cap.withHandle((handle) => api.getShareMeta(handle));
        throw new FileStopped();
      });
      const type = opened.meta.content_type || "application/octet-stream";
      const blob = new Blob([opened.body as BlobPart], { type });
      const safety = await classifyBlob(opened.meta.filename ?? "", type, blob);
      const safeBlob = blob.slice(0, blob.size, safety.contentType);
      const inline = safety.disposition === "inline";
      const text = inline && safety.previewKind === "text" ? await safeBlob.text() : null;
      const url = URL.createObjectURL(safeBlob);
      // An opaque saved name per file: a collection's files never share one.
      const name = safeFileName(count > 1 ? newFileId() : fileId, safety);
      // Each sealed file is its own file (a collection is not served as one .zip), so the
      // viewer's copy is the single-file copy.
      const view: LoadedFile = {
        url, downloadUrl: url, downloadName: name, file: safeBlob, kind: safety.previewKind, text, html: null, inline, name,
        meta: { ...meta, kind: "document", filename: opened.meta.filename ?? null },
      };
      return { view, asOf: opened.meta.as_of };
    },
    enabled: keys.ready,
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const shownUrl = file.data?.view.url;
  useEffect(() => () => { if (shownUrl) URL.revokeObjectURL(shownUrl); }, [shownUrl]);
  // A type that can't be previewed is saved, as the legacy path does, so "Downloaded" is true:
  // once per opened file, through the same helper, under its opaque safe name.
  const saved = useRef<string | null>(null);
  useEffect(() => {
    const v = file.data?.view;
    if (!v || v.inline || saved.current === v.url) return;
    saved.current = v.url;
    downloadBlobUrl(v.url, v.name);
  }, [file.data?.view]);

  if (keys.missingKey) return <Shell><KeyMissing /></Shell>;
  if (keys.unsupported) return <Shell><Errored /></Shell>;
  if (keys.needsPassword) {
    return (
      <Shell expiresAt={meta.expires_at}>
        <PasswordGate
          value={password}
          onChange={setPassword}
          onSubmit={() => void keys.submitPassword(password)}
          loading={keys.deriving}
          intro={ENTER_PASSWORD}
          error={keys.wrongPassword ? "That password didn't work. Please try again." : undefined}
        />
      </Shell>
    );
  }
  const pager = count > 1 && (
    <div className="mb-3 flex items-center justify-between gap-2 text-sm">
      <Button variant="outline" size="sm" disabled={index === 0} onClick={() => setIndex((i) => i - 1)}>
        Previous file
      </Button>
      <span aria-live="polite">File {index + 1} of {count}</span>
      <Button variant="outline" size="sm" disabled={index >= count - 1} onClick={() => setIndex((i) => i + 1)}>
        Next file
      </Button>
    </div>
  );
  if (file.isLoading || file.isFetching) return <LoadingScreen />;
  if (file.isError || !file.data) {
    const busy = foregroundRetryFromError(file.error);
    if (busy) {
      return (
        <Shell>
          <ForegroundRetryNotice key={busy.wait.deadlineEpochSeconds} retry={busy} onRetry={() => void file.refetch()} />
        </Shell>
      );
    }
    if (file.error instanceof FileStopped) {
      return <Shell expiresAt={meta.expires_at}>{pager}<FileUnavailable /></Shell>;
    }
    return <Shell>{isGone(file.error) ? <Unavailable /> : <Errored />}</Shell>;
  }
  const { view, asOf } = file.data;
  return (
    <Shell wide={view.inline} expiresAt={meta.expires_at}>
      <div className="mb-3 space-y-1 text-sm text-muted-foreground" role="note">
        <p className="font-medium text-ink-1">{asOfLine(formatDateTime(asOf))}</p>
        <p>{snapshotNote(formatDate(asOf))}</p>
      </div>
      {pager}
      <FileViewer view={view} meta={view.meta} onRedownload={() => downloadBlobUrl(view.url, view.name)} />
    </Shell>
  );
}

function KeyMissing() {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Link unavailable</CardTitle>
      </CardHeader>
      <CardContent className="text-sm text-muted-foreground">{LINK_KEY_MISSING}</CardContent>
    </Card>
  );
}

function FileViewer({
  view,
  meta,
  onRedownload,
}: {
  view: LoadedFile;
  meta: ShareLinkMeta;
  onRedownload: () => void;
}) {
  const displayName = documentName({ ...meta, filename: meta.filename ?? "File" });
  if (!view.inline) {
    return (
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Download className="size-5" /> {meta.kind === "collection" ? "Download ready" : "Downloaded"}
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <p className="text-sm text-muted-foreground">
            {meta.kind === "collection"
              ? "This shared study has downloaded as a .zip."
              : "This file type can't be previewed in the browser, so it has downloaded to your device."}
          </p>
          <p className="truncate text-sm font-medium">{displayName}</p>
          <Button onClick={onRedownload} className="w-full">
            <Download /> Download again
          </Button>
        </CardContent>
      </Card>
    );
  }
  const subtitle = meta.kind === "collection" ? "Shared study" : "Shared document";
  return (
    <div className="space-y-3">
      <FileHeading name={displayName} subtitle={subtitle} onRedownload={onRedownload} />
      <div className="h-[82vh]"><SafeFilePreview title={displayName} loaded={view} allowDownload={false} /></div>
    </div>
  );
}

function FileHeading({
  name,
  subtitle,
  onRedownload,
}: {
  name: string;
  subtitle: string;
  onRedownload: () => void;
}) {
  return (
    <div className="flex items-center justify-between gap-3">
      <div className="flex min-w-0 items-center gap-2.5">
        <FileText className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <div className="min-w-0">
          <h1 className="min-w-0 truncate font-serif text-xl font-semibold">{name}</h1>
          <p className="text-xs font-medium text-muted-foreground">{subtitle}</p>
        </div>
      </div>
      <Button variant="outline" size="sm" onClick={onRedownload}>
        <Download /> Download
      </Button>
    </div>
  );
}

function PasswordGate({
  value,
  filename,
  onChange,
  onSubmit,
  loading,
  error,
  intro,
}: {
  value: string;
  filename?: string;
  intro?: string;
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
          {intro ?? (
            <>
              {filename ? `“${filename}” is password-protected. ` : "This file is password-protected. "}
              Enter the password the sender shared with you.
            </>
          )}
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
            aria-label="File password"
          />
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
          <Button type="submit" className="w-full" disabled={!value.trim() || loading}>
            View file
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
      <main className={`mx-auto px-4 py-8 sm:px-6 ${wide ? "max-w-5xl" : "max-w-lg"}`}>
        <div className="mb-5 flex items-center gap-2.5">
          <BrandMark boxed size={30} />
          <span className="font-semibold tracking-tight">
            Dossier<span className="text-primary">MD</span>
          </span>
          <span className="ml-auto inline-flex items-center gap-1.5 rounded-full bg-sage-tint px-3 py-1 text-[11px] font-semibold text-sage">
            <Lock className="size-3.5" /> Shared link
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
      <CardContent className="text-sm text-muted-foreground">
        This share link has expired or been revoked. Ask the sender for a fresh link.
      </CardContent>
    </Card>
  );
}

function FileUnavailable() {
  return (
    <Card>
      <CardHeader>
        <CardTitle>File unavailable</CardTitle>
      </CardHeader>
      <CardContent className="text-sm text-muted-foreground">
        This file can't be opened. Try the other files, or ask the sender for a fresh link.
      </CardContent>
    </Card>
  );
}

function Errored() {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Couldn't open this file</CardTitle>
      </CardHeader>
      <CardContent className="text-sm text-muted-foreground">
        Something went wrong. Please try again later.
      </CardContent>
    </Card>
  );
}

function downloadBlobUrl(url: string, filename: string) {
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
}
