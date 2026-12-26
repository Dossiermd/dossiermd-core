import { useLaunchGettingStarted } from "@/components/GettingStartedWizard";
import { useSettingsDraft, useSettingsDraftGuard } from "@/components/settings/SettingsDraftGuard";
import { useSignOutConfirm } from "@/components/SignOutConfirm";
import { LegalLinks } from "@/components/AccountAcceptanceFields";
import { StickySectionNav } from "@/components/StickySectionNav";
import { SETTINGS_SECTIONS, settingsSectionForArg, type SettingsSectionId } from "@/lib/settingsSections";
import { useUnitCapabilities } from "@/lib/capabilities";
import { OwnerCodeFields } from "@/components/OwnerCodeFields";
import { useReauthOwner } from "@/lib/useOwnerAdmission";
import { SaveReceipt } from "@/components/settings/SaveReceipt";
import { useSettingsSave, useProfileSetting, useFamilySetting } from "@/components/settings/useSettingsSave";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { reauthFactorMessage } from "@/lib/authMessages";
import { reauthErrorMessage } from "@/components/ReauthFields";
import { useReauthPasskey } from "@/lib/useReauthPasskey";
import { EmailInCard } from "@/components/settings/EmailInCard";
import { GeneratedAvatar } from "@/components/GeneratedAvatar";
import { LeaveFamilyDialog } from "@/components/LeaveFamilyDialog";
import { NewOwnerPicker, NoOwnerWarning, RetentionChooser } from "@/components/RetentionChooser";
import { PageHeader } from "@/components/PageHeader";
import { PlanSummaryCard } from "@/components/PlanSummaryCard";
import { UnitSwitcher } from "@/components/UnitSwitcher";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { CardNote, SectionCard, Segmented } from "@/components/ui/section";
import { Switch } from "@/components/ui/switch";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import { renameSelfInFamilies } from "@/lib/selfRename";
import { ERASURE_COPY, STAYS_OPTIONS } from "@/lib/erasure";
import { useUnitRole } from "@/lib/roles";
import type { Schemas } from "@/lib/schema";
import type { NutritionUnits, TaxonomySystem } from "@/lib/types";
import { cn, type DateStyle, formatDateTime, resolveFormatContext, deviceDisplayRuntime, deviceTimeZone, type TimeStyle } from "@/lib/utils";
import { readLegacyFormatPreferences, discardLegacyFormatPreferences } from "@/lib/legacyFormatPreferences";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { COUNTRIES } from "@/lib/countries";
import { CountryField } from "@/components/CountryField";
import { SearchableSelect } from "@/components/ui/searchable-select";
import { getNavCollapsed, setNavCollapsed } from "@/lib/prefs";
import { useOperatorFlag } from "@/lib/featureFlags";
import { HIDEABLE_FEATURES, HIDEABLE_FEATURE_GROUPS } from "@/lib/features";

type UnitSystem = "metric" | "imperial";
import { getSparklineDays, setSparklineDays, SPARKLINE_PERIODS } from "@/lib/prefs";
import { useAuth } from "@/providers/AuthProvider";
import { ACCENTS, useTheme, type Theme } from "@/providers/ThemeProvider";
import { UnitContext, useUnit } from "@/providers/UnitProvider";
import { AiAssistantsPointerCard } from "@/pages/AiAssistantsPage";
import { eeWeb } from "#extension/web";

const THEMES: { value: Theme; label: string }[] = [
  { value: "system", label: "System" },
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
];

// On a phone the control drops below the text when the text's longest word and the control
// can't share a line (the 224px Timezone picker at 320-360px); wider screens are unchanged.
function Row({ title, description, children }: { title: string; description: string; children: React.ReactNode }) {
  return (
    <div role="group" aria-label={title} className="flex items-center justify-between gap-4 py-3 max-sm:flex-wrap max-sm:gap-y-2">
      <div className="max-sm:flex-1">
        <p className="text-sm font-medium">{title}</p>
        <p className="text-sm text-muted-foreground">{description}</p>
      </div>
      {children}
    </div>
  );
}

// The browser's full IANA timezone list (modern browsers); a small fallback otherwise.
const _supportedValuesOf = (Intl as unknown as { supportedValuesOf?: (k: string) => string[] })
  .supportedValuesOf;
const TIMEZONES: string[] =
  typeof _supportedValuesOf === "function"
    ? _supportedValuesOf("timeZone")
    : ["UTC", "Europe/London", "America/New_York", "America/Los_Angeles"];
const DEVICE_TZ = deviceTimeZone() ?? "UTC";
// Strict timezone options, with a leading "device default" so blank (= device-local) stays
// selectable. The backend validates the chosen IANA zone independently.
const TIMEZONE_OPTIONS = [
  { value: "", label: `Device default (${DEVICE_TZ})` },
  ...TIMEZONES.map((z) => ({ value: z, label: z })),
];

type ProfileDraft = {name: string; country: string};
type ExplicitDrafts = {
  profile: ReturnType<typeof useSettingsDraft<ProfileDraft>>;
  family: ReturnType<typeof useSettingsDraft<string>>;
};
const ExplicitDraftsContext = createContext<ExplicitDrafts | null>(null);

// The owner stays mounted when responsive presentation hides an individual section.
function ExplicitDraftsProvider({children}: {children: React.ReactNode}) {
  const {user} = useAuth();
  const {activeUnit} = useUnit();
  const profile = useSettingsDraft("profile", {name: user?.display_name ?? "", country: user?.country ?? ""}, user);
  const family = useSettingsDraft("family", activeUnit?.name ?? "", user);
  return <ExplicitDraftsContext.Provider value={{profile, family}}>{children}</ExplicitDraftsContext.Provider>;
}

function ProfileCard() {
  const { user, saveSettingsProfile } = useAuth();
  const qc = useQueryClient();
  const form = useContext(ExplicitDraftsContext)!.profile;
  const {name, country} = form.value;
  const setName = (name: string) => form.setValue(v => ({...v, name}));
  const setCountry = (country: string) => form.setValue(v => ({...v, country}));
  const saving = form.phase === "saving", dirty = form.dirty;
  const save = () => form.save(async () => {
    if (!saveSettingsProfile) throw new Error("Settings owner unavailable");
    const me = await saveSettingsProfile({display_name: name.trim(), country: country || null});
    // A family that holds its own keys renames its person through the member edit.
    await renameSelfInFamilies(api, me.units, me.display_name);
    void qc.invalidateQueries({queryKey: ["members"]});
    void qc.invalidateQueries({queryKey: ["tree"]});
    return {name: me.display_name, country: me.country ?? ""};
  });

  return (
    <SectionCard label="Profile">
      <div className="mb-4 flex items-center gap-3.5 border-b border-border pb-4">
        <GeneratedAvatar name={name || user?.display_name || "?"} className="size-12" decorative />
        <div className="min-w-0 flex-1">
          <p className="truncate text-[15px] font-semibold">
            {name || user?.display_name || "Your account"}
          </p>
          {user?.email && (
            <p className="truncate text-[11.5px] font-medium text-muted-foreground">{user.email}</p>
          )}
        </div>
      </div>
      <CardNote>
        Your name and country. Country can affect which features are available in your region.
      </CardNote>
      <div className="space-y-4">
        <Field label="Display name" htmlFor="profile-name">
          <Input
            id="profile-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            disabled={saving}
            maxLength={200}
          />
        </Field>
        <CountryField
          id="profile-country"
          value={country}
          onChange={value => { if (!saving) setCountry(value); }}
          allowUnset
          hint="Optional. Pick your country — affects regional defaults (e.g. reference intakes)."
        />
        <Button onClick={save} disabled={!dirty || saving || !name.trim() || name.trim().length > 200}>
          {saving ? "Saving…" : "Save profile"}
        </Button>
        <ExplicitFormReceipt form={form} label="Profile save" />
        <p className="text-sm text-muted-foreground">You can't change an existing account's storage region in Settings. To use the other region, you need a separate account there and must transfer your records.</p>
        <p className="text-sm text-muted-foreground">Some optional features may use separately explained services in another region.</p>
        <Link to="/help/backup-export" className="text-primary underline">Your data and recovery help</Link>
        <Link to="/security" className="block text-primary underline">Email and sign-in settings</Link>
      </div>
    </SectionCard>
  );
}

function ExplicitFormReceipt({form, label}: {form: {dirty: boolean; changedElsewhere: boolean; phase: string}; label: string}) {
  return <div className="space-y-2 text-sm">
    {form.dirty && <p>Unsaved changes</p>}
    {form.changedElsewhere && <p>Your account changed elsewhere. Review your changes before saving.</p>}
    <p role="status" aria-label={label} aria-live="polite" aria-atomic="true">
      {form.phase === "saving" ? "Saving…" : form.phase === "saved" ? "Saved" : form.phase === "failed" ? "Couldn't save. Try again." : ""}
    </p>
  </div>;
}

export function FamilyNameCard() {
  const {beginProfileRequest, applyProfileUpdate} = useAuth();
  const {activeUnit} = useUnit();
  const {canManage} = useUnitRole();
  const form = useContext(ExplicitDraftsContext)!.family;
  const epoch = sessionEpoch();
  const authority = useRef({id: activeUnit?.id, canManage});
  authority.current = {id: activeUnit?.id, canManage};
  const save = () => form.save(async current => {
    const fid = activeUnit?.id, name = form.value.trim();
    const check = () => {
      if (!current() || !fid || epoch !== sessionEpoch() || authority.current.id !== fid || !authority.current.canManage)
        throw new Error("Settings owner retired");
    };
    check();
    const receipt = await api.updateUnit(fid!, {name});
    check();
    if (receipt.id !== fid || receipt.name !== name) throw new Error("Family name not confirmed");
    const request = beginProfileRequest?.();
    const me = await api.me();
    check();
    if (!applyProfileUpdate?.(me, epoch, request) || me.units.find(u => u.id === fid)?.name !== name)
      throw new Error("Family name not confirmed");
    return name;
  });
  return <SectionCard label="Family name">
    <Field label="Family name" htmlFor="family-name"><Input id="family-name" value={form.value}
      disabled={!canManage || form.phase === "saving"} maxLength={200} onChange={e => form.setValue(e.target.value)} /></Field>
    {!canManage && <CardNote>Only a family owner or admin can change the family name.</CardNote>}
    <Button className="mt-4" onClick={save} disabled={!canManage || !form.dirty || form.phase === "saving" || !form.value.trim() || form.value.trim().length > 200}>Save family</Button>
    <ExplicitFormReceipt form={form} label="Family save" />
  </SectionCard>;
}

const UNIT_SYSTEMS: { value: UnitSystem; label: string }[] = [
  { value: "metric", label: "Metric" },
  { value: "imperial", label: "Imperial" },
];

/** Localisation → the measurement systems used across the app. Measurement units and the
 *  temperature unit are synced per-account settings; food units are a per-family default
 *  (owner/admin only). Each saves immediately on change. */
export function UnitsCard() {
  const { activeUnit } = useUnit();
  const { canManage } = useUnitRole();
  const units = useProfileSetting("unit_system", "metric" as UnitSystem);
  const temperature = useProfileSetting("temperature_unit", "c" as "c" | "f");
  const usage = useQuery({ queryKey: ["usage", activeUnit?.id], queryFn: () => api.unitUsage(activeUnit!.id), enabled: !!activeUnit });
  const food = useFamilySetting("nutrition_units", usage.data?.nutrition_units ?? "metric");

  return (
    <SectionCard label="Units & measurements">
      <CardNote>The measurement systems used across the app.</CardNote>
      <div className="space-y-5">
        <div role="group" aria-label="Measurement units">
          <p className="mb-2 text-[12px] font-semibold text-muted-foreground">Measurement units</p>
          <Segmented
            options={UNIT_SYSTEMS}
            value={units.value}
            onChange={units.select}
          />
          <SaveReceipt {...units} label="Measurement units" attemptLabel={units.attempted === null ? undefined : units.attempted === "metric" ? "Metric" : "Imperial"} />
          <p className="mt-1.5 text-xs text-muted-foreground">
            Default units when logging measurements (weight, height, glucose…) — synced across
            your devices. You can still choose another unit — or type a custom one — for any reading.
          </p>
        </div>
        <div role="group" aria-label="Temperature unit">
          <p className="mb-2 text-[12px] font-semibold text-muted-foreground">Temperature unit</p>
          <div className="flex gap-2" role="radiogroup" aria-label="Temperature unit">
            {(["c", "f"] as const).map((u) => (
              <Button
                key={u}
                type="button"
                variant={temperature.value === u ? "default" : "outline"}
                size="sm"
                role="radio"
                aria-checked={temperature.value === u}
                onClick={() => temperature.select(u)}
              >
                {u === "c" ? "°C (Celsius)" : "°F (Fahrenheit)"}
              </Button>
            ))}
          </div>
          <SaveReceipt {...temperature} label="Temperature unit" attemptLabel={temperature.attempted === null ? undefined : temperature.attempted === "c" ? "°C (Celsius)" : "°F (Fahrenheit)"} />
          <p className="mt-1.5 text-xs text-muted-foreground">
            Used for basal body temperature and the default for temperature readings.
          </p>
        </div>
        <div role="group" aria-label="Food and nutrition units">
          <p className="mb-2 text-[12px] font-semibold text-muted-foreground">
            Food &amp; nutrition units
          </p>
          <Select
            className="w-full max-w-[16rem]"
            value={food.value}
            disabled={!usage.data || !canManage}
            onChange={(e) => food.select(e.target.value as NutritionUnits)}
            aria-label="Food and nutrition units"
          >
            <option value="metric">Metric (g / ml)</option>
            <option value="imperial">Imperial (oz / fl oz)</option>
          </Select>
          <SaveReceipt {...food} label="Food and nutrition units" attemptLabel={food.attempted === null ? undefined : food.attempted === "metric" ? "Metric (g / ml)" : "Imperial (oz / fl oz)"} />
          <p className="mt-1.5 text-xs text-muted-foreground">
            Default for serving sizes in the food diary. Separate from body-measurement units;
            calories stay kcal and macros stay grams either way.
          </p>
        </div>
      </div>
    </SectionCard>
  );
}

function useDeviceSetting<T>(confirmed: T, persist: (value: T) => unknown) {
  const { user } = useAuth();
  return useSettingsSave({ ownerKey: `${user?.id}:${sessionEpoch()}`, confirmed, scope: "device", write: async value => {
    if (await persist(value) === false) throw new Error("Preference not persisted");
    return value;
  } });
}

function AppearanceCard() {
  const { theme, setTheme, accent, setAccent, highContrast, setHighContrast } = useTheme();
  const [navCollapsed, setNavCollapsedState] = useState(getNavCollapsed);
  const mode = useDeviceSetting(theme, value => setTheme(value, true));
  const colour = useDeviceSetting(accent, value => setAccent(value, true));
  const contrast = useDeviceSetting(highContrast, value => setHighContrast(value, true));
  const menu = useDeviceSetting(navCollapsed, (v: boolean) => { setNavCollapsed(v); setNavCollapsedState(v); });
  return (
    <SectionCard label="Appearance">
      <CardNote>Choose how DossierMD looks.</CardNote>
      <div className="space-y-5">
        <div role="group" aria-label="Mode">
          <p className="mb-2 text-[12px] font-semibold text-muted-foreground">Mode</p>
          <Segmented options={THEMES} value={mode.value} onChange={mode.select} />
          <SaveReceipt {...mode} label="Mode" attemptLabel={THEMES.find(t => t.value === mode.attempted)?.label} />
        </div>
        <div role="group" aria-label="Accent colour">
          <p className="mb-2.5 text-[12px] font-semibold text-muted-foreground">Accent colour</p>
          <div className="flex flex-wrap items-center gap-2.5" role="radiogroup" aria-label="Accent colour">
            {ACCENTS.map(({ value, label, swatch }) => (
              <button
                key={value}
                type="button"
                role="radio"
                aria-checked={colour.value === value}
                aria-label={label}
                title={label}
                onClick={() => colour.select(value)}
                className={cn(
                  "size-7 rounded-full ring-1 ring-border transition",
                  colour.value === value && "outline outline-2 outline-offset-2 outline-primary",
                )}
                style={{ backgroundColor: swatch }}
              />
            ))}
          </div>
          <SaveReceipt {...colour} label="Accent colour" attemptLabel={ACCENTS.find(a => a.value === colour.attempted)?.label} />
        </div>
        <div role="group" aria-label="High contrast"><label className="flex items-start justify-between gap-3 rounded-xl border border-border p-3">
          <span className="min-w-0">
            <span className="block text-sm font-medium">High contrast</span>
            <span className="block text-xs text-muted-foreground">
              Stronger text, borders and focus outlines for low vision or colour-blindness.
            </span>
          </span>
          <Switch
            aria-label="High contrast"
            checked={contrast.value}
            onCheckedChange={contrast.select}
            className="mt-0.5"
          />
        </label><SaveReceipt {...contrast} label="High contrast" attemptLabel={contrast.attempted === null ? undefined : contrast.attempted ? "On" : "Off"} /></div>
        <div role="group" aria-label="Collapse side menu by default"><label className="flex items-start justify-between gap-3 rounded-xl border border-border p-3">
          <span className="min-w-0">
            <span className="block text-sm font-medium">Collapse side menu by default</span>
            <span className="block text-xs text-muted-foreground">
              Start with the side navigation as a compact icon rail (wider screens). You can
              still expand it any time from the menu.
            </span>
          </span>
          <Switch
            aria-label="Collapse side menu by default"
            checked={menu.value}
            onCheckedChange={menu.select}
            className="mt-0.5"
          />
        </label><SaveReceipt {...menu} label="Collapse side menu by default" attemptLabel={menu.attempted === null ? undefined : menu.attempted ? "On" : "Off"} /></div>
      </div>
    </SectionCard>
  );
}

/**
 * Menu features — let the user hide optional pages they don't need from their own nav
 * (e.g. the Menstrual cycle page). A synced personal preference (`hidden_features` on the
 * account), composed with operator flags by `useFeatureFlags`. Only features the operator
 * has made available are listed; a switch OFF hides the item, and its route then renders
 * a "you hid this" panel offering to restore it.
 */
function FeatureChoice({ feature }: { feature: typeof HIDEABLE_FEATURES[number] }) {
  const { user, setFeatureVisibility } = useAuth();
  const save = useSettingsSave({ ownerKey: `${user?.id}:${sessionEpoch()}`, scope: "account",
    confirmed: !(user?.hidden_features ?? []).includes(feature.key),
    write: async (visible: boolean) => {
      if (!setFeatureVisibility) throw new Error("Settings owner unavailable");
      return setFeatureVisibility(feature.key, visible);
    } });
  return <div role="group" aria-label={feature.label} className="rounded-xl border border-border px-3 py-2.5">
    <label className="flex items-center justify-between gap-3">
      <span className="text-sm font-medium">{feature.label}</span>
      <Switch aria-label={`Show ${feature.label} in the menu`} checked={save.value} onCheckedChange={save.select} />
    </label>
    <SaveReceipt {...save} label={feature.label} attemptLabel={save.attempted === null ? undefined : save.attempted ? "On" : "Off"} />
  </div>;
}

function MenuFeaturesCard() {
  const operatorFlag = useOperatorFlag();
  const [search, setSearch] = useState("");
  const available = HIDEABLE_FEATURES.filter((f) => operatorFlag(f.key));

  // Case-insensitive substring filter on the label; empty query = show everything.
  const q = search.trim().toLowerCase();
  const filtered = useMemo(
    () => (q ? available.filter((f) => f.label.toLowerCase().includes(q)) : available),
    [available, q],
  );

  // Group in the registry's first-appearance order (HIDEABLE_FEATURE_GROUPS); anything with an
  // unrecognised group falls into a trailing "Other" bucket so a future entry doesn't vanish.
  const groupedSections = useMemo(() => {
    const knownGroups = new Set(HIDEABLE_FEATURE_GROUPS);
    const orderedGroups = [...HIDEABLE_FEATURE_GROUPS];
    const hasOther = filtered.some((f) => !knownGroups.has(f.group));
    if (hasOther) orderedGroups.push("Other");
    return orderedGroups
      .map((group) => ({
        group,
        items: filtered.filter((f) =>
          group === "Other" ? !knownGroups.has(f.group) : f.group === group,
        ),
      }))
      .filter((s) => s.items.length > 0);
  }, [filtered]);

  return (
    <SectionCard label="Menu features">
      <CardNote>
        Hide pages you don't need from your side menu. This only tidies your own navigation —
        your data stays, and you can switch anything back on here anytime.
      </CardNote>
      <div className="mb-4">
        <Input
          type="search"
          aria-label="Search features"
          placeholder="Search features…"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      {groupedSections.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No features match &ldquo;{search.trim()}&rdquo;.{" "}
          <button
            type="button"
            onClick={() => setSearch("")}
            className="font-medium text-primary hover:underline"
          >
            Clear
          </button>
        </p>
      ) : (
        <div className="space-y-5">
          {groupedSections.map(({ group, items }) => (
            <div key={group}>
              <p className="mb-2 text-[10px] font-semibold uppercase tracking-[0.14em] text-muted-foreground">
                {group}
              </p>
              <div className="grid gap-2 lg:grid-cols-2">
                {items.map((f) => <FeatureChoice key={f.key} feature={f} />)}
              </div>
            </div>
          ))}
        </div>
      )}
    </SectionCard>
  );
}

export function FormatCard() {
  const { user, saveSettingsProfile, settingsFormatQueue } = useAuth();
  useFormatPreferences();
  // Twins: Android/iOS MainViewModel.formatControl. Import overlaps both pickers.
  const localFormatQueue = useRef({ tail: Promise.resolve() }).current;
  const formatQueue = settingsFormatQueue ?? localFormatQueue;
  const date = useProfileSetting("date_style", "auto" as DateStyle, undefined, formatQueue);
  const time = useProfileSetting("time_style", "auto" as TimeStyle, undefined, formatQueue);
  const zone = useProfileSetting("timezone", "");
  const [sparklineDays, setSparkDays] = useState(getSparklineDays);
  const sparkline = useDeviceSetting(sparklineDays, (value: number) => { setSparklineDays(value); setSparkDays(value); });
  const [legacy, setLegacy] = useState(readLegacyFormatPreferences);
  const discardLegacy = () => { discardLegacyFormatPreferences(); setLegacy(null); };
  type FormatImport = { choice: "automatic" | "device"; patch: { date_style: DateStyle; time_style: TimeStyle } };
  const imported = useSettingsSave<FormatImport | null>({ ownerKey: `${user?.id}:${sessionEpoch()}`, confirmed: null, scope: "account", queue: formatQueue,
    write: async value => {
      if (!saveSettingsProfile || !value) throw new Error("Settings owner unavailable");
      await saveSettingsProfile(value.patch);
      discardLegacy();
      return value;
    } });
  useEffect(() => { if (date.phase === "saved" || time.phase === "saved") discardLegacy(); }, [date.phase, time.phase]);
  const country = COUNTRIES.find(row => row.code === user?.country)?.name;
  const automatic = country ? `Automatic (from your country: ${country})` : "Automatic (from this device)";
  const dateLabels = { auto: automatic, dmy: "DD/MM/YYYY", mdy: "MM/DD/YYYY", ymd: "YYYY-MM-DD", long: "D Mon YYYY" };
  const timeLabels = { auto: automatic, h12: "12-hour", h24: "24-hour" };
  const offer = user && user.date_style == null && user.time_style == null && legacy;
  return <SectionCard label="Date & time">
    <CardNote>How dates and times appear across the app (charts, timelines, logs). Example:{" "}
      <span className="font-medium text-foreground">{formatDateTime("2026-06-22T08:05:00Z")}</span>
    </CardNote>
    {(offer || imported.phase !== "idle") && <div role="group" aria-label="Saved device formats" className="space-y-2 py-3">
      {offer && <>
        <p>Use this device's saved date and time format for your account?</p>
        <p>{formatDateTime("2026-06-22T08:05:00Z", resolveFormatContext({ ...user, ...legacy }, deviceDisplayRuntime()))}</p>
        <Button onClick={() => imported.select({ choice: "device", patch: legacy })}>Use these settings</Button>{" "}
        <Button onClick={() => imported.select({ choice: "automatic", patch: { date_style: "auto", time_style: "auto" } })}>Use Automatic</Button>
      </>}
      <SaveReceipt {...imported} label="Saved device formats" attemptLabel={imported.attempted === null ? undefined : imported.attempted.choice === "automatic" ? "Automatic" : "Device formats"} />
    </div>}
    <div className="divide-y divide-border">
      <Row title="Timezone" description={`Dates & times display in this zone everywhere. Device default = ${DEVICE_TZ}.`}>
        <div><SearchableSelect id="profile-tz" aria-label="Timezone" className="w-56" value={zone.value}
          onChange={zone.select} options={TIMEZONE_OPTIONS} placeholder="Search timezones…" />
          <SaveReceipt {...zone} label="Timezone" attemptLabel={zone.attempted === null ? undefined : zone.attempted || `Device default (${DEVICE_TZ})`} /></div>
      </Row>
      <Row title="Date format" description="Order of day, month and year.">
        <div><Select className="w-48" aria-label="Date format" value={date.value} onChange={e => date.select(e.target.value as DateStyle)}>
          {Object.entries(dateLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </Select><SaveReceipt {...date} label="Date format" attemptLabel={date.attempted === null ? undefined : dateLabels[date.attempted]} /></div>
      </Row>
      <Row title="Time format" description="12-hour (AM/PM) or 24-hour clock.">
        <div><Select className="w-48" aria-label="Time format" value={time.value} onChange={e => time.select(e.target.value as TimeStyle)}>
          {Object.entries(timeLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </Select><SaveReceipt {...time} label="Time format" attemptLabel={time.attempted === null ? undefined : timeLabels[time.attempted]} /></div>
      </Row>
      <Row title="Measurement sparklines" description="The period the at-a-glance sparklines summarise. Saved on this device.">
        <div><Select className="w-48" aria-label="Measurement sparklines" value={String(sparkline.value)} onChange={e => sparkline.select(Number(e.target.value))}>
          {SPARKLINE_PERIODS.map(p => <option key={p.value} value={p.value}>{p.label}</option>)}
        </Select><SaveReceipt {...sparkline} label="Measurement sparklines" attemptLabel={SPARKLINE_PERIODS.find(p => p.value === sparkline.attempted)?.label} /></div>
      </Row>
    </div>
  </SectionCard>;
}

function CalendarCard() {
  const { activeUnit } = useUnit();
  // A unit-level setting — the server allows owner/admin only, so the toggle follows.
  const { canManage } = useUnitRole();
  const usage = useQuery({ queryKey: ["usage", activeUnit?.id], queryFn: () => api.unitUsage(activeUnit!.id), enabled: !!activeUnit });
  const past = useFamilySetting("hide_past_reminders", usage.data?.hide_past_reminders ?? true);
  const caregiver = useFamilySetting("caregiver_digest_enabled", usage.data?.caregiver_digest_enabled ?? false);
  const weekly = useFamilySetting("digest_email_enabled", usage.data?.digest_email_enabled ?? false);
  return (
    <SectionCard label="Calendar & care">
      <CardNote>How the calendar shows your appointments, and weekly care check-ins.</CardNote>
      <div className="divide-y divide-border">
        <Row
          title="Hide past reminders"
          description="Keep the calendar forward-looking — don't draw measurement & supplement reminders on days that have already passed. Past appointments stay as history."
        >
          <div><Switch aria-label="Hide past reminders" checked={past.value}
            disabled={!usage.data || !canManage} onCheckedChange={past.select} />
            <SaveReceipt {...past} label="Hide past reminders" attemptLabel={past.attempted === null ? undefined : past.attempted ? "On" : "Off"} /></div>
        </Row>
        <Row
          title="Weekly caregiver digest"
          description="Email me each Monday if anyone in this family needs a check-in (overdue appointments or missed doses). The email carries only a count and a link — no health details."
        >
          <div><Switch aria-label="Weekly caregiver digest" checked={caregiver.value}
            disabled={!usage.data || !canManage} onCheckedChange={caregiver.select} />
            <SaveReceipt {...caregiver} label="Weekly caregiver digest" attemptLabel={caregiver.attempted === null ? undefined : caregiver.attempted ? "On" : "Off"} /></div>
        </Row>
        <Row
          title="Weekly summary email"
          description="Email me each Sunday when something's waiting — overdue reminders, appointments in the week ahead, unread notifications. Counts and a link only, never health details."
        >
          <div><Switch aria-label="Weekly summary email" checked={weekly.value}
            disabled={!usage.data || !canManage} onCheckedChange={weekly.select} />
            <SaveReceipt {...weekly} label="Weekly summary email" attemptLabel={weekly.attempted === null ? undefined : weekly.attempted ? "On" : "Off"} /></div>
        </Row>
      </div>
    </SectionCard>
  );
}

/** Renders an otpauth:// URI as a scannable QR (generated locally — the secret never
 *  leaves the device). */
/** Password, two-factor, passkeys and encryption keys now live on their own Security page
 *  (reachable from the top-right account menu). This card points there from Settings. */
function SecurityPointerCard() {
  return (
    <SectionCard label="Security">
      <CardNote>Password, two-factor authentication, passkeys and your encryption keys.</CardNote>
      <Link to="/security" className="text-sm font-medium text-primary underline">
        Open security settings →
      </Link>
    </SectionCard>
  );
}

/** Pointer to the Developer (API keys) page — deliberately subdued and LAST on the
 *  page: most people never need it, and the copy says so up front. Rendered only
 *  so existing keys can always be revoked. */
function DeveloperPointerCard() {
  return (
      <SectionCard label="Developer">
        <CardNote>
          API keys for programmatic access to your data. Only useful if you write scripts
          or connect third-party tools — most people never need this.
        </CardNote>
        <Link to="/developer" className="text-sm font-medium text-primary underline">
          Open developer settings →
        </Link>
      </SectionCard>

  );
}

export function PlanCard() { return <PlanSummaryCard />; }

function MedicalCodeCard() {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  // Unit-level settings — the server allows owner/admin only, so the pickers follow.
  const { canManage } = useUnitRole();
  const usage = useQuery({
    queryKey: ["usage", activeUnit?.id],
    queryFn: () => api.unitUsage(activeUnit!.id),
    enabled: !!activeUnit,
  });
  const u = usage.data;
  const taxonomy = useFamilySetting("preferred_taxonomy", u?.preferred_taxonomy ?? "icd10");
  return (<SectionCard label="Medical code preferences">
      <CardNote>Codes identify conditions and tests consistently. Most people can leave this unchanged.</CardNote>
      {usage.isError && <LoadError title="Couldn't load medical code preferences." onRetry={() => void usage.refetch()} />}
      <div className="mt-4 divide-y divide-border border-t border-border pt-1">
        <Row
          title="Medical code preferences"
          description="Applies to new conditions & allergies you pick from the list. Existing records keep the code they were saved with — switching doesn't re-map them."
        >
          <div><Select
            className="w-40"
            value={taxonomy.value}
            disabled={!canManage || !u}
            onChange={e => taxonomy.select(e.target.value as TaxonomySystem)}
            aria-label="Preferred coding system"
          >
            <option value="icd10">ICD-10</option>
            <option value="snomed">SNOMED CT</option>
            <option value="loinc">LOINC (labs &amp; observations)</option>
            <option value="none">Free text only</option>
          </Select><SaveReceipt {...taxonomy} label="Medical code preferences" attemptLabel={taxonomy.attempted === null ? undefined : { icd10: "ICD-10", snomed: "SNOMED CT", loinc: "LOINC (labs & observations)", none: "Free text only" }[taxonomy.attempted]} /></div>
        </Row>
      </div>
    </SectionCard>
  );
}
/** Leave is a self-service action for every role, including viewers and unclaimed logins. */
export function FamiliesCard() {
  const [leaveOpen, setLeaveOpen] = useState(false);
  // A refresh after the access cut removes this dialog's row. Hold it until the result closes.
  const preview = useQuery({
    queryKey: ["close-account-preview"],
    queryFn: api.getCloseAccountPreview,
    enabled: !leaveOpen,
  });
  return (
    <SectionCard label="Families">
      <CardNote>Leave a shared family and choose what stays behind. Your account stays open.</CardNote>
      {preview.isError && !preview.data ? (
        <LoadError
          variant="inline"
          title="Couldn't load your families."
          onRetry={() => void preview.refetch()}
          retrying={preview.isFetching}
        />
      ) : !preview.data ? <Spinner /> : (
        <div className="space-y-4">
          {preview.data.shared.map((family) => (
            <div key={family.family_id} className="flex items-center justify-between gap-3">
              <p className="text-sm font-medium">{family.name}</p>
              <LeaveFamilyDialog
                familyId={family.family_id}
                familyName={family.name}
                isLastOwner={family.is_last_owner}
                leftWithoutOwner={family.left_without_owner}
                candidates={family.candidates}
                onOpenChange={setLeaveOpen}
              />
            </div>
          ))}
          {preview.data.shared.length === 0 && (
            <p className="text-sm text-muted-foreground">You have no shared families to leave.</p>
          )}
          {preview.data.erase.length > 0 && (
            <p className="text-sm text-muted-foreground">
              For a family only you can sign into, use Delete this family in{" "}
              <Link to="/your-data" className="text-primary hover:underline">Your data</Link>.
            </p>
          )}
        </div>
      )}
    </SectionCard>
  );
}

// Membership identity excludes names, counts and ordering: those may refresh without
// changing what was submitted. Ownership/candidate changes need an editable confirmation.
function closeMembership(preview: Schemas["ClosePreviewOut"]): string {
  return JSON.stringify({
    erase: preview.erase.map((family) => family.family_id).sort(),
    shared: preview.shared.map((family) => [family.family_id, family.is_last_owner, family.left_without_owner, family.candidates.map((candidate) => candidate.user_id).sort()])
      .sort((a, b) => String(a[0]).localeCompare(String(b[0]))),
  });
}

/** The page-footer account actions — sign out and the (guarded) account-closure flow. */
export function AccountActions() {
  const { user } = useAuth();
  const unit = useContext(UnitContext);
  return <AccountActionsForm key={`${user?.id}:${unit?.activeUnit?.id}`} />;
}
function AccountActionsForm() {
  const { logout } = useAuth();
  const draftGuard = useSettingsDraftGuard();
  const { askSignOut, signOutConfirm } = useSignOutConfirm();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const owner = useReauthOwner(open);
  const [selectedMode, setSelectedMode] = useState<"revoke" | "keep" | null>(null);
  const closing = useRef(false);
  const submitted = useRef<{
    mode: "revoke" | "keep";
    payload: Pick<Schemas["CloseAccountRequest"], "password" | "totp_code" | "shared_families" | "preauth_nonce" | "attempt_grant">;
    membership: string;
  } | null>(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; submitted.current = null; }; }, []);
  // Preview reveals re-auth before submission; retain the server refusal for membership
  // changes between preview and acceptance. A clean refusal is distinct from an unknown result.
  const [familyChoices, setFamilyChoices] = useState<Record<string, Schemas["SharedFamilyChoice"]>>({});
  const preview = useQuery({
    queryKey: ["close-account-preview"],
    queryFn: api.getCloseAccountPreview,
    enabled: open,
  });
  const sharedFamilies = (preview.data?.shared ?? []).map((family) => ({
    ...(familyChoices[family.family_id] ?? { family_id: family.family_id, stays: "everything" as const }),
    accept_no_owner: family.left_without_owner,
  }));
  const needsPassword = true; // TWIN: Android CloseAccountDialog ↔ iOS CloseAccountChoices.
  const missingOwner = preview.data?.shared.some((family, index) => family.is_last_owner && !family.candidates.some((candidate) => candidate.user_id === sharedFamilies[index].new_owner_user_id));
  const [password, setPassword] = useState("");
  const [totpCode, setTotpCode] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);
  const [ambiguous, setAmbiguous] = useState(false);
  const [retryAt, setRetryAt] = useState(0);
  useEffect(() => {
    if (!retryAt) return;
    const timer = setTimeout(() => setRetryAt(0), Math.max(0, retryAt - Date.now()));
    return () => clearTimeout(timer);
  }, [retryAt]);
  const twofa = useQuery({
    queryKey: ["twofa-status"],
    queryFn: () => api.twofaStatus(),
    enabled: open,
    retry: false,
    staleTime: 0,
  });
  const closePasskey = useReauthPasskey(twofa.data?.enabled, useContext(UnitContext)?.activeUnit?.id);
  const close = useMutation({
    mutationFn: async () => {
      // Snapshot stays in component memory; credentials never become mutation-cache variables.
      const request = submitted.current!;
      const body = request.payload;
      request.payload = { ...body, preauth_nonce: undefined, attempt_grant: undefined };
      // A passkey-only account closes with its passkey too (fresh per try).
      const receipt = await api.closeAccount(request.mode, {
        ...body,
        ...(body.password ? await closePasskey.reauth("password", body.password) : await closePasskey.proof()),
      });
      if (receipt.closed !== true) throw new Error("The server did not confirm account closure.");
      return receipt;
    },
    onSuccess: () => {
      if (!alive.current) return;
      submitted.current = null;
      setPassword("");
      setTotpCode("");
      setOpen(false);
      logout();
      navigate("/login?closed=1");
    },
    onError: (err) => {
      if (!alive.current) return;
      setAuthError(null);
      setAmbiguous(false);
      closePasskey.learn(err);
      // A passkey ceremony that ended without an assertion sent nothing: not an unknown outcome.
      const ceremony = err instanceof ApiError ? null : reauthErrorMessage(err);
      if (ceremony) {
        submitted.current = null;
        setAuthError(ceremony);
        return;
      }
      if (err instanceof ApiError) {
        if (err.status < 500) submitted.current = null;
        if (err.status === 400 && err.message.startsWith("password_required")) {
          setPassword("");
          setTotpCode("");
          setAuthError("Enter your password to close your account, even when your family keeps its data.");
          void twofa.refetch();
          return;
        }
        if ([400, 403].includes(err.status) && /password/i.test(err.message)) {
          setPassword(""); setTotpCode("");
          setAuthError("That password didn't match.");
          void twofa.refetch();
          return;
        }
        const factorMessage = reauthFactorMessage(err);
        if (factorMessage) {
          setPassword(""); setTotpCode("");
          setAuthError(factorMessage);
          void twofa.refetch();
          return;
        }
        if (err.status === 429) {
          if (err.retryAfterSeconds) setRetryAt(Date.now() + err.retryAfterSeconds * 1000);
          setAuthError("Too many security checks. Try again later.");
          return;
        }
        if (err.status === 409 && ((err.detail as { code?: string } | undefined)?.code === "reauth_changed" || /reauthentication_required|reauth_changed/.test(err.message))) {
          setPassword(""); setTotpCode("");
          setAuthError("Your sign-in settings changed. Enter your password and code again.");
          void twofa.refetch();
          return;
        }
        if (err.status === 409 && err.message.includes("no_owner_left")) {
          setAuthError(ERASURE_COPY.noOwnerLeft);
          void preview.refetch();
          return;
        }
        if (err.status === 422 && err.message.includes("new_owner_required")) {
          setAuthError("Choose a new owner for each family where you are the last owner.");
          void preview.refetch();
          return;
        }
        if (err.status === 409 && err.message.includes("membership_changed")) {
          setAuthError("Your family memberships changed. Review the updated choices and confirm again.");
          void preview.refetch();
          return;
        }
        if (err.status < 500) {
          setAuthError(err.message);
          void preview.refetch();
          return;
        }
      }
      setAmbiguous(true);
    },
    onSettled: () => { closing.current = false; },
  });
  useEffect(() => {
    if (ambiguous && !close.isPending && preview.data && submitted.current && closeMembership(preview.data) !== submitted.current.membership) {
      submitted.current = null;
      setAmbiguous(false);
      setAuthError("Your family memberships changed. Review the updated choices and confirm again.");
    }
  }, [ambiguous, close.isPending, preview.data]);
  const requestClose = (mode: "revoke" | "keep") => {
    if (closing.current || (owner.busy || !owner.ready && retryAt > 0) || !preview.data || preview.isError || missingOwner || !password || !twofa.isSuccess || twofa.isFetching || twofa.isError || (twofa.data.enabled && !totpCode.trim())) return;
    const choices = sharedFamilies.map((choice) => ({ ...choice }));
    submitted.current = {
      mode,
      payload: { ...owner.take(), password, totp_code: totpCode.trim() || undefined, shared_families: choices },
      membership: closeMembership(preview.data),
    };
    closing.current = true;
    setSelectedMode(mode);
    setAuthError(null);
    close.mutate();
  };
  const retryClose = () => {
    if (closing.current || !submitted.current) return;
    closing.current = true;
    close.mutate();
  };

  return (
    <div className="space-y-3">
      <p className="text-[12.5px] font-medium leading-relaxed text-muted-foreground">
        Leaving a family keeps your account open. Use Families above to choose what stays and
        optionally take your records into a new personal family.
      </p>
      <div className="flex flex-wrap gap-3">
        <Button
          variant="outline"
          disabled={close.isPending}
          onClick={() => {
            if (closing.current) return;
            const leave = () => { logout(); navigate("/login"); };
            askSignOut(() => { if (draftGuard) draftGuard.requestLeave(leave); else leave(); });
          }}
        >
          Sign out
        </Button>
        {signOutConfirm}
        <Dialog
          open={open}
          onOpenChange={(next) => {
            if (closing.current) return;
            setOpen(next);
            if (!next) {
              owner.clear();
              // Fresh state next time the dialog opens — a password shouldn't linger.
              setSelectedMode(null);
              setFamilyChoices({});
              setPassword("");
              setTotpCode("");
              setAuthError(null);
              setAmbiguous(false);
              submitted.current = null;
            }
          }}
        >
          <DialogTrigger asChild>
            <Button
              variant="outline"
              className="border-destructive/40 text-destructive hover:bg-destructive/10 hover:text-destructive"
            >
              Close account…
            </Button>
          </DialogTrigger>
          <DialogContent
            aria-busy={close.isPending}
            onEscapeKeyDown={(event) => { if (closing.current) event.preventDefault(); }}
            onInteractOutside={(event) => { if (closing.current) event.preventDefault(); }}
          >
            <DialogHeader>
              <DialogTitle>Close your account?</DialogTitle>
              <DialogDescription>
                You won’t be able to sign in again. Families only you can sign into will be deleted.
                Choose what stays in shared families and what happens to copies you shared with relatives.
              </DialogDescription>
            </DialogHeader>
            <div className="mt-2 space-y-2">
              {preview.isError ? <LoadError variant="inline" title="Couldn't preview account closure." onRetry={() => void preview.refetch()} retrying={preview.isFetching} />
                : !preview.data ? <Spinner /> : <>
              {preview.data.erase.length > 0 && <div className="space-y-2 rounded-lg border p-3">
                <p className="text-sm font-semibold">Families to be deleted</p>
                {preview.data.erase.map((family) => <div key={family.family_id}>
                  <p className="text-sm font-medium">{family.name}</p>
                  <p className="text-sm text-muted-foreground">{family.members} {family.members === 1 ? "person" : "people"} · {family.records} {family.records === 1 ? "record" : "records"} · {family.documents} {family.documents === 1 ? "document" : "documents"}</p>
                </div>)}
              </div>}
              {preview.data.shared.map((family, index) => {
                const choice = sharedFamilies[index];
                const updateChoice = (patch: Partial<Schemas["SharedFamilyChoice"]>) => setFamilyChoices((current) => ({ ...current, [family.family_id]: { ...choice, ...patch } }));
                return <fieldset key={family.family_id} className="space-y-3 rounded-lg border p-3" disabled={close.isPending || ambiguous}>
                  <legend className="px-1 text-sm font-semibold">{family.name}</legend>
                  <RetentionChooser value={choice.stays} options={STAYS_OPTIONS} onChange={(stays) => updateChoice({ stays })} disabled={close.isPending || ambiguous} />
                  {family.left_without_owner && <NoOwnerWarning family={family.name} />}
                  {family.is_last_owner && <NewOwnerPicker candidates={family.candidates} value={choice.new_owner_user_id ?? ""} onChange={(new_owner_user_id) => updateChoice({ new_owner_user_id })} disabled={close.isPending || ambiguous} />}
                </fieldset>;
              })}
              <p className="text-sm text-muted-foreground">{ERASURE_COPY.notReached}</p>
              {(
                <>
                  <Button
                    variant="outline"
                    className="h-auto w-full flex-col items-start gap-1 py-3 text-left"
                    disabled={close.isPending || (owner.busy || !owner.ready && retryAt > 0) || ambiguous || missingOwner || !twofa.isSuccess || twofa.isFetching || twofa.isError || (needsPassword && !password) || (needsPassword && twofa.data?.enabled && !totpCode.trim())}
                    onClick={() => requestClose("keep")}
                  >
                    <span className="font-medium">Leave shared copies in place</span>
                    <span className="text-xs text-muted-foreground">
                      Copies shared from families used by other logins stay. Shares from families only you used are removed.
                    </span>
                  </Button>
                  <Button
                    variant="destructive"
                    className="h-auto w-full flex-col items-start gap-1 py-3 text-left"
                    disabled={close.isPending || (owner.busy || !owner.ready && retryAt > 0) || ambiguous || missingOwner || !twofa.isSuccess || twofa.isFetching || twofa.isError || (needsPassword && !password) || (needsPassword && twofa.data?.enabled && !totpCode.trim())}
                    onClick={() => requestClose("revoke")}
                  >
                    <span className="font-medium">Revoke everything I shared</span>
                    <span className="text-xs opacity-90">
                      Relatives lose access to what you shared.
                    </span>
                  </Button>
                </>
              )}
              {needsPassword && (
                <div className="space-y-2 rounded-xl border border-ochre/40 bg-ochre-tint p-3">
                  <p className="text-[13px] font-medium leading-snug">
                    Enter your password to close your account, even when your family keeps its data.
                  </p>
                  <OwnerCodeFields owner={owner} disabled={close.isPending || ambiguous} />
                  <Field label="Your password" htmlFor="close-account-password">
                    <Input
                      id="close-account-password"
                      type="password"
                      autoComplete="current-password"
                      value={password}
                      disabled={close.isPending || ambiguous}
                      onChange={(e) => setPassword(e.target.value)}
                    />
                  </Field>
                  {twofa.isFetching ? <p>Checking two-factor authentication…</p> : twofa.isError ? <><p>Couldn't check two-factor authentication. Try again.</p><Button variant="outline" onClick={() => void twofa.refetch()}>Try again</Button></> : null}
                  {twofa.data?.enabled && (
                    <Field label="Authentication code" htmlFor="close-account-totp">
                      <Input
                        id="close-account-totp"
                        autoComplete="one-time-code"
                        value={totpCode}
                        disabled={close.isPending || ambiguous}
                        onChange={(e) => setTotpCode(e.target.value)}
                      />
                      <p>Use an authenticator code or an unused recovery code.</p>
                    </Field>
                  )}
                  {selectedMode && <Button
                    variant="destructive"
                    className="w-full"
                    disabled={close.isPending || (owner.busy || !owner.ready && retryAt > 0) || ambiguous || !password || missingOwner || !twofa.isSuccess || twofa.isFetching || twofa.isError || (twofa.data?.enabled && !totpCode.trim())}
                    onClick={() => selectedMode && requestClose(selectedMode)}
                  >
                    {close.isPending && <Spinner className="size-4" />}
                    Confirm and close account
                  </Button>}
                </div>
              )}
              {authError && <FormError message={authError} />}
              {ambiguous && (
                <div role="alert" className="space-y-2 text-sm">
                  <p>We couldn't confirm whether your account closed. If you can no longer sign in, account closure may already have completed.</p>
                  <p>Your choice: {selectedMode === "keep" ? "leave shared copies in place" : "revoke everything you shared"}.</p>
                  <Button variant="outline" disabled={close.isPending} onClick={retryClose}>
                    Try again
                  </Button>
                </div>
              )}
              </>}
              <DialogClose asChild>
                <Button variant="ghost" className="w-full" disabled={close.isPending}>
                  Cancel
                </Button>
              </DialogClose>
            </div>
          </DialogContent>
        </Dialog>
      </div>
    </div>
  );
}

function SettingsGroup({id, title, children}: {id: string; title: string; children: React.ReactNode}) {
  return <section id={id} aria-labelledby={`${id}-heading`} className="scroll-mt-28">
    <h2 id={`${id}-heading`} tabIndex={-1} className="mb-3 scroll-mt-28 text-lg font-semibold">{title}</h2>
    <div className="grid items-start gap-4 [grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr))]">{children}</div>
  </section>;
}

export function SettingsPage() {
  const {user} = useAuth();
  const {activeUnit} = useUnit();
  return <ExplicitDraftsProvider key={`${user?.id}:${sessionEpoch()}:${activeUnit?.id}`}><SettingsSections /></ExplicitDraftsProvider>;
}

function SettingsSections() {
  useFormatPreferences();
  const location = useLocation(), navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const {canEdit} = useUnitRole();
  const {soloUsers} = useUnitCapabilities();
  const launchSetup = useLaunchGettingStarted();
  const {profile, family} = useContext(ExplicitDraftsContext)!;
  const draftGuard = useSettingsDraftGuard()!;
  const [mobile, setMobile] = useState(() => window.matchMedia("(max-width: 767px)").matches);
  const [responsiveSection, setResponsiveSection] = useState<SettingsSectionId | null>(null);
  const selectedFromUrl = settingsSectionForArg(location.hash.slice(1)) ??
    (eeWeb.signupPlan?.opensPlan(searchParams) ? "plan" : null);
  const selected = selectedFromUrl ?? responsiveSection;
  useEffect(() => {
    const media = window.matchMedia("(max-width: 767px)");
    const update = () => {
      // A zoom/resize is not permission to abandon a draft. Keep an editor visible.
      if (media.matches && !mobile && !selectedFromUrl && (profile.dirty || family.dirty))
        setResponsiveSection(profile.dirty ? "profile" : "family");
      setMobile(media.matches);
    };
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, [mobile, selectedFromUrl, profile.dirty, family.dirty]);
  useEffect(() => { setResponsiveSection(null); }, [location.key]);
  const [active, setActive] = useState<string>(selected ?? "profile");
  const emailIn = location.hash === "#email-in" && canEdit;
  useEffect(() => {
    if (!selected) return;
    setActive(selected);
    if (emailIn) return;
    const heading = document.getElementById(`${selected}-heading`);
    heading?.scrollIntoView({block: "start", behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
    heading?.focus({preventScroll: true});
  }, [location.key, selected, mobile, emailIn]);
  const select = (id: string) => navigate({pathname: location.pathname, search: location.search, hash: `#${id}`});
  const backToSettings = () => draftGuard.requestLeave(() => {
    const query = new URLSearchParams(location.search);
    // Explicit Back ends the signup/checkout landing.
    for (const key of eeWeb.signupPlan?.landingParams ?? []) query.delete(key);
    setResponsiveSection(null);
    navigate({pathname: location.pathname, search: query.toString(), hash: ""}, {replace: !location.state?.settingsIndex});
  });
  const link = (to: string, label: string) => <Link key={to} to={to} className="block rounded-md border border-border p-3 text-primary underline">{label}</Link>;
  const sections: Record<SettingsSectionId, React.ReactNode> = {
    profile: <ProfileCard />,
    family: <><FamilyNameCard /><FamiliesCard /><div className="space-y-2">{link("/sharing", "Sharing & access")}{!soloUsers && link("/users", "People with sign-in access")}</div></>,
    formats: <><UnitsCard /><FormatCard /></>,
    appearance: <AppearanceCard />,
    features: <div className="space-y-4"><MenuFeaturesCard />{canEdit && <Button variant="outline" onClick={launchSetup}>Replay setup</Button>}</div>,
    notifications: <><CalendarCard /><EmailInCard /><div className="space-y-2">{link("/reminders", "Reminders")}{link("/notifications", "Notifications")}{link("/security", "Notification privacy and app lock")}</div></>,
    data: <div className="space-y-2">{link("/your-data", "Download and back up your data")}{canEdit && link("/import-data", "Import data")}{link("/integrations", "Integrations and connected services")}</div>,
    plan: <><PlanCard />{eeWeb.SettingsPlanCards && <eeWeb.SettingsPlanCards />}</>,
    security: <><SecurityPointerCard /><div className="space-y-2">{link("/security#devices", "Signed-in devices")}{link("/audit", "Activity log")}{link("/help", "Help")}{eeWeb.SupportLink && <eeWeb.SupportLink className="block rounded-md border border-border p-3 text-primary underline">Send feedback</eeWeb.SupportLink>}<a href="/THIRD-PARTY-LICENSES.txt" target="_blank" rel="noreferrer" className="block rounded-md border border-border p-3 text-primary underline">Third-party licences</a></div><AccountActions /></>,
    advanced: <><MedicalCodeCard /><DeveloperPointerCard /><AiAssistantsPointerCard /></>,
  };
  return <div className="mx-auto max-w-[1100px]">
    <PageHeader title="Settings" actions={<UnitSwitcher />} />
    {mobile ? selected ? <Button variant="outline" className="mb-4" onClick={backToSettings}>Back to settings</Button> :
      <nav aria-label="Settings sections" className="space-y-2">{SETTINGS_SECTIONS.map(s =>
        <Link className="flex items-center justify-between rounded-xl border border-border bg-card p-4 font-medium transition-colors hover:bg-accent/40" key={s.id}
          to={{pathname: location.pathname, search: location.search, hash: `#${s.id}`}} state={{settingsIndex: true}}><span>{s.label}</span><ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden /></Link>)}</nav> :
      <StickySectionNav items={[...SETTINGS_SECTIONS]} label="Settings sections" onSelect={select} activeId={active} onActiveChange={setActive} />}
    <div className="space-y-9">{SETTINGS_SECTIONS.filter(s => !mobile || s.id === selected).map(s =>
      <SettingsGroup key={s.id} id={s.id} title={s.label}>{sections[s.id]}</SettingsGroup>)}</div>
    {(!mobile || !selected) && <LegalLinks />}
  </div>;
}
