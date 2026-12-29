import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useRouteHeading } from "@/components/RouteFocus";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { personDepartureMessage } from "@/lib/invites";
import { ClaimGrantDialog } from "@/components/ClaimGrantDialog";
import { ClaimSelfDialog } from "@/components/ClaimSelfDialog";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Bot, ImageOff, Link2, MoreHorizontal, Pencil, Siren, Stethoscope, Tag, Trash2, Upload, UserCog } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { AddRecordDialog } from "@/components/AddRecordDialog";
import { PersonHubsCard } from "@/components/hubs/PersonHubsCard";
import { AllergiesCard } from "@/components/AllergiesCard";
import { PollReadError } from "@/components/PollReadError";
import { CaregiverCard } from "@/components/CaregiverCard";
import { GeneticsCard } from "@/components/GeneticsCard";
import { TreatmentsCard } from "@/components/TreatmentsCard";
import { EmergencyCard } from "@/components/EmergencyCard";
import { PersonDocumentsCard } from "@/components/PersonDocumentsCard";
import { GlucoseAnalyticsCard } from "@/components/GlucoseAnalyticsCard";
import { HereditaryConditions, type HereditaryItem } from "@/components/HereditaryConditions";
import { IntakeCard } from "@/components/IntakeCard";
import { EditDetailsDialog } from "@/components/EditDetailsDialog";
import { EditPhotoButton } from "@/components/EditPhotoButton";
import { BiologicalAgeCard } from "@/components/BiologicalAgeCard";
import { LabResultsCard } from "@/components/LabResultsCard";
import { DosesCard } from "@/components/DosesCard";
import { AssessmentsCard } from "@/components/AssessmentsCard";
import { MeasurementSparklines } from "@/components/MeasurementSparklines";
import { MeasurementsCard } from "@/components/MeasurementsCard";
import { MemberAvatar } from "@/components/MemberAvatar";
import { MoveOutDialog } from "@/components/MoveOutDialog";
import { LeaveFamilyDialog } from "@/components/LeaveFamilyDialog";
import { ERASURE_COPY } from "@/lib/erasure";
import { MemberStatusBadges } from "@/components/MemberStatusBadges";
import { NutrientsCard } from "@/components/NutrientsCard";
import { NutritionCard } from "@/components/NutritionCard";
import { ExerciseCard } from "@/components/ExerciseCard";
import { PersonTimeline } from "@/components/PersonTimeline";
import { RecordDetailDialog } from "@/components/RecordDetailDialog";
import { RelationshipsCard } from "@/components/RelationshipsCard";
import { ReportShareDialog } from "@/components/ReportShareDialog";
import { SleepCard } from "@/components/SleepCard";
import { SocialHistoryCard } from "@/components/SocialHistoryCard";
import { CycleCard } from "@/components/CycleCard";
import { StickySectionNav, type SectionNavItem } from "@/components/StickySectionNav";
import { SupplementsCard } from "@/components/SupplementsCard";
import { GiveLoginAccessDialog } from "@/components/GiveLoginAccessDialog";
import { GraduateDialog } from "@/components/GraduateDialog";
import { PhoneShortLabel } from "@/components/PhoneShortLabel";
import { useDialogOpen } from "@/components/useDialogOpen";
import { UploadDocumentDialog } from "@/components/UploadDocumentDialog";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { FormError } from "@/components/ui/form-error";
import { ReauthFields, useReauthForm } from "@/components/ReauthFields";
import { Disclosure } from "@/components/ui/disclosure";
import { Card, CardContent } from "@/components/ui/card";
import { EmptyState, LoadingScreen } from "@/components/ui/feedback";
import { DividedList, Dot, SectionCard, type Tone } from "@/components/ui/section";
import { ageInYears, formatAge, lifespan } from "@/lib/age";
import { personRecordsQuery, recordRows } from "@/lib/allRecords";
import { api, ApiError } from "@/lib/api";
import { scanRefetchInterval } from "@/lib/fileScan";
import { useUnitCapabilities } from "@/lib/capabilities";
import { sharedConditionItems } from "@/lib/familyHistory";
import { familyHistoryBackLabel, familyHistoryReturnPath, rosterSelector } from "@/lib/familyHistoryNavigation";
import { allKnown, readState, sectionReadError } from "@/lib/readState";
import { codedTermLabel, recordDateGroup, recordDateLabel, recordDateRangeLabel, recordStatus } from "@/lib/records";
import { useUnitRole } from "@/lib/roles";
import { intakeTimingLabel } from "@/lib/supplements";
import { cn, formatDate, today } from "@/lib/utils";
import type { MedicalRecord, Member, NutritionUnits } from "@/lib/types";
import { useFeatureFlags, useOperatorFlagOff } from "@/lib/featureFlags";
import { useActiveMember } from "@/providers/ActiveMemberProvider";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

function recordTypeLabel(t: string): string {
  return t.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

/** The profile hero identity block: avatar (with photo editor) + serif name + meta line. */
function PersonHeader({ familyId, member, isMe }: { familyId: string; member: Member; isMe: boolean }) {
  const routeHeading = useRouteHeading();
  const age = ageInYears(member, today());
  return (
    <div className="flex min-w-0 flex-1 basis-96 items-center gap-4">
      <div className="relative shrink-0">
        <MemberAvatar
          familyId={familyId}
          memberId={member.id}
          name={member.display_name}
          hasPhoto={member.has_photo}
          photoScanStatus={member.photo_scan_status}
          className="size-[60px] text-xl"
          decorative
        />
        <WriteGate>
          <EditPhotoButton familyId={familyId} member={member} />
        </WriteGate>
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <h1 ref={routeHeading} tabIndex={-1} className="font-serif text-[30px] font-semibold leading-none tracking-tight">
            {member.display_name}
          </h1>
          <MemberStatusBadges member={member} isMe={isMe} />
        </div>
        <p className="mt-2 truncate text-[13px] font-medium text-muted-foreground">
          {[
            // "You" is already surfaced by the badge next to the name (`MemberStatusBadges`),
            // so skip it here to avoid a duplicated pill + word.
            isMe ? null : member.relationship_label,
            member.sex,
            // Deceased: a lifespan line ("1941–2025") instead of a running age.
            member.is_deceased ? lifespan(member) : member.birth_year && `b. ${member.birth_year}`,
            !member.is_deceased && age ? `${formatAge(age)} yrs` : null,
            // A relative with no birth recorded: say so rather than leave a gap. Your
            // own row keeps the "add your date of birth" nudge below.
            !member.is_deceased && !isMe && !member.birth_date && member.birth_year == null
              ? "Age unknown"
              : null,
          ]
            .filter(Boolean)
            .join(" · ") || "No details yet — add your date of birth and sex below"}
        </p>
      </div>
    </div>
  );
}

function recordDetailLine(record: MedicalRecord): string | null {
  const d = record.details ?? {};
  const parts: string[] = [];
  if (record.record_type === "medication") {
    const dose = [d.dose, d.dose_unit].filter(Boolean).join(" ");
    if (dose) parts.push(dose);
    if (d.frequency) parts.push(d.frequency);
    if (d.route) parts.push(d.route);
    const intake = intakeTimingLabel(d.intake_timing);
    if (intake) parts.push(intake);
  } else if (record.record_type === "allergy" || record.record_type === "intolerance") {
    if (d.severity) parts.push(d.severity);
    if (d.reaction) parts.push(d.reaction);
  } else if (record.record_type === "incident") {
    if (d.injury) parts.push(d.injury);
    if (d.er_visit === "true") parts.push("A&E / ER visit");
  }
  return parts.length ? parts.join(" · ") : null;
}

/** The "when" descriptor for the problem-list meta line: an open record reads "since <start>",
 *  a closed one the canonical range; a year stays a year and an undated one says so. */
function recordWhen(record: MedicalRecord): string {
  if (record.ended_on) return recordDateRangeLabel(record);
  const start = recordDateLabel(record);
  return recordDateGroup(record).kind === "unknown" ? start : `since ${start}`;
}

/** A problem-list row: status dot + title + status/since/prescriber meta + code + a trailing
 *  status pill from `recordStatus` (never a generic "Active" for a note/procedure) + hereditary badge. */
function RecordRow({ record, onOpen }: { record: MedicalRecord; onOpen: (r: MedicalRecord) => void }) {
  useFormatPreferences();
  const detail = recordDetailLine(record);
  const coded = codedTermLabel(record.code_system, record.code, record.code_display);
  const status = recordStatus(record, today());
  const resolved = status === "Resolved" || status === "Ended";
  const type = recordTypeLabel(record.record_type);
  // A procedure's status is its type: say it once.
  const meta = [status, recordWhen(record), record.details?.prescriber, type === status ? null : type]
    .filter(Boolean)
    .join(" · ");
  // Hereditary stands out (clay); a resolved/ended record is muted; an active one is sage.
  const tone: Tone = record.is_hereditary ? "clay" : resolved ? "muted" : "sage";
  return (
    <button
      type="button"
      onClick={() => onOpen(record)}
      className="flex w-full items-start gap-3 py-2.5 text-left transition-colors hover:opacity-80"
    >
      <Dot tone={tone} className="mt-1.5" />
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-semibold">{record.title}</p>
        {detail && <p className="truncate text-[12px] font-medium text-foreground/80">{detail}</p>}
        <p className="text-[12px] font-medium text-muted-foreground">{meta}</p>
        {coded && (
          <p className="mt-0.5 flex items-center gap-1 text-[11px] text-muted-foreground">
            <Tag className="size-3 shrink-0" aria-hidden />
            <span className="truncate">{coded}</span>
          </p>
        )}
      </div>
      <div className="flex shrink-0 flex-col items-end gap-1">
        {resolved ? (
          <Badge className="border-transparent bg-muted text-muted-foreground">{status}</Badge>
        ) : (
          <Badge variant={record.record_type === "condition" || record.record_type === "medication" ? "success" : "outline"}>
            {status}
          </Badge>
        )}
        {record.is_hereditary && <Badge variant="warning">Hereditary</Badge>}
      </div>
    </button>
  );
}

/** Fold ≥3 records that share a title into one expandable row so a course of
 *  repeated visits (physio, therapy, dialysis) doesn't push the interesting rows
 *  off the page. Preserves order: the group takes the position of its first
 *  member. Case-insensitive on title. */
type RecordItem = { kind: "one"; record: MedicalRecord } | { kind: "group"; title: string; records: MedicalRecord[] };
function groupRepeatedRecords(records: MedicalRecord[]): RecordItem[] {
  const byTitle = new Map<string, MedicalRecord[]>();
  for (const r of records) {
    const key = (r.title ?? "").trim().toLowerCase();
    if (!key) continue;
    if (!byTitle.has(key)) byTitle.set(key, []);
    byTitle.get(key)!.push(r);
  }
  const grouped = new Set<string>();
  const out: RecordItem[] = [];
  for (const r of records) {
    const key = (r.title ?? "").trim().toLowerCase();
    const bucket = byTitle.get(key);
    if (bucket && bucket.length >= 3) {
      if (grouped.has(key)) continue;
      grouped.add(key);
      out.push({ kind: "group", title: r.title, records: bucket });
    } else {
      out.push({ kind: "one", record: r });
    }
  }
  return out;
}

function RepeatedRecordGroup({
  title,
  records,
  onOpen,
}: {
  title: string;
  records: MedicalRecord[];
  onOpen: (r: MedicalRecord) => void;
}) {
  useFormatPreferences();
  const [open, setOpen] = useState(false);
  const earliest = records
    .filter((r) => recordDateGroup(r).kind === "day")
    .map((r) => r.occurred_on as string)
    .sort()[0];
  const anyActive = records.some((r) => !r.ended_on);
  const type = recordTypeLabel(records[0].record_type);
  const meta = [`${records.length} entries`, earliest ? `since ${formatDate(earliest)}` : null, type]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className="py-1">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-start gap-3 py-1.5 text-left transition-colors hover:opacity-80"
        aria-expanded={open}
      >
        <Dot tone={anyActive ? "sage" : "muted"} className="mt-1.5" />
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-semibold">{title}</p>
          <p className="text-[12px] font-medium text-muted-foreground">{meta}</p>
        </div>
        <span className="shrink-0 text-[11px] font-medium text-muted-foreground">
          {open ? "Hide" : "Show all"}
        </span>
      </button>
      {open && (
        <div className="ml-6 border-l border-border pl-3">
          <DividedList>
            {records.map((r) => (
              <RecordRow key={r.id} record={r} onOpen={onOpen} />
            ))}
          </DividedList>
        </div>
      )}
    </div>
  );
}

/** Legacy anchor ids kept working: `#person-lab-results` still lands on (and opens) Labs. */
const SECTION_ALIASES: Record<string, string> = { "person-lab-results": "labs" };

/**
 * An always-visible profile section. The DOM id is the sticky nav's anchor target; the
 * aria-label names the region so a screen reader can jump between sections too.
 *
 * `empty:hidden` matters here: several cards render nothing for a person who doesn't track
 * that domain (Glucose, Genetics, Treatments, Cycle), and an empty grid item would still take
 * a row and its `gap-4` — a phantom gap between two collapsed rows.
 */
function ProfileSection({
  id,
  title,
  className,
  children,
}: {
  id: string;
  title: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section id={id} aria-label={title} className={cn("scroll-mt-32 empty:hidden", className)}>
      {children}
    </section>
  );
}

/**
 * A profile section using the shared `Disclosure`. Summary sections start open; the others
 * start collapsed. The section keeps its DOM id, and each navigation to it opens it again.
 *
 * The child card brings its own padding and card frame, so that frame is neutralised here and
 * the Disclosure supplies the single card surface (a card inside a card would double the
 * border). Radix's Collapsible gives the trigger `aria-expanded`/`aria-controls` for free.
 */
function CollapsedSection({
  id,
  title,
  summary,
  anchored,
  defaultOpen = false,
  className,
  children,
}: {
  id: string;
  title: string;
  summary?: ReactNode;
  anchored: number | boolean;
  defaultOpen?: boolean;
  className?: string;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(!!anchored || defaultOpen);
  useEffect(() => {
    if (anchored) setOpen(true);
  }, [anchored]);
  return (
    <section id={id} aria-label={title} className={cn("scroll-mt-32", className)}>
      <Disclosure
        open={open}
        onOpenChange={setOpen}
        label={
          <span className="flex flex-1 flex-wrap items-baseline gap-x-2 gap-y-0.5 text-left">
            <span className="font-semibold text-foreground">{title}</span>
            {summary ? <span className="text-xs text-muted-foreground">{summary}</span> : null}
          </span>
        }
      >
        <div className="-mx-3 -mb-3 [&>*]:rounded-none [&>*]:border-0 [&>*]:bg-transparent [&>*]:shadow-none">
          {children}
        </div>
      </Disclosure>
    </section>
  );
}

/**
 * Which of `items` actually rendered content, read back from the DOM.
 *
 * A few domain cards render nothing at all for a person who doesn't track that domain
 * (Glucose, Genetics, Treatments, Cycle) and their data arrives asynchronously, so the page
 * can't know up front. Reading presence from the DOM — and re-reading it on mutation — is what
 * keeps the sticky nav from offering a chip that jumps to an empty band, without duplicating
 * every card's query here. Starts optimistic (everything present) and prunes once measured.
 */
function useRenderedSections(items: SectionNavItem[], root: HTMLElement | null): Set<string> {
  const wanted = items.map((it) => it.id).join("|");
  const [present, setPresent] = useState(wanted);
  useEffect(() => {
    if (!root || typeof MutationObserver === "undefined") return;
    const read = () => {
      const next = wanted
        .split("|")
        .filter((id) => id && (document.getElementById(id)?.childElementCount ?? 0) > 0)
        .join("|");
      // Idempotent: an unchanged reading never re-renders, so the observer settles.
      setPresent((prev) => (prev === next ? prev : next));
    };
    read();
    const observer = new MutationObserver(read);
    observer.observe(root, { childList: true, subtree: true });
    return () => observer.disconnect();
  }, [wanted, root]);
  return useMemo(() => new Set(present.split("|").filter(Boolean)), [present]);
}

/** A scan study / uploaded folder shown as one row (not one per slice). */
/** Twins: Android/iOS person delete confirm. */
const DELETE_PERSON_REAUTH = "Deleting a person can't be undone. Enter your password to confirm.";

/**
 * `/people/:memberId`. A relative opened from family history carries
 * `?historySubject=<subject>`: both people are validated against the current family's
 * roster BEFORE the profile mounts, and that contextual view never adopts the relative into the
 * global selection nor registers a header navigator — the header keeps showing the subject
 * (AppShell derives it from this route). An invalid context is unavailable, never a silent
 * ordinary profile.
 */
export function PersonPage() {
  const { memberId } = useParams<{ memberId: string }>();
  const [search] = useSearchParams();
  const { activeUnit } = useUnit();
  const navigate = useNavigate();
  const familyId = activeUnit?.id;
  const hasContext = search.has("historySubject");
  const roster = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId && hasContext,
  });
  if (!hasContext) return <PersonProfile historySubject={null} />;
  if (roster.isError && !roster.data) {
    return (
      <div className="mx-auto max-w-[1040px] space-y-4 py-10">
        <PollReadError message={sectionReadError("this family")} onRetry={() => void roster.refetch()} checking={roster.isFetching} />
      </div>
    );
  }
  if (!roster.data) return <LoadingScreen />;
  const ids = roster.data.map((m) => m.id);
  const selector = rosterSelector(search, "historySubject", ids);
  const subject = selector.state === "valid" ? roster.data.find((m) => m.id === selector.id) : undefined;
  if (!subject || !memberId || !ids.includes(memberId)) {
    return (
      <EmptyState
        title="This family history link isn't available"
        description="The person may have been removed, or belong to another family."
        action={
          <Button variant="outline" onClick={() => navigate("/people")}>
            Back to people
          </Button>
        }
      />
    );
  }
  return <PersonProfile key={`${memberId}:${subject.id}`} historySubject={subject} />;
}

function PersonProfile({ historySubject }: { historySubject: Member | null }) {
  const formatContext = useFormatPreferences();
  const { memberId } = useParams<{ memberId: string }>();
  const contextual = historySubject !== null;
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const flag = useFeatureFlags();
  // Hidden only when known to be off: a failed flag read must not hide a questionnaire's warning.
  const assessmentsSwitchedOff = useOperatorFlagOff("assessments");
  const showAssessments = !assessmentsSwitchedOff && !user?.hidden_features?.includes("assessments");
  // Person deletion + issuing login invites are admin-only server-side (require_family_admin).
  const { canManage, canEdit } = useUnitRole();
  const { soloUsers: soloLogins } = useUnitCapabilities();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { adoptMember, setPageNavigator } = useActiveMember();
  const familyId = activeUnit?.id;
  const [leaveOpen, setLeaveOpen] = useState(false);
  const [actionDialog, setActionDialog] = useState<"upload" | "edit" | "share" | "login" | "grant" | "claim" | null>(null);
  const dialogOpen = useDialogOpen();
  const moreButton = useRef<HTMLButtonElement>(null);
  const uploadButton = useRef<HTMLButtonElement>(null);
  const shareButton = useRef<HTMLButtonElement>(null);
  const restoreMoreFocus = () => requestAnimationFrame(() => moreButton.current?.focus());
  const changeActionDialog = (open: boolean) => {
    if (!open) {
      const target = actionDialog === "upload" ? uploadButton : actionDialog === "share" ? shareButton : moreButton;
      setActionDialog(null);
      requestAnimationFrame(() => target.current?.focus());
    }
  };
  // Shares the ["usage", familyId] cache useUnitCapabilities already populates.
  const usage = useQuery({
    queryKey: ["usage", activeUnit?.id],
    queryFn: () => api.unitUsage(activeUnit!.id),
    enabled: !!activeUnit && !leaveOpen,
  });
  const units: NutritionUnits = usage.data?.nutrition_units ?? "metric";
  const [confirmDelete, setConfirmDelete] = useState(false);
  // Deleting a person needs the caller's re-auth, as leave does.
  const deleteReauth = useReauthForm(familyId, `delete-member:${memberId}:${confirmDelete}`, confirmDelete);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const changeDeleteOpen = (open: boolean) => {
    setConfirmDelete(open);
    if (!open) {
      deleteReauth.reset();
      setDeleteError(null);
      restoreMoreFocus();
    }
  };
  const changeLeaveOpen = (open: boolean) => {
    setLeaveOpen(open);
    if (!open) restoreMoreFocus();
  };
  const [selectedRecord, setSelectedRecord] = useState<MedicalRecord | null>(null);

  // Viewing a person IS selecting them: reflect the person in the URL up into the global
  // header switcher, so a link into a profile (e.g. from Data quality) keeps the switcher in
  // sync instead of showing a different person.
  // Not in a family-history context: inspecting a relative there leaves the subject selected.
  useEffect(() => {
    if (memberId && !contextual) adoptMember(memberId);
  }, [memberId, adoptMember, contextual]);

  // And the reverse: while on a profile, picking someone in the header navigates to *their*
  // profile — so the switcher stays a live control here too.
  const gotoPerson = useCallback((id: string) => navigate(`/people/${id}`), [navigate]);
  useEffect(() => {
    if (contextual) return;
    setPageNavigator(gotoPerson);
    return () => setPageNavigator(null);
  }, [gotoPerson, setPageNavigator, contextual]);

  const member = useQuery({
    queryKey: ["member", familyId, memberId],
    queryFn: () => api.getMember(familyId!, memberId!),
    // Held while a dialog is open: a live refresh could close it over typed input or a link that
    // is shown only once, or find the person gone before their own removal has answered.
    enabled: ({ state }) => !!familyId && !!memberId && !leaveOpen
      && (state.data === undefined || !dialogOpen),
  });
  // A read already under way when the dialog opened would do the same: read again once it closes.
  // (The claim dialog reads the person itself.)
  const holdMember = dialogOpen && member.data !== undefined && actionDialog !== "claim";
  useEffect(() => {
    if (!holdMember) return;
    const queryKey = ["member", familyId, memberId];
    if (!qc.isFetching({ queryKey })) return;
    void qc.cancelQueries({ queryKey }).then(() => qc.invalidateQueries({ queryKey, refetchType: "none" }));
  }, [holdMember, qc, familyId, memberId]);
  const records = useFeatureQuery([], {
    ...personRecordsQuery(familyId!, memberId!), select: recordRows,
    enabled: !!familyId && !!memberId,
  });
  // The same read: whether its rows are all there.
  const recordsWhole = useFeatureQuery([], {
    ...personRecordsQuery(familyId!, memberId!), select: (read) => !read.privateLeftOut,
    enabled: !!familyId && !!memberId,
  });
  // Allergy/intolerance records have a canonical card on this page. Legacy MedicalRecord
  // medication/lab_result rows remain in the history feed because they are distinct from
  // dedicated regimen/panel entities and must stay reachable without inferred merging.
  const generalRecords = useMemo(
    () =>
      (records.data ?? []).filter(
        (r) =>
          !["allergy", "intolerance"].includes(r.record_type),
      ),
    [records.data],
  );
  // "No records yet." is a claim about the person, so it is said only from a read that landed:
  // `?? []` typeset a failed or still-pending read as an empty problem list.
  const recordsRead = readState(records);
  const scanSeen = useRef<{ at: number | null }>({ at: null });
  const documents = useFeatureQuery(["documents"], {
    queryKey: ["documents", familyId, memberId, { ungrouped: true }],
    queryFn: ({ signal }) => api.listDocuments(familyId!, { member_id: memberId!, ungrouped: true }, signal),
    enabled: !!familyId && !!memberId,
    // Poll while a file is still being virus-checked (5 s, backing off; see lib/fileScan.ts).
    refetchInterval: (q) => scanRefetchInterval(q.state.data, scanSeen.current),
  });
  const collections = useFeatureQuery(["documents"], {
    queryKey: ["collections", familyId, memberId],
    queryFn: ({ signal }) => api.listCollections(familyId!, { member_id: memberId! }, signal),
    enabled: !!familyId && !!memberId,
  });
  // Hereditary conditions relatives shared *about* this person (record lives in a
  // connected unit, so it isn't in this person's local records).
  const familyHistory = useFeatureQuery(["family_history"], {
    queryKey: ["family-history", familyId],
    queryFn: ({ signal }) => api.familyHistory(familyId!, undefined, signal),
    enabled: !!familyId,
  });
  // Hereditary conditions in this person's blood relatives — their inherited risk.
  const hereditaryRisk = useFeatureQuery(["family_history"], {
    queryKey: ["hereditary-risk", familyId, memberId],
    queryFn: ({ signal }) => api.hereditaryRisk(familyId!, memberId!, signal),
    enabled: !!familyId && !!memberId,
  });

  const del = useMutation({
    mutationFn: async () => api.deleteMember(familyId!, memberId!, await deleteReauth.body()),
    onMutate: () => setDeleteError(null),
    onSuccess: () => {
      deleteReauth.reset();
      qc.setQueryData<Member[]>(["members", familyId], (members) => members?.filter((m) => m.id !== memberId));
      qc.invalidateQueries({ queryKey: ["members", familyId] });
      // Removing a person also changes the single + merged trees and relatives' inherited risk.
      qc.invalidateQueries({ queryKey: ["tree", familyId] });
      qc.invalidateQueries({ queryKey: ["connected-tree", familyId] });
      qc.invalidateQueries({ queryKey: ["hereditary-risk", familyId] });
      toast.success(ERASURE_COPY.deleting);
      navigate("/people");
    },
    onError: (err) => {
      const message = deleteReauth.message(err);
      if (message) setDeleteError(message);
      else toast.error(err instanceof ApiError ? personDepartureMessage((err.detail as { code?: string } | undefined)?.code, err.message) : "Could not remove.");
    },
  });

  const removePhoto = useMutation({
    mutationFn: () => api.deleteMemberPhoto(familyId!, memberId!),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["member", familyId, memberId] });
      qc.invalidateQueries({ queryKey: ["members", familyId] });
      qc.invalidateQueries({ queryKey: ["member-photo", familyId, memberId] });
      toast.success("Photo removed");
    },
    onError: () => toast.error("Could not remove photo."),
  });

  // This person's hereditary conditions: their own flagged records + what connected
  // relatives shared about them (those records live in the other unit). Declared
  // before any early return so hook order stays stable across renders.
  const hereditaryItems: HereditaryItem[] = useMemo(() => {
    const own = (records.data ?? [])
      .filter((r) => r.is_hereditary)
      .map<HereditaryItem>((r) => ({
        key: `rec:${r.id}`,
        title: r.title,
        pattern: r.inheritance_pattern,
        body: r.body,
        date: r.occurred_on,
        dateApproximate: r.occurred_on_approximate === true,
        datePrecision: r.date_precision,
        dateYear: r.occurred_year,
        onsetAgeYears: r.onset_age_years,
        onsetAgePrecision: r.onset_age_precision,
        source: "Recorded here",
      }));
    // Never dated by when it was shared — an undated one says "Date unknown" in its source.
    const shared = memberId ? sharedConditionItems(familyHistory.data?.entries ?? [], memberId) : [];
    return [...own, ...shared];
  }, [records.data, familyHistory.data, memberId]);

  // Conditions in this person's blood relatives — the relative + their relation, the
  // inheritance pattern, and the date. The relative's profile is openable.
  const riskItems: HereditaryItem[] = useMemo(
    () =>
      (hereditaryRisk.data ?? []).map<HereditaryItem>((r, i) => ({
        key: `risk:${r.relative_id}:${i}`,
        title: r.title,
        relativeName: r.relation
          ? `${r.relation} · ${r.relative_name ?? "Relative"}`
          : (r.relative_name ?? "Relative"),
        degree: r.degree,
        pattern: r.inheritance_pattern,
        date: r.occurred_on,
        dateApproximate: r.occurred_on_approximate === true,
        datePrecision: r.date_precision,
        dateYear: r.occurred_year,
        onsetAgeYears: r.onset_age_years,
        onsetAgePrecision: r.onset_age_precision,
        href: `/people/${r.relative_id}`,
      })),
    [hereditaryRisk.data],
  );
  // Both hereditary sections appear only when they have something to show — so a FAILED read of
  // either vanished them without a word, dropping inherited-risk information silently.
  // A failed read keeps its section and says what is missing.
  const riskRead = readState(hereditaryRisk);
  const sharedAboutRead = readState(familyHistory);

  // The sticky in-page nav. Candidates are listed in DOM order and gated by exactly the same
  // conditions as the JSX below (`linked`, feature flags, age ≥ 65, hereditary-data presence);
  // `useRenderedSections` then drops any whose card turned out to render nothing, so a chip
  // never jumps to an empty band. A "linked" person keeps almost no local data, so their nav is
  // just Relationships.
  const candidateItems: SectionNavItem[] = useMemo(() => {
    const p = member.data;
    if (!p) return [];
    const items: SectionNavItem[] = [];
    if (p.linked_unit_name) return [{ id: "relationships", label: "Relationships" }];
    items.push({ id: "timeline", label: "Timeline" });
    if (flag("family_history") && (hereditaryItems.length > 0 || sharedAboutRead.state === "unavailable"))
      items.push({ id: "hereditary", label: "Hereditary" });
    if (flag("family_history") && (riskItems.length > 0 || riskRead.state !== "known"))
      items.push({ id: "hereditary-risk", label: "Hereditary risk" });
    items.push({ id: "records", label: "Records" });
    items.push({ id: "allergies", label: "Allergies" });
    if (flag("condition_hubs")) items.push({ id: "hubs", label: "Hubs" });
    items.push({ id: "social-history", label: "Social history" });
    items.push({ id: "emergency", label: "Emergency" });
    items.push({ id: "intake", label: "Intake" });
    if (!p.is_deceased && (ageInYears(p, today())?.years ?? 0) >= 65)
      items.push({ id: "caregiver", label: "Caregiver" });
    if (flag("documents")) items.push({ id: "documents", label: "Documents" });
    items.push({ id: "measurements", label: "Measurements" });
    items.push({ id: "glucose", label: "Glucose" });
    if (flag("labs")) items.push({ id: "labs", label: "Labs" });
    if (flag("genetics")) items.push({ id: "genetics", label: "Genetics" });
    items.push({ id: "medications", label: "Medications" });
    items.push({ id: "supplements", label: "Supplements" });
    items.push({ id: "doses", label: "Doses" });
    if (flag("treatments")) items.push({ id: "treatments", label: "Treatment cycles" });
    if (showAssessments) items.push({ id: "assessments", label: "Assessments" });
    items.push({ id: "sleep", label: "Sleep" });
    items.push({ id: "cycle", label: "Cycle" });
    items.push({ id: "nutrition", label: "Nutrition" });
    items.push({ id: "nutrients", label: "Nutrients" });
    items.push({ id: "exercise", label: "Exercise" });
    items.push({ id: "relationships", label: "Relationships" });
    return items;
  }, [
    member.data,
    flag,
    hereditaryItems.length,
    riskItems.length,
    riskRead.state,
    sharedAboutRead.state,
  ]);

  const [pageEl, setPageEl] = useState<HTMLDivElement | null>(null);
  const rendered = useRenderedSections(candidateItems, pageEl);
  const navItems = useMemo(
    () => candidateItems.filter((it) => rendered.has(it.id)),
    [candidateItems, rendered],
  );

  // Navigation revisions open only the target section; the others keep their toggle state.
  const [anchored, setAnchored] = useState<Record<string, number>>(() => {
    const hash = typeof window === "undefined" ? "" : window.location.hash.slice(1);
    return hash ? { [SECTION_ALIASES[hash] ?? hash]: 1 } : {};
  });
  const openSection = useCallback((id: string) => {
    const target = SECTION_ALIASES[id] ?? id;
    setAnchored((prev) => ({ ...prev, [target]: (prev[target] ?? 0) + 1 }));
  }, []);
  // Back/forward and links from elsewhere in the app change the hash without remounting us.
  useEffect(() => {
    const onHash = () => {
      const hash = window.location.hash.slice(1);
      if (hash) openSection(hash);
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, [openSection]);
  const isAnchored = (id: string) => anchored[id] ?? 0;

  // Only the server saying so may call a person "not found" (gone, another unit's, or a
  // mangled link). A read that never reached it — offline, timed out, a proxy's 502 — said the
  // same thing, over a person who is still there; a cached profile whose refetch merely failed
  // stays `known` and keeps rendering. But the server's answer outranks the cache: react-query
  // keeps the old data beside a 404, so a person removed (or moved out) elsewhere kept their full
  // profile here, with Edit / Upload / Log dose that could only fail.
  const serverSaidNo =
    member.isError &&
    member.error instanceof ApiError &&
    [403, 404, 422].includes(member.error.status);
  if (serverSaidNo) {
    return (
      <EmptyState
        title="Person not found"
        description="They may have been removed, or belong to another family."
        action={
          <Button variant="outline" onClick={() => navigate("/people")}>
            Back to people
          </Button>
        }
      />
    );
  }
  const person = readState(member);
  if (!activeUnit || person.state === "pending") return <LoadingScreen />;
  if (person.state === "unavailable") {
    return (
      <div className="mx-auto max-w-[1040px] space-y-4 py-10">
        <PollReadError
          message={sectionReadError("this person")}
          onRetry={() => void member.refetch()}
          checking={false}
        />
        <Button variant="outline" onClick={() => navigate("/people")}>
          Back to people
        </Button>
      </div>
    );
  }

  const m = person.value;
  const isMe = !!user && m.user_id === user.id;
  // A "shared in" person: identity-linked to a connected account. Their real health
  // data lives in their own account; here we only track how they relate to us and
  // any hereditary info shared across the connection.
  const linked = !!m.linked_unit_name;
  // Only the subject's actual login may move their person, including a non-root person.
  const canMoveOut = !linked && isMe;
  const canClaim = !linked && !m.user_id && canEdit && user?.email_status === "verified";
  // Graduation: the same destination for a MANAGED person (no login of their own) — we can't
  // move them out ourselves (there's no account to move), so we invite them to make one and
  // take their record with them. Owner/admin only, matching the server's invitation guard.
  // Deliberately NOT hidden on a 1-login unit (unlike "give login access"): the new login
  // lands in THEIR family, so this unit's user seat isn't consumed.
  const canGraduate = !linked && !m.user_id && canManage;

  // Collapsed-section summary lines are static descriptors of what's inside, except where this
  // page already holds the data — Documents counts come straight from the queries above.
  // "Nothing uploaded yet" is only said once BOTH reads landed; `?? 0` said it over a failure.
  const docReads = allKnown(readState(documents), readState(collections));
  const docCount = documents.data?.length ?? 0;
  const studyCount = collections.data?.length ?? 0;
  const documentsSummary =
    docReads.state === "pending"
      ? "Checking…"
      : docReads.state === "unavailable"
        ? "Didn't load — open to try again"
        : docCount + studyCount === 0
          ? "Nothing uploaded yet"
          : [
              docCount ? `${docCount} file${docCount === 1 ? "" : "s"}` : null,
              studyCount ? `${studyCount} scan stud${studyCount === 1 ? "y" : "ies"}` : null,
            ]
              .filter(Boolean)
              .join(" · ");
  const retryDocuments = () => {
    if (documents.isError) void documents.refetch();
    if (collections.isError) void collections.refetch();
  };

  return (
    <div ref={setPageEl} className="mx-auto max-w-[1040px]">
      {historySubject ? (
        <Link
          to={familyHistoryReturnPath(historySubject.id)}
          className="mb-4 inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="size-4" /> {familyHistoryBackLabel(historySubject.display_name)}
        </Link>
      ) : (
        <Link
          to="/people"
          className="mb-4 inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="size-4" /> People
        </Link>
      )}

      {/* Name and actions share one row. The name block keeps at least 24rem (`basis-96`): when
          the row can't spare that (phones, long names) the actions wrap under it rather than
          squeezing it — an older six-button row wrapped the meta line letter by letter. */}
      <div className="mb-6 flex flex-wrap items-center justify-between gap-x-4 gap-y-3">
        <PersonHeader familyId={activeUnit.id} member={m} isMe={isMe} />
        {/* Three primary actions + ONE "More" menu, all the same outline/sm button. Below the `sm`
            breakpoint the labels drop their trailing words visually (`PhoneShortLabel`; the accessible
            names stay "Add record" / "Upload document" / "Share with a doctor"); `max-w-full` lets the
            group wrap instead of running off the screen. "Share with a doctor" is the one
            doctor-sharing entry here (no duplicate in More). */}
        <div data-testid="person-actions" className="flex max-w-full shrink-0 flex-wrap items-center gap-2">
          <WriteGate>
            {!linked && (
              <>
                <AddRecordDialog familyId={activeUnit.id} member={m} />
                <Button ref={uploadButton} variant="outline" size="sm" onClick={() => setActionDialog("upload")}>
                  <Upload /> <PhoneShortLabel short="Upload" rest="document" />
                </Button>
                {flag("reports") && (
                  <Button ref={shareButton} data-testid="doctor.entry" variant="outline" size="sm" onClick={() => setActionDialog("share")}>
                    <Stethoscope /> <PhoneShortLabel short="Share" rest="with a doctor" />
                  </Button>
                )}
              </>
            )}
          </WriteGate>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              {/* Icon-only on a phone so the three actions keep one row; the name stays "More". */}
              <Button ref={moreButton} variant="outline" size="sm">
                <MoreHorizontal /> <span className="sr-only sm:not-sr-only">More</span>
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              {flag("assistant") && (
                <DropdownMenuItem onSelect={() => navigate(`/assistant?member=${m.id}&ask=${encodeURIComponent("Give me a health summary")}`)}>
                  <Bot /> Ask assistant
                </DropdownMenuItem>
              )}
              {!linked && (
                <DropdownMenuItem onSelect={() => navigate(`/emergency/${m.id}`)}>
                  <Siren /> Emergency card
                </DropdownMenuItem>
              )}
              <WriteGate>
                <DropdownMenuSeparator />
                <DropdownMenuItem onSelect={() => setActionDialog("edit")}><Pencil /> Edit details</DropdownMenuItem>
                {!linked && (
                  <>
                    {canManage && !m.user_id && !soloLogins && (
                      <DropdownMenuItem onSelect={() => setActionDialog("login")}><UserCog /> Give login access</DropdownMenuItem>
                    )}
                    {canManage && !m.user_id && <DropdownMenuItem onSelect={() => setActionDialog("grant")}>Allow a login to claim this person</DropdownMenuItem>}
                    {canClaim && <DropdownMenuItem onSelect={() => setActionDialog("claim")}>Link my login</DropdownMenuItem>}
                    {m.has_photo && (
                      <DropdownMenuItem disabled={removePhoto.isPending} onSelect={() => removePhoto.mutate()}><ImageOff /> Remove photo</DropdownMenuItem>
                    )}
                  </>
                )}
                {canManage && !m.is_self && !m.user_id && (
                  <DropdownMenuItem className="text-destructive" onSelect={() => setConfirmDelete(true)}><Trash2 /> Remove person</DropdownMenuItem>
                )}
              </WriteGate>
              {isMe && !linked && (usage.data?.users_used ?? 0) > 1 && (
                <>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem onSelect={() => setLeaveOpen(true)}>Leave family…</DropdownMenuItem>
                </>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>

      <WriteGate>
        <EditDetailsDialog familyId={activeUnit.id} member={m} open={actionDialog === "edit"} onOpenChange={changeActionDialog} />
        {(!linked || actionDialog === "claim") && (
          <>
            {canManage && !m.user_id && <ClaimGrantDialog familyId={activeUnit.id} memberId={m.id} open={actionDialog === "grant"} onOpenChange={changeActionDialog} />}
            {/* Reads the person itself, so it stays until it closes: a refresh can show the new login before the claim is answered. */}
            {(canClaim || actionDialog === "claim") && <ClaimSelfDialog familyId={activeUnit.id} memberId={m.id} open={actionDialog === "claim"} onOpenChange={changeActionDialog} />}
            <UploadDocumentDialog familyId={activeUnit.id} members={[m]} open={actionDialog === "upload"} onOpenChange={changeActionDialog} />
            {flag("reports") && (
              <ReportShareDialog familyId={activeUnit.id} member={m} open={actionDialog === "share"} onOpenChange={changeActionDialog} />
            )}
            {canManage && !m.user_id && !soloLogins && (
              <GiveLoginAccessDialog familyId={activeUnit.id} member={m} open={actionDialog === "login"} onOpenChange={changeActionDialog} />
            )}
          </>
        )}
      </WriteGate>
      {isMe && !linked && (usage.data?.users_used ?? 0) > 1 && (
        <LeaveFamilyDialog familyId={activeUnit.id} familyName={activeUnit.name} open={leaveOpen}
          onOpenChange={changeLeaveOpen} onLeft={() => navigate("/people")} />
      )}

      {linked ? (
        <ConfirmDialog
          open={confirmDelete}
          onOpenChange={changeDeleteOpen}
          title={`${m.display_name} is shared from a connected account`}
          description={`${m.display_name} is linked from ${m.linked_unit_name}. To remove them, unlink the two accounts on the Connections page — they can't be deleted from here.`}
          confirmLabel="Go to Connections"
          cancelLabel="Close"
          onConfirm={() => {
            setConfirmDelete(false);
            navigate("/connections");
          }}
        />
      ) : (
        <ConfirmDialog
          open={confirmDelete}
          onOpenChange={changeDeleteOpen}
          destructive
          title={`Remove ${m.display_name}?`}
          description="This permanently removes this person and everything recorded for them — records, measurements, documents, and relationships. This can't be undone."
          confirmLabel="Remove person"
          loading={del.isPending}
          confirmDisabled={!deleteReauth.complete}
          onConfirm={() => { if (deleteReauth.complete) del.mutate(); }}
        >
          <div className="space-y-4">
            <p className="text-sm text-muted-foreground">{DELETE_PERSON_REAUTH}</p>
            <ReauthFields id="delete-member" form={deleteReauth} disabled={del.isPending} />
            {deleteError && <FormError message={deleteError} />}
          </div>
        </ConfirmDialog>
      )}

      <RecordDetailDialog
        familyId={activeUnit.id}
        record={selectedRecord}
        onOpenChange={(o) => !o && setSelectedRecord(null)}
      />

      {/* In-page anchor nav — sticks under the AppShell header. Every section stays mounted;
          a chip (or a `#labs` deep-link) both scrolls to its section AND expands it when it's
          one of the collapsed ones, so nothing on this page is ever unreachable. */}
      <StickySectionNav items={navItems} onNavigate={openSection} />

      {linked && (
        <Card className="mb-6 border-primary/30 bg-primary/5">
          <CardContent className="flex items-start gap-3 p-4">
            <Link2 className="mt-0.5 size-5 shrink-0 text-primary" />
            <div>
              <p className="text-sm font-medium">Shared from {m.linked_unit_name}</p>
              <p className="mt-0.5 text-sm text-muted-foreground">
                Health details for {m.display_name} are managed in their own account. Here you only
                track how they relate to you and any hereditary information shared across the
                connection.
              </p>
            </div>
          </CardContent>
        </Card>
      )}

      {!linked && (
        <ProfileSection id="timeline" title="Timeline" className="mb-6">
          <PersonTimeline
            familyId={activeUnit.id}
            memberId={m.id}
            memberName={m.display_name}
            horizontal
          />
        </ProfileSection>
      )}

      {flag("family_history") && (hereditaryItems.length > 0 || sharedAboutRead.state === "unavailable") && (
        <ProfileSection id="hereditary" title="Hereditary conditions">
          <SectionCard className="mb-6" label="Hereditary conditions">
            {sharedAboutRead.state === "unavailable" && (
              // Above what did load (this person's own flagged records), never "None recorded."
              <div className={hereditaryItems.length > 0 ? "mb-4" : undefined}>
                <PollReadError
                  message={sectionReadError("this person's shared hereditary conditions")}
                  onRetry={() => void familyHistory.refetch()}
                  checking={false}
                />
              </div>
            )}
            {hereditaryItems.length > 0 && (
              <HereditaryConditions items={hereditaryItems} emptyText="None recorded." />
            )}
          </SectionCard>
        </ProfileSection>
      )}

      {flag("family_history") && (riskItems.length > 0 || riskRead.state !== "known") && (
        <ProfileSection id="hereditary-risk" title="Hereditary risk">
          <SectionCard className="mb-6" label="Hereditary risk">
            <p className="mb-3 text-sm text-muted-foreground">
              Conditions recorded in {m.display_name}'s blood relatives.
            </p>
            {riskRead.state === "pending" ? (
              <p className="py-2 text-sm text-muted-foreground">Loading…</p>
            ) : riskRead.state === "unavailable" ? (
              <PollReadError
                message={sectionReadError("this person's hereditary risk")}
                onRetry={() => void hereditaryRisk.refetch()}
                checking={false}
              />
            ) : (
              <HereditaryConditions
                items={riskItems}
                emptyText="No hereditary conditions recorded in blood relatives."
              />
            )}
          </SectionCard>
        </ProfileSection>
      )}

      {/* The summary sections start open and can be collapsed like every other section. */}
      {/* grid-cols-[minmax(0,1fr)] below lg: a row's truncated subtitle must not size the single
          column wider than a phone. */}
      <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-2">
        {!linked && (
          <>
            <CollapsedSection id="records" title="Records" defaultOpen anchored={isAnchored("records")}>
              <SectionCard>
                {recordsRead.state === "pending" ? (
                  <p className="py-4 text-center text-sm text-muted-foreground">
                    Checking this person&apos;s records…
                  </p>
                ) : recordsRead.state === "unavailable" ? (
                  <PollReadError
                    message={sectionReadError("this person's records")}
                    onRetry={() => void records.refetch()}
                    checking={false}
                  />
                ) : generalRecords.length > 0 ? (
                  <DividedList>
                    {groupRepeatedRecords(generalRecords).map((item) =>
                      item.kind === "group" ? (
                        <RepeatedRecordGroup
                          key={`grp:${item.title.toLowerCase()}`}
                          title={item.title}
                          records={item.records}
                          onOpen={setSelectedRecord}
                        />
                      ) : (
                        <RecordRow key={item.record.id} record={item.record} onOpen={setSelectedRecord} />
                      ),
                    )}
                  </DividedList>
                ) : (
                  <p className="py-4 text-center text-sm text-muted-foreground">
                    No records yet.<WriteGate> Use “Add record”.</WriteGate>
                  </p>
                )}
              </SectionCard>
            </CollapsedSection>

            <CollapsedSection id="allergies" title="Allergies" defaultOpen anchored={isAnchored("allergies")}>
              <AllergiesCard familyId={activeUnit.id} member={m} />
            </CollapsedSection>

            {flag("condition_hubs") && (
              <CollapsedSection
                id="hubs"
                title="Hubs"
                summary="Dashboards for this person's conditions — or ones you build"
                anchored={isAnchored("hubs")}
                className="lg:col-span-2"
              >
                <PersonHubsCard familyId={activeUnit.id} member={m} />
              </CollapsedSection>
            )}


            <CollapsedSection
              id="social-history"
              title="Social history"
              summary="Smoking, alcohol & substance use"
              anchored={isAnchored("social-history")}
              className="lg:col-span-2"
            >
              <SocialHistoryCard familyId={activeUnit.id} member={m} />
            </CollapsedSection>

            <CollapsedSection
              id="emergency"
              title="Emergency"
              summary="Contacts, blood type & the card you can hand a paramedic"
              anchored={isAnchored("emergency")}
              className="lg:col-span-2"
            >
              <EmergencyCard familyId={activeUnit.id} member={m} />
            </CollapsedSection>

            {/* Guided health-history intake: in-app wizard, send-a-link, and review queue. */}
            <CollapsedSection
              id="intake"
              title="Intake"
              summary="Guided health-history questionnaire — fill it in or send a link"
              anchored={isAnchored("intake")}
              className="lg:col-span-2"
            >
              <IntakeCard familyId={activeUnit.id} member={m} />
            </CollapsedSection>

            {/* Geriatric snapshot — suggest-only surfacing for adults 65+ (never for the deceased). */}
            {!m.is_deceased && (ageInYears(m, today())?.years ?? 0) >= 65 && (
              <CollapsedSection
                id="caregiver"
                title="Caregiver"
                summary="Geriatric snapshot for whoever helps out"
                anchored={isAnchored("caregiver")}
                className="lg:col-span-2"
              >
                <CaregiverCard familyId={activeUnit.id} member={m} />
              </CollapsedSection>
            )}

            {flag("documents") && (
            <CollapsedSection
              id="documents"
              title="Documents"
              summary={documentsSummary}
              anchored={isAnchored("documents")}
              className="lg:col-span-2"
            >
              {docReads.state === "pending" ? (
                <p className="py-4 text-center text-sm text-muted-foreground">
                  Checking this person&apos;s documents…
                </p>
              ) : docReads.state === "unavailable" ? (
                // Wrapped: CollapsedSection strips the frame off its direct child (a card's).
                <div className="px-3 pb-3">
                  <PollReadError
                    message={sectionReadError("this person's documents")}
                    onRetry={retryDocuments}
                    checking={false}
                  />
                </div>
              ) : (
                <PersonDocumentsCard
                  familyId={activeUnit.id}
                  member={m}
                  documents={documents.data ?? []}
                  collections={collections.data ?? []}
                  records={records.data ?? []}
                  recordsWhole={recordsWhole.data === true}
                />
              )}
            </CollapsedSection>
            )}

            <CollapsedSection
              id="measurements"
              title="Measurements" defaultOpen anchored={isAnchored("measurements")}
              className="lg:col-span-2 space-y-3"
            >
              <MeasurementSparklines familyId={activeUnit.id} memberId={m.id} />
              <MeasurementsCard familyId={activeUnit.id} member={m} />
            </CollapsedSection>

            {/* Renders only when this person has glucose readings (e.g. from LibreView) — so it
                stays open: for the people who see it at all, it's the headline. */}
            <ProfileSection id="glucose" title="Glucose" className="lg:col-span-2">
              <GlucoseAnalyticsCard familyId={activeUnit.id} member={m} />
            </ProfileSection>

            {/* Kept the legacy `person-lab-results` id as an alias so old deep-links still land —
                it maps to `labs` in SECTION_ALIASES, so it opens the section as well as reaching it. */}
            {flag("labs") && (
            <CollapsedSection
              id="labs"
              title="Labs"
              summary="Test results by panel, with per-analyte trends"
              anchored={isAnchored("labs")}
              className="lg:col-span-2"
            >
              <span id="person-lab-results" aria-hidden />
              {/* Derived from the same bloodwork, so it belongs beside it. Renders nothing
                  unless all nine PhenoAge markers are present and recent. */}
              <BiologicalAgeCard familyId={activeUnit.id} memberId={m.id} />
              <LabResultsCard familyId={activeUnit.id} member={m} />
            </CollapsedSection>
            )}

            {/* Only rendered for a person with recorded variants — open, like the other
                conditional cards. */}
            {flag("genetics") && (
              <ProfileSection id="genetics" title="Genetics" className="lg:col-span-2">
                <GeneticsCard familyId={activeUnit.id} member={m} />
              </ProfileSection>
            )}

            <CollapsedSection id="medications" title="Medications" defaultOpen anchored={isAnchored("medications")} className="lg:col-span-2">
              <SupplementsCard familyId={activeUnit.id} member={m} kind="medication" />
            </CollapsedSection>

            <CollapsedSection
              id="supplements"
              title="Supplements"
              summary="Daily stack, adherence & intake history"
              anchored={isAnchored("supplements")}
              className="lg:col-span-2"
            >
              <SupplementsCard familyId={activeUnit.id} member={m} />
            </CollapsedSection>

            <CollapsedSection
              id="doses"
              title="Doses"
              summary="One-off doses — insulin, painkillers, rescue meds"
              anchored={isAnchored("doses")}
              className="lg:col-span-2"
            >
              <DosesCard familyId={activeUnit.id} member={m} />
            </CollapsedSection>

            {/* Only rendered while a treatment cycle is active, so it stays open. */}
            {flag("treatments") && (
              <ProfileSection id="treatments" title="Treatment cycles" className="lg:col-span-2">
                <TreatmentsCard familyId={activeUnit.id} member={m} />
              </ProfileSection>
            )}

            {/* Open, so a questionnaire's warning is never behind a closed section. */}
            {showAssessments && (
              <CollapsedSection id="assessments" title="Assessments" defaultOpen anchored={isAnchored("assessments")} className="lg:col-span-2">
                <AssessmentsCard familyId={activeUnit.id} member={m} />
              </CollapsedSection>
            )}

            <CollapsedSection
              id="sleep"
              title="Sleep"
              summary="Nightly duration, quality & schedule"
              anchored={isAnchored("sleep")}
              className="lg:col-span-2"
            >
              <SleepCard familyId={activeUnit.id} member={m} />
            </CollapsedSection>

            {/* Only rendered for someone who logs cycles, so it stays open. */}
            <ProfileSection id="cycle" title="Cycle" className="lg:col-span-2">
              <CycleCard familyId={activeUnit.id} member={m} />
            </ProfileSection>

            <CollapsedSection
              id="nutrition"
              title="Nutrition"
              summary="Food diary — calories & macros per day"
              anchored={isAnchored("nutrition")}
              className="lg:col-span-2"
            >
              <NutritionCard familyId={activeUnit.id} member={m} />
            </CollapsedSection>

            <CollapsedSection
              id="nutrients"
              title="Nutrients"
              summary="Intake vs daily reference targets"
              anchored={isAnchored("nutrients")}
              className="lg:col-span-2"
            >
              <NutrientsCard
                familyId={activeUnit.id}
                member={m}
                day={today()}
                zone={formatContext.timezone}
                units={units}
                view="list"
              />
            </CollapsedSection>

            <CollapsedSection
              id="exercise"
              title="Exercise"
              summary="Workouts, volume & active minutes"
              anchored={isAnchored("exercise")}
              className="lg:col-span-2"
            >
              <ExerciseCard familyId={activeUnit.id} member={m} />
            </CollapsedSection>
          </>
        )}

        <CollapsedSection
          id="relationships"
          title="Relationships"
          summary="Parents, children, partners & siblings"
          // A linked person has no other local section, so don't hand them a page that's a
          // single collapsed row — open it.
          anchored={linked || isAnchored("relationships")}
          className="lg:col-span-2"
        >
          <RelationshipsCard familyId={activeUnit.id} member={m} />
        </CollapsedSection>
      </div>

      {canMoveOut && (
        <div className="mt-8 flex flex-wrap items-center justify-between gap-3 border-t pt-6">
          <div className="min-w-0 text-sm text-muted-foreground">
            <p className="font-medium text-foreground">Move to a separate family</p>
            <p className="mt-0.5">
              Split {isMe ? "yourself" : m.display_name} out into a new family with a copy of{" "}
              {isMe ? "your" : "their"} data. {isMe ? "Your" : "Their"} record stays here as managed.
            </p>
          </div>
          <MoveOutDialog familyId={activeUnit.id} member={m} />
        </div>
      )}

      {canGraduate && (
        <div className="mt-8 flex flex-wrap items-center justify-between gap-3 border-t pt-6">
          <div className="min-w-0 text-sm text-muted-foreground">
            <p className="font-medium text-foreground">Hand their record over</p>
            <p className="mt-0.5">
              Invite {m.display_name} to set up their own account and take a copy of their record
              into a family of their own — unlike giving them a login here, they’d hold their
              records themselves.
            </p>
          </div>
          <GraduateDialog familyId={activeUnit.id} member={m} />
        </div>
      )}
    </div>
  );
}
