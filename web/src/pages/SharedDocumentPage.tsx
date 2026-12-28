import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { Download, FileText, Lock } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { CapabilityStatus } from "@/components/CapabilityStatus";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { LoadingScreen } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { ForegroundRetryNotice } from "@/components/ForegroundRetryNotice";
import { foregroundRetryFromError } from "@/lib/foregroundAdmission";
import { api, ApiError } from "@/lib/api";
import { SafeFilePreview, type SafePreviewFile } from "@/components/DocumentPreview";
import { classifyBlob, newFileId, safeFileName } from "@/lib/fileSafety";
import type { ShareLinkMeta } from "@/lib/types";
import { formatDate, formatDateTime } from "@/lib/utils";
import { isCapabilityUnavailable } from "@/lib/capabilityTransport";
import { capabilityKey, useCapability } from "@/lib/useCapability";
import { BrandMark } from "@dossiermd/shared/brand/BrandMark";
import { asOfLine, ENTER_PASSWORD, LINK_KEY_MISSING, snapshotNote } from "@/lib/outwardSharing";
import { DOCUMENT_LINK_PURPOSES } from "@/lib/outwardOpen";
import { useSealedKeys } from "@/lib/useSealedCopy";
import type { Capability } from "@/lib/useCapability";

type LoadedFile = SafePreviewFile & { inline: boolean; name: string; filename: string | null };

const isGone = (error: unknown) =>
  isCapabilityUnavailable(error) || (error instanceof ApiError && error.status === 404);

/** One file of a collection has stopped, and its link has not. */
class FileStopped extends Error {}

/**
 * Public, NO-AUTH viewer for an opened document or collection link (`/share#token=…`; the
 * former `/s/<token>` is captured the same way). Probes the meta POST for whether a
 * password is needed, gates on it, then POSTs for each sealed file, opens it here and
 * shows it through a revocable blob URL — never a token-bearing src or href. Inline-safe
 * types (image/PDF/text) preview here; everything else downloads.
 */
export function SharedDocumentPage() {
  const cap = useCapability("document");
  const fileId = useMemo(() => newFileId(), [cap.generation]);

  const meta = useQuery({
    queryKey: capabilityKey(cap, "document-meta"),
    queryFn: () => cap.withHandle((handle) => api.getShareMeta(handle)),
    enabled: cap.status === "ready",
    retry: false,
    // A refused read never retries on focus/reconnect — only the explicit button.
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  if (cap.status !== "ready") return <Shell><CapabilityStatus cap={cap} unavailable={<Unavailable />} /></Shell>;
  if (meta.isLoading) return <LoadingScreen />;
  if (meta.isError || !meta.data) {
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

  // ADR-0061: every copy is sealed on a device; it is fetched as ciphertext and opened here, in memory.
  return <SealedDocument cap={cap} meta={meta.data} fileId={fileId} />;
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
      const view: LoadedFile = {
        url, downloadUrl: url, downloadName: name, file: safeBlob, kind: safety.previewKind, text, html: null, inline, name,
        filename: opened.meta.filename ?? null,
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
  // A type that can't be previewed is saved, so "Downloaded" is true:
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
      <FileViewer view={view} onRedownload={() => downloadBlobUrl(view.url, view.name)} />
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
  onRedownload,
}: {
  view: LoadedFile;
  onRedownload: () => void;
}) {
  const displayName = view.filename ?? "File";
  if (!view.inline) {
    return (
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Download className="size-5" /> Downloaded
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <p className="text-sm text-muted-foreground">
            This file type can't be previewed in the browser, so it has downloaded to your device.
          </p>
          <p className="truncate text-sm font-medium">{displayName}</p>
          <Button onClick={onRedownload} className="w-full">
            <Download /> Download again
          </Button>
        </CardContent>
      </Card>
    );
  }
  return (
    <div className="space-y-3">
      <FileHeading name={displayName} subtitle="Shared document" onRedownload={onRedownload} />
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
  onChange,
  onSubmit,
  loading,
  error,
}: {
  value: string;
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
          {ENTER_PASSWORD}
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
