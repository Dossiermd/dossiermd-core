import { useFileSaveOwner } from "@/lib/useFileSaveOwner";
import { rasterBlob } from "@/lib/fileSafety";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Camera } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { PhotoCropDialog } from "@/components/PhotoCropDialog";
import { Spinner } from "@/components/ui/feedback";
import { api, ApiError, NetworkError } from "@/lib/api";
import * as pendingUploads from "@/lib/pendingUploads";
import type { Member } from "@/lib/types";

const ACCEPT = "image/png,image/jpeg,image/webp,image/gif";
const MAX_BYTES = 5 * 1024 * 1024;

/** A camera button overlaid on an avatar to upload or replace the person's
 *  photo. Removal lives in the page header (see PersonPage). */
export function EditPhotoButton({ familyId, member }: { familyId: string; member: Member }) {
  const qc = useQueryClient();
  const inputRef = useRef<HTMLInputElement>(null);
  // Object URL of the picked image while the crop dialog is open.
  const [cropSrc, setCropSrc] = useState<string | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  // The crop dialog opens from a file pick, not a Radix DialogTrigger, so Radix has nothing to
  // return focus to when it closes and it fell to <body>. Hand it back to the camera trigger.
  const cropOpen = cropSrc !== null;
  const wasCropOpen = useRef(false);
  useEffect(() => {
    if (wasCropOpen.current && !cropOpen) triggerRef.current?.focus();
    wasCropOpen.current = cropOpen;
  }, [cropOpen]);

  // One per picked photo. Leaving the dialog, or the page, cancels the upload it started.
  const cancelUpload = useRef<AbortController | null>(null);
  useEffect(() => () => cancelUpload.current?.abort(), []);

  const closeCrop = () => {
    cancelUpload.current?.abort();
    setCropSrc((prev) => {
      if (prev) URL.revokeObjectURL(prev);
      return null;
    });
  };

  const refreshPhoto = () => {
    qc.invalidateQueries({ queryKey: ["member", familyId, member.id] });
    qc.invalidateQueries({ queryKey: ["members", familyId] });
    qc.invalidateQueries({ queryKey: ["member-photo", familyId, member.id] });
  };
  const upload = useMutation({
    mutationFn: ({ file, signal }: { file: File; signal: AbortSignal }) =>
      api.uploadMemberPhoto(familyId, member.id, file, signal).then((m) => {
        // Only after the server answered: the uploader sees their own photo while it is checked.
        if (m.photo_scan_status === "pending") pendingUploads.put(member.id, file);
        return m;
      }),
    onSuccess: () => {
      refreshPhoto();
      toast.success("Photo updated");
      closeCrop();
    },
    onError: (err, { signal }) => {
      if (signal.aborted) {
        // The cancel can reach the server after it stored the photo: show what it has.
        refreshPhoto();
        return;
      }
      toast.error(
        err instanceof ApiError || err instanceof NetworkError ? err.message : "Upload failed.",
      );
    },
  });

  const isCurrent = useFileSaveOwner(`${familyId}|${member.id}`);
  const onPick = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = ""; // allow re-picking the same file
    if (!file) return;
    if (file.size > MAX_BYTES) {
      toast.error("Photo must be 5 MB or smaller.");
      return;
    }
    const safe = await rasterBlob(file);
    if (!isCurrent()) return;
    if (!safe) { toast.error("Choose a PNG, JPEG, WebP, GIF or BMP image."); return; }
    cancelUpload.current = new AbortController();
    setCropSrc(URL.createObjectURL(safe));
  };

  return (
    <>
      <input
        ref={inputRef}
        type="file"
        accept={ACCEPT}
        aria-label="Upload profile photo"
        className="hidden"
        onChange={onPick}
      />
      {/* Busy, not `disabled`, while the upload runs: the crop dialog can be closed mid-upload,
          and focus goes back to this trigger, which a disabled button can't take. Twin: Android
          PersonScreen MemberPhotoHeader's progress indicator. */}
      <button
        ref={triggerRef}
        type="button"
        onClick={() => {
          if (upload.isPending) return;
          inputRef.current?.click();
        }}
        aria-disabled={upload.isPending}
        aria-busy={upload.isPending}
        aria-label={
          upload.isPending ? "Uploading photo…" : member.has_photo ? "Change photo" : "Add photo"
        }
        className="absolute -bottom-1 -right-1 flex size-7 items-center justify-center rounded-full border-2 border-background bg-primary text-primary-foreground shadow-sm transition hover:opacity-90 aria-disabled:opacity-50"
      >
        {upload.isPending ? (
          <Spinner decorative className="size-3.5 text-primary-foreground" />
        ) : (
          <Camera className="size-3.5" />
        )}
      </button>
      {cropSrc && (
        <PhotoCropDialog
          src={cropSrc}
          open
          // Closable while the upload runs. Refusing to close held the user in front of this
          // dialog for as long as the upload took, and a photo gets the 5-minute upload budget.
          // Closing cancels it, so a photo the user backed out of isn't saved.
          onOpenChange={(o) => !o && closeCrop()}
          saving={upload.isPending}
          onSave={(blob) => {
            const signal = cancelUpload.current?.signal;
            // Closed while the photo was still being cropped.
            if (!signal || signal.aborted) return;
            upload.mutate({ file: new File([blob], "photo.jpg", { type: "image/jpeg" }), signal });
          }}
        />
      )}
    </>
  );
}
