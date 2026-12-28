/**
 * The one "when do I take this" editor, used by the add AND edit dialogs for medications AND
 * supplements. One concept, one component — a second copy per dialog would drift.
 *
 * Controlled and pure: no API calls. Every change goes through the editor operations in
 * `lib/doseSchedule.ts` (ported 1:1 to Android/iOS), so the three editors can't disagree
 * about what a click does. Transient invalid states (a cleared number, a duplicate time) are
 * allowed through `onChange`; the caller blocks Save while `scheduleProblem` is non-null.
 *
 * Twin editors: Android `ui/DoseScheduleEditor.kt`, iOS `UI/DoseScheduleEditor.swift`.
 */
import { useEffect, useRef, useState } from "react";
import { Plus, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ChoiceChip } from "@/components/ui/choice-chip";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  MAX_SLOTS,
  PATTERN_OPTIONS,
  SCHEDULE_PRESETS,
  SLOT_LABELS,
  addSlot,
  applyPreset,
  describeSchedule,
  evenlySpacedTimes,
  removeSlot,
  resolvedTimeZone,
  scheduleProblem,
  setPattern,
  setRemind,
  setSlotLabel,
  setSlotTime,
  setZone,
  toggleWeekday,
  labelTimeAnnouncement,
  refusalSlotIndex,
  TIMING_KEEP_LABEL_TIME,
  TIMING_USE_TIME_ONLY,
  timingConflicts,
  timingKeepTimeChoice,
  timingUseDefaultChoice,
  timingUseLabelTime,
  timingUseTimeOnly,
  timingWarning,
  type DoseSchedule,
  type DoseSlot,
  type ScheduleTimingRefusal,
  type SlotLabel,
} from "@/lib/doseSchedule";
import { formatClock, today } from "@/lib/utils";
import { adoptZoneHint, adoptZoneLabel } from "@/lib/zoneNote";

const WEEKDAYS = [
  { short: "M", name: "Monday" },
  { short: "T", name: "Tuesday" },
  { short: "W", name: "Wednesday" },
  { short: "T", name: "Thursday" },
  { short: "F", name: "Friday" },
  { short: "S", name: "Saturday" },
  { short: "S", name: "Sunday" },
];
const LABEL_GROUPS = [
  { group: "routine", label: "Routine" },
  { group: "meals", label: "Meals" },
] as const;

// A cleared number input is NaN, not 0: 0 would render back into the field and the person
// could never empty it to type a new value. scheduleProblem reports NaN as out of range.
const toNumber = (raw: string) => (raw === "" ? Number.NaN : Number(raw));
const shown = (n: number | null) => (n != null && Number.isFinite(n) ? String(n) : "");

/** A slot's remove button names the exact dose: "Remove the 08:00 dose", or its number when
 *  it has no time ("Remove dose 2"). Twins: Android/iOS `slotRemovalName`. */
export const slotRemovalName = (slot: DoseSlot, index: number) =>
  slot.time ? `Remove the ${slot.time} dose` : `Remove dose ${index + 1}`;

const sameSlots = (a: DoseSlot[], b: DoseSlot[]) =>
  a.length === b.length && a.every((x, i) => x.time === b[i].time && x.label === b[i].label);

// ChoiceChip capitalises every word; these labels are sentence case ("Once a day").
const CHIP = "normal-case";

export function DoseScheduleEditor({
  value,
  onChange,
  idPrefix,
  originalSchedule = null,
  refusal = null,
  onRefusalResolved,
}: {
  value: DoseSchedule;
  onChange: (next: DoseSchedule) => void;
  idPrefix: string;
  /** Which regimen is being edited. The dialogs pass it; the copy is the same for both. */
  kind: "medication" | "supplement";
  /** The schedule as it opened (edit only). A label/time conflict it already held is a
   *  legacy one, reviewed with "Use 21:00" / "Keep 08:00 without a label"; a conflict the
   *  person just typed is asked about with "Use time only" / "Keep label time". */
  originalSchedule?: DoseSchedule | null;
  /** The server's typed timing refusal: its slot is focused and offered both choices. */
  refusal?: ScheduleTimingRefusal | null;
  /** Called once the person has chosen for the refused slot. */
  onRefusalResolved?: () => void;
}) {
  const p = value.pattern;
  const conflicts = timingConflicts(value);
  const rawProblem = scheduleProblem(value);
  // A timing conflict is shown on its own row, with its choices; the summary stays readable.
  const problem =
    rawProblem && conflicts.length > 0 && rawProblem === timingWarning(conflicts[0].label, conflicts[0].time)
      ? null
      : rawProblem;
  // The zone the times are in: the schedule's own (an edit keeps it), else the one a new or
  // zoneless schedule is saved in — the viewer's. Twin: Android/iOS
  // `scheduleZoneLine`.
  const own = resolvedTimeZone();
  const zone = value.tz ?? own;

  return (
    <div className="space-y-4">
      <div className="space-y-2">
        <p className="text-sm font-medium">How often</p>
        <div role="group" aria-label="How often" className="flex flex-wrap gap-1.5">
          {PATTERN_OPTIONS.map((o) => (
            <ChoiceChip
              key={o.value}
              className={CHIP}
              selected={p === o.value}
              // setPattern re-seeds the pattern's inputs, so re-clicking the current one
              // would silently reset the days the person just picked.
              onToggle={() => {
                if (p !== o.value) onChange(setPattern(value, o.value, today()));
              }}
            >
              {o.label}
            </ChoiceChip>
          ))}
        </div>
        <PatternFields value={value} onChange={onChange} idPrefix={idPrefix} />
      </div>

      {p !== "as_needed" && (
        <>
          <TimesSection
            value={value}
            onChange={onChange}
            idPrefix={idPrefix}
            originalSchedule={originalSchedule}
            refusal={refusal}
            onRefusalResolved={onRefusalResolved}
          />
          <div className="flex items-center justify-between gap-3 rounded-md border p-3">
            <div>
              <p className="text-sm font-medium">Remind me at these times</p>
              <p role="status" className="text-xs text-muted-foreground">
                {zone === own ? `Uses your time zone: ${zone}` : `Times are in ${zone}`}
              </p>
            </div>
            <Switch
              checked={value.remind}
              onCheckedChange={(on) => onChange(setRemind(value, on))}
              aria-label="Remind me"
            />
          </div>
          {zone !== own && (
            <div className="space-y-1">
              <Button type="button" size="sm" variant="outline" onClick={() => onChange(setZone(value, own))}>
                {adoptZoneLabel(own)}
              </Button>
              <p className="text-xs text-muted-foreground">{adoptZoneHint(own)}</p>
            </div>
          )}
        </>
      )}

      {/* The live region stays mounted so a screen reader hears the new summary as it
          changes. While the schedule has a problem, describeSchedule would read nonsense
          ("Every NaN days"), so only the alert shows — one or the other, never both. */}
      <div>
        <div
          aria-live="polite"
          className={
            problem ? undefined : "rounded-md bg-muted px-3 py-2 text-sm text-muted-foreground"
          }
        >
          {problem ? null : describeSchedule(value, formatClock)}
        </div>
        {problem && (
          <p role="alert" className="text-sm text-destructive">
            {problem}
          </p>
        )}
      </div>
    </div>
  );
}

type SectionProps = {
  value: DoseSchedule;
  onChange: (next: DoseSchedule) => void;
  idPrefix: string;
};

/** The inputs the chosen pattern needs (days, every-N, day of month, cycle length, start). */
function PatternFields({ value, onChange, idPrefix }: SectionProps) {
  const set = (patch: Partial<DoseSchedule>) => onChange({ ...value, ...patch });
  const every = (label: string, min: number, max: number, unit: string) => (
    <Field label={label} htmlFor={`${idPrefix}-every`}>
      <div className="flex items-center gap-2">
        <Input
          id={`${idPrefix}-every`}
          type="number"
          min={min}
          max={max}
          inputMode="numeric"
          className="w-20"
          value={shown(value.every)}
          onChange={(e) => set({ every: toNumber(e.target.value) })}
        />
        <span className="text-sm text-muted-foreground">{unit}</span>
      </div>
    </Field>
  );
  const anchor = (label: string) => (
    <Field label={label} htmlFor={`${idPrefix}-anchor`}>
      <Input
        id={`${idPrefix}-anchor`}
        type="date"
        value={value.anchor_date ?? ""}
        onChange={(e) => set({ anchor_date: e.target.value || null })}
      />
    </Field>
  );
  const count = (
    label: string,
    key: "month_day" | "cycle_on" | "cycle_off",
    min: number,
    max: number,
  ) => (
    <Field label={label} htmlFor={`${idPrefix}-${key}`}>
      <Input
        id={`${idPrefix}-${key}`}
        type="number"
        min={min}
        max={max}
        inputMode="numeric"
        className="w-20"
        value={shown(value[key])}
        onChange={(e) => set({ [key]: toNumber(e.target.value) })}
      />
    </Field>
  );

  switch (value.pattern) {
    case "weekdays":
      return (
        <div className="space-y-3">
          <div role="group" aria-label="Days of the week" className="flex flex-wrap gap-1.5">
            {WEEKDAYS.map((d, i) => (
              <ChoiceChip
                key={d.name}
                className={CHIP}
                selected={value.weekdays.includes(i)}
                onToggle={() => onChange(toggleWeekday(value, i))}
              >
                <span aria-hidden>{d.short}</span>
                <span className="sr-only">{d.name}</span>
              </ChoiceChip>
            ))}
          </div>
          {every("Repeat every", 1, 52, "week(s)")}
        </div>
      );
    case "interval":
      return (
        <div className="grid grid-cols-2 gap-3">
          {every("Every", 2, 366, "days")}
          {anchor("Starting")}
        </div>
      );
    case "monthly":
      return (
        <div className="grid grid-cols-2 gap-3">
          {count("On day", "month_day", 1, 28)}
          {every("Every", 1, 12, "month(s)")}
          {Number.isFinite(value.every) && value.every > 1 && anchor("Starting")}
        </div>
      );
    case "cycle":
      return (
        <div className="grid grid-cols-2 gap-3">
          {count("Days on", "cycle_on", 1, 90)}
          {count("Days off", "cycle_off", 1, 90)}
          {anchor("Cycle starts")}
        </div>
      );
    case "as_needed":
      return (
        <p className="text-sm text-muted-foreground">
          No schedule — log a dose whenever you take one.
        </p>
      );
    case "daily":
      return null;
  }
}

/** What one slot row says about its timing: nothing, a conflict the schedule already had
 *  (legacy review), one the person just made (pending), or the server's refusal. */
type RowTiming =
  | { kind: "legacy" | "refused"; label: SlotLabel; time: string; defaultTime: string; message: string }
  | { kind: "pending"; label: SlotLabel; time: string; message: string }
  | null;

/** Quick picks, the every-N-hours helper, then one row per dose time. */
function TimesSection({
  value,
  onChange,
  idPrefix,
  originalSchedule,
  refusal,
  onRefusalResolved,
}: SectionProps & {
  originalSchedule: DoseSchedule | null;
  refusal: ScheduleTimingRefusal | null;
  onRefusalResolved?: () => void;
}) {
  const [announcement, setAnnouncement] = useState("");
  const timeInputs = useRef<(HTMLInputElement | null)[]>([]);
  const target = refusal ? refusalSlotIndex(value.slots, refusal) : null;
  const targetRef = useRef(target);
  targetRef.current = target;
  // The refused slot is focused once, when a refusal arrives (callers pass one object per
  // refusal) — never re-stolen while the person edits other rows.
  useEffect(() => {
    if (refusal && targetRef.current != null) timeInputs.current[targetRef.current]?.focus();
  }, [refusal]);
  const legacy = originalSchedule ? timingConflicts(originalSchedule) : [];
  const rowTiming = (i: number): RowTiming => {
    if (refusal && target === i) {
      return {
        kind: "refused",
        label: refusal.label,
        time: refusal.time,
        defaultTime: refusal.default_time,
        message: refusal.message,
      };
    }
    const c = timingConflicts(value).find((x) => x.slot_index === i);
    if (!c) return null;
    const message = timingWarning(c.label, c.time);
    return legacy.some((o) => o.label === c.label && o.time === c.time)
      ? { kind: "legacy", label: c.label, time: c.time, defaultTime: c.default_time, message }
      : { kind: "pending", label: c.label, time: c.time, message };
  };
  const choose = (next: DoseSchedule, refused: boolean) => {
    onChange(next);
    if (refused) onRefusalResolved?.();
  };
  const [spacingOpen, setSpacingOpen] = useState(false);
  const [hours, setHours] = useState("4");
  const [from, setFrom] = useState("08:00");
  const [to, setTo] = useState("20:00");
  const step = Number(hours);
  const spaced =
    Number.isInteger(step) && step >= 1 && from && to ? evenlySpacedTimes(from, step, to) : [];
  const atCap = value.slots.length >= MAX_SLOTS;

  return (
    <div className="space-y-2">
      <p className="text-sm font-medium">Times</p>
      <div role="group" aria-label="Quick picks" className="flex flex-wrap gap-1.5">
        {SCHEDULE_PRESETS.map((preset) => (
          <ChoiceChip
            key={preset.key}
            className={CHIP}
            selected={sameSlots(value.slots, preset.slots)}
            onToggle={() => onChange(applyPreset(value, preset.key))}
          >
            {preset.label}
          </ChoiceChip>
        ))}
      </div>

      <Button
        type="button"
        variant="link"
        size="sm"
        className="h-auto px-0"
        aria-expanded={spacingOpen}
        aria-controls={`${idPrefix}-spacing`}
        onClick={() => setSpacingOpen((o) => !o)}
      >
        Every few hours…
      </Button>
      {spacingOpen && (
        <div
          id={`${idPrefix}-spacing`}
          className="flex flex-wrap items-center gap-2 rounded-md border p-3 text-sm"
        >
          <span>Every</span>
          <Input
            type="number"
            min={1}
            max={24}
            inputMode="numeric"
            aria-label="Hours between doses"
            className="w-16"
            value={hours}
            onChange={(e) => setHours(e.target.value)}
          />
          <span>hours from</span>
          <Input
            type="time"
            aria-label="From"
            className="w-32"
            value={from}
            onChange={(e) => setFrom(e.target.value)}
          />
          <span>to</span>
          <Input
            type="time"
            aria-label="To"
            className="w-32"
            value={to}
            onChange={(e) => setTo(e.target.value)}
          />
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={spaced.length === 0}
            // Replaces every row: the helper describes the whole day, not extra doses.
            onClick={() =>
              onChange({ ...value, slots: spaced.map((time) => ({ time, label: null })) })
            }
          >
            Apply
          </Button>
        </div>
      )}

      <div className="space-y-2">
        {value.slots.map((slot, i) => {
          const timing = rowTiming(i);
          const timingId = `${idPrefix}-timing-${i}`;
          return (
          <div key={i} className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <Input
              ref={(el) => {
                timeInputs.current[i] = el;
              }}
              type="time"
              aria-label={`Time ${i + 1}`}
              aria-describedby={timing ? timingId : undefined}
              aria-invalid={timing ? true : undefined}
              className="w-32 shrink-0"
              value={slot.time ?? ""}
              onChange={(e) => {
                setAnnouncement("");
                onChange(setSlotTime(value, i, e.target.value));
              }}
            />
            <Select
              aria-label={`When ${i + 1}`}
              className="min-w-[10rem] flex-1"
              value={slot.label ?? ""}
              onChange={(e) => {
                const label = (e.target.value || null) as SlotLabel | null;
                setAnnouncement(label ? labelTimeAnnouncement(label) : "");
                onChange(setSlotLabel(value, i, label));
              }}
            >
              <option value="">No label</option>
              {LABEL_GROUPS.map((g) => (
                <optgroup key={g.group} label={g.label}>
                  {SLOT_LABELS.filter((l) => l.group === g.group).map((l) => (
                    <option key={l.value} value={l.value}>
                      {l.label}
                    </option>
                  ))}
                </optgroup>
              ))}
            </Select>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              aria-label={slotRemovalName(slot, i)}
              disabled={value.slots.length <= 1}
              onClick={() => onChange(removeSlot(value, i))}
            >
              <X aria-hidden />
            </Button>
          </div>
          {timing && (
            <div
              role="group"
              aria-labelledby={timingId}
              className="space-y-2 rounded-md border border-amber-500/40 p-3 text-sm"
            >
              <p id={timingId} className="font-medium">
                {timing.message}
              </p>
              <div className="flex flex-wrap gap-2">
                {timing.kind === "pending" ? (
                  <>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => choose(timingUseTimeOnly(value, i, timing.time), false)}
                    >
                      {TIMING_USE_TIME_ONLY}
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => choose(timingUseLabelTime(value, i, timing.label), false)}
                    >
                      {TIMING_KEEP_LABEL_TIME}
                    </Button>
                  </>
                ) : (
                  <>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() =>
                        choose(timingUseLabelTime(value, i, timing.label), timing.kind === "refused")
                      }
                    >
                      {timingUseDefaultChoice(timing.defaultTime)}
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() =>
                        choose(timingUseTimeOnly(value, i, timing.time), timing.kind === "refused")
                      }
                    >
                      {timingKeepTimeChoice(timing.time)}
                    </Button>
                  </>
                )}
              </div>
            </div>
          )}
          </div>
          );
        })}
      </div>
      {/* role="status" is a polite live region; the label-time announcement. */}
      <p role="status" className="text-xs text-muted-foreground">
        {announcement}
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={atCap}
          aria-describedby={`${idPrefix}-slot-cap`}
          onClick={() => onChange(addSlot(value))}
        >
          <Plus aria-hidden />
          Add a time
        </Button>
        <span id={`${idPrefix}-slot-cap`} className="text-xs text-muted-foreground">
          Up to {MAX_SLOTS} times a day
        </span>
      </div>
    </div>
  );
}
