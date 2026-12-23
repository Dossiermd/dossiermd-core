import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { formatBytes, oversizeMessage } from "@/lib/documents";
import type { Schemas } from "@/lib/schema";

export type UploadLimits = Schemas["UploadLimitsOut"];

/**
 * What the server accepts in one upload, so files over it are refused HERE rather than after
 * they have been sent. The server can only refuse a multipart body once it has read all of it:
 * on a slow link an over-limit scan cost the whole upload — minutes — before the 413, and an
 * access token expiring on the way sent it all a second time. It watches the usage read the
 * page frame already makes and never sends one itself; until that has landed nothing is refused
 * here and the server stays the authority. Shared by every document upload: the document dialog,
 * the scan/folder upload and the getting-started wizard.
 *
 * Deliberately SEPARATE from lib/documents.ts (where the pure `oversizeMessage` lives): this
 * file imports `api` and TanStack Query, which the archive viewer's build refuses.
 */
export function useUploadLimits(familyId: string): UploadLimits | null {
  const usage = useQuery({
    queryKey: ["usage", familyId],
    queryFn: () => api.unitUsage(familyId),
    enabled: false,
  });
  return usage.data?.upload_limits ?? null;
}

/** Why `files` can't be sent as one upload, or null when they can (or the limits are unknown). */
export function uploadRefusal(files: File[], limits: UploadLimits | null): string | null {
  if (!limits) return null;
  const tooBig = oversizeMessage(files, limits.file_bytes);
  if (tooBig) return tooBig;
  const sent = files.filter((f) => f.size > 0); // the server skips empty files
  if (sent.length > limits.files) {
    return `You chose ${sent.length} files. One upload can have up to ${limits.files}.`;
  }
  const total = sent.reduce((sum, f) => sum + f.size, 0);
  return total > limits.total_bytes
    ? `These files are ${formatBytes(total)} together. One upload can be up to ${formatBytes(limits.total_bytes)}.`
    : null;
}
