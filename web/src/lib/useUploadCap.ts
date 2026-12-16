import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

/**
 * The server's per-file upload cap in bytes (`Settings.max_upload_mb`), so a file over it is
 * refused HERE rather than after it has been sent. The server can only refuse a multipart
 * body once it has read all of it: on a slow link an over-limit scan cost the whole upload —
 * minutes — before the 413, and an access token expiring on the way sent it all a second time.
 * The one response that echoes the cap is the import history's `limits` (Tier-0, member-tier,
 * not flag-gated). Until it has loaded, or if that read fails, nothing is refused here and the
 * server stays the authority. Shared by every document upload: the document dialog, the
 * scan/folder upload and the getting-started wizard.
 *
 * Deliberately SEPARATE from lib/documents.ts (where the pure `oversizeMessage` lives): this
 * file imports `api` and TanStack Query, which the archive viewer's build refuses.
 */
export function useUploadCapBytes(familyId: string, enabled: boolean): number | null {
  const limits = useQuery({
    queryKey: ["upload-cap", familyId],
    queryFn: () => api.listImportRuns(familyId, { limit: 1 }),
    enabled: enabled && !!familyId,
    staleTime: Infinity,
  });
  const mb = limits.data?.limits.max_upload_mb;
  return mb ? mb * 1024 * 1024 : null;
}
