import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Check, FileText, Heart, HeartPulse, Ruler, Users } from "lucide-react";
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { BrandMark } from "@dossiermd/shared/brand/BrandMark";
import { AuthHalo } from "@/components/AuthLayout";
import { useRouteFocus } from "@/components/RouteFocus";
import { useSettingsDraftGuard } from "@/components/settings/SettingsDraftGuard";
import { useSignOutConfirm } from "@/components/SignOutConfirm";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api } from "@/lib/api";
import { useUnitCapabilities } from "@/lib/capabilities";
import { useFeatureFlagState } from "@/lib/featureFlags";
import { birthYearProblem } from "@/lib/lifeDates";
import { onboardingStatus } from "@/lib/onboarding";
import { availableGoals, FIRST_STEPS_KEY, GOAL_COPY, GOAL_IDS, normalizeGoals, type GoalId } from "@/lib/onboardingGoals";
import { useUnitRole } from "@/lib/roles";
import type { BiologicalSex, Me, Member } from "@/lib/types";
import { hasPrivateOmitted } from "@/lib/privateOmitted";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { cn, today } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

// TWIN: Android ui/OnboardingScreens.kt ↔ iOS Screens/Onboarding.swift — the pages, their copy and
// what each saves.

/**
 * Whether this account is new: no measurement units, never set up, and nothing in it. The units are
 * the first thing setup saves, so an account that has them was set up before. A read that has not
 * answered is a wait, never "none". An account that can't be new runs none of the reads.
 * TWIN: Android `OpenWelcomeSetupWhenNew` ↔ iOS `opensWelcomeSetup`.
 */
function useIsNewAccount(): boolean {
  const { user } = useAuth();
  const { activeUnit } = useUnit();
  const { canEdit } = useUnitRole();
  const familyId = activeUnit?.id;
  const enabled = canEdit && !!familyId && !!user?.disclaimer_acknowledged_at
    && !user.unit_system && onboardingStatus(user, "welcome") === undefined;

  const members = useQuery({ queryKey: ["members", familyId], queryFn: () => api.listMembers(familyId!), enabled });
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId, "setup-probe"],
    queryFn: ({ signal }) => api.listRecords(familyId!, { limit: 1 }, signal),
    enabled,
  });
  const measurements = useQuery({
    queryKey: ["measurements", familyId, "setup-probe"],
    queryFn: () => api.listMeasurements(familyId!, { limit: 1 }),
    enabled,
  });
  const documents = useFeatureQuery(["documents"], {
    queryKey: ["documents", familyId, { ungrouped: true }],
    queryFn: ({ signal }) => api.listDocuments(familyId!, { ungrouped: true }, signal),
    enabled,
  });
  const collections = useFeatureQuery(["documents"], {
    queryKey: ["collections", familyId],
    queryFn: ({ signal }) => api.listCollections(familyId!, undefined, signal),
    enabled,
  });
  const medications = useFeatureQuery(["medications"], {
    queryKey: ["supplements", familyId, "setup-probe"],
    queryFn: ({ signal }) => api.listSupplements(familyId!, { kind: "medication", include_inactive: true }, signal),
    enabled,
  });
  // A switched-off page is never read: that is an answer. Not knowing yet whether it is on is a wait.
  const { flag, raw } = useFeatureFlagState();
  const answered = raw !== undefined && members.isSuccess && records.isSuccess && measurements.isSuccess
    && (!flag("documents") || (documents.isSuccess && collections.isSuccess))
    && (!flag("medications") || medications.isSuccess);
  // A private entry this device can't open is left out of the answer, but the account holds it.
  return enabled && answered && members.data.length <= 1
    && !hasPrivateOmitted(["records", "documents", "collections", "supplements"], null, familyId)
    && [records, measurements, documents, collections, medications].every((q) => (q.data?.length ?? 0) === 0);
}

const LaunchSetup = createContext<() => void>(() => {});

/** Open setup again (Settings → Replay setup). */
export function useLaunchSetup(): () => void {
  return useContext(LaunchSetup);
}

/**
 * Opens setup by itself, once, for a new account, and stands it in for the app. Mounted around the
 * whole shell, so it doesn't matter which page the person landed on.
 */
export function WelcomeSetupProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const { canEdit } = useUnitRole();
  const isNew = useIsNewAccount();
  // It belongs to one account, so it never carries over to the next.
  const [openFor, setOpenFor] = useState<string | null>(null);
  const autoOpened = useRef(false);
  useEffect(() => {
    if (!isNew || autoOpened.current || !user) return;
    autoOpened.current = true;
    setOpenFor(user.id);
  }, [isNew, user]);
  const open = canEdit && !!user && openFor === user.id;
  return (
    <LaunchSetup.Provider value={() => setOpenFor(user?.id ?? null)}>
      {/* The shell behind stays mounted (a page's typed input is kept) but is neither shown,
          focusable nor read out. */}
      <div className={open ? "hidden" : "contents"}>{children}</div>
      {open && <WelcomeSetup key={user.id} user={user} onClose={() => setOpenFor(null)} />}
    </LaunchSetup.Provider>
  );
}

/** First-run setup: three questions on a page of its own. Only the units are required. */
export function WelcomeSetup({ user, onClose }: { user: Me; onClose: () => void }) {
  const [page, setPage] = useState(0);
  const { requestHeadingFocus } = useRouteFocus();
  const root = useRef<HTMLDivElement>(null);
  // A page moves focus itself: to its heading on every question, and back to whatever opened it (or
  // the app's content) when it closes.
  useEffect(() => { root.current?.querySelector("h1")?.focus(); }, [page]);
  const opener = useRef(document.activeElement as HTMLElement | null);
  const leave = useRef(requestHeadingFocus);
  leave.current = requestHeadingFocus;
  useEffect(() => () => {
    const back = opener.current;
    requestAnimationFrame(() => {
      if (back && back !== document.body) back.focus();
      if (!back || back === document.body || document.activeElement !== back) leave.current();
    });
  }, []);
  // Setup opened again from Settings can be left; the first time the units are needed.
  const back = page > 0 ? () => setPage(page - 1) : user.unit_system ? onClose : null;
  return (
    <div ref={root} className="relative min-h-screen bg-background">
      <AuthHalo />
      {page === 0 ? <UnitsPage user={user} onBack={back} onDone={() => setPage(1)} />
        : page === 1 ? <AboutYouPage onBack={back} onDone={() => setPage(2)} />
        : <GoalsPage user={user} onBack={back} onClose={onClose} />}
    </div>
  );
}

/** One question: how far along, a title, a line of explanation, the answers and its button. */
function SetupPage({ step, title, intro, onBack, error, children, actions }: {
  step: number;
  title: string;
  intro: string;
  onBack: (() => void) | null;
  error: string | null;
  children: ReactNode;
  actions: ReactNode;
}) {
  return (
    <main aria-labelledby="setup-title" className="relative mx-auto flex max-w-md flex-col gap-5 px-6 pb-12 pt-6">
      <div className="flex min-h-[44px] items-center gap-3">
        {onBack
          ? <Button variant="ghost" size="icon" aria-label="Back" onClick={onBack}><ArrowLeft /></Button>
          : <BrandMark boxed size={40} />}
        <div role="img" aria-label={`Step ${step} of 3`} className="flex flex-1 items-center gap-1.5">
          {[1, 2, 3].map((n) => (
            <span key={n} className={cn("h-1.5 flex-1 rounded-full", n <= step ? "bg-primary" : "bg-muted")} />
          ))}
        </div>
      </div>
      <div>
        <h1 id="setup-title" tabIndex={-1}
          className="font-serif text-[30px] font-semibold leading-tight tracking-tight focus-visible:ring-0 focus-visible:ring-offset-0">
          {title}
        </h1>
        <p className="mt-2 text-sm text-muted-foreground">{intro}</p>
      </div>
      {children}
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <div className="flex flex-col gap-2">{actions}</div>
    </main>
  );
}

/** An answer drawn as a card over a real radio button or checkbox. */
function AnswerCard({ type, icon, title, note, checked, disabled, onChange }: {
  type: "radio" | "checkbox";
  icon: ReactNode;
  title: string;
  note: string;
  checked: boolean;
  disabled: boolean;
  onChange: () => void;
}) {
  return (
    <label className={cn(
      "flex cursor-pointer items-center gap-3 rounded-2xl border p-4 text-left focus-within:ring-2 focus-within:ring-ring",
      checked ? "border-primary bg-primary/10" : "bg-card hover:bg-accent",
    )}>
      <input type={type} name={type === "radio" ? "setup-units" : undefined} className="sr-only"
        checked={checked} disabled={disabled} onChange={onChange} />
      <span aria-hidden="true" className="text-primary [&_svg]:size-5">{icon}</span>
      <span className="min-w-0 flex-1">
        <span className="block text-[15px] font-semibold">{title}</span>
        <span className="block text-xs text-muted-foreground">{note}</span>
      </span>
      <Check aria-hidden="true" className={cn("size-5 shrink-0 text-primary", !checked && "invisible")} />
    </label>
  );
}

type UnitSystem = "metric" | "imperial";
const UNITS: { value: UnitSystem; title: string; note: string }[] = [
  { value: "metric", title: "Metric", note: "kg, cm, °C" },
  { value: "imperial", title: "Imperial", note: "lb, in, °F" },
];

function UnitsPage({ user, onBack, onDone }: { user: Me; onBack: (() => void) | null; onDone: () => void }) {
  const { saveSettingsProfile, logout } = useAuth();
  const { askSignOut, signOutConfirm } = useSignOutConfirm();
  const draftGuard = useSettingsDraftGuard();
  const [units, setUnits] = useState<UnitSystem | null>(user.unit_system ?? null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const name = user.display_name.split(" ")[0];
  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await saveSettingsProfile!({
        unit_system: units,
        // The same units again leave a temperature unit chosen in Settings alone.
        ...(units !== user.unit_system && { temperature_unit: units === "imperial" ? "f" : "c" }),
        // From here on Home offers the first steps, also to someone who leaves setup now.
        onboarding: { [FIRST_STEPS_KEY]: "done" },
      });
      onDone();
    } catch {
      setError("Couldn't save your units. Try again.");
      setSaving(false);
    }
  };
  return (
    <SetupPage step={1} title={name ? `Welcome, ${name}` : "Welcome"}
      intro="Which units do you use? You can change this later." onBack={onBack} error={error}
      actions={<>
        <Button size="lg" disabled={!units || saving} onClick={() => void save()}>{saving ? "Saving…" : "Continue"}</Button>
        {/* Until the units are saved the app can't open, so the page offers the account's way out. A
            replay from Settings can have unsaved edits waiting behind it. */}
        {!onBack && <Button variant="ghost" onClick={() => askSignOut(() => {
          if (draftGuard) draftGuard.requestLeave(logout); else logout();
        })}>Sign out</Button>}
        {signOutConfirm}
      </>}>
      <div role="radiogroup" aria-label="Units" className="flex flex-col gap-3">
        {UNITS.map((u) => (
          <AnswerCard key={u.value} type="radio" icon={<Ruler />} title={u.title} note={u.note}
            checked={units === u.value} disabled={saving} onChange={() => { setUnits(u.value); setError(null); }} />
        ))}
      </div>
    </SetupPage>
  );
}

function AboutYouPage({ onBack, onDone }: { onBack: (() => void) | null; onDone: () => void }) {
  const qc = useQueryClient();
  const { activeUnit } = useUnit();
  const familyId = activeUnit!.id;
  const members = useQuery({ queryKey: ["members", familyId], queryFn: () => api.listMembers(familyId) });
  const self: Member | undefined = members.data?.find((m) => m.is_self);
  // Null until typed or picked: what is on record shows until then.
  const [typedYear, setTypedYear] = useState<string | null>(null);
  const [pickedSex, setPickedSex] = useState<string | null>(null);
  const [yearFocused, setYearFocused] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const storedYear = self?.birth_year ? String(self.birth_year) : "";
  const year = typedYear ?? storedYear;
  const sex = pickedSex ?? self?.sex ?? "";
  const problem = birthYearProblem(year, today());
  const save = async () => {
    if (!self) return;
    if (year === storedYear && sex === (self.sex ?? "")) { onDone(); return; }
    setSaving(true);
    setError(null);
    try {
      await api.updateMember(familyId, self.id, {
        birth_year: year ? Number(year) : null,
        sex: (sex || null) as BiologicalSex | null,
      });
      void qc.invalidateQueries({ queryKey: ["members", familyId] });
      onDone();
    } catch {
      setError("Couldn't save. Try again, or skip this for now.");
      setSaving(false);
    }
  };
  return (
    <SetupPage step={2} title="About you" intro="Normal ranges and reminders depend on your age and sex."
      onBack={onBack} error={error ?? (members.isLoadingError ? "Couldn't load your profile details. Try again, or skip this for now." : null)}
      actions={<>
        {members.isLoadingError && (
          <Button variant="outline" size="lg" disabled={members.isFetching} onClick={() => void members.refetch()}>
            {members.isFetching ? "Retrying…" : "Try again"}
          </Button>
        )}
        <Button size="lg" disabled={!self || !!problem || saving} onClick={() => void save()}>{saving ? "Saving…" : "Continue"}</Button>
        <Button variant="ghost" disabled={saving} onClick={onDone}>Skip</Button>
      </>}>
      {/* A full date of birth on record already says the year. A half-typed year isn't a mistake yet. */}
      {!self?.birth_date && <Field label="Birth year" htmlFor="setup-year" error={(yearFocused && year.length < 4 ? null : problem) ?? undefined}>
        <Input id="setup-year" inputMode="numeric" maxLength={4} placeholder="e.g. 1988" value={year} disabled={saving}
          onFocus={() => setYearFocused(true)} onBlur={() => setYearFocused(false)}
          onChange={(e) => { setTypedYear(e.target.value.replace(/\D/g, "")); setError(null); }} />
      </Field>}
      <Field label="Sex" htmlFor="setup-sex">
        <Select id="setup-sex" value={sex} disabled={saving} onChange={(e) => { setPickedSex(e.target.value); setError(null); }}>
          <option value="">Not set</option>
          <option value="female">Female</option>
          <option value="male">Male</option>
          <option value="intersex">Intersex</option>
          <option value="unknown">Unknown</option>
        </Select>
      </Field>
    </SetupPage>
  );
}

const GOAL_ICONS: Record<GoalId, ReactNode> = {
  condition: <Heart />,
  family: <Users />,
  documents: <FileText />,
  everyday: <HeartPulse />,
};

function GoalsPage({ user, onBack, onClose }: { user: Me; onBack: (() => void) | null; onClose: () => void }) {
  const { saveSettingsProfile } = useAuth();
  const { soloMembers } = useUnitCapabilities();
  const [goals, setGoals] = useState<GoalId[]>(() => normalizeGoals(user.goals));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await saveSettingsProfile!({ goals, onboarding: { welcome: "done" } });
      onClose();
    } catch {
      setError("Couldn't save your choices.");
      setSaving(false);
    }
  };
  return (
    <SetupPage step={3} title="What brings you here?" intro="Pick any that fit, or none." onBack={onBack} error={error}
      actions={<>
        <Button size="lg" disabled={saving} onClick={() => void save()}>{saving ? "Saving…" : "Open DossierMD"}</Button>
        {error && <Button variant="ghost" onClick={onClose}>Open without saving</Button>}
      </>}>
      <div role="group" aria-labelledby="setup-title" className="flex flex-col gap-3">
        {availableGoals(soloMembers).map((id) => {
          const on = goals.includes(id);
          return <AnswerCard key={id} type="checkbox" icon={GOAL_ICONS[id]} title={GOAL_COPY[id].title} note={GOAL_COPY[id].blurb}
            checked={on} disabled={saving} onChange={() => {
              setGoals(GOAL_IDS.filter((g) => (g === id ? !on : goals.includes(g))));
              setError(null);
            }} />;
        })}
      </div>
    </SetupPage>
  );
}
