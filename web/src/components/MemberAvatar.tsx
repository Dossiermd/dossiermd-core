import { isFileServable } from "@/lib/fileScan";
import { rasterBlob } from "@/lib/fileSafety";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { GeneratedAvatar } from "@/components/GeneratedAvatar";
import { api, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import * as pendingUploads from "@/lib/pendingUploads";
import { cn } from "@/lib/utils";

/**
 * Avatar for a tracked person. If they have a profile photo we fetch the
 * encrypted image (decrypted server-side through the audited boundary) as a
 * blob, cache it via React Query, and render it; otherwise we fall back to the
 * shared `GeneratedAvatar` (initials on a seeded muted gradient, keyed by name —
 * see lib/avatar.ts), so a person looks the same here and everywhere else. The
 * blob object-URL is revoked on cleanup.
 */
export function MemberAvatar({
  familyId,
  memberId,
  name,
  hasPhoto,
  photoScanStatus,
  className,
  decorative = false,
}: {
  familyId: string;
  memberId: string;
  name: string;
  hasPhoto: boolean;
  /** `FamilyMemberOut.photo_scan_status`; while "pending" the uploader sees their local copy. */
  photoScanStatus?: string | null;
  className?: string;
  /** Beside the visible name: hidden from assistive tech, so a link never reads the name twice. */
  decorative?: boolean;
}) {
  const pending = photoScanStatus === "pending";
  // The local copy is only for the pending window: drop it once the server says anything else.
  useEffect(() => {
    if (photoScanStatus && !pending) pendingUploads.evict(memberId);
  }, [photoScanStatus, pending, memberId]);
  const localBlob = pending ? pendingUploads.blobFor(memberId) : null;

  const photo = useQuery({
    queryKey: ["member-photo", familyId, memberId],
    queryFn: () => api.getMemberPhoto(familyId, memberId),
    enabled: hasPhoto && isFileServable(photoScanStatus),
    staleTime: 5 * 60_000,
  });

  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    const source = pending ? localBlob : isFileServable(photoScanStatus) ? photo.data : null;
    if (!source) {
      setUrl(null);
      return;
    }
    let cancelled = false;
    let objectUrl: string | null = null;
    setUrl(null);
    const clear = () => { cancelled = true; if (objectUrl) URL.revokeObjectURL(objectUrl); setUrl(null); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    void rasterBlob(source).then((safe) => {
      if (cancelled || !safe) return;
      objectUrl = URL.createObjectURL(safe);
      setUrl(objectUrl);
    });
    return () => { clear(); window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear); };
  }, [photo.data, localBlob, pending, photoScanStatus]);

  const shown = url;
  if (hasPhoto && shown) {
    return (
      <img
        src={shown}
        alt={decorative ? "" : name}
        className={cn("flex shrink-0 overflow-hidden rounded-full object-cover", className)}
      />
    );
  }

  return <GeneratedAvatar name={name} className={className} decorative={decorative} />;
}
