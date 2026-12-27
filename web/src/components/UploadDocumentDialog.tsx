import { useQueryClient } from "@tanstack/react-query";
import { Upload } from "lucide-react";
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
import { Disclosure } from "@/components/ui/disclosure";
import { Field } from "@/components/ui/label";
import { Input, Select } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Spinner } from "@/components/ui/feedback";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import * as pendingUploads from "@/lib/pendingUploads";
import { updateDocumentLists } from "@/lib/documentLists";
import { DOCUMENT_TYPES } from "@/lib/documents";
import { isDefiniteUploadRefusal, uploadRefusalCode, useFormWrite } from "@/lib/useFormWrite";
import { useAuth } from "@/providers/AuthProvider";
import type { DocumentMeta, DocumentType, Member } from "@/lib/types";
import { useKeepPrivateDefault } from "@/lib/useKeepPrivateDefault";
import { uploadRefusal, useUploadLimits } from "@/lib/useUploadLimits";

/**
 * The local copy must be exactly the bytes the server holds: never a zip (it unpacks), never a
 * password-protected upload (the server stores the decrypted file), and only when the stored
 * document is that very file.
 */
export function keepsLocalCopy(file: File, stored: Pick<DocumentMeta, "filename">, passwordSent: boolean): boolean {
  if (passwordSent) return false;
  if (/\.zip$/i.test(file.name) || file.type === "application/zip") return false;
  return stored.filename === file.name;
}

export function UploadDocumentDialog({
  familyId,
  members,
  open: controlledOpen,
  onOpenChange,
  defaultType,
  defaultMemberId,
}: {
  familyId: string;
  members: Member[];
  // Optional controlled mode (e.g. opened from a dropdown menu item). When
  // provided, the dialog is controlled and renders without its own trigger.
  open?: boolean;
  onOpenChange?: (o: boolean) => void;
  /** Pre-select the document type (e.g. the Immunisations page's "Attach certificate"
   *  opens with vaccination_record). Still editable in the form. */
  defaultType?: DocumentType;
  defaultMemberId?: string;
}) {
  const qc = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const isControlled = controlledOpen !== undefined;
  const [uncontrolledOpen, setUncontrolledOpen] = useState(false);
  const open = isControlled ? controlledOpen : uncontrolledOpen;
  const setOpen = (o: boolean) => {
    if (isControlled) onOpenChange?.(o);
    else setUncontrolledOpen(o);
  };
  // When there's only one possible person (e.g. on their profile) it's obvious —
  // pre-select them and hide the picker.
  const single = members.length === 1 ? members[0] : null;
  // The person's own choice. The default is worked out on every render: the header's quick add
  // mounts this dialog before the people have loaded.
  const [pickedId, setPickedId] = useState<string | null>(null);
  const memberId = pickedId ?? defaultMemberId ?? members.find((m) => m.is_self)?.id ?? "";
  const [type, setType] = useState<DocumentType>(defaultType ?? "letter");
  const [date, setDate] = useState("");
  const [name, setName] = useState("");
  // The person's own choice; null follows the family's default.
  const [privChoice, setPrivChoice] = useState<boolean | null>(null);
  const [needsPassword, setNeedsPassword] = useState(false);
  const [password, setPassword] = useState("");
  const [pwError, setPwError] = useState<string | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);

  const { defaultPrivate, privacyReady } = useKeepPrivateDefault(familyId, open);
  const priv = privChoice ?? defaultPrivate;
  const limits = useUploadLimits(familyId);
  const reset = () => {
    setPickedId(null);
    setDate("");
    setName("");
    setPrivChoice(null);
    setNeedsPassword(false);
    setPassword("");
    setPwError(null);
    setFileError(null);
    if (fileRef.current) fileRef.current.value = "";
  };

  // One frozen attempt per upload — the chosen file's immutable bytes and
  // the person, type, date, privacy and password — with its own key. A lost answer keeps every
  // field locked with Retry of the same parts and key (the first upload replays instead of a
  // second stored, parsed and scanned copy). A definite password refusal (422) unlocks the form
  // to correct the password or file under the same key; only a verified answer closes it.
  const { user } = useAuth();
  const errorId = useId();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const subject = single ? single.id : memberId;
  type UploadBody = Parameters<typeof api.uploadDocument>[1];
  const upload = useFormWrite<UploadBody, DocumentMeta[]>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: subject, endpoint: "documents" },
    send: async (snapshot) => {
      try {
        return { outcome: "confirmed", result: await api.uploadDocument(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) };
      } catch (err) {
        const code = uploadRefusalCode(err);
        if (code === "password_required") { setNeedsPassword(true); setPwError(null); }
        else if (code === "password_incorrect" || code === "zip_password_invalid") {
          setNeedsPassword(true); setPwError("Incorrect password — please try again.");
        }
        throw err;
      }
    },
    // Nothing was stored for an unreadable, oversized or wrongly typed file, a wrong password
    // (a ZIP's is a 400) or document processing being unavailable: the form reopens under the
    // same key.
    correctable: isDefiniteUploadRefusal,
    // Malware / scanner-unavailable are already remapped to a friendly message in api.ts.
    failureMessage: (err) => {
      if (!(err instanceof ApiError) || (err.status >= 500 && !isDefiniteUploadRefusal(err))) return null;
      const code = uploadRefusalCode(err);
      if (code === "password_required") return "This file is password-protected. Enter its password.";
      if (code === "password_incorrect" || code === "zip_password_invalid") return "Incorrect password.";
      return err.message || null;
    },
    onAcknowledged: (ack, snapshot) => {
      if (ack.outcome !== "confirmed") return;
      const docs = ack.result;
      const familyKey = snapshot.owner.familyId;
      // Show the new documents immediately (own action), then revalidate. A replay returns what
      // the lost attempt stored, usually listed already by SSE or a reconnect refetch — prepend
      // only documents not yet there, or they show twice under one key.
      updateDocumentLists(qc, familyKey, (items, page, all) =>
        page === 0 ? [...docs.filter((d) => !all.some((o) => o.id === d.id)), ...items] : items,
      );
      qc.invalidateQueries({ queryKey: ["documents", familyKey] });
      // Refresh the Documents page's year filter so a new year appears in the dropdown.
      qc.invalidateQueries({ queryKey: ["document-years", familyKey] });
      // Single files only (an unpacked zip keeps nothing local). Kept after the server answered,
      // keyed by the new document id, so the uploader can open it while it is virus-checked.
      const checking = docs.length === 1 && docs[0].scan_status === "pending";
      if (checking && keepsLocalCopy(snapshot.body.file, docs[0], !!snapshot.body.password)) pendingUploads.put(docs[0].id, snapshot.body.file);
      toast.success(
        docs.length > 1
          ? `${docs.length} files unpacked & encrypted`
          : checking
            ? "Document uploaded & encrypted — checking it now"
            : "Document uploaded & encrypted",
      );
      setOpen(false);
      reset();
    },
  });
  // An attempt waiting for its answer shows what Retry sends, not a setting read since.
  const shownPriv = upload.editsLocked && upload.snapshot ? !!upload.snapshot.body.exclude_from_processing : priv;
  const submit = () => {
    if (!privacyReady) return;
    const file = fileRef.current?.files?.[0];
    if (!file) {
      const msg = "Choose a file to upload.";
      setFileError(msg);
      toast.error(msg);
      return;
    }
    const tooBig = uploadRefusal([file], limits);
    if (tooBig) {
      setFileError(tooBig);
      toast.error(tooBig);
      return;
    }
    setFileError(null);
    const body: UploadBody = {
      file,
      member_id: subject,
      document_type: type,
      document_date: date || undefined,
      display_name: name.trim() || undefined,
      // Off without a choice is left to the server, which applies the setting as it is when the
      // upload is stored.
      exclude_from_processing: priv || (privChoice ?? undefined),
      password: needsPassword && password ? password : undefined,
    };
    upload.correct(body);
    void upload.submit(body);
  };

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
          <Button>
            <Upload /> Upload document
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
            <DialogTitle>Upload a document</DialogTitle>
            <DialogDescription>
              PDFs, scans, or reports — or a .zip, which is unpacked into one
              document per file. Everything is encrypted before it’s stored.
            </DialogDescription>
          </DialogHeader>
          <fieldset disabled={upload.editsLocked} className="mt-4 min-w-0 space-y-4">
            <Field label="File" htmlFor="doc-file" error={fileError ?? undefined}>
              <Input
                id="doc-file"
                type="file"
                ref={fileRef}
                required
                onChange={() => {
                  // A new file may not be protected — reset the password prompt.
                  setNeedsPassword(false);
                  setPassword("");
                  setPwError(null);
                  setFileError(null);
                }}
                className="h-auto cursor-pointer py-2 text-muted-foreground file:mr-3 file:cursor-pointer file:rounded-md file:border-0 file:bg-secondary file:px-3 file:py-1.5 file:text-sm file:font-medium file:text-secondary-foreground hover:file:bg-secondary/70"
              />
            </Field>

            <Field
              label="Name (optional)"
              htmlFor="doc-name"
              hint="For example, Sleep test results. Leave it blank to use the file name."
            >
              <Input id="doc-name" value={name} maxLength={400} onChange={(e) => setName(e.target.value)} />
            </Field>

            {needsPassword && (
              <Field
                label="Document password"
                htmlFor="doc-password"
                hint="This file is password-protected. We’ll unlock it once and store it unlocked — your password isn’t saved."
                error={pwError ?? undefined}
              >
                <Input
                  id="doc-password"
                  type="password"
                  autoComplete="off"
                  autoFocus
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
              </Field>
            )}
            {single ? (
              <p className="text-sm text-muted-foreground">
                For <span className="font-medium text-foreground">{single.display_name}</span>
              </p>
            ) : (
              <Field label="Person" htmlFor="doc-member">
                <Select id="doc-member" required value={memberId} onChange={(e) => setPickedId(e.target.value)}>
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
              <Field label="Type" htmlFor="doc-type">
                <Select id="doc-type" value={type} onChange={(e) => setType(e.target.value as DocumentType)}>
                  {DOCUMENT_TYPES.map((t) => (
                    <option key={t.value} value={t.value}>
                      {t.label}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Date" htmlFor="doc-date" hint="On the document.">
                <Input id="doc-date" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
              </Field>
            </div>

            <Disclosure label="Privacy">
              <div className="flex items-start justify-between gap-4">
                <div>
                  <label htmlFor="doc-priv" className="text-sm font-medium">
                    Keep private
                  </label>
                  <p className="text-xs text-muted-foreground">Never analysed or auto-shared.</p>
                </div>
                <Switch id="doc-priv" checked={shownPriv} disabled={!privacyReady} onCheckedChange={setPrivChoice} />
              </div>
            </Disclosure>

            <Button type="submit" className="w-full" disabled={upload.editsLocked || !privacyReady}>
              {upload.busy && <Spinner className="size-4 text-primary-foreground" />}
              {needsPassword ? "Unlock & upload" : "Upload"}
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
