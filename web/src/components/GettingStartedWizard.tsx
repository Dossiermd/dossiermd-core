import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Check,
  ChevronLeft,
  ChevronRight,
  FileText,
  HeartPulse,
  Stethoscope,
  UserPlus,
  UserRound,
} from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode, useId } from "react";
import { useLocation } from "react-router-dom";
import { toast } from "sonner";
import { BrandMark } from "@dossiermd/shared/brand/BrandMark";
import { AuthHalo } from "@/components/AuthLayout";
import { useRouteFocus } from "@/components/RouteFocus";
import { useSettingsDraftGuard } from "@/components/settings/SettingsDraftGuard";
import { useSignOutConfirm } from "@/components/SignOutConfirm";
import { Button } from "@/components/ui/button";
import { OptionRadioGroup } from "@/components/ui/option-radio-group";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Spinner } from "@/components/ui/feedback";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { useUnitCapabilities } from "@/lib/capabilities";
import { useFeatureFlags, useFeatureFlagState } from "@/lib/featureFlags";
import {
  availableGoals,
  followUpKeys,
  normalizeGoals,
  type FollowUpKey,
  type GoalContext,
  type GoalId,
} from "@/lib/onboardingGoals";
import { type RecapItem } from "@/lib/onboardingRecap";
import { clearResume, takeResume } from "@/lib/onboardingResume";
import { FOLLOW_UP_STEPS } from "@/components/onboarding/followUps";
import { FollowUpHost } from "@/components/onboarding/FollowUpHost";
import { MedicationStep } from "@/components/onboarding/MedicationStep";
import { GoalGate } from "@/components/onboarding/GoalGate";
import { Recap } from "@/components/onboarding/Recap";
import {
  StarterDirtyContext,
  StarterRecapContext,
  StarterSavedContext,
  StarterWriteContext,
  useReportDirty,
} from "@/components/onboarding/contexts";
import { DOCUMENT_TYPES } from "@/lib/documents";
import { isDefiniteUploadRefusal, uploadRefusalCode, useFormWrite } from "@/lib/useFormWrite";
import { CONDITION_EXISTS_MESSAGE, conditionExistsRecordId } from "@/lib/conditionIdentity";
import { FormWriteError } from "@/components/FormWriteError";
import { RECORD_TYPE_LABELS, RecordForm } from "@/components/RecordForm";
import { emptyRecordFormValue, recordCreateBody, recordFormSavable, type RecordFormValue } from "@/lib/records";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { DecimalInput } from "@/components/DecimalInput";
import { birthYearProblem } from "@/lib/lifeDates";
import { parseNumber, today } from "@/lib/utils";
import { measurementDraftError, unusualNote } from "@/lib/measurementBounds";
import { onboardingStatus, useMarkOnboarding, type OnboardingStatus } from "@/lib/onboarding";
import { ownWrite } from "@/lib/realtime";
import { useUnitRole } from "@/lib/roles";
import {
  newMemberRelationship,
  NO_RELATIONSHIP,
  NO_RELATIONSHIP_LABEL,
  RELATION_OPTIONS,
  RELATIONSHIP_PLACEHOLDER,
  relationshipChoiceReady,
  relationshipPreview,
  relationshipRefusal,
  UNSELECTED_RELATIONSHIP,
} from "@/lib/relationships";
import { METRICS, accountDisplayUnit } from "@/lib/schedule";
import { useMeasurementBounds } from "@/lib/useMeasurementBounds";
import type {
  BiologicalSex,
  DocumentType,
  Member,
  MetricType,
  NutritionUnits,
  RecordType,
  UnitUsage,
} from "@/lib/types";
import { uploadRefusal, useUploadLimits } from "@/lib/useUploadLimits";
import { cn } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

export interface StarterStep {
  key: string;
  title: string;
  description: string;
  icon: ReactNode;
  done: boolean;
  /** Where the action button takes the user. */
  to: string;
  cta: string;
}

/**
 * Builds the five starter steps from the cheap dashboard queries. Kept here so the
 * banner (progress) and the wizard (stepped flow) compute the SAME list from the
 * same inputs — one source of truth, no duplication.
 */
export function buildStarterSteps(input: {
  selfHref: string | null;
  selfHasProfileDetail: boolean;
  hasOtherMember: boolean;
  hasRecord: boolean;
  hasMeasurement: boolean;
  hasDocument: boolean;
  /** False on a 1-member-seat unit (solo declutter) — drops the "add a person" step. */
  canAddOthers?: boolean;
  /** False while Medications is switched off: the record step then doesn't offer one. */
  medications?: boolean;
  /** False while Documents is switched off — drops the "upload a document" step. */
  documents?: boolean;
}): StarterStep[] {
  const self = input.selfHref ?? "/people";
  const steps = [
    {
      key: "profile",
      title: "Complete your profile",
      description: "Add a photo, your birth year, or sex so your space feels like yours.",
      icon: <UserRound />,
      done: input.selfHasProfileDetail,
      to: self,
      cta: "Edit my profile",
    },
    {
      key: "member",
      title: "Add a family member",
      description: "Track a partner, child, parent — anyone whose health you follow.",
      icon: <UserPlus />,
      done: input.hasOtherMember,
      to: "/people",
      cta: "Add a person",
    },
    {
      key: "record",
      title: input.medications === false ? "Record a condition or allergy" : "Record a condition, medication or allergy",
      description: "Keep your important health facts in one private place.",
      icon: <Stethoscope />,
      done: input.hasRecord,
      to: self,
      cta: "Add a record",
    },
    {
      key: "measurement",
      title: "Log a measurement",
      description: "Weight, blood pressure, glucose — start a trend you can watch over time.",
      icon: <HeartPulse />,
      done: input.hasMeasurement,
      to: self,
      cta: "Log a reading",
    },
    {
      key: "document",
      title: "Upload a document",
      description: "A letter, lab result, or scan — encrypted before it's stored.",
      icon: <FileText />,
      done: input.hasDocument,
      to: "/documents",
      cta: "Upload a file",
    },
  ];
  return steps.filter((s) => !(s.key === "member" && input.canAddOthers === false)
    && !(s.key === "document" && input.documents === false));
}

export function stepsProgress(steps: StarterStep[]): { done: number; total: number } {
  return { done: steps.filter((s) => s.done).length, total: steps.length };
}

/** Whether anyone in the family has a medication, past ones included. A medication added in the
 *  record step is a real one, not a record, so the step's done check needs both reads. `known` is
 *  true without a read while Medications is switched off. */
function useMedicationProbe(familyId: string | undefined, enabled: boolean) {
  const on = useFeatureFlags()("medications");
  const query = useFeatureQuery(["medications"], {
    queryKey: ["supplements", familyId, "onboarding-probe"],
    queryFn: ({ signal }) => api.listSupplements(familyId!, { kind: "medication", include_inactive: true }, signal),
    enabled,
  });
  return { on, known: !on || query.isSuccess, any: (query.data?.length ?? 0) > 0 };
}

/**
 * Whether a fresh, editable account still needs first-run onboarding, plus the starter
 * checklist. Only fetches when it could still matter (`welcome` unset), so an established
 * account runs ZERO extra queries. Query keys match the dashboard's so they dedupe.
 */
export function useOnboardingState() {
  const { user } = useAuth();
  const { activeUnit } = useUnit();
  const { canEdit } = useUnitRole();
  const { soloMembers: solo } = useUnitCapabilities();
  const familyId = activeUnit?.id;
  const welcome = onboardingStatus(user, "welcome");
  const eligible = canEdit && !!familyId && welcome === undefined;

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: eligible,
  });
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId, "dashboard-probe"],
    queryFn: ({ signal }) => api.listRecords(familyId!, { limit: 1 }, signal),
    enabled: eligible,
  });
  const measurements = useQuery({
    queryKey: ["measurements", familyId, "dashboard-probe"],
    queryFn: () => api.listMeasurements(familyId!, { limit: 1 }),
    enabled: eligible,
  });
  const documents = useFeatureQuery(["documents"], {
    queryKey: ["documents", familyId, { ungrouped: true }],
    queryFn: ({ signal }) => api.listDocuments(familyId!, { ungrouped: true }, signal),
    enabled: eligible,
  });
  const collections = useFeatureQuery(["documents"], {
    queryKey: ["collections", familyId],
    queryFn: ({ signal }) => api.listCollections(familyId!, undefined, signal),
    enabled: eligible,
  });
  const medications = useMedicationProbe(familyId, eligible);
  // Switched off, neither documents read ever runs: that is an answer, not a wait. Not knowing yet is a wait.
  const flags = useFeatureFlagState();
  const documentsOn = flags.flag("documents");

  const allLoaded =
    members.isSuccess &&
    records.isSuccess &&
    medications.known &&
    measurements.isSuccess &&
    ((flags.raw !== undefined && !documentsOn) || (documents.isSuccess && collections.isSuccess));
  const self = members.data?.find((m) => m.is_self) ?? null;
  const hasRealActivity =
    (members.data?.length ?? 0) > 1 ||
    (records.data?.length ?? 0) > 0 ||
    medications.any ||
    (measurements.data?.length ?? 0) > 0 ||
    (documents.data?.length ?? 0) + (collections.data?.length ?? 0) > 0;
  const starterSteps = buildStarterSteps({
    selfHref: self ? `/people/${self.id}` : null,
    selfHasProfileDetail: !!(self?.has_photo || self?.birth_year || self?.sex),
    hasOtherMember: (members.data?.length ?? 0) > 1,
    hasRecord: (records.data?.length ?? 0) > 0 || medications.any,
    hasMeasurement: (measurements.data?.length ?? 0) > 0,
    hasDocument: (documents.data?.length ?? 0) + (collections.data?.length ?? 0) > 0,
    canAddOthers: !solo,
    medications: medications.on,
    documents: documentsOn,
  });

  return {
    eligible,
    canEdit,
    welcome,
    allLoaded,
    hasRealActivity,
    starterSteps,
    progress: stepsProgress(starterSteps),
    self,
  };
}

const OnboardingLaunchCtx = createContext<(() => void) | null>(null);

/** Open the getting-started wizard from anywhere (e.g. the dashboard "Getting started" card). */
export function useLaunchGettingStarted(): () => void {
  return useContext(OnboardingLaunchCtx) ?? (() => {});
}

/**
 * First-run flow controller. Mounts the wizard ONCE (so it's landing-page-independent) and
 * auto-opens it the moment a fresh account accepts the "not a medical device" disclaimer — the
 * onboarding flows straight out of that acknowledgement, not tied to the dashboard. Also exposes
 * a launcher so re-entry points (the dashboard card) reopen the same instance. Viewers never see
 * it (write-only CTAs). Wrap the routed content with this (in AppShell, outside the
 * pathname-keyed boundary so it survives navigation).
 */
export function OnboardingProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const st = useOnboardingState();
  const [open, setOpen] = useState(false);
  const autoOpened = useRef(false);
  // A step that left the page (connecting a device) leaves a resume marker; once the connect has
  // finished and we are off the callback page, reopen the wizard on that step (takeResume ignores
  // a stale or foreign marker).
  const { pathname } = useLocation();
  const [resume, setResume] = useState<{ step: string; saved: RecapItem[] } | null>(null);
  const resumeTaken = useRef(false);
  const disclaimerAcked = !!user?.disclaimer_acknowledged_at;
  const unitsChosen = !!user?.unit_system;

  useEffect(() => {
    if (autoOpened.current) return;
    // Gate on the disclaimer being acknowledged: accepting it flips this true, which is what
    // chains onboarding directly out of the "not a medical device" tickbox — on any page.
    // The units are the first thing setup saves, so an account that has them was set up before.
    // TWIN: Android and iOS `GettingStartedCard`.
    if (unitsChosen) return;
    if (!st.eligible || !disclaimerAcked || !st.allLoaded || st.hasRealActivity) return;
    autoOpened.current = true;
    setOpen(true);
  }, [unitsChosen, st.eligible, disclaimerAcked, st.allLoaded, st.hasRealActivity]);

  useEffect(() => {
    if (resumeTaken.current || !user?.id || !st.canEdit || pathname === "/integrations/callback") return;
    resumeTaken.current = true;
    const marker = takeResume(user.id);
    if (!marker) return;
    autoOpened.current = true;
    setResume(marker);
    setOpen(true);
  }, [pathname, user?.id, st.canEdit]);

  return (
    <OnboardingLaunchCtx.Provider value={() => setOpen(true)}>
      {/* Setup stands in for the app: the shell behind it stays mounted (a page's typed input is
          kept) but is neither shown, focusable nor read out. */}
      <div className={open && st.canEdit ? "hidden" : "contents"}>{children}</div>
      {st.canEdit && <GettingStartedWizard open={open} onOpenChange={setOpen} resume={resume} />}
    </OnboardingLaunchCtx.Provider>
  );
}

/**
 * The basics on the first screen (the same settings live in Settings later). The MEASUREMENT units
 * are the one REQUIRED answer of setup: they have no safe default, because a US person's first
 * weight would be taken as kg. They are saved by the footer button; `unit_system` is a synced
 * per-user setting, null until someone has chosen. The food units default to metric, so they stay
 * optional and save at once.
 */
type UnitSystem = "metric" | "imperial";
const UNIT_OPTIONS: { value: UnitSystem; label: string }[] = [
  { value: "metric", label: "Metric (kg, cm, °C)" },
  { value: "imperial", label: "Imperial (lb, in, °F)" },
];

function PreferencesSection({ units, onUnits, saving }: { units: UnitSystem | undefined; onUnits: (u: UnitSystem) => void; saving: boolean }) {
  const nutrition = useFeatureFlags()("nutrition");
  const { activeUnit } = useUnit();
  const qc = useQueryClient();
  const usageKey = ["usage", activeUnit?.id];
  const usage = useQuery({
    queryKey: usageKey,
    queryFn: () => api.unitUsage(activeUnit!.id),
    enabled: !!activeUnit,
  });
  const setUnits = useMutation({
    mutationFn: (nutrition_units: NutritionUnits) =>
      api.updateUnit(activeUnit!.id, { nutrition_units }),
    onMutate: async (nutrition_units) => {
      await qc.cancelQueries({ queryKey: usageKey });
      const prev = qc.getQueryData<UnitUsage>(usageKey);
      qc.setQueryData<UnitUsage>(usageKey, (old) => (old ? { ...old, nutrition_units } : old));
      return { prev };
    },
    onError: (_e, _v, ctx) => {
      if (ctx?.prev) qc.setQueryData(usageKey, ctx.prev);
    },
    onSettled: () => qc.invalidateQueries({ queryKey: usageKey }),
  });
  return (
    <div className="space-y-3">
    <div className="space-y-2 rounded-lg border bg-card p-4">
      <p id="ob-units" className="text-sm font-medium">Measurement units</p>
      <p className="text-xs text-muted-foreground">
        What weight, height and temperature are logged in. You can change this later in Settings.
      </p>
      <OptionRadioGroup labelledBy="ob-units" options={UNIT_OPTIONS} value={units} onChange={onUnits} disabled={saving} className="sm:grid-cols-2" />
    </div>
    {nutrition && <div className="flex items-center justify-between gap-3 rounded-lg border bg-card p-4">
      <div className="min-w-0">
        <p className="text-sm font-medium">Food &amp; nutrition units</p>
        <p className="text-xs text-muted-foreground">
          How serving sizes show in the food diary. You can change this later in Settings.
        </p>
      </div>
      <Select
        className="w-36 shrink-0"
        aria-label="Food units"
        value={usage.data?.nutrition_units ?? "metric"}
        disabled={!usage.data || setUnits.isPending}
        onChange={(e) => setUnits.mutate(e.target.value as NutritionUnits)}
      >
        <option value="metric">Metric (g / ml)</option>
        <option value="imperial">Imperial (oz / fl oz)</option>
      </Select>
    </div>}
    </div>
  );
}

// A tiny curated type set for the onboarding quick-add (the full editor on the Medical history page
// offers the rest: details, end date, notes, privacy). "medication" saves a real medication.
const ONBOARD_RECORD_TYPES: RecordType[] = ["condition", "medication", "allergy", "procedure", "note"];

/** One focused step card: the glyph, title, description, then a "Done" badge once complete, else
 *  the step's **inline** quick-add form — the input lives right inside the wizard (no second modal,
 *  no navigation). Each form saves via the same API the full editors use, then advances. */
function StepBody({
  step,
  familyId,
  self,
  onDone,
  pending = false,
  form,
}: {
  step: StarterStep;
  pending?: boolean;
  form?: ReactNode;
  familyId: string;
  self: Member | undefined;
  onDone: () => void;
}) {
  return (
    <div className="flex flex-col items-center gap-3 rounded-xl border bg-card p-5 text-center">
      <span
        className={cn(
          "flex size-12 items-center justify-center rounded-full [&_svg]:size-6",
          step.done ? "bg-primary text-primary-foreground" : "bg-accent text-primary",
        )}
      >
        {step.done ? <Check /> : step.icon}
      </span>
      <div>
        <h2 className="font-serif text-base font-medium">{step.title}</h2>
        <p className="mt-1 text-sm text-muted-foreground">{step.description}</p>
      </div>
      {step.done && !pending ? (
        <span className="inline-flex items-center gap-1 rounded-full bg-sage-tint px-2.5 py-1 text-xs font-semibold text-sage">
          <Check className="size-3.5" aria-hidden /> Done
        </span>
      ) : !self ? (
        <Spinner className="size-5" />
      ) : (
        form ?? <StepForm step={step} familyId={familyId} self={self} onDone={onDone} />
      )}
    </div>
  );
}

/** A small "Save" button row shared by every inline step form. */
function SaveRow({
  onSave,
  pending,
  disabled,
  label = "Save",
}: {
  onSave: () => void;
  pending: boolean;
  disabled?: boolean;
  label?: string;
}) {
  return (
    <Button className="w-full" onClick={onSave} disabled={pending || disabled}>
      {pending ? <Spinner className="size-4 text-primary-foreground" /> : <Check />} {label}
    </Button>
  );
}


/** The document step's hand-off to the wizard footer. A chosen file is NOT a finished step until it
 *  is uploaded, so the footer's final button must save it: never close the wizard over it.
 *  TWIN: Android OnboardingScreens / iOS Onboarding `OnboardDocumentForm`. */
const StarterDocumentContext = createContext<{
  /** `chosen`: a file is picked (whatever the upload is doing). `enabled`: the upload may start now. */
  setState: (state: { chosen: boolean; enabled: boolean }) => void;
  submit: { current: (() => void) | null };
} | null>(null);

type FormProps = { familyId: string; self: Member; onDone: () => void };
type RetainedFormProps = FormProps & { renderContent?: (form: ReactNode) => ReactNode };

/** The inline form of a follow-up step, looked up in the registry. */
function FollowUpForm({ stepKey, ...props }: FormProps & { stepKey: FollowUpKey }) {
  const Form = FOLLOW_UP_STEPS[stepKey].Form;
  return <Form {...props} />;
}

/** Dispatches to the right inline quick-add form for the step. */
function StepForm({ step, familyId, self, onDone }: FormProps & { step: StarterStep }) {
  switch (step.key) {
    case "profile":
      return <ProfileForm familyId={familyId} self={self} onDone={onDone} />;
    case "measurement":
      return <MeasurementForm familyId={familyId} self={self} onDone={onDone} />;
    case "document":
      return <DocumentForm familyId={familyId} self={self} onDone={onDone} />;
    default:
      return null;
  }
}

function ProfileForm({ familyId, self, onDone }: FormProps) {
  const qc = useQueryClient();
  const [birthYear, setBirthYear] = useState(self.birth_year ? String(self.birth_year) : "");
  const [sex, setSex] = useState<string>(self.sex ?? "");
  const yearProblem = birthYearProblem(birthYear, today());
  // A half-typed year isn't a mistake yet.
  const [yearFocused, setYearFocused] = useState(false);
  const shownYearProblem = yearFocused && birthYear.length < 4 ? null : yearProblem;
  const setDirty = useReportDirty(birthYear !== (self.birth_year ? String(self.birth_year) : "") || sex !== (self.sex ?? ""));
  const addRecap = useContext(StarterRecapContext);
  const save = useMutation({
    mutationFn: () =>
      api.updateMember(familyId, self.id, {
        birth_year: birthYear ? Number(birthYear) : null,
        ...(sex ? { sex: sex as BiologicalSex } : {}),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["members", familyId] });
      addRecap({ kind: "person", id: self.id, label: self.display_name, href: `/people/${self.id}` });
      setDirty(false);
      onDone();
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Couldn't save your profile."),
  });
  return (
    <div className="w-full space-y-3 text-left">
      <div className="grid grid-cols-2 gap-3">
        <Field label="Birth year" htmlFor="ob-by" error={shownYearProblem ?? undefined}>
          <Input
            id="ob-by"
            type="number"
            inputMode="numeric"
            placeholder="1990"
            aria-invalid={!!shownYearProblem || undefined}
            onFocus={() => setYearFocused(true)}
            onBlur={() => setYearFocused(false)}
            value={birthYear}
            onChange={(e) => setBirthYear(e.target.value)}
          />
        </Field>
        <Field label="Sex" htmlFor="ob-sex">
          <Select id="ob-sex" value={sex} onChange={(e) => setSex(e.target.value)}>
            <option value="">Prefer not to say</option>
            <option value="female">Female</option>
            <option value="male">Male</option>
            <option value="intersex">Intersex</option>
            <option value="unknown">Unknown</option>
          </Select>
        </Field>
      </div>
      <SaveRow onSave={() => save.mutate()} pending={save.isPending} disabled={(!birthYear && !sex) || !!yearProblem} />
    </div>
  );
}

/** Exported for tests. */
export function MemberForm({ familyId, self, onDone, renderContent = (form) => form }: RetainedFormProps) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const epoch = sessionEpoch();
  const setPending = useContext(StarterWriteContext);
  const [reviewed, setReviewed] = useState(false);
  const [name, setName] = useState("");
  // Nothing is preselected (this used to default to Father); "none" is deliberate.
  const [term, setTerm] = useState(UNSELECTED_RELATIONSHIP);
  const setDirty = useReportDirty(name.trim() !== "" || term !== UNSELECTED_RELATIONSHIP);
  const addRecap = useContext(StarterRecapContext);
  const choiceReady = relationshipChoiceReady(term, self.id, [self.id]);
  const buildBody = (): Parameters<typeof api.createMember>[1] => {
    const opt = RELATION_OPTIONS.find((o) => o.label === term);
    if (!opt) return { display_name: name.trim() };
    return { display_name: name.trim(), ...(opt.sex ? { sex: opt.sex as BiologicalSex } : {}),
      relationship: newMemberRelationship(opt, self.id, { shareParents: true, biological: true }) };
  };
  const write = useFormWrite<Parameters<typeof api.createMember>[1], Awaited<ReturnType<typeof api.createMember>>>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: self.id, endpoint: "members" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createMember(
      snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key },
    ) }),
    failureMessage: relationshipRefusal,
    onAcknowledged: (ack, snapshot) => {
      qc.invalidateQueries({ queryKey: ["members", familyId] });
      qc.invalidateQueries({ queryKey: ["relationships", familyId] });
      qc.invalidateQueries({ queryKey: ["tree", familyId] });
      const id = ack.outcome === "confirmed" ? ack.result?.id : undefined;
      addRecap({ kind: "person", id, label: snapshot.body.display_name, href: id ? `/people/${id}` : "/people" });
      setPending?.(false);
      setDirty(false);
      onDone();
    },
  });
  useEffect(() => { setPending?.(write.snapshot !== null); }, [setPending, write.snapshot]);
  useEffect(() => () => setPending?.(false), [setPending]);
  const reset = () => { setName(""); setTerm(UNSELECTED_RELATIONSHIP); setReviewed(false); };
  const ownerScope = [familyId, self.id, user?.id, epoch].join(":");
  const previousScope = useRef(ownerScope);
  useEffect(() => {
    if (previousScope.current === ownerScope) return;
    previousScope.current = ownerScope;
    reset();
  }, [ownerScope]);
  useEffect(() => {
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, reset);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, reset);
  }, []);
  useEffect(() => {
    if (!write.snapshot) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [write.snapshot]);

  return renderContent(
    <div className="w-full space-y-3 text-left" aria-describedby={write.error ? "onboard-members-write-error" : undefined}>
      <fieldset disabled={write.editsLocked} className="space-y-3">
      <Field label="Their name" htmlFor="ob-name">
        <Input
          id="ob-name"
          placeholder="e.g. Jamie"
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
      </Field>
      <Field label="Relationship to you" htmlFor="ob-rel">
        <Select id="ob-rel" value={term} onChange={(e) => setTerm(e.target.value)}>
          <option value={UNSELECTED_RELATIONSHIP} disabled>{RELATIONSHIP_PLACEHOLDER}</option>
          {RELATION_OPTIONS.map((o) => (
            <option key={o.label} value={o.label}>
              {o.label}
            </option>
          ))}
          <option value={NO_RELATIONSHIP}>{NO_RELATIONSHIP_LABEL}</option>
        </Select>
      </Field>
      {choiceReady && (
        <p className="-mt-1 text-xs text-muted-foreground">
          {relationshipPreview(name, term, self.display_name, true)}
        </p>
      )}
      <SaveRow onSave={() => {
        if (write.editsLocked) return;
        const body = buildBody();
        write.correct(body);
        void write.submit(body);
      }} pending={write.busy} disabled={write.editsLocked || !name.trim() || !choiceReady} />
      </fieldset>
      <FormWriteError id="onboard-members-write-error" write={write} onRetry={write.retry} />
      {write.snapshot && !write.canRetry && !write.busy && <>
        <Button type="button" variant="outline" onClick={() => setReviewed(true)}>I've checked saved history</Button>
        {reviewed && <>
          <p>Starting a new entry could create a duplicate if the earlier save completed.</p>
          <Button type="button" onClick={() => { write.startNewAfterReview(); reset(); }}>Start a new entry</Button>
        </>}
      </>}
    </div>
  );
}

function RecordStepForm({ familyId, self, onDone, renderContent = (form) => form }: RetainedFormProps) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const epoch = sessionEpoch();
  const setPending = useContext(StarterWriteContext);
  const [reviewed, setReviewed] = useState(false);
  // The canonical record form; a new record's date starts unknown, never today.
  const [value, setValue] = useState<RecordFormValue>(() => emptyRecordFormValue("condition"));
  const setDirty = useReportDirty(value.title.trim() !== "");
  const addRecap = useContext(StarterRecapContext);
  // A listed condition/allergy is stored coded, exactly as the main Add-record dialog does.
  const buildBody = () => recordCreateBody(value, self.id);
  // A medication is saved as a real one, by the same step the goals add (MedicationStep). Its form
  // stays mounted here, above the dialog, so "Leave form" cannot drop its frozen save (FollowUpHost).
  const isMedication = value.type === "medication";
  const offered = useFeatureFlags()("medications") || isMedication
    ? ONBOARD_RECORD_TYPES : ONBOARD_RECORD_TYPES.filter((t) => t !== "medication");
  const [medicationSlot, setMedicationSlot] = useState<HTMLElement | null>(null);
  const [medicationLocked, setMedicationLocked] = useState(false);
  // The medication form clears the unsaved-input flag when it goes; the typed name is still here.
  useEffect(() => { setDirty(value.title.trim() !== ""); }, [value.type]);
  const write = useFormWrite<Parameters<typeof api.createRecord>[1], Awaited<ReturnType<typeof api.createRecord>>>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: self.id, endpoint: "records" },
    failureMessage: (e) => conditionExistsRecordId(e) ? CONDITION_EXISTS_MESSAGE : null,
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createRecord(
      snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key },
    ) }),
    onAcknowledged: (ack, snapshot) => {
      qc.invalidateQueries({ queryKey: ["records", familyId] });
      addRecap({ kind: "record", id: ack.outcome === "confirmed" ? ack.result?.id : undefined,
        label: snapshot.body.title, href: `/history/${self.id}` });
      setPending?.(false);
      setDirty(false);
      onDone();
    },
  });
  useEffect(() => { setPending?.(write.snapshot !== null); }, [setPending, write.snapshot]);
  useEffect(() => () => setPending?.(false), [setPending]);
  const reset = () => { setValue(emptyRecordFormValue("condition")); setReviewed(false); };
  const ownerScope = [familyId, self.id, user?.id, epoch].join(":");
  const previousScope = useRef(ownerScope);
  useEffect(() => {
    if (previousScope.current === ownerScope) return;
    previousScope.current = ownerScope;
    reset();
  }, [ownerScope]);
  useEffect(() => {
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, reset);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, reset);
  }, []);
  useEffect(() => {
    if (!write.snapshot) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [write.snapshot]);

  return <>
    {isMedication && (
      <FollowUpHost container={medicationSlot}>
        <MedicationStep familyId={familyId} self={self} onDone={onDone} initialName={value.title}
          onNameChange={(title) => setValue((v) => ({ ...v, title }))} onLockedChange={setMedicationLocked} />
      </FollowUpHost>
    )}
    {renderContent(<div className="w-full space-y-3 text-left" aria-describedby={write.error ? "onboard-records-write-error" : undefined}>
      <Field label="Type" htmlFor="ob-r-type">
        <Select id="ob-r-type" value={value.type} disabled={write.editsLocked || medicationLocked}
          onChange={(e) => setValue((v) => ({ ...v, type: e.target.value as RecordType, concept: null }))}>
          {offered.map((t) => <option key={t} value={t}>{RECORD_TYPE_LABELS[t]}</option>)}
        </Select>
      </Field>
      {isMedication ? <div ref={setMedicationSlot} className="w-full" /> : <>
        <RecordForm familyId={familyId} member={self} value={value} onChange={setValue} quick idPrefix="ob-r"
          allowedTypes={[value.type]} busy={write.editsLocked} />
        <SaveRow onSave={() => {
          if (write.editsLocked) return;
          const body = buildBody();
          write.correct(body);
          void write.submit(body);
        }} pending={write.busy} disabled={write.editsLocked || !recordFormSavable(value)} />
        <FormWriteError id="onboard-records-write-error" write={write} onRetry={write.retry} />
        {write.snapshot && !write.canRetry && !write.busy && <>
          <Button type="button" variant="outline" onClick={() => setReviewed(true)}>I've checked saved history</Button>
          {reviewed && <>
            <p>Starting a new entry could create a duplicate if the earlier save completed.</p>
            <Button type="button" onClick={() => { write.startNewAfterReview(); reset(); }}>Start a new entry</Button>
          </>}
        </>}
      </>}
    </div>)}
  </>;
}

export function MeasurementForm({ familyId, self, onDone, renderContent = (form) => form }: RetainedFormProps) {
  const qc = useQueryClient();
  const setPending = useContext(StarterWriteContext);
  const { user } = useAuth();
  const [metric, setMetric] = useState<MetricType>("weight");
  const [value, setValue] = useState("");
  const [value2, setValue2] = useState("");
  const setDirty = useReportDirty(value.trim() !== "" || value2.trim() !== "");
  const addRecap = useContext(StarterRecapContext);
  const m = METRICS.find((x) => x.value === metric);
  const paired = !!m?.paired;
  // The units chosen on the setup's first screen (glucose follows the account country), as in the
  // main Log dialog.
  const unit = accountDisplayUnit(metric, user) ?? "";
  // The shared plausibility bounds, as in the main Log dialog: the hard limits become
  // domain validation limits; an unusual value is confirmed, never refused — the first Save
  // acknowledges the note, the second ("Save anyway") saves. Any edit asks again.
  const bounds = useMeasurementBounds();
  const parsed = parseNumber(value), parsed2 = parseNumber(value2);
  const draftError = value.trim() ? measurementDraftError(metric, value, paired ? value2 : null, unit) : null;
  const softPrompt = parsed !== null && !draftError ? unusualNote(bounds, metric, parsed, unit, value) : null;
  const [confirmed, setConfirmed] = useState(false);
  useEffect(() => setConfirmed(false), [metric, value, value2]);
  const saveErrorId = useId();
    const writeOwner = { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: self.id, endpoint: "measurements" };
  const currentWriteOwner = useRef(writeOwner); currentWriteOwner.current = writeOwner;
  const writeMounted = useRef(true);
  useEffect(() => { writeMounted.current = true; return () => { writeMounted.current = false; }; }, []);
  const isCurrent = (submitted: typeof writeOwner) => {
    const current = currentWriteOwner.current;
    return writeMounted.current && submitted.epoch === sessionEpoch() && submitted.epoch === current.epoch
      && submitted.userId === current.userId && submitted.familyId === current.familyId && submitted.subjectId === current.subjectId;
  };
const save = useFormWrite<{ payload: Parameters<typeof api.createMeasurement>[1] }, Awaited<ReturnType<typeof api.createMeasurement>>>({
    owner: writeOwner,
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await ownWrite(qc, owner.familyId, "measurements", () => api.createMeasurement(owner.familyId, body.payload, { idempotencyKey: key }), (created) => !("idempotent_replay" in created && created.idempotent_replay === true), () => isCurrent(owner)) }),
    // The server's specific reason (e.g. "999 is outside the plausible range for weight"), as
    // in the main Log dialog — kept inline with the retained reading.
    failureMessage: (e) => (e instanceof ApiError && e.status === 422 ? e.message : null),
    onAcknowledged: (_ack, snapshot) => {
      const sent = snapshot.body.payload;
      addRecap({ kind: "measurement", label: `${m?.label ?? "Reading"}: ${sent.value}${sent.value2 != null ? `/${sent.value2}` : ""}${unit ? ` ${unit}` : ""}`,
        href: `/measurements/${self.id}` });
      setDirty(false);
      onDone();
    },
  });

  useEffect(() => { setPending?.(save.snapshot !== null); }, [setPending, save.snapshot]);
  useEffect(() => () => setPending?.(false), [setPending]);

  function submitSave() {
    const capturedBody: { payload: Parameters<typeof api.createMeasurement>[1] } = { payload: {
            member_id: self.id,
            metric_type: metric,
            unit,
            value: parsed!,
            value2: paired ? parsed2 : null,
            measured_at: new Date().toISOString(),
          } };
    save.correct(capturedBody);
    void save.submit(capturedBody);
  }
  return renderContent(
    <div className="w-full space-y-3 text-left">
      <fieldset disabled={save.editsLocked} aria-describedby={saveErrorId} className="space-y-3">
      <Field label="Metric" htmlFor="ob-metric">
        <Select
          id="ob-metric"
          value={metric}
          onChange={(e) => {
            setMetric(e.target.value as MetricType);
            setValue("");
            setValue2("");
          }}
        >
          {METRICS.filter((x) => x.value !== "other").map((x) => (
            <option key={x.value} value={x.value}>
              {x.label}
            </option>
          ))}
        </Select>
      </Field>
      <div className={cn("grid gap-3", paired ? "grid-cols-2" : "grid-cols-1")}>
        <DecimalInput
          label={paired ? `Systolic (${unit})` : `Value${unit ? ` (${unit})` : ""}`}
          id="ob-val" value={value} onChange={setValue}
          error={draftError?.field === "value" ? draftError.message : undefined}
        />
        {paired && <DecimalInput label={`Diastolic (${unit})`} id="ob-val2"
          value={value2} onChange={setValue2}
          error={draftError?.field === "value2" ? draftError.message : undefined} />}
      </div>
      {softPrompt && (
        <p role="status" className="text-[13px] text-ochre">
          {softPrompt}
        </p>
      )}
      <SaveRow
        onSave={() => {
          if (draftError || parsed === null || (paired && parsed2 === null)) return;
          if (softPrompt && !confirmed) {
            setConfirmed(true);
            return;
          }
          submitSave();
        }}
        pending={save.busy}
        disabled={save.editsLocked || parsed === null || !!draftError || (paired && parsed2 === null)}
        label={softPrompt && confirmed ? "Save anyway" : "Save"}
      />
      </fieldset>
      <FormWriteError id={saveErrorId} write={save} onRetry={save.retry} onStartNewAfterReview={save.startNewAfterReview} />
    </div>
  );
}

export function DocumentForm({ familyId, self, onDone }: FormProps) {
  const qc = useQueryClient();
  const setPending = useContext(StarterWriteContext);
  const { user } = useAuth();
  const errorId = useId();
  const [file, setFile] = useState<File | null>(null);
  const [type, setType] = useState<DocumentType>("letter");
  const [name, setName] = useState("");
  const setDirty = useReportDirty(!!file || name.trim() !== "");
  const addRecap = useContext(StarterRecapContext);
  const doc = useContext(StarterDocumentContext);
  const limits = useUploadLimits(familyId);
  // As in UploadDocumentDialog: one frozen attempt — the file's bytes, the
  // person and type — with its own key. A lost answer keeps the file locked with Retry of the same
  // upload; leaving the step (the wizard's unconfirmed-save guard) is the deliberate way out.
  const save = useFormWrite<Parameters<typeof api.uploadDocument>[1], Awaited<ReturnType<typeof api.uploadDocument>>>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: self.id, endpoint: "documents" },
    send: async (snapshot) => ({
      outcome: "confirmed",
      result: await api.uploadDocument(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }),
    }),
    failureMessage: (err) => {
      if (!(err instanceof ApiError) || (err.status >= 500 && !isDefiniteUploadRefusal(err))) return null;
      // No password field in this step. TWIN: Android / iOS OnboardDocumentForm copy.
      const code = uploadRefusalCode(err);
      if (code === "password_required" || code === "password_incorrect" || code === "zip_password_invalid") {
        return "This file is password-protected. Use Documents to upload it with its password.";
      }
      return err.message;
    },
    // A refused file stored nothing: choose another under the same key.
    correctable: isDefiniteUploadRefusal,
    onAcknowledged: (ack, snapshot) => {
      qc.invalidateQueries({ queryKey: ["documents", snapshot.owner.familyId] });
      const first = ack.outcome === "confirmed" ? ack.result?.[0] : undefined;
      addRecap({ kind: "document", id: first?.id,
        label: snapshot.body.display_name || snapshot.body.file.name,
        href: first?.id ? `/documents/${first.id}` : "/documents" });
      setDirty(false);
      // Clear the pending guard first (as the other steps do): on the LAST step onDone closes the
      // wizard, and a still-pending save would turn that into a "Leave this form?" prompt.
      setPending?.(false);
      onDone();
    },
  });
  useEffect(() => { setPending?.(save.snapshot !== null); }, [setPending, save.snapshot]);
  useEffect(() => () => setPending?.(false), [setPending]);
  const submit = () => {
    if (!file) return;
    const tooBig = uploadRefusal([file], limits);
    if (tooBig) { toast.error(tooBig); return; }
    const body = { file, member_id: self.id, document_type: type, display_name: name.trim() || undefined };
    save.correct(body);
    void save.submit(body);
  };
  // The footer's final button uploads the chosen file instead of finishing over it.
  useEffect(() => { if (doc) doc.submit.current = submit; });
  useEffect(() => {
    doc?.setState({ chosen: !!file, enabled: !save.editsLocked && !save.busy });
  }, [doc, file, save.editsLocked, save.busy]);
  useEffect(() => () => { doc?.setState({ chosen: false, enabled: false }); if (doc) doc.submit.current = null; }, [doc]);
  return (
    <div className="w-full space-y-3 text-left">
      <fieldset disabled={save.editsLocked} aria-describedby={errorId} className="space-y-3">
      <Field label="Type" htmlFor="ob-dtype">
        <Select id="ob-dtype" value={type} onChange={(e) => setType(e.target.value as DocumentType)}>
          {DOCUMENT_TYPES.map((t) => (
            <option key={t.value} value={t.value}>
              {t.label}
            </option>
          ))}
        </Select>
      </Field>
      <Field label="File" htmlFor="ob-file">
        <Input
          id="ob-file"
          type="file"
          onChange={(e) => setFile(e.target.files?.[0] ?? null)}
        />
      </Field>
      {/* TWIN: the main upload dialog's optional name (UploadDocumentDialog). */}
      <Field
        label="Name (optional)"
        htmlFor="ob-dname"
        hint="For example, Sleep test results. Leave it blank to use the file name."
      >
        <Input id="ob-dname" value={name} maxLength={400} onChange={(e) => setName(e.target.value)} />
      </Field>
      <SaveRow onSave={submit} pending={save.busy} disabled={!file || save.editsLocked} />
      </fieldset>
      {save.snapshot && <FormWriteError id={errorId} write={save} onRetry={save.retry} onStartNewAfterReview={save.startNewAfterReview} />}
    </div>
  );
}

/**
 * A friendly, stepped getting-started wizard for a fresh account: a short welcome (with the
 * required measurement units) then a card per starter step. It is a PAGE, not a dialog: it stands in for the
 * app (OnboardingProvider hides the shell), with its own `<main>` and `<h1>`, and Escape does
 * nothing. There is no way past the first screen, and no way out but "Sign out", until the
 * measurement units are chosen; nothing is marked, so the person comes back to the same screen.
 * After that every step is optional: "Skip step" advances one step, and "Finish later" leaves the
 * setup ("welcome" → "skipped"); Finish completes it ("welcome" → "done") — synced across devices via the onboarding progress on `/me`.
 * Self-contained (fetches the same cheap probes the dashboard uses, sharing its cache) so it can
 * be reused from both the dashboard and Settings → Replay setup. Android twin: the stepped
 * welcome flow `GettingStartedCard` in `ui/Screens.kt`.
 */
export function GettingStartedWizard({
  open: requestedOpen,
  onOpenChange,
  resume = null,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Reopen on this follow-up step with these items already saved (a device connect returned). */
  resume?: { step: string; saved: RecapItem[] } | null;
}) {
  const [open, setOpen] = useState(requestedOpen);
  const [pending, setPendingState] = useState(false);
  // Read by `close` through a ref: a step's onAcknowledged clears the guard and then finishes the
  // wizard in the same tick, before this render's `pending` could update.
  const pendingRef = useRef(false);
  const setPending = useCallback((value: boolean) => { pendingRef.current = value; setPendingState(value); }, []);
  const [confirmLeave, setConfirmLeave] = useState(false);
  // Typed-but-unsaved input, reported by the current form (a ref so `close` and `guard` read the
  // live value) and the action waiting on the "Discard what you've typed?" answer.
  const dirtyRef = useRef(false);
  const setDirty = useCallback((value: boolean) => { dirtyRef.current = value; }, []);
  const [discardAction, setDiscardAction] = useState<(() => void) | null>(null);
  const guard = (action: () => void) => {
    if (dirtyRef.current) setDiscardAction(() => action);
    else action();
  };
  const [followSlot, setFollowSlot] = useState<HTMLElement | null>(null);
  const [saved, setSaved] = useState<RecapItem[]>([]);
  const addSaved = useCallback((item: RecapItem) => setSaved((prev) =>
    item.id && prev.some((p) => p.kind === item.kind && p.id === item.id) ? prev : [...prev, item]), []);
  // A step that leaves the page reads the items saved so far through this ref.
  const savedRef = useRef<RecapItem[]>([]);
  savedRef.current = saved;
  const getSaved = useCallback(() => savedRef.current, []);
  const [generation, setGeneration] = useState(0);
  const [docState, setDocState] = useState({ chosen: false, enabled: false });
  const docSubmit = useRef<(() => void) | null>(null);
  const docCtx = useMemo(() => ({ setState: setDocState, submit: docSubmit }), []);
  const { activeUnit } = useUnit();
  const { user, refreshUser, saveSettingsProfile, logout } = useAuth();
  const { askSignOut, signOutConfirm } = useSignOutConfirm();
  const draftGuard = useSettingsDraftGuard();
  const { requestHeadingFocus } = useRouteFocus();
  // The one required answer: null until chosen. Picked here, saved by "Get started".
  const savedUnits = user?.unit_system ?? undefined;
  const [pickedUnits, setPickedUnits] = useState<UnitSystem | undefined>(undefined);
  const units = pickedUnits ?? savedUnits;
  const [savingUnits, setSavingUnits] = useState(false);
  const [unitsError, setUnitsError] = useState<string | null>(null);
  const mark = useMarkOnboarding();
  const familyId = activeUnit?.id;

  // The same cheap probes the dashboard runs (identical query keys → shared cache, no refetch);
  // only fetched while the wizard is open.
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: open && !!familyId,
  });
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId, "dashboard-probe"],
    queryFn: ({ signal }) => api.listRecords(familyId!, { limit: 1 }, signal),
    enabled: open && !!familyId,
  });
  const measurements = useQuery({
    queryKey: ["measurements", familyId, "dashboard-probe"],
    queryFn: () => api.listMeasurements(familyId!, { limit: 1 }),
    enabled: open && !!familyId,
  });
  const documents = useFeatureQuery(["documents"], {
    queryKey: ["documents", familyId, { ungrouped: true }],
    queryFn: ({ signal }) => api.listDocuments(familyId!, { ungrouped: true }, signal),
    enabled: open && !!familyId,
  });
  const collections = useFeatureQuery(["documents"], {
    queryKey: ["collections", familyId],
    queryFn: ({ signal }) => api.listCollections(familyId!, undefined, signal),
    enabled: open && !!familyId,
  });
  const medications = useMedicationProbe(familyId, open && !!familyId);

  const self = members.data?.find((m) => m.is_self);
  const caps = useUnitCapabilities();
  const solo = caps.soloMembers;
  const { flag, raw: rawFlags } = useFeatureFlagState();
  // Fixed once the welcome screen is left: the document step going away later would drop a chosen
  // file and move every screen after it.
  const [documentsPage, setDocumentsPage] = useState<boolean | null>(null);
  const documentsOn = documentsPage ?? flag("documents");
  const steps = buildStarterSteps({
    selfHref: self ? `/people/${self.id}` : null,
    selfHasProfileDetail: !!(self?.has_photo || self?.birth_year || self?.sex),
    hasOtherMember: (members.data?.length ?? 0) > 1,
    hasRecord: (records.data?.length ?? 0) > 0 || medications.any,
    hasMeasurement: (measurements.data?.length ?? 0) > 0,
    hasDocument: (documents.data?.length ?? 0) + (collections.data?.length ?? 0) > 0,
    canAddOthers: !solo,
    medications: medications.on,
    documents: documentsOn,
  });
  const { done, total } = stepsProgress(steps);

  // The goals question and its follow-up steps (lib/onboardingGoals.ts). A goal the user can't act
  // on (family on a one-person unit) is never offered, so it can't add steps either.
  const { canManage } = useUnitRole();
  const livePages = { medicationsEnabled: flag("medications"), labsEnabled: flag("labs"), documentsEnabled: documentsOn };
  // Fixed once the goal question is left: a page switched off later must not take away a step the
  // person is typing in, or one that holds an unconfirmed save.
  const [stepPages, setStepPages] = useState<typeof livePages | null>(null);
  const goalCtx: GoalContext = {
    canManage, soloMembers: solo, soloUsers: caps.soloUsers, emailInEnabled: flag("email_in"),
    ...(stepPages ?? livePages),
  };
  const offered = availableGoals(goalCtx);
  const [goals, setGoals] = useState<GoalId[]>(() => normalizeGoals(user?.goals));
  const activeGoals = goals.filter((g) => offered.includes(g));
  const followKeys = followUpKeys(activeGoals, goalCtx);

  // screen 0 = welcome; 1..total = each starter step; then the goal gate; then one screen per
  // follow-up step; then the recap.
  const gateScreen = total + 1;
  const followBase = total + 2;
  const recapScreen = followBase + followKeys.length;
  // A follow-up (or the recap) is remembered by KEY, not by its index: the offered steps can change
  // after the screen was reached (a feature flag or the role resolving late), and an index would
  // then land on a different step. A key no longer on offer falls to the recap.
  const [baseScreen, setBaseScreen] = useState(0);
  const [pin, setPin] = useState<FollowUpKey | "recap" | null>(null);
  const pinIndex = pin !== null && pin !== "recap" ? followKeys.indexOf(pin) : -1;
  const screen = pin === null ? baseScreen : pinIndex >= 0 ? followBase + pinIndex : recapScreen;
  const screenRef = useRef(screen);
  screenRef.current = screen;
  const layoutRef = useRef({ followBase, recapScreen, followKeys });
  layoutRef.current = { followBase, recapScreen, followKeys };
  const setScreen = useCallback((next: number | ((s: number) => number)) => {
    const n = typeof next === "function" ? next(screenRef.current) : next;
    const l = layoutRef.current;
    if (n >= l.recapScreen) { setPin("recap"); return; }
    if (n >= l.followBase) { setPin(l.followKeys[n - l.followBase]); return; }
    setPin(null);
    setBaseScreen(n);
  }, []);
  // Any way past the welcome screen counts (a resume skips "Get started"), but only a known flag.
  useEffect(() => {
    if (screen > 0 && documentsPage === null && rawFlags !== undefined) setDocumentsPage(flag("documents"));
  });
  const resolved = useRef(false);
  // Reset to the welcome screen each time it opens (stored goals pre-ticked); arm the settle-on-close.
  useEffect(() => {
    if (open && !pending) {
      setScreen(0);
      setPickedUnits(undefined);
      setUnitsError(null);
      setGoals(normalizeGoals(user?.goals));
      setSaved([]);
      setStepPages(null);
      setDocumentsPage(null);
      dirtyRef.current = false;
      resolved.current = false;
    }
  }, [open]);

  // Resume: restore the saved items and jump to the step once, then drop the marker. Declared
  // after the reset above so its state wins when both run on the same render.
  const [resumeStep, setResumeStep] = useState<string | null>(null);
  const resumeApplied = useRef(false);
  useEffect(() => {
    if (!resume || !open || resumeApplied.current) return;
    resumeApplied.current = true;
    setSaved(resume.saved);
    setResumeStep(resume.step);
    clearResume();
  }, [resume, open]);
  useEffect(() => {
    if (!resumeStep) return;
    // A step not on offer (goals changed) falls through to the recap of what was saved.
    setPin(Object.prototype.hasOwnProperty.call(FOLLOW_UP_STEPS, resumeStep) ? (resumeStep as FollowUpKey) : "recap");
    setResumeStep(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resumeStep]);

  // Persist the outcome exactly once. An explicit value wins; a bare dismiss marks "skipped"
  // only if "welcome" is still unset (so replaying from Settings never downgrades "done").
  const settle = (value?: OnboardingStatus) => {
    if (resolved.current) return;
    resolved.current = true;
    if (value) void mark("welcome", value);
    else if (onboardingStatus(user, "welcome") === undefined) void mark("welcome", "skipped");
  };
  const close = (value?: OnboardingStatus) => {
    // An unconfirmed save wins over typed-but-unsaved input: it is the more serious loss.
    if (pendingRef.current) { setConfirmLeave(true); return; }
    guard(() => {
      settle(value);
      clearResume();
      setOpen(false);
      onOpenChange(false);
    });
  };
  const current = screen >= 1 && screen <= total ? steps[screen - 1] : null;
  const onGate = screen === gateScreen;
  const followIndex = screen - followBase;
  const followKey = followIndex >= 0 && followIndex < followKeys.length ? followKeys[followIndex] : null;
  const onRecap = screen === recapScreen;
  // After a step's inline save (or an explicit skip), move to the next screen. The wizard itself
  // ends only on the recap's Finish.
  const advance = () => setScreen((s) => s + 1);
  const pickUnits = (next: UnitSystem) => {
    setPickedUnits(next);
    setUnitsError(null);
    setDirty(next !== savedUnits);
  };
  // Nothing but a saved choice leaves the first screen.
  const leaveWelcome = async () => {
    if (!units) return;
    if (units !== savedUnits) {
      setSavingUnits(true);
      setUnitsError(null);
      try {
        // Temperature has its own °C/°F setting, so imperial implies °F here — otherwise picking
        // "Imperial" would still offer °C on the first temperature reading.
        if (!saveSettingsProfile) throw new Error("Settings owner unavailable");
        await saveSettingsProfile({ unit_system: units, temperature_unit: units === "imperial" ? "f" : "c" });
      } catch (e) {
        setUnitsError(e instanceof ApiError ? e.message : "Couldn't save your units. Try again.");
        return;
      } finally {
        setSavingUnits(false);
      }
    }
    setDirty(false);
    setScreen(1);
  };
  // Leaving the goal question keeps the answer (best-effort: a failed save never blocks setup).
  const leaveGate = () => {
    setStepPages(livePages);
    const stored = normalizeGoals(user?.goals);
    if (activeGoals.join() !== stored.join()) {
      void (async () => {
        try {
          await api.updateProfile({ goals: activeGoals });
          await refreshUser();
        } catch {
          // The goals are only a hint for which steps to offer; carry on.
        }
      })();
    }
    advance();
  };

  useEffect(() => {
    if (requestedOpen === open) return;
    if (requestedOpen) setOpen(true);
    else close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requestedOpen]);
  const ownerScope = [familyId, user?.id, sessionEpoch()].join(":");
  const previousScope = useRef(ownerScope);
  useEffect(() => {
    if (previousScope.current === ownerScope) return;
    previousScope.current = ownerScope;
    setGeneration((n) => n + 1); setPending(false); setConfirmLeave(false); setScreen(0); setPickedUnits(undefined);
    setSaved([]); setStepPages(null); setDocumentsPage(null); setDiscardAction(null); dirtyRef.current = false; clearResume();
  }, [ownerScope]);
  useEffect(() => {
    const clear = () => {
      setGeneration((n) => n + 1); setPending(false); setConfirmLeave(false); setScreen(0); setPickedUnits(undefined);
      setSaved([]); setStepPages(null); setDocumentsPage(null); setDiscardAction(null); dirtyRef.current = false; clearResume();
    };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);

  // A page moves focus itself: to its heading when it opens and on every new screen, and back to
  // whatever opened it (or the app's content) when it closes.
  const headingRef = useRef<HTMLHeadingElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  const shown = useRef(false);
  useEffect(() => {
    if (open) {
      if (!shown.current) opener.current = document.activeElement as HTMLElement | null;
      shown.current = true;
      headingRef.current?.focus();
    } else if (shown.current) {
      shown.current = false;
      const back = opener.current;
      if (back !== document.body) back?.focus();
      if (back === document.body || document.activeElement !== back) requestHeadingFocus();
    }
  }, [open, screen]);

  // TWIN: Android GettingStartedCard / iOS Onboarding. Keep the create owners above the page
  // itself: leaving it must not discard a frozen save or draft.
  const renderPage = (form?: ReactNode) => open && (
    <div className="relative min-h-screen bg-background">
      <AuthHalo />
      <header className="relative mx-auto flex max-w-xl items-center justify-between px-6 pt-6">
        <BrandMark boxed size={40} />
        {!savedUnits ? (
          <Button variant="ghost" onClick={() => askSignOut(() => {
            // A replay from Settings can have unsaved edits waiting behind this page.
            if (draftGuard) draftGuard.requestLeave(logout); else logout();
          })}>Sign out</Button>
        ) : !onRecap && (
          <Button variant="ghost" onClick={() => close()}>Finish later</Button>
        )}
      </header>
      <main aria-labelledby="ob-title" className="relative mx-auto flex max-w-xl flex-col gap-5 px-6 pb-12 pt-8">
        <div>
          <h1 id="ob-title" ref={headingRef} tabIndex={-1}
            className="font-serif text-[30px] font-semibold leading-tight tracking-tight focus-visible:ring-0 focus-visible:ring-offset-0">
            {screen === 0 ? "Welcome to DossierMD" : onRecap ? "You're all set" : "Get set up"}
          </h1>
          <p className="mt-2 text-sm text-muted-foreground">
            {screen === 0
              ? "Let's set up your private health space. Choose your units first. You can skip any step after that, and come back anytime."
              : onGate
                ? "One quick question, so we can suggest a few more steps. You can skip it."
                : followKey
                  ? `Step ${followIndex + 1} of ${followKeys.length} · picked for your goals`
                  : onRecap
                    ? "Here's what you saved just now."
                    : `Step ${screen} of ${total} · ${done} done so far`}
          </p>
        </div>

        {(current || followKey) && (
          <div className="flex items-center gap-1.5" aria-hidden>
            {(current ? steps.map((s) => s.key) : followKeys).map((key, i) => (
              <span
                key={key}
                className={cn(
                  "h-1.5 flex-1 rounded-full",
                  i < (current ? screen : followIndex + 1) ? "bg-primary" : "bg-muted",
                )}
              />
            ))}
          </div>
        )}

        {screen === 0 ? (
          <div className="space-y-3">
            <PreferencesSection units={units} onUnits={pickUnits} saving={savingUnits} />
            {unitsError && <p role="alert" className="text-sm text-destructive">{unitsError}</p>}
            {!units && (
              <p id="ob-units-needed" className="text-sm text-muted-foreground">
                Choose your measurement units to continue.
              </p>
            )}
          </div>
        ) : onGate ? (
          <GoalGate available={offered} selected={activeGoals} onChange={setGoals} />
        ) : followKey ? (
          <StepBody key={`${ownerScope}:${generation}:${followKey}`} pending={false}
            step={{ key: followKey, ...FOLLOW_UP_STEPS[followKey], done: false, to: "", cta: "" }}
            form={self ? <div ref={setFollowSlot} className="w-full" /> : undefined}
            familyId={familyId ?? ""}
            self={self}
            onDone={advance}
          />
        ) : onRecap ? (
          <Recap items={saved} onOpen={() => close("done")} />
        ) : (
          <StepBody key={`${ownerScope}:${generation}`} pending={pending}
            form={form}
            step={steps[screen - 1]}
            familyId={familyId ?? ""}
            self={self}
            onDone={advance}
          />
        )}

        <div className="mt-2 flex items-center justify-between gap-2">
          {screen > 0 ? (
            <Button variant="ghost" disabled={pending} onClick={() => guard(() => setScreen((s) => s - 1))}>
              <ChevronLeft /> Back
            </Button>
          ) : (
            <span />
          )}
          <div className="flex items-center gap-2">
            {/* Advance one step. "Skip step" (not done) skips just this step — never the whole
                setup; "Next" (done) continues. "Finish later" in the header is the only way out. */}
            {screen === 0 ? (
              <Button disabled={pending || savingUnits || !units} aria-describedby={units ? undefined : "ob-units-needed"}
                onClick={() => void leaveWelcome()}>
                Get started <ChevronRight />
              </Button>
            ) : current?.key === "document" && docState.chosen ? (
              // A file is chosen: this button saves it (and moves on once it is saved), it never
              // skips it. Disabled only while the upload is in flight or locked on an unresolved
              // attempt; after a refusal it is enabled again so the file can be retried (or another
              // chosen).
              <Button disabled={!docState.enabled} onClick={() => docSubmit.current?.()}>
                <Check /> Upload and continue
              </Button>
            ) : onGate ? (
              <Button disabled={pending} onClick={leaveGate}>
                Continue <ChevronRight />
              </Button>
            ) : onRecap ? (
              <Button disabled={pending} onClick={() => close("done")}>
                <Check /> Finish
              </Button>
            ) : (
              <Button disabled={pending} onClick={() => guard(advance)}>
                {current?.done ? "Next" : "Skip step"} <ChevronRight />
              </Button>
            )}
          </div>
        </div>
      </main>
      {signOutConfirm}
    </div>
  );
  return (
    <StarterWriteContext.Provider value={setPending}>
    <StarterDirtyContext.Provider value={setDirty}>
    <StarterRecapContext.Provider value={addSaved}>
    <StarterSavedContext.Provider value={getSaved}>
    <StarterDocumentContext.Provider value={docCtx}>
    {/* A follow-up step stays mounted here, above the page, and shows inside it (FollowUpHost),
        so "Leave form" cannot drop its frozen save body or idempotency key. */}
    {followKey && self && (
      <FollowUpHost key={`${ownerScope}:${generation}:${followKey}`} container={followSlot}>
        <FollowUpForm stepKey={followKey} familyId={familyId ?? ""} self={self} onDone={advance} />
      </FollowUpHost>
    )}
    {current?.key === "member" && self ? (
      <MemberForm key={`${ownerScope}:${generation}`} familyId={familyId ?? ""} self={self}
        onDone={advance} renderContent={renderPage} />
    ) : current?.key === "record" && self ? (
      <RecordStepForm key={`${ownerScope}:${generation}`} familyId={familyId ?? ""} self={self}
        onDone={advance} renderContent={renderPage} />
    ) : current?.key === "measurement" && self ? (
      <MeasurementForm key={`${ownerScope}:${generation}`} familyId={familyId ?? ""} self={self}
        onDone={advance} renderContent={renderPage} />
    ) : renderPage()}
    <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => { setOpen(false); onOpenChange(false); }} />
    <ConfirmDialog open={discardAction !== null} onOpenChange={(o) => { if (!o) setDiscardAction(null); }}
      title="Discard what you've typed?"
      description="What you typed in this step hasn't been saved."
      confirmLabel="Discard" cancelLabel="Keep editing"
      onConfirm={() => {
        const action = discardAction;
        setDiscardAction(null);
        dirtyRef.current = false;
        action?.();
      }} />
    </StarterDocumentContext.Provider>
    </StarterSavedContext.Provider>
    </StarterRecapContext.Provider>
    </StarterDirtyContext.Provider>
    </StarterWriteContext.Provider>
  );
}
