import { scanErrorMessage, SCAN_PENDING_ERROR, SCAN_BLOCKED_ERROR } from "@/lib/fileScan";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Loader2, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { PollReadError } from "@/components/PollReadError";
import { ClaimSelfDialog } from "@/components/ClaimSelfDialog";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { api, ApiError } from "@/lib/api";
import { importSummary } from "@/lib/archiveImport";
import { addJournalWords, journalWordsNote, leftOutDaysNote } from "@/lib/archiveJournal";
import { exportJobErrorMessage } from "@/lib/foregroundAdmission";
import { RecentAuthBoundary, useRecentAuth } from "@/lib/useRecentAuth";
import { RecentAuthCancelled, publishRecentDownload } from "@/lib/recentAuth";
import { useUnitRole } from "@/lib/roles";
import type { ExportJob } from "@/lib/types";
import { formatDateTime } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";

// Copy twin: Android ui/Roles.kt ↔ iOS UI/Roles.swift.
export const EXPORT_DELETE_RETRY_MESSAGE = "We couldn't delete this export yet; please try again shortly.";

/** Async archive/backup + import for LARGE families: the build/import runs on the worker (no
 *  request timeout, no OOM, no pinned connection), and this lists the jobs with live status +
 *  a download when ready. The `exports` realtime event refreshes the list; we also poll while a
 *  job is still working (in case Redis/SSE is down). Mirrors the sync buttons above for small
 *  families. Android is a parity gap (tracked as an issue). */
export function BackgroundExports({ familyId }: { familyId: string }) {
  return <RecentAuthBoundary familyId={familyId}><BackgroundExportsContent familyId={familyId} /></RecentAuthBoundary>;
}
function BackgroundExportsContent({ familyId }: { familyId: string }) {
  const recentAuth = useRecentAuth();
  const { user } = useAuth();
  useFormatPreferences();
  const qc = useQueryClient();
  // An import job's suggested "is this you?" person, once one is picked — opens ClaimSelfDialog.
  const [claimMemberId, setClaimMemberId] = useState<string | null>(null);
  const [confirmDeleteJob, setConfirmDeleteJob] = useState<ExportJob | null>(null);
  // Jobs the server refused with a 409. Until the nightly prune the list still says "ready"
  // with the same expires_at, so the refetch changes nothing and would never redraw the row.
  const [refused, setRefused] = useState<ReadonlySet<string>>(new Set());
  const [authorityChanged, setAuthorityChanged] = useState<ReadonlySet<string>>(new Set());
  // Only a member or higher can prepare an export; a viewer isn't told to.
  const { canEdit } = useUnitRole();
  const jobs = useQuery({
    queryKey: ["exports", familyId],
    queryFn: () => api.listExports(familyId),
    enabled: !!familyId,
    // Poll while anything is in flight; stop once everything's settled (realtime still refreshes).
    // While the read is failing, back off to 30 s: a failed poll keeps its last rows, so this
    // used to hit an unreachable server every 2.5 s for as long as the page stayed open.
    refetchInterval: (q) =>
      q.state.status === "error"
        ? 30_000
        : (q.state.data ?? []).some((j) => j.status === "pending" || j.status === "running")
          ? 2500
          : false,
  });
  const invalidate = () => qc.invalidateQueries({ queryKey: ["exports", familyId] });

  const request = useMutation({
    mutationFn: (kind: "archive" | "backup") => recentAuth.run({kind: "prepare", familyId, exportKind: kind}, async (stepUpToken, action) => {
      if (action.kind !== "prepare") return;
      return api.requestExport(action.familyId, action.exportKind, {stepUpToken});
    }),
    onSuccess: () => {
      toast.success("Preparing your export — it'll appear below when ready.");
      invalidate();
    },
    onError: (e) => !(e instanceof RecentAuthCancelled) && toast.error(e instanceof Error ? e.message : "Could not start the export."),
  });

  const del = useMutation({
    mutationFn: (jobId: string) => api.deleteExport(familyId, jobId),
    onSuccess: invalidate,
    onError: (e) => toast.error(
      e instanceof ApiError && e.status === 503 && e.message === "artifact_cleanup_deferred"
        ? EXPORT_DELETE_RETRY_MESSAGE
        : "Could not delete the export.",
    ),
    onSettled: () => setConfirmDeleteJob(null),
  });

  async function downloadJob(job: ExportJob) {
    try {
      await recentAuth.run({kind: "job", familyId, jobId: job.id}, async (stepUpToken, action, valid) => {
        if (action.kind !== "job") return;
        const download = await api.downloadExportJob(action.familyId, action.jobId, {stepUpToken});
        const { blob, unopened } = job.kind === "archive" && user
          ? await addJournalWords(download.blob, action.familyId, user.id)
          : { blob: download.blob, unopened: 0 };
        publishRecentDownload({ ...download, blob }, valid, action.jobId, "zip");
        const note = [leftOutDaysNote(download.unreadableDays), journalWordsNote(unopened)].filter(Boolean).join(" ");
        if (note) toast.warning(note);
      });
    } catch (e) {
      if (e instanceof RecentAuthCancelled) return;
      const code = e instanceof ApiError && e.detail && typeof e.detail === "object" && "code" in e.detail
        ? String(e.detail.code) : e instanceof Error ? e.message : "";
      const fileError = e instanceof ApiError ? scanErrorMessage(e.status, code) : null;
      if (e instanceof ApiError && e.status === 409 && code === "private_source") {
        toast.error("Private files cannot be shared or exported.");
      } else if (fileError || (e instanceof ApiError && [SCAN_PENDING_ERROR, SCAN_BLOCKED_ERROR].includes(e.message))) {
        toast.error(fileError ?? (e as ApiError).message);
      } else if (e instanceof ApiError && e.status === 409 && e.message === "export_authority_changed") {
        toast.error("Prepare a new archive.");
        setAuthorityChanged((prev) => new Set(prev).add(job.id));
        invalidate();
      } else if (e instanceof ApiError && e.status === 409) {
        // An ordinary 409 is past its expiry (the list can lag the clock).
        toast.error(
          canEdit ? "This export has expired — prepare a new one." : "This export has expired.",
        );
        setRefused((prev) => new Set(prev).add(job.id));
        invalidate();
      } else {
        toast.error(e instanceof Error && e.message === "Update your server before downloading your data." ? e.message : "Could not download.");
      }
    }
  }

  const list = jobs.data ?? [];
  // Prepare only once the list has been read: a failed (or not yet answered) read is not "no
  // jobs", and POST /exports does not dedupe one that is already being prepared.
  const listKnown = jobs.isSuccess;
  const now = Date.now();

  return (
    <div className="space-y-4">
      <div>
        <p className="text-sm font-medium">Background exports</p>
        <p className="text-sm text-muted-foreground">
          For a large or long-running family, prepare an archive or backup in the background — it's
          built on the server and appears here to download (kept for 24 hours).
        </p>
      </div>
      <WriteGate block>
        <div className="flex flex-wrap gap-2">
          <Button
            variant="outline"
            size="sm"
            onClick={() => request.mutate("archive")}
            disabled={request.isPending || !listKnown}
          >
            Prepare archive
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => request.mutate("backup")}
            disabled={request.isPending || !listKnown}
          >
            Prepare backup
          </Button>
        </div>
      </WriteGate>

      {jobs.isError && (
        <PollReadError
          message="Couldn't check your background exports. Anything already being prepared carries on — check again before starting another."
          onRetry={() => void jobs.refetch()}
          checking={jobs.isFetching}
        />
      )}

      {list.length > 0 && (
        <ul className="divide-y rounded-md border">
          {list.map((job) => (
            <li key={job.id} className="flex items-center gap-3 px-3 py-2.5 text-sm">
              <StatusDot status={authorityChanged.has(job.id) ? "unavailable" : isExpired(job, now, refused) ? "expired" : job.status} />
              <div className="min-w-0 flex-1">
                <p className="font-medium capitalize">
                  {job.kind}
                  {job.byte_size ? (
                    <span className="ml-2 font-normal text-muted-foreground">
                      {formatBytes(job.byte_size)}
                    </span>
                  ) : null}
                </p>
                <p className="text-xs text-muted-foreground">
                  {authorityChanged.has(job.id)
                    ? "Prepare a new archive."
                    : job.status === "failed"
                      ? exportJobErrorMessage(job.error)
                      : isExpired(job, now, refused)
                        ? canEdit
                          ? "Expired — prepare a new one"
                          : "Expired"
                        : job.kind === "import" && job.result
                          ? importSummary(job.result)
                          : formatDateTime(job.created_at)}
                </p>
              </div>
              {(job.status === "pending" || job.status === "running") && (
                <Loader2 className="size-4 animate-spin text-muted-foreground" aria-label="Working" />
              )}
              {job.status === "ready" && !isExpired(job, now, refused) && !authorityChanged.has(job.id) && job.kind !== "import" && (
                <Button size="sm" variant="ghost" onClick={() => downloadJob(job)}>
                  <Download className="size-4" /> Download
                </Button>
              )}
              {job.kind === "import" && job.status === "ready" && job.suggested_self_member_id && (
                <WriteGate>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => setClaimMemberId(job.suggested_self_member_id!)}
                  >
                    Is this you?
                  </Button>
                </WriteGate>
              )}
              <WriteGate>
                <Button
                  size="icon"
                  variant="ghost"
                  className="size-8"
                  aria-label="Delete export"
                  disabled={del.isPending}
                  onClick={() => setConfirmDeleteJob(job)}
                >
                  <Trash2 className="size-4" />
                </Button>
              </WriteGate>
            </li>
          ))}
        </ul>
      )}
      {claimMemberId && (
        <ClaimSelfDialog
          familyId={familyId}
          memberId={claimMemberId}
          open={!!claimMemberId}
          onOpenChange={(o) => {
            if (!o) setClaimMemberId(null);
          }}
        />
      )}
      <ConfirmDialog
        open={!!confirmDeleteJob}
        onOpenChange={(o) => !o && !del.isPending && setConfirmDeleteJob(null)}
        destructive
        title={confirmDeleteJob ? `Delete this ${confirmDeleteJob.kind}?` : ""}
        // Copy TWIN: Android ui/BackgroundExports.kt ↔ iOS Screens/BackgroundExports.swift.
        description={confirmDeleteJob?.kind === "import"
          ? "This removes the import from the list and deletes its uploaded file. Anything already imported stays in your records."
          : "This deletes the prepared file. Your records in DossierMD aren't affected."}
        confirmLabel="Delete"
        loading={del.isPending}
        onConfirm={() => confirmDeleteJob && del.mutate(confirmDeleteJob.id)}
      />
    </div>
  );
}

/** The server refuses a download once `expires_at` is at or before now (409), while the row
 *  stays "ready" until the nightly prune flips it — so a ready job past its expiry is expired.
 *  A job the server already refused is expired whatever this device's clock says. */
function isExpired(job: ExportJob, now: number, refused: ReadonlySet<string>): boolean {
  // Completed imports may carry a past TTL solely to retry deleting their source file.
  if (job.kind === "import") return false;
  if (job.status === "expired" || refused.has(job.id)) return true;
  return job.status === "ready" && !!job.expires_at && new Date(job.expires_at).getTime() <= now;
}

function StatusDot({ status }: { status: string }) {
  const color =
    status === "ready"
      ? "bg-emerald-500"
      : status === "failed"
        ? "bg-destructive"
        : status === "expired"
          ? "bg-muted-foreground"
          : "bg-amber-500";
  return <span className={`size-2 shrink-0 rounded-full ${color}`} aria-label={status} />;
}

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}
