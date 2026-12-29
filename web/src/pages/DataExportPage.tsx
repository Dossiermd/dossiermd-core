import { Link } from "react-router-dom";
import { eeWeb } from "#extension/web";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRight, Download, Lock, LockOpen, ShieldCheck, Upload } from "lucide-react";
import { useId, useRef, useState } from "react";
import { toast } from "sonner";
import { ArchiveContents } from "@/components/ArchiveContents";
import { BackgroundExports } from "@/components/BackgroundExports";
import { ClaimSelfDialog } from "@/components/ClaimSelfDialog";
import { EraseFamilyCard } from "@/components/EraseFamilyDialog";
import { PageHeader } from "@/components/PageHeader";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Disclosure } from "@/components/ui/disclosure";
import { Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DividedList, ListRow, SectionCard, SectionLabel } from "@/components/ui/section";
import { api, ApiError, sessionIdentity } from "@/lib/api";
import { importLeftOut } from "@/lib/archiveImport";
import { useUnitRole } from "@/lib/roles";
import { addJournalWords, archiveForImport, journalWordsNote, leftOutDaysNote } from "@/lib/archiveJournal";
import { ARCHIVE_PASSPHRASE_REFUSED, ArchiveRefused, archivePassphraseAccepted, archivePassphraseTooShort, protectArchive } from "@/lib/archivePassphrase";
import { RecentAuthBoundary, useRecentAuth } from "@/lib/useRecentAuth";
import { RecentAuthCancelled, publishRecentDownload } from "@/lib/recentAuth";
import { cn, downloadBlob } from "@/lib/utils";
import { newFileId } from "@/lib/fileSafety";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/**
 * "Your data" — the portable archive, the encrypted backup, and import.
 *
 * Redesigned from a stack of four near-identical label+paragraph+button rows with two naked
 * password fields and a checkbox wedged between them, which read as an engineering form rather
 * than the product's strongest promise. Changes:
 *  - the archive LEADS, and shows what's actually in it (ArchiveContents) instead of describing
 *    it in one sentence full of implementation vocabulary ("index.html", ".enc", "AES-256-GCM")
 *  - export and import are separate concerns, no longer crammed into one card
 *  - the passphrase moves behind the Disclosure primitive — it's optional, so it shouldn't cost
 *    every user a form field (progressive disclosure)
 *  - the consent step is weighted like a consent step, not like fine print
 *  - "Large families" is no longer its own IA section; background preparation is an escape
 *    hatch inside the export card where it's relevant
 */

// Twins: Android ui/DataPortabilityCopy.kt ↔ iOS UI/DataPortabilityCopy.swift.
const dataPortabilityCopy = {
  "plainAck": "This archive is not encrypted — I'll look after it.",
  "plainAckDetail": "It contains the readable health data you can access in this family, including relatives, leaving the app's protection. Anyone who opens the file can read it.",
  "protectedAck": "I'll keep the file and its passphrase safe.",
  "protectedAckDetail": "It contains the health data you can access in this family, including relatives. Anyone with the file and the passphrase can read it.",
  "archiveAction": "Download my archive",
  "backupAction": "Download encrypted backup",
  "recovery": "An encrypted backup needs the recovery phrase that matches that backup. It does not contain login accounts.",
  "restoreRecovery": "You can download and read your archive yourself. Restoring an encrypted backup requires an instance operator and the matching recovery phrase. You cannot upload a backup to restore it yourself.",
  "supportWarning": "Do not send recovery phrases, archive passphrases or medical files in a support ticket.",
  "passphrase": "An optional archive passphrase protects the downloaded archive; it is separate from your recovery phrase. A forgotten archive passphrase cannot be recovered.",
  "offline": "The protected download is an encrypted .enc file. To open it, use the unlock page on a computer: it gives you back the ZIP, with no internet and no DossierMD server. Save the page from Your data and keep it with the file.",
  "unlockAction": "Save the unlock page",
  "unlockReminder": "It needs the unlock page to open, so save that page too.",
  "advancedTitle": "Advanced — JSON and FHIR",
  "advancedIntro": "Your archive includes structured JSON files and a FHIR bundle. For a simpler feed without original files, self-hosters and developers can use the export API or CLI.",
  "json": "JSON includes people, relationships, medical records and document metadata, without original file bytes.",
  "fhir": "FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes.",
  "fhirLimit": "FHIR is an interchange bundle, not a guarantee that every domain maps to FHIR."
};

/** The page that opens a protected download, built from viewer/unlock/. All three apps carry it.
 *  Saved as plain bytes, so the browser can never open it as a page of this site. */
async function saveUnlockPage() {
  const page = await import("../../../shared/dossiermd-unlock.html?raw");
  downloadBlob(new Blob([page.default], { type: "application/octet-stream" }), "dossiermd-unlock.html");
}

function bytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

function BringInRow({ to, title, subtitle }: { to: string; title: string; subtitle: string }) {
  const id = useId();
  return (
    <Link to={to} aria-label={title} aria-describedby={id} className="block transition-colors hover:bg-accent/40">
      <ListRow wrap title={title} subtitle={<span id={id}>{subtitle}</span>}
        trailing={<ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />} />
    </Link>
  );
}

export function DataExportPage() {
  const { activeUnit } = useUnit();
  return <RecentAuthBoundary familyId={activeUnit?.id ?? ""}><DataExportContent /></RecentAuthBoundary>;
}
function DataExportContent() {
  const recentAuth = useRecentAuth();
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const qc = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  // The picked file, kept so "Import anyway" can retry the SAME file with force=true.
  const pendingFile = useRef<File | null>(null);
  // Gate the export: the archive is the DECRYPTED health data of EVERYONE in this family
  // (including managed relatives) leaving the encryption boundary, so require an explicit
  // acknowledgment before downloading.
  const [exportAck, setExportAck] = useState(false);
  // Optional archive passphrase (Argon2id + AES-256-GCM outer wrapper). Blank = plain ZIP.
  const [passphrase, setPassphrase] = useState("");
  const [importPassphrase, setImportPassphrase] = useState("");
  const passphraseTooShort = archivePassphraseTooShort(passphrase);
  // The exact archive was already imported before — offer "Import anyway" (force=true).
  const [duplicateImport, setDuplicateImport] = useState(false);
  // An imported person looks like the caller's own self — offer "Is this you?".
  const [claimMemberId, setClaimMemberId] = useState<string | null>(null);

  // Scale, so "what am I about to download" isn't a mystery.
  const usage = useQuery({
    queryKey: ["usage", activeUnit?.id],
    queryFn: () => api.unitUsage(activeUnit!.id),
    enabled: !!activeUnit,
  });

  const download = useMutation({
    mutationFn: async () => {
      if (!activeUnit || !user) throw new Error("no unit");
      if (passphrase && !archivePassphraseAccepted(passphrase)) throw new Error(ARCHIVE_PASSPHRASE_REFUSED);
      const fileId = newFileId();
      const isProtected = !!passphrase;
      const notes: (string | null | false)[] = [];
      await recentAuth.run({kind: "archive", familyId: activeUnit.id, passphrase: passphrase || undefined}, async (stepUpToken, action, valid) => {
        if (action.kind !== "archive") return;
        const { blob, filename, unreadableDays } = await api.downloadArchive(action.familyId, {stepUpToken, memberIds: action.memberIds});
        // Both on this device: the server never sees the words of a sealed journal, or the passphrase.
        const archive = await addJournalWords(blob, action.familyId, user.id);
        const file = action.passphrase ? await protectArchive(archive.blob, action.passphrase) : archive.blob;
        publishRecentDownload({ blob: file, filename }, valid, fileId, action.passphrase ? "enc" : "zip");
        notes.push(leftOutDaysNote(unreadableDays), journalWordsNote(archive.unopened));
      });
      return [...notes, isProtected && dataPortabilityCopy.unlockReminder].filter(Boolean).join(" ");
    },
    onSuccess: (description) => toast.success("Archive downloaded", description ? { description } : undefined),
    onError: (err) =>
      !(err instanceof RecentAuthCancelled) && toast.error(
        err instanceof ApiError && err.status === 429
          ? "You can export up to 6 times an hour — try again shortly."
          : err instanceof ApiError && err.status === 409 && err.message === "export_authority_changed"
            ? "Prepare a new archive."
          : err instanceof ApiError && err.status === 404
            ? "Could not build the archive."
          : err instanceof Error ? err.message : "Could not build the archive.",
      ),
  });

  const backup = useMutation({
    mutationFn: async () => {
      if (!activeUnit) throw new Error("no unit");
      const fileId = newFileId();
      await recentAuth.run({kind: "backup", familyId: activeUnit.id}, async (stepUpToken, action, valid) => {
        publishRecentDownload(await api.downloadBackup(action.familyId, {stepUpToken}), valid, fileId, "zip");
      });
    },
    onSuccess: () => toast.success("Encrypted backup downloaded"),
    onError: (err) =>
      !(err instanceof RecentAuthCancelled) && toast.error(
        err instanceof ApiError && err.status === 429
          ? "You can export up to 6 times an hour — try again shortly."
          : err instanceof Error ? err.message : "Could not build the backup.",
      ),
  });

  const importMut = useMutation({
    mutationFn: async ({ file, force }: { file: File; force?: boolean }) => {
      if (!activeUnit || !user) throw new Error("no unit");
      const session = sessionIdentity();
      const archive = await archiveForImport(file, importPassphrase);
      // Opening a large archive takes a while: it must not go out under the next person's sign-in.
      if (sessionIdentity() !== session) throw new RecentAuthCancelled();
      return api.importArchive(activeUnit.id, archive, file.name, force);
    },
    onSuccess: (r) => {
      qc.invalidateQueries();
      setImportPassphrase("");
      const { counts } = r;
      toast.success(
        `Imported ${counts.members ?? 0} people, ${counts.records ?? 0} records, ${counts.measurements ?? 0} measurements, ${counts.documents ?? 0} documents.`,
        { description: importLeftOut(counts) },
      );
      if (r.suggested_self_member_id) setClaimMemberId(r.suggested_self_member_id);
    },
    onError: (err) => {
      if (err instanceof RecentAuthCancelled) return;
      // The exact archive was already imported before — offer to re-import anyway rather
      // than just failing (the raw prefix is machine-checked, never remapped in request()).
      if (
        err instanceof ApiError &&
        err.status === 409 &&
        err.message.startsWith("archive_already_imported")
      ) {
        setDuplicateImport(true);
        return;
      }
      toast.error(
        err instanceof Error && err.message.includes("archive_passphrase_required")
          ? "This archive is passphrase-protected — enter its passphrase, then import again."
          : err instanceof Error && err.message.includes("archive_passphrase_incorrect")
            ? "That passphrase didn’t match the archive."
            : err instanceof ApiError || err instanceof ArchiveRefused
              ? err.message
              : "Import failed.",
      );
    },
  });

  const { canEdit } = useUnitRole();

  const onPick = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (file) {
      pendingFile.current = file;
      importMut.mutate({ file });
    }
  };

  return (
    <div>
      <PageHeader
        title="Your data"
        description="Everything here is yours to take, whenever you want it — no request, no waiting, no lock-in."
      />

      <div className="space-y-6">
        {/* ── THE ARCHIVE — the lead, and the thing worth showing off ───────────────────── */}
        <div id="portable-archive" className="overflow-hidden rounded-xl border border-border bg-card">
          <div className="flex flex-wrap items-start justify-between gap-x-10 gap-y-5 border-b border-border p-6">
            <div className="min-w-[min(300px,100%)] flex-1">
              <SectionLabel className="!tracking-[0.1em]">Portable archive</SectionLabel>
              <h2 className="mt-2 max-w-[24ch] font-serif text-[26px] font-semibold leading-tight tracking-tight">
                A copy of your record that needs nothing from us.
              </h2>
              <p className="mt-2 max-w-[52ch] text-[14px] leading-relaxed text-muted-foreground">
                One download of the records you can access, in formats that outlive apps and companies.
                Keep it on a drive, hand it to a new clinician, or open it in twenty years.
              </p>
            </div>
            {/* The scale, as a figure rather than a clause — it answers "what am I about to
                download?" and balances a header that was otherwise half empty. */}
            {usage.data && (
              <dl className="flex shrink-0 gap-8">
                <div>
                  <dt className="text-[11px] font-semibold uppercase tracking-[0.1em] text-muted-foreground">
                    People
                  </dt>
                  <dd className="mt-1.5 font-serif text-[30px] font-semibold leading-none tabular-nums">
                    {usage.data.members_used}
                  </dd>
                </div>
                <div>
                  <dt className="text-[11px] font-semibold uppercase tracking-[0.1em] text-muted-foreground">
                    Files
                  </dt>
                  <dd className="mt-1.5 font-serif text-[30px] font-semibold leading-none tabular-nums">
                    {bytes(usage.data.storage_used_bytes)}
                  </dd>
                </div>
              </dl>
            )}
          </div>

          <div className="p-6">
            <ArchiveContents />

            {/* Consent — weighted as the deliberate step it is, not as fine print. */}
            <label
              className={cn(
                "mt-5 flex cursor-pointer items-start gap-3 rounded-xl border p-4 transition-colors",
                exportAck
                  ? "border-primary/40 bg-primary/[0.04]"
                  : "border-ochre/40 bg-ochre-tint hover:bg-ochre-tint/70",
              )}
            >
              <input
                type="checkbox"
                checked={exportAck}
                onChange={(e) => setExportAck(e.target.checked)}
                className="mt-[3px] size-4 shrink-0 accent-[--color-primary]"
              />
              <span>
                <span className="block text-[14px] font-semibold leading-snug">
                  {passphrase ? dataPortabilityCopy.protectedAck : dataPortabilityCopy.plainAck}
                </span>
                <span className="mt-1 block text-[13px] leading-snug text-muted-foreground">
                  {passphrase ? dataPortabilityCopy.protectedAckDetail : dataPortabilityCopy.plainAckDetail}
                </span>
              </span>
            </label>

            <div className="mt-5 flex flex-wrap items-center gap-3">
              <Button
                size="lg"
                className="h-auto whitespace-normal py-2"
                onClick={() => download.mutate()}
                disabled={download.isPending || !exportAck || passphraseTooShort}
              >
                {download.isPending ? <Spinner className="size-4" /> : <Download />}
                {dataPortabilityCopy.archiveAction}
              </Button>
              {!exportAck && (
                <p className="text-[13px] text-muted-foreground">Tick the box above to enable.</p>
              )}
            </div>

            {/* Optional, so it costs nobody a visible form field until they want it. */}
            <div className="mt-4">
              <Disclosure label="Add a passphrase">
                <Field
                  label="Passphrase"
                  htmlFor="arc-pass"
                  hint={
                    passphraseTooShort
                      ? "At least 8 characters."
                      : dataPortabilityCopy.passphrase
                  }
                >
                  <Input
                    id="arc-pass"
                    type="password"
                    autoComplete="off"
                    placeholder="Leave blank for an unprotected file"
                    value={passphrase}
                    onChange={(e) => {
                      setPassphrase(e.target.value);
                      // Agreeing to keep a protected file safe is not agreeing to a readable one.
                      if (!e.target.value) setExportAck(false);
                    }}
                    aria-invalid={passphraseTooShort}
                  />
                </Field>
              </Disclosure>
            </div>

            <div className="mt-4 space-y-2">
              <p className="max-w-[58ch] text-sm text-muted-foreground">{dataPortabilityCopy.offline}</p>
              <Button
                variant="outline"
                className="h-auto whitespace-normal py-2"
                onClick={() => saveUnlockPage().catch(() => toast.error("Could not save the unlock page."))}
              >
                <LockOpen />
                {dataPortabilityCopy.unlockAction}
              </Button>
            </div>

            {/* Background preparation belongs here — an escape hatch for big records, not a
                top-level "Large families" section in the page's information architecture. */}
            {activeUnit && (
              <div className="mt-4">
                <Disclosure label="Taking too long? Prepare it in the background">
                  <BackgroundExports familyId={activeUnit.id} />
                </Disclosure>
              </div>
            )}
          </div>
        </div>

        {/* ── ENCRYPTED BACKUP — the other half of the pair, clearly contrasted ──────────── */}
        <SectionCard label="Encrypted backup">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="flex min-w-[min(280px,100%)] flex-1 gap-3">
              <span className="mt-0.5 shrink-0 text-steel [&_svg]:size-[18px]" aria-hidden="true">
                <ShieldCheck />
              </span>
              <div>
                <p className="text-[15px] font-semibold leading-snug">
                  For safekeeping, not for reading
                </p>
                <p className="mt-1 max-w-[58ch] text-[13.5px] leading-relaxed text-muted-foreground">
                  {dataPortabilityCopy.recovery}
                </p>
              </div>
            </div>
            <Button
              variant="outline"
              className="h-auto whitespace-normal py-2"
              onClick={() => backup.mutate()}
              disabled={backup.isPending}
            >
              {backup.isPending ? <Spinner className="size-4" /> : <Lock />}
              {dataPortabilityCopy.backupAction}
            </Button>
          </div>
        </SectionCard>

        <SectionCard label="Recovery">
          <p className="text-sm text-muted-foreground">{dataPortabilityCopy.restoreRecovery}</p>
          <p className="mt-2 text-sm text-muted-foreground">{dataPortabilityCopy.supportWarning}</p>
          {eeWeb.SupportLink && <eeWeb.SupportLink className="mt-3 inline-block text-sm font-medium text-primary underline">Contact support</eeWeb.SupportLink>}
        </SectionCard>
        <Disclosure label={dataPortabilityCopy.advancedTitle}>
          <div className="space-y-3 text-sm text-muted-foreground">
            <p>{dataPortabilityCopy.advancedIntro}</p><p>{dataPortabilityCopy.json}</p>
            <p>{dataPortabilityCopy.fhir}</p><p>{dataPortabilityCopy.fhirLimit}</p>
          </div>
        </Disclosure>

        {/* TWIN: Android DataPortabilityCard (Screens.kt) ↔ iOS DataExportScreen, "Bring data in". */}
        <SectionCard label="Bring data in">
          <DividedList>
            {canEdit && (
              <BringInRow to="/import-data" title="Import data" subtitle="Files and exports from other apps" />
            )}
            <BringInRow to="/integrations" title="Integrations" subtitle="Connected apps and devices" />
          </DividedList>
        </SectionCard>

        {/* ── IMPORT — off by default at launch (DM_ARCHIVE_IMPORT_ENABLED); the backend
             endpoints 404 and this card is hidden until the operator enables it. ───────── */}
        {usage.data?.archive_import_enabled && (
        <WriteGate block>
          <SectionCard label="Import an archive">
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div className="flex min-w-[min(280px,100%)] flex-1 gap-3">
                <span className="mt-0.5 shrink-0 text-sage [&_svg]:size-[18px]" aria-hidden="true">
                  <Upload />
                </span>
                <div>
                  <p className="max-w-[58ch] text-[13.5px] leading-relaxed text-muted-foreground">
                    Merge a previously exported archive back in — from another DossierMD, an older
                    version, or a backup of this one. Nothing is overwritten: everything is added
                    and re-protected under this family's key.
                  </p>
                </div>
              </div>
              <input
                ref={fileRef}
                type="file"
                accept=".zip,.enc,application/zip,application/octet-stream"
                aria-label="Import archive file"
                className="hidden"
                onChange={onPick}
              />
              <Button
                variant="outline"
                onClick={() => fileRef.current?.click()}
                disabled={importMut.isPending}
              >
                {importMut.isPending ? <Spinner className="size-4" /> : <Upload />}
                Choose a file
              </Button>
            </div>
            <div className="mt-4">
              <Disclosure label="The archive has a passphrase">
                <Field
                  label="Archive passphrase"
                  htmlFor="arc-import-pass"
                  hint="Only needed for an archive you protected with a passphrase when you exported it."
                >
                  <Input
                    id="arc-import-pass"
                    type="password"
                    autoComplete="off"
                    value={importPassphrase}
                    onChange={(e) => setImportPassphrase(e.target.value)}
                  />
                </Field>
              </Disclosure>
            </div>
          </SectionCard>
        </WriteGate>
        )}

        {/* ── DELETE — owner-only, whole-family crypto-shred ────── */}
        {activeUnit && <EraseFamilyCard unit={activeUnit} />}
      </div>

      <ConfirmDialog
        open={duplicateImport}
        onOpenChange={setDuplicateImport}
        title="Already imported"
        description="This archive has been imported into this family before. Importing it again will create a second copy of everything it contains."
        confirmLabel="Import anyway"
        destructive
        onConfirm={() => {
          setDuplicateImport(false);
          if (pendingFile.current) importMut.mutate({ file: pendingFile.current, force: true });
        }}
      />
      {activeUnit && claimMemberId && (
        <ClaimSelfDialog
          familyId={activeUnit.id}
          memberId={claimMemberId}
          open={!!claimMemberId}
          onOpenChange={(o) => {
            if (!o) setClaimMemberId(null);
          }}
        />
      )}
    </div>
  );
}
