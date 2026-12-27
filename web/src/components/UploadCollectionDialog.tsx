import { useQueryClient } from "@tanstack/react-query";
import { FolderUp } from "lucide-react";
import { useId, useRef, useState } from "react";
import { toast } from "sonner";
import { FormWriteError } from "@/components/FormWriteError";
import { Button } from "@/components/ui/button";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { Field } from "@/components/ui/label";
import { Input, Select } from "@/components/ui/input";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import { isDefiniteUploadRefusal, useFormWrite } from "@/lib/useFormWrite";
import { useAuth } from "@/providers/AuthProvider";
import { DOCUMENT_TYPES } from "@/lib/documents";
import type { DocumentType, Member } from "@/lib/types";
import { uploadRefusal, useUploadLimits } from "@/lib/useUploadLimits";

/**
 * Upload a folder or zip of files (e.g. a DICOM scan) as one collection/study.
 * The browser's folder picker (`webkitdirectory`) sends every file in the
 * folder; a single .zip is unpacked server-side into the same collection.
 */
export function UploadCollectionDialog({
  familyId,
  members,
  defaultMemberId,
  open: controlledOpen,
  onOpenChange,
}: {
  familyId: string;
  members: Member[];
  defaultMemberId?: string;
  // Optional controlled mode (e.g. opened from a dropdown menu item). When
  // provided, the dialog is controlled and renders without its own trigger.
  open?: boolean;
  onOpenChange?: (o: boolean) => void;
}) {
  const qc = useQueryClient();
  const folderRef = useRef<HTMLInputElement | null>(null);
  const filesRef = useRef<HTMLInputElement>(null);
  const isControlled = controlledOpen !== undefined;
  const [uncontrolledOpen, setUncontrolledOpen] = useState(false);
  const open = isControlled ? controlledOpen : uncontrolledOpen;
  const setOpen = (o: boolean) => {
    if (isControlled) onOpenChange?.(o);
    else setUncontrolledOpen(o);
  };
  const single = members.length === 1 ? members[0] : null;
  const [pickedId, setPickedId] = useState<string | null>(null);
  const memberId = pickedId ?? defaultMemberId ?? single?.id ?? members.find((m) => m.is_self)?.id ?? "";
  const [name, setName] = useState("");
  const [type, setType] = useState<DocumentType>("imaging");
  const [date, setDate] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [fileError, setFileError] = useState<string | null>(null);
  const limits = useUploadLimits(familyId);

  // webkitdirectory isn't in the TS DOM types and must be present when the input
  // mounts — a ref callback sets it reliably on attach (a useEffect races Radix's
  // portal mounting). `directory`/`mozdirectory` cover other engines.
  const setFolderInput = (el: HTMLInputElement | null) => {
    folderRef.current = el;
    if (el) {
      el.setAttribute("webkitdirectory", "");
      el.setAttribute("directory", "");
      el.setAttribute("mozdirectory", "");
    }
  };

  const reset = () => {
    setPickedId(null);
    setName("");
    setDate("");
    setFiles([]);
    setFileError(null);
    if (folderRef.current) folderRef.current.value = "";
    if (filesRef.current) filesRef.current.value = "";
  };

  const onPick = (list: FileList | null, deriveName: boolean) => {
    const picked = list ? Array.from(list) : [];
    setFiles(picked);
    setFileError(null);
    if (deriveName && picked.length && !name.trim()) {
      // Folder name from the first file's relative path; else strip a .zip name.
      const rel = (picked[0] as File & { webkitRelativePath?: string }).webkitRelativePath;
      const folder = rel?.split("/")[0];
      setName(folder || picked[0].name.replace(/\.zip$/i, ""));
    }
  };

  // One frozen attempt — the chosen files (immutable bytes), person, name, type and
  // date — with its own key. A lost answer keeps every field locked with Retry of the same parts
  // and key; only a verified answer closes the dialog. Online only; nothing is stored locally.
  const { user } = useAuth();
  const errorId = useId();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const subject = single ? single.id : memberId;
  const upload = useFormWrite<Parameters<typeof api.uploadCollection>[1], Awaited<ReturnType<typeof api.uploadCollection>>>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: subject, endpoint: "collections" },
    send: async (snapshot) => ({
      outcome: "confirmed",
      result: await api.uploadCollection(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }),
    }),
    failureMessage: (failure) => failure instanceof ApiError && (failure.status < 500 || isDefiniteUploadRefusal(failure)) ? failure.message : null,
    // An unreadable, oversized or wrongly typed file, or document processing being unavailable,
    // stored nothing: reopen for a correction under the same key.
    correctable: isDefiniteUploadRefusal,
    onAcknowledged: (ack, snapshot) => {
      if (ack.outcome !== "confirmed") return;
      const col = ack.result;
      qc.invalidateQueries({ queryKey: ["collections", snapshot.owner.familyId] });
      qc.invalidateQueries({ queryKey: ["documents", snapshot.owner.familyId] });
      // Collections keep no local copy; the toast just says the checker is on it.
      toast.success(
        (col.documents ?? []).some((d) => d.scan_status === "pending")
          ? "Document uploaded & encrypted — checking it now"
          : `Uploaded "${col.name}" — ${col.document_count} ${col.document_count === 1 ? "file" : "files"} encrypted`,
      );
      setOpen(false);
      reset();
    },
  });
  const submit = () => {
    if (files.length === 0) {
      const msg = "Choose a folder or files to upload.";
      setFileError(msg);
      toast.error(msg);
      return;
    }
    const tooBig = uploadRefusal(files, limits);
    if (tooBig) {
      setFileError(tooBig);
      toast.error(tooBig);
      return;
    }
    setFileError(null);
    const body = {
      files: [...files],
      member_id: subject,
      name: name.trim() || "Untitled",
      document_type: type,
      collection_date: date || undefined,
    };
    upload.correct(body);
    void upload.submit(body);
  };

  const fileCountLabel = `${files.length} ${files.length === 1 ? "file" : "files"}`;

  return (
    <>
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (!o && upload.busy) return;
        if (!o && upload.snapshot) { setConfirmLeave(true); return; }
        setOpen(o);
        if (!o) reset();
      }}
    >
      {!isControlled && (
        <DialogTrigger asChild>
          <Button variant="outline">
            <FolderUp /> Upload scan / folder
          </Button>
        </DialogTrigger>
      )}
      <DialogContent>
        <form
          aria-describedby={errorId}
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
        >
          <DialogHeader>
            <DialogTitle>Upload a scan or folder</DialogTitle>
            <DialogDescription>
              Pick a folder of scan images or a .zip — they’re kept together as one study and
              encrypted before they’re stored.
            </DialogDescription>
          </DialogHeader>
          <fieldset disabled={upload.editsLocked} className="mt-4 min-w-0 space-y-4">
            <div className="grid grid-cols-2 gap-3">
              <Field label="Choose a folder" htmlFor="col-folder">
                <Input
                  id="col-folder"
                  type="file"
                  ref={setFolderInput}
                  multiple
                  onChange={(e) => onPick(e.target.files, true)}
                  className="h-auto cursor-pointer py-2 text-xs text-muted-foreground file:mr-2 file:cursor-pointer file:rounded-md file:border-0 file:bg-secondary file:px-2 file:py-1 file:text-xs file:font-medium file:text-secondary-foreground hover:file:bg-secondary/70"
                />
              </Field>
              <Field label="…or files / a .zip" htmlFor="col-files">
                <Input
                  id="col-files"
                  type="file"
                  ref={filesRef}
                  multiple
                  onChange={(e) => onPick(e.target.files, true)}
                  className="h-auto cursor-pointer py-2 text-xs text-muted-foreground file:mr-2 file:cursor-pointer file:rounded-md file:border-0 file:bg-secondary file:px-2 file:py-1 file:text-xs file:font-medium file:text-secondary-foreground hover:file:bg-secondary/70"
                />
              </Field>
            </div>
            {files.length > 0 && (
              <p className="-mt-1 text-xs text-muted-foreground">{fileCountLabel} selected</p>
            )}
            <FormError message={fileError} />

            <Field label="Study name" htmlFor="col-name" hint="e.g. Brain MRI, Chest CT.">
              <Input
                id="col-name"
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Brain MRI 2024"
              />
            </Field>

            {single ? (
              <p className="text-sm text-muted-foreground">
                For <span className="font-medium text-foreground">{single.display_name}</span>
              </p>
            ) : (
              <Field label="Person" htmlFor="col-member">
                <Select id="col-member" required value={memberId} onChange={(e) => setPickedId(e.target.value)}>
                  <option value="">Select…</option>
                  {members.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.display_name}
                      {m.is_self ? " (you)" : ""}
                    </option>
                  ))}
                </Select>
              </Field>
            )}
            <div className="grid grid-cols-2 gap-3">
              <Field label="Type" htmlFor="col-type">
                <Select id="col-type" value={type} onChange={(e) => setType(e.target.value as DocumentType)}>
                  {DOCUMENT_TYPES.map((t) => (
                    <option key={t.value} value={t.value}>
                      {t.label}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Date" htmlFor="col-date" hint="Scan date.">
                <Input id="col-date" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
              </Field>
            </div>

            <Button type="submit" className="w-full" disabled={upload.editsLocked}>
              {upload.busy && <Spinner className="size-4 text-primary-foreground" />}
              {files.length > 0 ? `Upload ${fileCountLabel}` : "Upload"}
            </Button>
          </fieldset>
          {upload.snapshot && <FormWriteError id={errorId} write={upload} onRetry={upload.retry} onStartNewAfterReview={upload.startNewAfterReview} />}
        </form>
      </DialogContent>
    </Dialog>
    <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => { upload.clear(); setOpen(false); reset(); }} />
    </>
  );
}
