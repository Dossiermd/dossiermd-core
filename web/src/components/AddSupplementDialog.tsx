import { REGIMEN_PRIVACY_COPY } from "@/lib/regimenDisplay";
import { useAuth } from "@/providers/AuthProvider";
import { FormWriteError } from "@/components/FormWriteError";
import { createDuplicateReview, RegimenDuplicateReview, regimenConflictMessage, SavedRegimenLink, useAskedReview } from "@/components/RegimenDuplicateReview";
import { useFormWrite } from "@/lib/useFormWrite";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import { outcomeUnknown } from "@/lib/writeOutcome";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Pencil, Pill, Plus, Search, Sparkles } from "lucide-react";
import { type ReactNode, useEffect, useMemo, useRef, useState, useId } from "react";
import { toast } from "sonner";
import { DecimalInput } from "@/components/DecimalInput";
import { doseDraft, type DoseDraft, doseOf, RegimenDoseFields } from "@/components/RegimenDoseFields";
import { DoseScheduleEditor } from "@/components/DoseScheduleEditor";
import { supplyBlocksSave, supplyBody, supplyDraft, SupplyFields, type SupplyDraft } from "@/components/SupplyFields";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Disclosure } from "@/components/ui/disclosure";
import { Spinner } from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import type { SupplementWriteBody } from "@/lib/api";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import {
  defaultSchedule,
  type DoseSchedule,
  normalizeForSave,
  resolvedTimeZone,
  scheduleOf,
  scheduleProblem,
  refusalSlotIndex,
  scheduleTimingRefusal,
  type ScheduleTimingRefusal,
  setRemind,
  SLOT_LABELS,
} from "@/lib/doseSchedule";
import { editAttemptKey, type EditAttempt, newIdempotencyKey } from "@/lib/idempotency";
import { nextCatalogParentKey } from "@/lib/catalogParent";
import { MICRONUTRIENT_KEYS, NUTRIENT_LABELS, NUTRIENT_UNITS } from "@/lib/nutrition";
import { confirmingDuplicate, COURSE_DAYS_REQUIRED, courseStart, type DuplicateReview, duplicateReview, parseCourseDays, REGIMEN_DOSE_PROMPT, sendRegimen } from "@/lib/regimenCreation";
import type { Schemas } from "@/lib/schema";
import {
  classifySupplement,
  derivedSupplementNutrient,
  INTAKE_TIMINGS,
  MEDICATION_CLASS_LABELS,
  regimenClassLabel,
  regimenVocabulary,
  SUPPLEMENT_CLASSES,
} from "@/lib/supplements";
import type { Nutrients, Supplement, SupplementCatalogItem } from "@/lib/types";
import { CatalogueScopeNote, CatalogueSearchNotice, useCatalogueSearch } from "@/lib/useCatalogueSearch";
import { useKeepPrivateDefault } from "@/lib/useKeepPrivateDefault";
import { addDaysIso, formatDecimalInput, parseNumber, today as todayIso } from "@/lib/utils";

/** The generated `Schemas` types mark every field the server defaults as required
 *  (openapi-typescript's `defaultNonNullable`), but a request may leave one out. This dialog never
 *  sends `frequency` (the schedule decides it) nor `reminder_days_before` (on an edit it would reset
 *  the reminders' lead time). */
type DefaultsOptional<T, K extends keyof T> = Omit<T, K> & Partial<Pick<T, K>>;
/** A create body exactly as this dialog sends it: `POST …/supplements`, or a draft host's request. */
export type SupplementCreateBody = DefaultsOptional<
  Schemas["SupplementCreate"],
  "frequency" | "reminder_days_before" | "confirm_duplicate" | "exclude_from_processing"
>;
/** An update body exactly as this dialog sends it: `PATCH …/supplements/{id}`, or a draft host's
 *  request. */
export type SupplementUpdateBody = DefaultsOptional<Schemas["SupplementUpdate"], "reminder_days_before" | "confirm_duplicate">;
/** What a draft host can prefill a new item with — typically a body this dialog handed it earlier. */
type SupplementDraft = Partial<Schemas["SupplementCreate"]>;

/** Nutrients a supplement might declare (protein/fiber + the micros). */
const SUPP_NUTRIENT_KEYS: (keyof Nutrients)[] = ["protein_g", "fiber_g", ...MICRONUTRIENT_KEYS];

const toNutrients = (v: Record<string, string>): Record<string, number> => {
  const out: Record<string, number> = {};
  for (const [k, s] of Object.entries(v)) {
    const n = parseNumber(s);
    if (n !== null && n !== 0) out[k] = n;
  }
  return out;
};
const fromNutrients = (n: Record<string, number> | undefined): Record<string, string> => {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(n ?? {})) out[k] = formatDecimalInput(v);
  return out;
};

const decimalError = (raw: string, value = parseNumber(raw)): string | undefined =>
  raw.trim() && value === null ? "Enter a number using a dot or comma." : undefined;
const invalidNutrients = (values: Record<string, string>) => Object.values(values).some((raw) => decimalError(raw));

/** "What this provides per dose" editor — the whole point of tracking a supplement, so it's
 *  shown prominently (not tucked away). Folds in the auto-recognition hint for a single-nutrient
 *  supplement; fill the fields for a multivitamin or to override. */
function NutrientContribFields({
  value,
  onChange,
  name,
  dose,
}: {
  value: Record<string, string>;
  onChange: (v: Record<string, string>) => void;
  name: string;
  dose: DoseDraft;
}) {
  return (
    <div className="space-y-2 rounded-lg border border-primary/25 bg-primary/[0.04] p-3">
      <p className="text-sm font-semibold">Nutrient contributions</p>
      <p className="text-xs text-muted-foreground">
        What one dose provides — this is what makes a supplement count toward your daily nutrient
        totals. A single-nutrient supplement (e.g. Vitamin C) is recognised automatically from the
        name + dose above; fill these in for a multivitamin or to override.
      </p>
      <DerivedNutrientHint name={name} dose={dose} explicit={value} />
      <div className="space-y-2">
        {SUPP_NUTRIENT_KEYS.map((k) => (
          <div key={k} className="flex items-start gap-3">
            <div className="min-w-0 flex-1">
              <DecimalInput label={`${NUTRIENT_LABELS[k]} per dose`} value={value[k] ?? ""}
                onChange={(raw) => onChange({ ...value, [k]: raw })}
                error={decimalError(value[k] ?? "")} />
            </div>
            <span className="w-8 pt-7 text-xs text-muted-foreground">{NUTRIENT_UNITS[k]}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

/** Live confirmation that a single-ingredient supplement (e.g. "Vitamin C" @ 500 mg) is
 *  recognised and counted toward daily nutrients — so structured tracking is visible without
 *  opening the "Nutrient contributions" editor. Mirrors the backend derivation. */
function DerivedNutrientHint({
  name,
  dose,
  explicit,
}: {
  name: string;
  dose: DoseDraft;
  explicit?: Record<string, string>;
}) {
  const pair = doseOf(dose);
  const d = derivedSupplementNutrient(name, pair?.dose, pair?.dose_unit);
  if (!d) return null;
  // If the user already typed an amount for this nutrient, their value wins — no auto hint.
  if (explicit && (explicit[d.key] ?? "").trim() !== "") return null;
  const amt = d.amount >= 100 ? Math.round(d.amount) : Math.round(d.amount * 10) / 10;
  return (
    <p className="flex items-start gap-1.5 rounded-md bg-primary/5 px-3 py-2 text-xs text-muted-foreground">
      <Sparkles className="mt-0.5 size-3.5 shrink-0 text-primary" aria-hidden />
      <span>
        Counted as{" "}
        <span className="font-medium text-foreground">
          {amt} {NUTRIENT_UNITS[d.key]} {NUTRIENT_LABELS[d.key]}
        </span>{" "}
        in your daily nutrient totals.
      </span>
    </p>
  );
}

/** The shared fields below the catalog/custom picker — the dose schedule (how often, the
 *  times and their reminders), food relationship ("with food" / "empty stomach" / …),
 *  course, storage and privacy. Reused so both tabs and the edit dialog collect the same
 *  regimen detail. */
interface RegimenState {
  schedule: DoseSchedule; // edited by the canonical DoseScheduleEditor
  intakeTiming: string; // an INTAKE_TIMINGS value ("" = no preference)
  // Course = finite (antibiotics); ongoing = long-term (blood pressure).
  isCourse: boolean;
  courseDays: string; // course length in days (when isCourse)
  storage: string; // optional storage instructions ("Keep refrigerated", "Store below 25°C")
  // exclude_from_processing — keep out of reports/caregiver digest/assistant. Null on a new item
  // until the person chooses: it follows the family's default.
  keepPrivate: boolean | null;
  // A pre-schedule item's time of day ("bedtime"). Sent back untouched only while no slot
  // carries a time or label — once one does, the slots say when and this is cleared. Null
  // when it was moved onto slot 0 (defaultRegimen): the slot's label then owns it.
  legacyTiming: string | null;
  // The "Track supply" section (components/SupplyFields.tsx): opens on the item's stored supply.
  supply: SupplyDraft;
}

// Inclusive course length in days between two ISO dates (for prefilling the edit form).
function courseLength(started: string | null, ended: string | null): string {
  if (!started || !ended) return "";
  const days = Math.round((Date.parse(ended) - Date.parse(started)) / 86_400_000) + 1;
  return days > 0 ? String(days) : "";
}

const defaultRegimen = (s?: Supplement): RegimenState => {
  let schedule = s ? scheduleOf(s, todayIso()) : defaultSchedule(resolvedTimeZone());
  let legacyTiming = s?.timing || null;
  // A legacy time of day that a slot label can say ("bedtime" → "At bedtime") moves onto the
  // first dose while no dose says when yet, so the editor shows it instead of dropping it.
  const label = SLOT_LABELS.find((l) => l.value === s?.timing)?.value;
  if (label && schedule.slots.length > 0 && schedule.slots.every((x) => !x.time && !x.label)) {
    const slots = schedule.slots.map((x, i) => (i === 0 ? { ...x, label } : x));
    schedule = { ...schedule, slots };
    // The slot owns it now, so choosing "No label" clears it rather than resending it.
    legacyTiming = null;
  }
  // A legacy row can remind at one time yet carry an untimed dose (twice daily with a single
  // reminder). The editor needs a time on every dose while reminders are on, so fill them the
  // way turning "Remind me" on does — the dialog opens valid, the times on screen to check.
  if (schedule.remind) schedule = setRemind(schedule, true);
  return {
    schedule,
    intakeTiming: s?.intake_timing && s.intake_timing !== "no_preference" ? s.intake_timing : "",
    isCourse: s?.is_course ?? false,
    courseDays: s?.is_course ? courseLength(courseStart(s.started_on, s.spans), s.ended_on) : "",
    storage: s?.storage ?? "",
    keepPrivate: s ? !!s.exclude_from_processing : null,
    legacyTiming,
    supply: supplyDraft(s?.supply),
  };
};

/** A schedule as the wire types it (optional fields) in the editor's shape. */
const editorSchedule = (s: Schemas["DoseSchedule"]): DoseSchedule => ({
  pattern: s.pattern,
  every: s.every,
  weekdays: s.weekdays ?? [],
  month_day: s.month_day ?? null,
  cycle_on: s.cycle_on ?? null,
  cycle_off: s.cycle_off ?? null,
  anchor_date: s.anchor_date ?? null,
  slots: (s.slots ?? []).map((x) => ({ time: x.time ?? null, label: x.label ?? null })),
  remind: s.remind,
  tz: s.tz ?? null,
});

/** A new item's regimen: the defaults, overlaid with whatever a draft host's body carries. */
const draftRegimen = (draft: SupplementDraft | undefined): RegimenState => {
  const base = defaultRegimen();
  if (!draft) return base;
  return {
    ...base,
    schedule: draft.schedule ? editorSchedule(draft.schedule) : base.schedule,
    intakeTiming: draft.intake_timing && draft.intake_timing !== "no_preference" ? draft.intake_timing : "",
    isCourse: draft.is_course ?? false,
    courseDays: draft.is_course ? courseLength(draft.started_on ?? null, draft.ended_on ?? null) : "",
    storage: draft.storage ?? "",
    keepPrivate: draft.exclude_from_processing ?? null,
  };
};

type AddSupplementDialogProps = {
  familyId: string;
  memberId: string;
  memberName?: string;
  isDeceased?: boolean;
  kind?: "supplement" | "medication";
  trigger?: ReactNode;
  /** Optional controlled-open — lets a help-center "Add a supplement" action open this
   *  same dialog via a `?do=add-supplement` deep link, or a draft host open it. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** Render no trigger at all — for a host (e.g. the header quick-add) that owns the
   *  open state entirely and supplies no button. */
  hideTrigger?: boolean;
} & (
  | {
      supplement?: undefined;
      /** Prefill a new item, reseeded each time the dialog opens: with a name it opens on its
       *  fields, filled in, with no Search/Custom tabs; `started_on` dates the item (else today). */
      draft?: SupplementDraft;
      /** Collect mode (e.g. a medication filed from a forwarded email): hand the create body to
       *  the host instead of saving it. Nothing is written — not the catalogue copy either. */
      onSubmitDraft?: (body: SupplementCreateBody) => void;
    }
  | {
      supplement: Supplement;
      draft?: undefined;
      /** Collect mode: hand the update body to the host instead of saving it. */
      onSubmitDraft?: (body: SupplementUpdateBody) => void;
    }
);

/** Add a supplement to the stack: search the catalog (common + your custom items),
 *  which prefills name/dose/unit/form, OR enter one by hand. The dose schedule (with its
 *  optional reminders) and food relationship ("with food") apply to either path. Also
 *  doubles as the edit dialog when `supplement` is passed. Mirrors AddFoodDialog.
 *
 *  Draft mode, for create AND edit — AddEventDialog's API: `hideTrigger`, controlled `open`/`onOpenChange`,
 *  `draft`, `onSubmitDraft`. The title and confirm label stay the same. */
export function AddSupplementDialog(props: AddSupplementDialogProps) {
  const {
    familyId,
    memberId,
    memberName,
    isDeceased = false,
    kind = "supplement",
    trigger,
    open: controlledOpen,
    onOpenChange,
    hideTrigger = false,
    draft,
  } = props;
  const qc = useQueryClient();
  const noun = kind === "medication" ? "medication" : "supplement";
  // "Keep private" defaults from the unit's default_private setting for a NEW item — except for a
  // draft host (the Inbox): a filing's own Keep private decides for everything in it, so a
  // collected item is never private, and the control is hidden.
  const collecting = !!props.onSubmitDraft;
  const [internalOpen, setInternalOpen] = useState(false);
  const open = controlledOpen ?? internalOpen;
  const setOpen = onOpenChange ?? setInternalOpen;
  const familyDefault = useKeepPrivateDefault(familyId, open && !collecting && !props.supplement);
  const defaultPrivate = !collecting && familyDefault.defaultPrivate;
  const privacyReady = collecting || familyDefault.privacyReady;
  // A reopened draft (one saved with a name) opens on its fields, with no Search/Custom tabs and so
  // no way back to the catalogue: the fields ARE the item. TWIN: Android ui/SupplementsScreen.kt /
  // iOS Screens/SupplementDialogs.swift AddSupplementDialog `reopened`.
  const reopened = !!draft?.name?.trim();
  // Which tab is active, and a name to prefill the Custom tab with (from an empty search).
  const [tab, setTab] = useState("search");
  const [prefillName, setPrefillName] = useState("");

  // Seed on each closed→open transition (AddEventDialog's rule) — during render, so the first
  // open frame is already on the right tab. A reopened draft's fields seed from it as they mount;
  // the content mounts afresh with every open, never while open.
  const [wasOpen, setWasOpen] = useState(open);
  // The tabs hold the form's state (and its keyed write) outside the dialog's content, so they are
  // told to reseed on each open instead of remounting; an unresolved create keeps its fields.
  const [seedVersion, setSeedVersion] = useState(0);
  if (wasOpen !== open) {
    setWasOpen(open);
    if (open) {
      setTab("search");
      setPrefillName("");
      setSeedVersion((v) => v + 1);
    }
  }

  const invalidate = () =>
    qc.invalidateQueries({ queryKey: ["supplements", familyId, memberId] });

  // Fresh create next open: back to the Search tab with no stale prefill. Called from
  // BOTH close paths — onOpenChange (✕/esc/backdrop) and the programmatic
  // setOpen(false) after a successful add, which does NOT fire onOpenChange.
  const close = () => {
    setOpen(false);
    setTab("search");
    setPrefillName("");
  };

  if (props.supplement) {
    return (
      <EditSupplementDialog
        familyId={familyId}
        memberId={memberId}
        memberName={memberName}
        isDeceased={isDeceased}
        supplement={props.supplement}
        open={open}
        setOpen={setOpen}
        onSaved={invalidate}
        trigger={trigger}
        hideTrigger={hideTrigger}
        onSubmitDraft={props.onSubmitDraft}
      />
    );
  }

  const { onSubmitDraft } = props;
  // Collect mode: a tab hands over the body it would have sent, and the dialog closes.
  const collect = onSubmitDraft
    ? (body: SupplementCreateBody) => {
        onSubmitDraft(body);
        close();
      }
    : undefined;

  return <SearchTab
              familyId={familyId}
              memberId={memberId}
              kind={kind}
              defaultPrivate={defaultPrivate}
              privacyReady={privacyReady}
              draft={draft}
              seedVersion={seedVersion}
              // Empty search + Enter → jump to Custom with the typed name prefilled.
              onNoResults={(typed) => {
                setPrefillName(typed);
                setTab("custom");
              }}
              onAdded={() => {
                invalidate();
                close();
              }}
              onLeave={close}
              onSubmitDraft={collect}
            renderContent={(searchTabContent, searchUnresolved) => <CustomTab
              familyId={familyId}
              memberId={memberId}
              kind={kind}
              initialName={prefillName}
              defaultPrivate={defaultPrivate}
              privacyReady={privacyReady}
              draft={draft}
              seedVersion={seedVersion}
              onAdded={() => {
                invalidate();
                close();
              }}
              onLeave={close}
              onSubmitDraft={collect}
            renderContent={(customTabContent, customUnresolved) => (
    <GuardedDialog open={open} onOpen={() => setOpen(true)} onClose={close} unresolved={searchUnresolved || customUnresolved}>
      {!hideTrigger && (
        <DialogTrigger asChild>
          {trigger ?? (
            <Button size="sm">
              <Plus /> {regimenVocabulary(kind).add}
            </Button>
          )}
        </DialogTrigger>
      )}
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>{regimenVocabulary(kind).add}</DialogTitle>
          <DialogDescription>
            {memberName ? `For ${memberName}. ` : ""}
            {/* A reopened draft offers no search. */}
            {reopened ? "Details are encrypted." : `Search common ${noun}s or enter your own. Details are encrypted.`}
          </DialogDescription>
        </DialogHeader>
        {isDeceased && memberName && (
          <p className="mt-2 rounded-md border border-ochre/40 bg-ochre-tint px-3 py-2 text-xs text-foreground">
            {memberName} is marked deceased — use this only to record historical {noun}s.
          </p>
        )}

        {reopened ? (
          customTabContent
        ) : (
          <Tabs value={tab} onValueChange={setTab} className="mt-3">
            <TabsList className="grid w-full grid-cols-2">
              <TabsTrigger value="search">
                <Search className="size-4" /> Search
              </TabsTrigger>
              <TabsTrigger value="custom">
                <Pill className="size-4" /> Custom
              </TabsTrigger>
            </TabsList>
            <TabsContent value="search">
              {searchTabContent}
            </TabsContent>
            <TabsContent value="custom">
              {customTabContent}
            </TabsContent>
          </Tabs>
        )}
      </DialogContent>
    </GuardedDialog>
  )} />} />;
}

/** The create dialog's frame: closing over a save whose answer never arrived asks first. The save
 *  and its fields stay for the next open. TWIN: Android SupplementsScreen.kt FormLeaveConfirmation /
 *  iOS SupplementDialogs.swift `unresolved`. */
function GuardedDialog({ open, onOpen, onClose, unresolved, children }: {
  open: boolean;
  onOpen: () => void;
  onClose: () => void;
  unresolved: boolean;
  children: ReactNode;
}) {
  const [confirmLeave, setConfirmLeave] = useState(false);
  // Nothing left to ask about: the answer arrived, or the session ended.
  useEffect(() => { if (!unresolved) setConfirmLeave(false); }, [unresolved]);
  return (
    <>
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (o) onOpen();
        else if (unresolved) setConfirmLeave(true);
        else onClose();
      }}
    >
      {children}
    </Dialog>
    <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={onClose} />
    </>
  );
}

/** The course / schedule / with-food / storage / privacy block shared across tabs and
 *  edit. The schedule is the canonical DoseScheduleEditor; callers block Save while
 *  `scheduleProblem(state.schedule)` is non-null. */
function RegimenFields({
  state,
  onChange,
  idPrefix,
  kind,
  originalSchedule = null,
  refusal = null,
  onRefusalResolved,
  defaultPrivate = false,
  privacyReady = true,
  hideKeepPrivate = false,
  hideSupply = false,
  form,
}: {
  state: RegimenState;
  onChange: (next: RegimenState) => void;
  idPrefix: string;
  kind: "supplement" | "medication";
  originalSchedule?: DoseSchedule | null;
  refusal?: ScheduleTimingRefusal | null;
  onRefusalResolved?: () => void;
  /** What "Keep private" shows until the person chooses, and whether that default is known yet. */
  defaultPrivate?: boolean;
  privacyReady?: boolean;
  /** A draft host (the Inbox) decides privacy for the whole filing, so the item can't. */
  hideKeepPrivate?: boolean;
  /** A draft host never files supply, so its editors have no Track supply section. */
  hideSupply?: boolean;
  /** The item's form, which suggests the supply unit. */
  form: string | null;
}) {
  return (
    <>
      {/* Ongoing (long-term, e.g. blood pressure) vs a finite course (e.g. antibiotics). */}
      <Field label="Type" htmlFor={`${idPrefix}-coursetype`}>
        <div className="flex gap-2">
          <button
            type="button"
            onClick={() => onChange({ ...state, isCourse: false })}
            className={`flex-1 rounded-md border px-3 py-2 text-sm ${
              !state.isCourse ? "border-primary bg-primary/10 text-primary" : "hover:bg-muted"
            }`}
          >
            Ongoing
          </button>
          <button
            type="button"
            onClick={() => onChange({ ...state, isCourse: true })}
            className={`flex-1 rounded-md border px-3 py-2 text-sm ${
              state.isCourse ? "border-primary bg-primary/10 text-primary" : "hover:bg-muted"
            }`}
          >
            Course
          </button>
        </div>
      </Field>
      {state.isCourse && (
        <Field
          label="Course length (days)"
          htmlFor={`${idPrefix}-coursedays`}
          hint="Reminders stop at the end of the course."
          error={courseBlocked(state) ? COURSE_DAYS_REQUIRED : undefined}
        >
          <Input
            id={`${idPrefix}-coursedays`}
            aria-invalid={courseBlocked(state) || undefined}
            inputMode="numeric"
            placeholder="e.g. 7"
            value={state.courseDays}
            onChange={(e) => onChange({ ...state, courseDays: e.target.value })}
          />
        </Field>
      )}
      <DoseScheduleEditor
        value={state.schedule}
        onChange={(schedule) => onChange({ ...state, schedule })}
        idPrefix={idPrefix}
        kind={kind}
        originalSchedule={originalSchedule}
        refusal={refusal}
        onRefusalResolved={onRefusalResolved}
      />
      <Field label="Food" htmlFor={`${idPrefix}-intake`}>
        <Select
          id={`${idPrefix}-intake`}
          value={state.intakeTiming}
          onChange={(e) => onChange({ ...state, intakeTiming: e.target.value })}
        >
          {INTAKE_TIMINGS.map((t) => (
            <option key={t.value} value={t.value}>
              {t.label}
            </option>
          ))}
        </Select>
      </Field>
      <Field label="Storage (optional)" htmlFor={`${idPrefix}-storage`}>
        <Input
          id={`${idPrefix}-storage`}
          value={state.storage}
          onChange={(e) => onChange({ ...state, storage: e.target.value })}
          placeholder="e.g. Keep refrigerated"
        />
      </Field>
      {!hideSupply && (
        <SupplyFields
          value={state.supply}
          onChange={(supply) => onChange({ ...state, supply })}
          idPrefix={idPrefix}
          form={form}
          asNeeded={state.schedule.pattern === "as_needed"}
        />
      )}
      {!hideKeepPrivate && (
        <div className="flex items-center justify-between rounded-md border p-3">
          <div className="pr-3">
            <p className="text-sm font-medium">Keep private</p>
            <p className="text-xs text-muted-foreground">
              {REGIMEN_PRIVACY_COPY}
            </p>
          </div>
          <Switch
            checked={state.keepPrivate ?? defaultPrivate}
            disabled={!privacyReady}
            onCheckedChange={(v) => onChange({ ...state, keepPrivate: v })}
            aria-label="Keep private"
          />
        </div>
      )}
    </>
  );
}

type RegimenBodyFields = {
  schedule?: DoseSchedule;
  timing?: string | null;
  intake_timing: string | null;
  is_course: boolean;
  ended_on: string | null;
  storage: string | null;
  exclude_from_processing?: boolean;
  supply?: Schemas["SupplyIn"] | null;
};

/** The schedule/timing fields a create or update body shares. The schedule is always sent
 *  (stamped with the zone its clock times are in), so the server ignores the legacy
 *  `frequency`/`reminder_times` — which are therefore never sent. An edit keeps the stored
 *  zone: re-stamping the editor's would move someone else's reminders; only a
 *  zoneless (legacy) schedule takes the editor's.
 *
 *  An edit passes the schedule it opened with (`baseline`): when the person left it untouched,
 *  `schedule` and `timing` are omitted, so an unrelated save never re-stamps a legacy zone or
 *  re-sends a stored label/time conflict.
 *
 *  `supply` follows `supplyBody` (components/SupplyFields.tsx): an object when tracking is on and
 *  something changed, `null` when a tracked item is switched off, left out otherwise — so an
 *  untouched section (and every draft host's body, which hides it) carries no supply at all. */
function regimenBody(
  regimen: RegimenState,
  startISO: string,
  baseline: DoseSchedule | null = null,
  form: string | null = null,
): RegimenBodyFields {
  const schedule = normalizeForSave(
    regimen.schedule,
    regimen.schedule.tz ?? resolvedTimeZone(),
  );
  // Once a slot has a time or label it says when; the legacy time of day would contradict it.
  const slotsSayWhen = schedule.slots.some((x) => x.time || x.label);
  // A course's end = start + (length − 1) inclusive; ongoing meds have no end.
  const days = parseCourseDays(regimen.courseDays);
  let endedOn: string | null = null;
  if (regimen.isCourse && days !== null) {
    // Course end = start + (length − 1) inclusive. addDaysIso is timezone-safe (the old inline
    // local-parse + toISOString mix ended a UTC+ user's course a day early — see utils.addDaysIso).
    endedOn = addDaysIso(startISO, days - 1);
  }
  const untouched = baseline != null && sameSchedule(regimen.schedule, baseline);
  const supply = supplyBody(regimen.supply, form, regimen.schedule.pattern === "as_needed");
  return {
    ...(untouched ? {} : { schedule, timing: slotsSayWhen ? null : regimen.legacyTiming }),
    intake_timing: regimen.intakeTiming.trim() || null,
    is_course: regimen.isCourse,
    ended_on: endedOn,
    storage: regimen.storage.trim() || null,
    // Unchosen: the server applies the family's setting as it is when the item is stored.
    exclude_from_processing: regimen.keepPrivate ?? undefined,
    ...(supply === undefined ? {} : { supply }),
  };
}

/** A course needs a length: without one it has no end, and its reminders never stop. */
const courseBlocked = (regimen: RegimenState) => regimen.isCourse && parseCourseDays(regimen.courseDays) === null;

/** Whether the Track supply section blocks Save. A hidden section (a draft host's editor)
 *  sends no supply, so it never blocks. */
const supplyBlocked = (regimen: RegimenState, form: string | null, hidden: boolean) =>
  !hidden && supplyBlocksSave(regimen.supply, form, regimen.schedule.pattern === "as_needed");

/** A dose refusal's sentence, or a typed timing refusal's own ("Check timing: ‘At night’ is saved with 08:00.")
 *  ahead of the form write's 422 guidance; anything else keeps the generic copy. */
function refusalMessage(failure: unknown): string | null {
  const detail = failure instanceof ApiError && failure.status === 422 ? failure.detail : null;
  if ((detail as { code?: unknown } | null)?.code === "regimen_dose_invalid") return REGIMEN_DOSE_PROMPT;
  return scheduleTimingRefusal(detail)?.message ?? regimenConflictMessage(failure);
}

/** Field-by-field schedule equality (both sides come from the same editor shapes). */
function sameSchedule(a: DoseSchedule, b: DoseSchedule): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

/** Why Save is blocked: an untouched original schedule is never re-validated (a stored
 *  label/time conflict stays accepted on an unrelated edit); a new or changed one must pass
 *  `scheduleProblem`, timing included. */
function scheduleSaveProblem(schedule: DoseSchedule, baseline: DoseSchedule | null): string | null {
  return baseline != null && sameSchedule(schedule, baseline) ? null : scheduleProblem(schedule);
}

/** A refusal still pending against this draft: only while it maps to one of its slots. Once
 *  the person edits that slot's time, re-sorts, removes slots or picks As needed, the local
 *  `scheduleProblem` governs Save again — a stale refusal must never lock the form.
 *  TWIN: Android/iOS `pendingRefusal`. */
export function pendingRefusal(
  refusal: ScheduleTimingRefusal | null,
  schedule: DoseSchedule,
): ScheduleTimingRefusal | null {
  return refusal && refusalSlotIndex(schedule.slots, refusal) != null ? refusal : null;
}

/** The typed timing refusal in a form write's 422 detail, one object per failure (so the
 *  editor focuses the refused slot once), until the person chooses or edits it away. `refused`
 *  stays true for that failure even then: Retry would resend the refused bytes, so it is hidden. */
function useTimingRefusal(write: { fieldErrors: unknown; failureRevision: number }, schedule: DoseSchedule) {
  const [resolved, setResolved] = useState(-1);
  const { fieldErrors, failureRevision } = write;
  const raw = useMemo(() => scheduleTimingRefusal(fieldErrors), [fieldErrors]);
  const refusal = pendingRefusal(resolved === failureRevision ? null : raw, schedule);
  return { refusal, refused: raw != null, resolve: () => setResolved(failureRevision) };
}

/** Build the create body from the collected fields — the API's body and a draft host's alike.
 *  `startedOn` is the item's first day: today, unless a draft brought its own. */
function buildCreateBody(
  memberId: string,
  kind: string,
  base: {
    name: string;
    brand: string | null;
    dose: number | null;
    dose_unit: string | null;
    form: string | null;
    source_url: string | null;
    nutrients?: Record<string, number>;
    route?: string | null;
    prescriber?: string | null;
    supplement_class?: string | null;
    unii_code?: string | null;
    unii_display?: string | null;
  },
  regimen: RegimenState,
  startedOn: string,
): SupplementWriteBody & SupplementCreateBody {
  return {
    member_id: memberId,
    kind,
    name: base.name,
    brand: base.brand,
    dose: base.dose,
    dose_unit: base.dose_unit,
    form: base.form,
    route: base.route ?? null,
    prescriber: base.prescriber ?? null,
    source_url: base.source_url,
    nutrients: base.nutrients ?? {},
    // Structured identity: an explicit class (else the server derives from the name), and a
    // UNII code + display when a coded catalog item was picked.
    supplement_class: base.supplement_class ?? null,
    unii_code: base.unii_code ?? null,
    unii_display: base.unii_display ?? null,
    started_on: startedOn,
    ...regimenBody(regimen, startedOn, null, base.form),
  };
}

function SearchTab({
  familyId,
  memberId,
  kind,
  defaultPrivate,
  privacyReady,
  draft,
  seedVersion = 0,
  onAdded,
  onLeave,
  onNoResults,
  renderContent,
  onSubmitDraft,
}: {
  familyId: string;
  memberId: string;
  kind: "supplement" | "medication";
  defaultPrivate: boolean;
  /** The family default has settled (known, or failed): the toggle and Save wait for it. */
  privacyReady: boolean;
  draft?: SupplementDraft;
  /** Moves on each open of the dialog: the tab reseeds from the draft then (unless a save is unresolved). */
  seedVersion?: number;
  onAdded: () => void;
  /** Closes the dialog on the way to an existing entry; what was typed is still here on return. */
  onLeave: () => void;
  onNoResults: (typed: string) => void;
  /** `unresolved`: this tab holds a save whose answer never arrived. */
  renderContent: (content: ReactNode, unresolved: boolean) => ReactNode;
  /** Collect mode: hand the body over instead of adding it. */
  onSubmitDraft?: (body: SupplementCreateBody) => void;
}) {
  const [q, setQ] = useState("");
  const [selected, setSelected] = useState<SupplementCatalogItem | null>(null);
  const [regimen, setRegimen] = useState<RegimenState>(() => draftRegimen(draft));
  // A shown "on" is sent; "off" that nobody chose is left out, for the server to decide. The Inbox has
  // its own Keep private, so a collected body always says.
  const keepPrivate = regimen.keepPrivate ?? (defaultPrivate || (onSubmitDraft ? false : null));
  // Seeded from the catalogue's suggestion on each pick; the person can change it.
  const [dose, setDose] = useState(doseDraft());
  const parsedDose = doseOf(dose);

  const results = useCatalogueSearch({
    queryKey: ["supplement-catalog", familyId, kind],
    query: q,
    search: (text, signal) => api.searchSupplementCatalog(familyId, text, kind, signal),
    enabled: !!familyId,
  });
  // Only an ANSWER with nothing in it: a failed or unfinished read must not offer "add it by
  // hand", which would turn a coded catalogue item into an uncoded duplicate.
  const empty = results.answeredNothing;

  const addErrorId = useId();
  const body = () =>
    buildCreateBody(
      memberId,
      kind,
      {
        name: selected!.name,
        brand: null,
        ...parsedDose!,
        form: selected!.form,
        source_url: null,
        // Carry the catalog row's structured identity onto the regimen (fixes the old
        // "quick-add drops the class/code" gap). UNII display = the canonical name.
        supplement_class: selected!.category,
        unii_code: selected!.unii,
        unii_display: selected!.unii ? selected!.name : null,
      },
      { ...regimen, keepPrivate },
      draft?.started_on ?? todayIso(),
    );
  const add = useFormWrite<{ payload: Parameters<typeof api.addSupplement>[1] }, Awaited<ReturnType<typeof api.addSupplement>>>({
 owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: "addSupplement" },
 send: async ({owner, body, key}) => ({outcome:"confirmed",result:await sendRegimen(body.payload, (payload) => api.addSupplement(owner.familyId, payload, {idempotencyKey:key}))}),
 failureMessage: refusalMessage,
 onAcknowledged: () => {
      toast.success(regimenVocabulary(kind).added);
      onAdded();
    },
});
  // One taken back from the duplicate review stored nothing.
  const unresolved = !!add.snapshot && add.phase !== "editing";
  const timing = useTimingRefusal(add, regimen.schedule);
  const addButton = useRef<HTMLButtonElement>(null);
  const duplicate = createDuplicateReview(add, (b) => b.payload, (b, payload) => ({ ...b, payload }));
  const viewingExisting = useRef(false);
  const latestSearch = useRef({ draft });
  latestSearch.current = { draft };
  const seededSearch = useRef(seedVersion);
  useEffect(() => {
    if (seededSearch.current === seedVersion) return;
    seededSearch.current = seedVersion;
    // An unresolved create keeps its fields and its frozen attempt, and so does a visit to an
    // existing entry. One taken back from the duplicate review stored nothing: it ends with the dialog.
    const viewing = viewingExisting.current;
    viewingExisting.current = false;
    if (add.snapshot && (viewing || add.phase !== "editing")) return;
    add.clear();
    setQ("");
    setSelected(null);
    setRegimen(draftRegimen(latestSearch.current.draft));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seedVersion]);

  function submitAdd() {
    // Collect mode hands the body to the host; nothing is written.
    if (onSubmitDraft) {
      onSubmitDraft(body());
      return;
    }
    const captured: { payload: Parameters<typeof api.addSupplement>[1] } = { payload: body() };
    // A sent value stays on the toggle, whatever the default does meanwhile.
    setRegimen((r) => ({ ...r, keepPrivate }));
    add.correct(captured); void add.submit(captured);
  }

  // An attempt waiting for its answer shows what Retry sends, not a setting read since.
  const shownDefault = add.editsLocked && add.snapshot ? !!add.snapshot.body.payload.exclude_from_processing : defaultPrivate;

  if (selected) {
    return renderContent((
      <>
      <fieldset disabled={add.editsLocked} aria-describedby={addErrorId} className="mt-3 space-y-3">
        <button
          type="button"
          className="text-xs text-muted-foreground hover:text-foreground"
          onClick={() => setSelected(null)}
        >
          ← Back to search
        </button>
        <div>
          <p className="text-sm font-medium">{selected.name}</p>
          <p className="text-xs text-muted-foreground">
            {[
              selected.form,
              regimenClassLabel(kind, selected.category) || null,
            ]
              .filter(Boolean)
              .join(" · ")}
          </p>
          {selected.unii && (
            <p className="mt-1 text-xs font-medium text-success">
              ✓ Coded as UNII {selected.unii}
            </p>
          )}
        </div>
        <RegimenDoseFields value={dose} onChange={setDose} idPrefix="as-search" />
        <DerivedNutrientHint name={selected.name} dose={dose} />
        <RegimenFields state={regimen} onChange={setRegimen} idPrefix="as-search" kind={kind} defaultPrivate={shownDefault} privacyReady={privacyReady} hideKeepPrivate={!!onSubmitDraft}
          hideSupply={!!onSubmitDraft} form={selected.form} refusal={timing.refusal} onRefusalResolved={timing.resolve} />
        <Button
          ref={addButton}
          className="w-full"
          disabled={add.editsLocked || !privacyReady || !parsedDose || courseBlocked(regimen) || !!timing.refusal || !!scheduleProblem(regimen.schedule) || supplyBlocked(regimen, selected.form, !!onSubmitDraft)}
          onClick={() => submitAdd()}
        >
          {add.busy && <Spinner className="size-4 text-primary-foreground" />}
          {regimenVocabulary(kind).add}
        </Button>
      </fieldset>
      {!duplicate.review && <FormWriteError id={addErrorId} write={{ ...add, canRetry: add.canRetry && !timing.refused }} onRetry={add.retry}
        onStartNewAfterReview={timing.refused ? undefined : add.startNewAfterReview} />}
      <SavedRegimenLink failure={add.failure} kind={kind} onLeave={onLeave} />
      <RegimenDuplicateReview familyId={familyId} review={duplicate.review} returnFocus={addButton}
        onConfirm={duplicate.confirm} onBack={duplicate.back} onLeave={() => { viewingExisting.current = true; duplicate.back(); onLeave(); }} />
      </>
    ), unresolved);
  }

  return renderContent((
    <div className="mt-3 space-y-3">
      <Input
        placeholder={
          kind === "medication"
            ? "Search (e.g. metformin, amlodipine)…"
            : "Search (e.g. vitamin D, magnesium)…"
        }
        value={q}
        onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => {
          // Enter with a typed query and no matches → add it by hand (Custom tab, prefilled).
          if (e.key === "Enter" && q.trim() && empty) {
            e.preventDefault();
            onNoResults(q.trim());
          }
        }}
        // eslint-disable-next-line jsx-a11y/no-autofocus
        autoFocus
      />
      <div className="max-h-72 space-y-1 overflow-y-auto">
        <CatalogueSearchNotice search={results} />
        {empty ? (
          <button
            type="button"
            onClick={() => onNoResults(q.trim())}
            className="w-full rounded-md border border-dashed px-3 py-6 text-center text-sm text-muted-foreground hover:bg-muted"
          >
            No matches{q.trim() ? ` for "${q.trim()}"` : ""}. {q.trim() ? "Press Enter or tap here" : "Use the Custom tab"} to add it by hand.
          </button>
        ) : (
          results.items.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => {
                setSelected(item);
                setDose(doseDraft(item.default_dose, item.default_unit));
                setRegimen(draftRegimen(draft));
              }}
              className="flex w-full items-center justify-between gap-2 rounded-md border bg-card px-3 py-2 text-left transition-colors hover:bg-muted"
            >
              <div className="min-w-0">
                <p className="truncate text-sm font-medium">{item.name}</p>
                <p className="truncate text-xs text-muted-foreground">
                  {[
                    item.default_dose != null
                      ? `${item.default_dose} ${item.default_unit ?? ""}`.trim()
                      : null,
                    item.form,
                    item.is_custom ? "yours" : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
              </div>
              {item.category && (
                <span className="shrink-0 text-xs text-muted-foreground">
                  {regimenClassLabel(kind, item.category)}
                </span>
              )}
            </button>
          ))
        )}
        <CatalogueScopeNote search={results} />
      </div>
    </div>
  ), unresolved);
}

function CustomTab({
  familyId,
  memberId,
  kind,
  defaultPrivate,
  privacyReady,
  draft,
  seedVersion = 0,
  onAdded,
  onLeave,
  onSubmitDraft,
  initialName = "",
  renderContent,
}: {
  familyId: string;
  memberId: string;
  kind: "supplement" | "medication";
  defaultPrivate: boolean;
  /** The family default has settled (known, or failed): the toggle and Save wait for it. */
  privacyReady: boolean;
  /** A draft host's item: the fields start from it (this tab mounts afresh each time it opens). */
  draft?: SupplementDraft;
  /** Moves on each open of the dialog: the tab reseeds from the draft then (unless a save is unresolved). */
  seedVersion?: number;
  onAdded: () => void;
  /** Closes the dialog on the way to an existing entry; what was typed is still here on return. */
  onLeave: () => void;
  /** Collect mode: hand the body over instead of adding it. */
  onSubmitDraft?: (body: SupplementCreateBody) => void;
  initialName?: string;
  /** `unresolved`: this tab holds a save whose answer never arrived. */
  renderContent: (content: ReactNode, unresolved: boolean) => ReactNode;
}) {
  const qc = useQueryClient();
  const [name, setName] = useState(initialName || (draft?.name ?? ""));
  const [brand, setBrand] = useState(draft?.brand ?? "");
  // A named draft was saved from these fields, so one without a dose was saved as not known.
  const [dose, setDose] = useState(() => doseDraft(draft?.dose, draft?.dose_unit, !!draft?.name?.trim()));
  const [form, setForm] = useState(draft?.form ?? "");
  const [sourceUrl, setSourceUrl] = useState(draft?.source_url ?? "");
  const [route, setRoute] = useState(draft?.route ?? "");
  const [prescriber, setPrescriber] = useState(draft?.prescriber ?? "");
  const [nutrients, setNutrients] = useState<Record<string, string>>(() =>
    fromNutrients(draft?.nutrients),
  );
  const [regimen, setRegimen] = useState<RegimenState>(() => draftRegimen(draft));
  // A shown "on" is sent; "off" that nobody chose is left out, for the server to decide. The Inbox has
  // its own Keep private, so a collected body always says.
  const keepPrivate = regimen.keepPrivate ?? (defaultPrivate || (onSubmitDraft ? false : null));
  const [saveToCatalog, setSaveToCatalog] = useState(false);
  // An explicit class wins; supplements otherwise follow the name, medications default to Other.
  // A draft's class that its own name gives anyway was never chosen, so it follows a rename (as on
  // Android/iOS).
  const classOf = (n: string) => (kind === "medication" ? "other" : classifySupplement(n));
  const [classOverride, setClassOverride] = useState(() =>
    draft?.supplement_class && draft.supplement_class !== classOf(draft.name ?? "") ? draft.supplement_class : "",
  );
  const effectiveClass = classOverride || classOf(name);
  // A draft picked from the catalogue keeps its UNII code while it still names that item.
  const uniiCode = draft?.unii_code && name.trim() === (draft.name ?? "").trim() ? draft.unii_code : null;
  const isMed = kind === "medication";
  // The last "Save to my …" parent sent, for ONE session epoch, family and person (`scope`): its key
  // follows nextCatalogParentKey, and a confirmed one skips its POST for the same entry attempt.
  const parentScope = `${sessionEpoch()}|${familyId}|${memberId}`;
  const catalogParent = useRef<{ key: string; body: Parameters<typeof api.createCustomSupplement>[1]; scope: string;
    refused?: boolean; confirmedId?: string | null; entryKey?: string | null } | null>(null);

  const parsedDose = doseOf(dose);
  const invalid = !parsedDose || courseBlocked(regimen) || invalidNutrients(nutrients);

  const addErrorId = useId();
  // "Save to my supplements": the catalogue parent is its own create with its own frozen key.
  const add = useFormWrite<{ payload: SupplementWriteBody; catalog?: { body: Parameters<typeof api.createCustomSupplement>[1]; key: string } }, Awaited<ReturnType<typeof api.addSupplement>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: "supplements" },
    send: async ({ owner, body, key }) => {
      const { catalog } = body;
      // A confirmed parent is never recreated for the same entry attempt (only the regimen child's
      // answer was lost). TWIN: mobile `confirmedId` skip.
      const held = catalogParent.current;
      const confirmedHere = !!catalog && held?.key === catalog.key && !!held.confirmedId && held.entryKey === key;
      if (catalog && !confirmedHere) {
        try {
          const parent = await api.createCustomSupplement(owner.familyId, catalog.body, { idempotencyKey: catalog.key });
          if (catalogParent.current?.key === catalog.key) catalogParent.current = { ...catalogParent.current, confirmedId: parent.id, entryKey: key, refused: false };
        } catch (err) {
          // A definitive refusal filed nothing: the next save mints a new parent key (refused wins;
          // TWIN: mobile SupplementCatalogParent.refused).
          if (err instanceof ApiError && err.status >= 400 && err.status < 500 && catalogParent.current?.key === catalog.key) {
            catalogParent.current = { ...catalogParent.current, refused: true, confirmedId: null };
          }
          throw err;
        }
      }
      return { outcome: "confirmed", result: await sendRegimen(body.payload, (payload) => api.addSupplement(owner.familyId, payload, { idempotencyKey: key })) };
    },
    failureMessage: refusalMessage,
    onAcknowledged: (_ack, snapshot) => {
      catalogParent.current = null;
      void qc.invalidateQueries({ queryKey: ["supplement-catalog", snapshot.owner.familyId] });
      toast.success(regimenVocabulary(kind).added); onAdded();
    },
  });
  // One taken back from the duplicate review stored nothing.
  const unresolved = !!add.snapshot && add.phase !== "editing";
  const timing = useTimingRefusal(add, regimen.schedule);
  const addButton = useRef<HTMLButtonElement>(null);
  const duplicate = createDuplicateReview(add, (b) => b.payload, (b, payload) => ({ ...b, payload }));
  const viewingExisting = useRef(false);

  const latestCustom = useRef({ draft, initialName });
  latestCustom.current = { draft, initialName };
  const seededCustom = useRef(seedVersion);
  useEffect(() => {
    if (seededCustom.current === seedVersion) return;
    seededCustom.current = seedVersion;
    // An unresolved create keeps its fields and its frozen attempt, and so does a visit to an
    // existing entry. One taken back from the duplicate review stored nothing: it ends with the dialog.
    const viewing = viewingExisting.current;
    viewingExisting.current = false;
    if (add.snapshot && (viewing || add.phase !== "editing")) return;
    add.clear();
    const { draft: d, initialName: n } = latestCustom.current;
    setName(n || (d?.name ?? ""));
    setBrand(d?.brand ?? "");
    setDose(doseDraft(d?.dose, d?.dose_unit, !!d?.name?.trim()));
    setForm(d?.form ?? "");
    setSourceUrl(d?.source_url ?? "");
    setRoute(d?.route ?? "");
    setPrescriber(d?.prescriber ?? "");
    setNutrients(fromNutrients(d?.nutrients));
    setRegimen(draftRegimen(d));
    setSaveToCatalog(false);
    setClassOverride(d?.supplement_class && d.supplement_class !== classOf(d.name ?? "") ? d.supplement_class : "");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seedVersion]);

  useEffect(() => { if (initialName && !add.snapshot) setName(initialName); }, [initialName, add.snapshot]);
  const saving = add.editsLocked;
  // An attempt waiting for its answer shows what Retry sends, not a setting read since.
  const shownDefault = add.editsLocked && add.snapshot ? !!add.snapshot.body.payload.exclude_from_processing : defaultPrivate;
  const submit = async () => {
    if (saving || !privacyReady || !name.trim() || invalid || supplyBlocked(regimen, form.trim() || null, !!onSubmitDraft)) return;
    // Keep both writes on the same validated draft across the catalog await.
    // Twins: Android SupplementsScreen.kt / iOS SupplementDialogs.swift AddSupplementDialog.
    const body = buildCreateBody(
      memberId,
      kind,
      {
        name: name.trim(),
        brand: brand.trim() || null,
        ...parsedDose,
        form: form.trim() || null,
        source_url: sourceUrl.trim() || null,
        route: route.trim() || null,
        prescriber: prescriber.trim() || null,
        nutrients: toNutrients(nutrients),
        supplement_class: effectiveClass,
        unii_code: uniiCode,
        unii_display: uniiCode ? (draft?.unii_display ?? null) : null,
      },
      { ...regimen, keepPrivate },
      draft?.started_on ?? todayIso(),
    );
    // Collect mode hands the body to the host; nothing is written, not the catalogue copy either.
    if (onSubmitDraft) {
      onSubmitDraft(body);
      return;
    }
    const catalogBody = saveToCatalog ? {
      kind, name: name.trim(), default_dose: parsedDose.dose, default_unit: parsedDose.dose_unit,
      form: form.trim() || null, category: effectiveClass,
    } : undefined;
    // Another session epoch, family or person never inherits a parent (nextCatalogParentKey decides
    // the rest: refused → new; confirmed → kept for this entry attempt only; identical → reused).
    const prior = catalogParent.current?.scope === parentScope ? catalogParent.current : null;
    const parent = catalogBody && { key: nextCatalogParentKey(prior, catalogBody, add.snapshot?.key, newIdempotencyKey), body: catalogBody };
    // A kept key keeps its parent (and its confirmed/refused state); a new key is a new parent.
    catalogParent.current = parent ? (prior && prior.key === parent.key ? prior : { ...parent, scope: parentScope }) : prior;
    const captured = { payload: body, catalog: parent };
    // A sent value stays on the toggle, whatever the default does meanwhile.
    setRegimen((r) => ({ ...r, keepPrivate }));
    add.correct(captured); void add.submit(captured);
  };

  return renderContent((
    <>
    <fieldset className="mt-3 space-y-3" disabled={saving} aria-describedby={addErrorId}>
      <Field label="Name" htmlFor="cs-name">
        <Input
          id="cs-name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder={isMed ? "e.g. Metformin" : "e.g. Vitamin C"}
        />
      </Field>
      <RegimenDoseFields value={dose} onChange={setDose} idPrefix="cs" />
      {/* What a dose adds to the day's nutrient totals — a supplement's question, not a
          medication's. */}
      {!isMed && (
        <NutrientContribFields
          value={nutrients}
          onChange={setNutrients}
          name={name}
          dose={dose}
        />
      )}
      <RegimenFields state={regimen} onChange={setRegimen} idPrefix="as-custom" kind={kind} defaultPrivate={shownDefault} privacyReady={privacyReady} hideKeepPrivate={!!onSubmitDraft}
        hideSupply={!!onSubmitDraft} form={form.trim() || null} refusal={timing.refusal} onRefusalResolved={timing.resolve} />
      <Disclosure label="More details (optional)">
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <Field label="Brand" htmlFor="cs-brand">
              <Input id="cs-brand" value={brand} onChange={(e) => setBrand(e.target.value)} />
            </Field>
            <Field label="Form" htmlFor="cs-form">
              <Input id="cs-form" value={form} onChange={(e) => setForm(e.target.value)} placeholder="tablet, capsule…" />
            </Field>
          </div>
          <Field label="Class" htmlFor="cs-class" hint={isMed ? undefined : "Auto-detected from the name; change if needed."}>
            <Select
              id="cs-class"
              value={effectiveClass}
              onChange={(e) => setClassOverride(e.target.value)}
            >
              {(kind === "medication" ? Object.keys(MEDICATION_CLASS_LABELS) : SUPPLEMENT_CLASSES).map((c) => (
                <option key={c} value={c}>
                  {regimenClassLabel(kind, c)}
                </option>
              ))}
            </Select>
          </Field>
          {isMed && (
            <div className="grid grid-cols-2 gap-3">
              <Field label="Route" htmlFor="cs-route">
                <Input
                  id="cs-route"
                  value={route}
                  onChange={(e) => setRoute(e.target.value)}
                  placeholder="oral, topical, injection…"
                />
              </Field>
              <Field label="Prescriber" htmlFor="cs-prescriber">
                <Input
                  id="cs-prescriber"
                  value={prescriber}
                  onChange={(e) => setPrescriber(e.target.value)}
                  placeholder="Dr Smith"
                />
              </Field>
            </div>
          )}
          <Field label="Source URL" htmlFor="cs-source" hint="Product or info link.">
            <Input
              id="cs-source"
              type="url"
              inputMode="url"
              value={sourceUrl}
              onChange={(e) => setSourceUrl(e.target.value)}
              placeholder="https://…"
            />
          </Field>
        </div>
      </Disclosure>
      {/* A write of its own, outside the item's body — a draft has no request to carry it. */}
      {!onSubmitDraft && (
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={saveToCatalog}
            onChange={(e) => setSaveToCatalog(e.target.checked)}
          />
          Save to my {isMed ? "medications" : "supplements"} for next time
        </label>
      )}
      <Button
        ref={addButton}
        className="w-full"
        disabled={saving || !privacyReady || invalid || !name.trim() || !!timing.refusal || !!scheduleProblem(regimen.schedule)
          || supplyBlocked(regimen, form.trim() || null, !!onSubmitDraft)}
        onClick={submit}
      >
        {saving && <Spinner className="size-4 text-primary-foreground" />}
        {regimenVocabulary(kind).add}
      </Button>
    </fieldset>
    {!duplicate.review && <FormWriteError id={addErrorId} write={{ ...add, canRetry: add.canRetry && !timing.refused }} onRetry={add.retry}
        onStartNewAfterReview={timing.refused ? undefined : add.startNewAfterReview} />}
    <SavedRegimenLink failure={add.failure} kind={kind} onLeave={onLeave} />
    <RegimenDuplicateReview familyId={familyId} review={duplicate.review} returnFocus={addButton}
      onConfirm={duplicate.confirm} onBack={duplicate.back} onLeave={() => { viewingExisting.current = true; duplicate.back(); onLeave(); }} />
    </>
  ), unresolved);
}

/** The edit dialog's form: each field as its input holds it. */
interface EditFields {
  name: string;
  brand: string;
  dose: DoseDraft;
  form: string;
  sourceUrl: string;
  route: string;
  prescriber: string;
  regimen: RegimenState;
  notes: string;
  nutrients: Record<string, string>;
  // A hand-picked class; "" = the class the name gives.
  classOverride: string;
}

/** The edit form as it opens on `s`. */
const editFields = (s: Supplement): EditFields => ({
  name: s.name,
  brand: s.brand ?? "",
  dose: doseDraft(s.dose, s.dose_unit, true),
  form: s.form ?? "",
  sourceUrl: s.source_url ?? "",
  route: s.route ?? "",
  prescriber: s.prescriber ?? "",
  regimen: defaultRegimen(s),
  notes: s.notes ?? "",
  nutrients: fromNutrients(s.nutrients),
  classOverride: s.supplement_class ?? "",
});

const sameDose = (a: DoseDraft, b: DoseDraft) => a.amount === b.amount && a.unit === b.unit && a.unknown === b.unknown;

/** The PATCH body the edit form makes — and, in collect mode, exactly what the host gets. A course
 *  is dated from `startISO`: its latest period's start (`courseStart`), else today. `baseline` is the schedule the form
 *  opened with (left untouched, it is not sent); `classChanged` false leaves the class out. The dose
 *  pair is left out while it still equals `openedDose`, so an old half-filled one stays as stored;
 *  without `openedDose` it is always there, as the form holds it. Clearing a dose sends two nulls. */
const editBody = (
  f: EditFields,
  startISO: string,
  { isMed, openedDose = null, baseline = null, classChanged = true }: {
    isMed: boolean; openedDose?: DoseDraft | null; baseline?: DoseSchedule | null; classChanged?: boolean;
  },
) => ({
  name: f.name.trim(),
  brand: f.brand.trim() || null,
  ...(openedDose && sameDose(f.dose, openedDose) ? {}
    : doseOf(f.dose) ?? { dose: parseNumber(f.dose.amount), dose_unit: f.dose.unit.trim() || null }),
  form: f.form.trim() || null,
  route: f.route.trim() || null,
  prescriber: f.prescriber.trim() || null,
  source_url: f.sourceUrl.trim() || null,
  notes: f.notes.trim() || null,
  nutrients: toNutrients(f.nutrients),
  ...(classChanged ? { supplement_class: f.classOverride || (isMed ? "other" : classifySupplement(f.name)) } : {}),
  ...regimenBody(f.regimen, startISO, baseline, f.form.trim() || null),
});

/** What the edit dialog's body reads from the item itself rather than the form, taken when the
 *  dialog opens: the day a course's length counts from (`editBody`'s `startISO`), and the
 *  class and dose the "changed" tests compare with. */
const openedItem = (s: Supplement) => ({
  startedOn: courseStart(s.started_on, s.spans) ?? todayIso(),
  supplementClass: s.supplement_class ?? "",
  dose: editFields(s).dose,
});

/** A supplement as the edit dialog below saves it untouched: every field its body sends, as an
 *  unchanged form sends it. That can differ from what is stored without the person changing
 *  anything: a pre-schedule row opens migrated (an untimed dose of a reminding row gets a time; its
 *  legacy time of day becomes dose 1's label, or goes once a dose says when), a zoneless schedule
 *  takes the editor's zone, a phone's "no_preference" food relationship saves as none, and
 *  text is trimmed (Android keeps a keyboard's trailing space in form, unit and notes). A draft host
 *  compares the dialog's body with this, not with the stored record (the Inbox's medication change,
 *  `medicationChanges` in components/inbox/RecordDrafts.tsx). This helper covers every field the
 *  body sends. Its twins, Android ui/SupplementsScreen.kt and iOS Screens/SupplementDialogs.swift
 *  `supplementAsEdited`, each cover the schedule, `timing` and exactly the text transforms their own
 *  dialog's body applies (a trim, a blank to null). Those bodies otherwise send the stored value,
 *  bar a zero nutrient, which they drop (no editor writes one). */
export function supplementAsEdited(s: Supplement): Supplement {
  // An untouched Track supply section sends no supply, and a draft host's editor has none:
  // the record as edited keeps its own.
  const { supply: _untouched, ...body } = editBody(editFields(s), courseStart(s.started_on, s.spans) ?? todayIso(), { isMed: s.kind === "medication" });
  return { ...s, ...body };
}

/** Edit an existing supplement or medication — name/brand/dose/form/schedule. In collect mode
 *  (`onSubmitDraft`) the PATCH body goes to the host instead of the API. */
function EditSupplementDialog({
  familyId,
  memberId,
  memberName,
  isDeceased = false,
  supplement,
  open,
  setOpen,
  onSaved,
  trigger,
  hideTrigger = false,
  onSubmitDraft,
}: {
  familyId: string;
  memberId: string;
  memberName?: string;
  isDeceased?: boolean;
  supplement: Supplement;
  open: boolean;
  setOpen: (o: boolean) => void;
  onSaved: () => void;
  trigger?: ReactNode;
  hideTrigger?: boolean;
  onSubmitDraft?: (body: SupplementUpdateBody) => void;
}) {
  const [fields, setFields] = useState<EditFields>(() => editFields(supplement));
  const { name, brand, dose, form, sourceUrl, route, prescriber, regimen, notes, nutrients, classOverride } =
    fields;
  const set =
    <K extends keyof EditFields>(key: K) =>
    (value: EditFields[K]) =>
      setFields((f) => ({ ...f, [key]: value }));
  // The schedule as the editor opened it: left untouched, it is not sent (and not re-checked).
  const [baseline, setBaseline] = useState<DoseSchedule | null>(() => editFields(supplement).regimen.schedule);
  // The rest of what the body reads from the item, also as the editor opened it: a refetch while
  // the dialog is open (the echo of a save whose answer was lost) must not change an unchanged
  // Save's body, or it would go out under a new key (`editAttemptKey`).
  const [opened, setOpened] = useState(() => openedItem(supplement));
  const [refusal, setRefusal] = useState<ScheduleTimingRefusal | null>(null);
  const isMed = supplement.kind === "medication";
  const effectiveClass = classOverride || (isMed ? "other" : classifySupplement(name));
  // The item's own kind, not the host page's: the person-page stack edits both kinds.
  const kind = isMed ? "medication" : "supplement";

  // Reset the form to the latest supplement each time it opens — and only then, so a host
  // re-render (a new object for the same item) never overwrites an edit in progress
  // (AddEventDialog's rule).
  const wasOpen = useRef(open);
  // The PATCH last sent and not yet resolved, kept while the dialog stays open. The body can
  // carry a supply count, which a blind re-send would record twice, so an unchanged Save after a
  // lost answer replays under the same key (`editAttemptKey`); any other body is a new attempt.
  const pending = useRef<EditAttempt | null>(null);
  // The duplicate review that attempt confirmed. The attempt is named by the form's own body, so
  // an unchanged Save after a lost confirmation sends the confirmation again under its key.
  const pendingReview = useRef<DuplicateReview | null>(null);
  const [asked, setAsked] = useAskedReview<DuplicateReview>();
  const saveButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (open && !wasOpen.current) {
      const openedFields = editFields(supplement);
      setFields(openedFields);
      setBaseline(openedFields.regimen.schedule);
      setOpened(openedItem(supplement));
      setRefusal(null);
      setAsked(null);
      pending.current = null;
    }
    wasOpen.current = open;
  }, [open, supplement, setAsked]);

  const invalid = (!sameDose(dose, opened.dose) && !doseOf(dose)) || courseBlocked(regimen) || invalidNutrients(nutrients);

  // The PATCH body. The class is sent only when the person changed it; an untouched schedule is
  // omitted (see `regimenBody`).
  const body = (): SupplementWriteBody & SupplementUpdateBody =>
    editBody(fields, opened.startedOn, {
      isMed: supplement.kind === "medication",
      // A draft host compares the whole body with the as-edited record, so it always gets the dose
      // and the schedule.
      openedDose: onSubmitDraft ? null : opened.dose,
      baseline: onSubmitDraft ? null : baseline,
      classChanged: !!onSubmitDraft || classOverride !== opened.supplementClass,
    });

  const save = useMutation({
    mutationFn: (review: DuplicateReview | null) => {
      const plain = body();
      const attempt = editAttemptKey(pending.current, JSON.stringify(plain));
      const confirmed = review ?? (attempt.key === pending.current?.key ? pendingReview.current : null);
      pending.current = attempt;
      pendingReview.current = confirmed;
      return sendRegimen(confirmingDuplicate(plain, confirmed), (b) => api.updateSupplement(familyId, supplement.id, b, { idempotencyKey: attempt.key }));
    },
    onSuccess: () => {
      pending.current = null;
      toast.success("Updated");
      onSaved();
      setOpen(false);
    },
    onError: (err) => {
      // DossierMD's own refusal stored nothing: the next Save is a new attempt. A lost answer
      // (transport, deadline, 5xx) keeps the attempt, so the same body replays under its key.
      if (!outcomeUnknown(err)) pending.current = null;
      // A typed timing refusal keeps the form as typed and asks about the refused slot;
      // nothing is re-sent until the person chooses and saves again.
      const timing = err instanceof ApiError && err.status === 422 ? scheduleTimingRefusal(err.detail) : null;
      // Giving a finished course more days starts it again.
      const review = duplicateReview(err, supplement);
      if (timing) setRefusal(timing);
      else if (review) setAsked(review);
      else toast.error(err instanceof ApiError ? err.message : "Could not save.");
    },
  });
  const scheduleBlock = scheduleSaveProblem(regimen.schedule, baseline);
  // Pending only while it still names a slot of this draft (see `pendingRefusal`).
  const activeRefusal = pendingRefusal(refusal, regimen.schedule);

  // memberId is part of the cache key the parent invalidates; touch it to keep the
  // signature uniform with the add path.
  void memberId;

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      {!hideTrigger && (
        <DialogTrigger asChild>
          {trigger ?? (
            <Button variant="ghost" size="sm">
              <Pencil className="size-4" /> Edit
            </Button>
          )}
        </DialogTrigger>
      )}
      <DialogContent>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (invalid || activeRefusal || scheduleBlock || supplyBlocked(regimen, form.trim() || null, !!onSubmitDraft)) return;
            if (onSubmitDraft) {
              onSubmitDraft(body());
              setOpen(false);
              return;
            }
            save.mutate(null);
          }}
        >
          <DialogHeader>
            <DialogTitle>Edit {kind}</DialogTitle>
            <DialogDescription>
              {memberName ? `For ${memberName}. ` : ""}Update the details of this {kind}.
            </DialogDescription>
          </DialogHeader>
          {isDeceased && memberName && (
            <p className="mt-2 rounded-md border border-ochre/40 bg-ochre-tint px-3 py-2 text-xs text-foreground">
              {memberName} is marked deceased — changes only update historical records.
            </p>
          )}
          <div className="mt-4 space-y-3">
            <Field label="Name" htmlFor="es-name">
              <Input id="es-name" value={name} onChange={(e) => set("name")(e.target.value)} />
            </Field>
            <RegimenDoseFields value={dose} onChange={set("dose")} idPrefix="es" />
            {/* A supplement's question, not a medication's — as on the add form. Hidden, not
                cleared: the stored values still ride the save. */}
            {!isMed && (
              <NutrientContribFields
                value={nutrients}
                onChange={set("nutrients")}
                name={name}
                dose={dose}
              />
            )}
            <RegimenFields state={regimen} onChange={set("regimen")} idPrefix="es" kind={kind} hideKeepPrivate={!!onSubmitDraft}
              hideSupply={!!onSubmitDraft} form={form.trim() || null} originalSchedule={baseline} refusal={activeRefusal} onRefusalResolved={() => {
                setRefusal(null);
                // An explicit timing choice is a schedule change: always sent, always checked.
                setBaseline(null);
              }} />
            <Disclosure label="More details (optional)">
              <div className="space-y-3">
                <div className="grid grid-cols-2 gap-3">
                  <Field label="Brand" htmlFor="es-brand">
                    <Input id="es-brand" value={brand} onChange={(e) => set("brand")(e.target.value)} />
                  </Field>
                  <Field label="Form" htmlFor="es-form">
                    <Input id="es-form" value={form} onChange={(e) => set("form")(e.target.value)} />
                  </Field>
                </div>
                <Field label="Class" htmlFor="es-class">
                  <Select
                    id="es-class"
                    value={effectiveClass}
                    onChange={(e) => set("classOverride")(e.target.value)}
                  >
                    {classOverride && !(isMed ? Object.keys(MEDICATION_CLASS_LABELS) : [...SUPPLEMENT_CLASSES]).includes(classOverride) && (
                      <option value={classOverride}>{regimenClassLabel(kind, classOverride)}</option>
                    )}
                    {(kind === "medication" ? Object.keys(MEDICATION_CLASS_LABELS) : SUPPLEMENT_CLASSES).map((c) => (
                      <option key={c} value={c}>
                        {regimenClassLabel(kind, c)}
                      </option>
                    ))}
                  </Select>
                  {classOverride && !(isMed ? Object.keys(MEDICATION_CLASS_LABELS) : [...SUPPLEMENT_CLASSES]).includes(classOverride) && (
                    <p className="text-xs text-muted-foreground">Review class</p>
                  )}
                </Field>
                {supplement.unii_code && (
                  <p className="text-xs text-muted-foreground">
                    Coded as UNII{" "}
                    <span className="font-medium text-foreground">{supplement.unii_code}</span>
                    {supplement.unii_display ? ` · ${supplement.unii_display}` : ""}
                  </p>
                )}
                {isMed && (
                  <div className="grid grid-cols-2 gap-3">
                    <Field label="Route" htmlFor="es-route">
                      <Input
                        id="es-route"
                        value={route}
                        onChange={(e) => set("route")(e.target.value)}
                        placeholder="oral, topical…"
                      />
                    </Field>
                    <Field label="Prescriber" htmlFor="es-prescriber">
                      <Input
                        id="es-prescriber"
                        value={prescriber}
                        onChange={(e) => set("prescriber")(e.target.value)}
                        placeholder="Dr Smith"
                      />
                    </Field>
                  </div>
                )}
                <Field label="Source URL" htmlFor="es-source">
                  <Input
                    id="es-source"
                    type="url"
                    inputMode="url"
                    value={sourceUrl}
                    onChange={(e) => set("sourceUrl")(e.target.value)}
                    placeholder="https://…"
                  />
                </Field>
                <Field label="Notes" htmlFor="es-notes">
                  <Input id="es-notes" value={notes} onChange={(e) => set("notes")(e.target.value)} />
                </Field>
              </div>
            </Disclosure>
            <Button
              ref={saveButton}
              type="submit"
              className="w-full"
              disabled={save.isPending || invalid || !name.trim() || !!activeRefusal || !!scheduleBlock
                || supplyBlocked(regimen, form.trim() || null, !!onSubmitDraft)}
            >
              {save.isPending && <Spinner className="size-4 text-primary-foreground" />}
              Save changes
            </Button>
          </div>
        </form>
        <RegimenDuplicateReview familyId={familyId} review={asked} restart returnFocus={saveButton}
          onConfirm={(review) => { setAsked(null); save.mutate(review); }}
          onBack={() => setAsked(null)}
          onLeave={() => { setAsked(null); setOpen(false); }} />
      </DialogContent>
    </Dialog>
  );
}
