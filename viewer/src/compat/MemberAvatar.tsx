import { archivePreviewKind, safeArchiveTarget } from "~/data/fileTargets";
import { GeneratedAvatar } from "@/components/GeneratedAvatar";
import { cn } from "@/lib/utils";
import { useState } from "react";
import { useDataset } from "~/data/hooks";

/**
 * Offline stand-in for web's `MemberAvatar`, swapped in by a resolve.alias in
 * vite.config.ts so components lifted from web/src keep working here unchanged.
 *
 * Web's fetches the encrypted photo through the API (React Query + lib/api) — both
 * forbidden in this bundle. The archive already exported the photo as a plain file, and the
 * member row says where (`photo_path`, e.g. `photos/<member id>.png`, relative to the
 * archive root exactly as `index.html` is), so this renders that file directly and falls
 * back to the shared `GeneratedAvatar` when there isn't one — the same fallback web uses,
 * so a person looks identical in both places.
 *
 * The props keep web's shape (call sites lifted from the app pass `familyId`/`hasPhoto`)
 * but neither is needed here: one archive is one family, and whether a photo exists is
 * `photo_path`, not a derived flag. Reaching for the row by id — rather than taking a path
 * prop — is what lets an unmodified web component render a real photo.
 */
export function MemberAvatar(props: {
  familyId?: string;
  memberId: string;
  name: string;
  hasPhoto?: boolean;
  className?: string;
  /** The name is written beside it, so screen readers skip the avatar. */
  decorative?: boolean;
}) {
  const { rows } = useDataset("members");
  const [brokenPath, setBrokenPath] = useState<string | null>(null);
  const member = rows.find((member) => member.id === props.memberId);
  const path = member && archivePreviewKind({ file_path: member.photo_path, content_type: member.photo_content_type,
    file_content_type: member.photo_file_content_type, scan_status: member.photo_scan_status,
    file_policy_version: member.file_policy_version, preview_kind: member.preview_kind }) === "image"
    ? safeArchiveTarget(member.photo_path, "photo") : null;

  if (!path || path === brokenPath) {
    return <GeneratedAvatar name={props.name} className={props.className} decorative={props.decorative} />;
  }
  return (
    <img
      src={path}
      alt={props.decorative ? "" : props.name}
      // A file the archive lists but doesn't carry (a partial copy) must not leave a broken
      // image icon where a face should be.
      onError={() => setBrokenPath(path)}
      className={cn("shrink-0 rounded-full object-cover", props.className)}
    />
  );
}
