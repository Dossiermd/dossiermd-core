import { useState } from "react";
import {
  MAX_SLOTS,
  PATTERN_OPTIONS,
  SCHEDULE_PRESETS,
  addSlot,
  applyPreset,
  derivedFrequency,
  describeSchedule,
  expectedDoses,
  isDoseDay,
  removeSlot,
  scheduleProblem,
  setPattern,
  setSlotTime,
  slotLabelText,
  toggleWeekday,
  type DosePattern,
  type DoseSchedule,
} from "@/lib/doseSchedule";
import type { TimeStyle } from "@/lib/utils";
import { Button, Field, Lab, Panel, Segmented, Select, Status, TextInput } from "../kit";
import { addDays, clockFormatter, daysBetween, floorMod, isIsoDate, literal, longDay, mondayOf, objectLiteral, shortDay, weeksFrom } from "./model";
import { CallResult, DayGrid, Rule, SourceLinks } from "./parts";
import { DOSE_SCHEDULE } from "./sources";
import styles from "./logic.module.css";

// The default is row F8 of the twin fixture table: 21 days on, 7 off, from Monday 7 September
// 2026. The four weeks start the Monday before, so the first week is days before the anchor.
const ANCHOR = "2026-09-07";
const START: DoseSchedule = {
  pattern: "cycle",
  every: 1,
  weekdays: [],
  month_day: null,
  cycle_on: 21,
  cycle_off: 7,
  anchor_date: ANCHOR,
  slots: [{ time: "20:00", label: null }],
  remind: false,
  tz: null,
};
const WEEKS = 4;
const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const CLOCKS = [
  { value: "h24", label: "24-hour" },
  { value: "h12", label: "12-hour" },
] as const;

const intOrNaN = (v: string) => (v.trim() === "" ? Number.NaN : Number.parseInt(v, 10));
const numberValue = (n: number | null) => (n == null || !Number.isFinite(n) ? "" : String(n));

export default function DoseScheduleLab() {
  const [schedule, setSchedule] = useState<DoseSchedule>(START);
  const [windowStart, setWindowStart] = useState(addDays(mondayOf(ANCHOR), -7));
  const [selected, setSelected] = useState(addDays(ANCHOR, -1));
  const [clock, setClock] = useState<TimeStyle>("h24");

  const reset = () => {
    setSchedule(START);
    setWindowStart(addDays(mondayOf(ANCHOR), -7));
    setSelected(addDays(ANCHOR, -1));
    setClock("h24");
  };

  return (
    <Lab
      title="Dose schedule"
      summary="Build a medication schedule and see which days the real isDoseDay and expectedDoses call dose days, including days before the schedule starts."
      onReset={reset}
    >
      {() => (
        <DoseScheduleBody
          schedule={schedule}
          setSchedule={setSchedule}
          windowStart={windowStart}
          setWindowStart={setWindowStart}
          selected={selected}
          setSelected={setSelected}
          clock={clock}
          setClock={setClock}
        />
      )}
    </Lab>
  );
}

function DoseScheduleBody({
  schedule: s,
  setSchedule,
  windowStart,
  setWindowStart,
  selected,
  setSelected,
  clock,
  setClock,
}: {
  schedule: DoseSchedule;
  setSchedule: (s: DoseSchedule) => void;
  windowStart: string;
  setWindowStart: (iso: string) => void;
  selected: string;
  setSelected: (iso: string) => void;
  clock: TimeStyle;
  setClock: (t: TimeStyle) => void;
}) {
  const anchor = s.anchor_date ?? ANCHOR;
  const weeks = weeksFrom(windowStart, WEEKS);
  const first = weeks[0][0];
  const last = weeks[WEEKS - 1][6];
  const fmtTime = clockFormatter(clock);
  const description = describeSchedule(s, fmtTime);
  const problem = scheduleProblem(s);
  const days = weeks.flat();
  const doseDays = days.filter((d) => isDoseDay(s, d)).length;
  const doses = days.reduce((sum, d) => sum + (expectedDoses(s, d) ?? 0), 0);

  const setAnchor = (iso: string) => {
    if (!isIsoDate(iso)) return;
    setSchedule({ ...s, anchor_date: iso });
    setWindowStart(addDays(mondayOf(iso), -7));
    setSelected(addDays(iso, -1));
  };
  const moveWindow = (weeksBy: number) => {
    const start = addDays(windowStart, weeksBy * 7);
    setWindowStart(start);
    setSelected(addDays(selected, weeksBy * 7));
  };

  const cell = (iso: string) => {
    const n = expectedDoses(s, iso);
    const before = iso < anchor;
    const isAnchor = iso === anchor;
    const where = isAnchor ? ", the anchor" : before ? ", before the anchor" : "";
    if (n === null) return { mark: "–", meaning: `as needed, no doses expected${where}`, on: false, before, ringed: isAnchor };
    return {
      mark: n > 0 ? `${n}×` : "–",
      meaning: n > 0 ? `${n} dose${n === 1 ? "" : "s"}${where}` : `no dose${where}`,
      on: n > 0,
      before,
      ringed: isAnchor,
    };
  };

  return (
    <>
      <Rule fn="isDoseDay(schedule, day) · expectedDoses(schedule, day) · describeSchedule(schedule, fmtTime)">
        A schedule repeats from its anchor date, and every day is placed by its offset from that anchor in
        whole ISO days. Days before the anchor have negative offsets, so every modulo is a floor-modulo: in
        TypeScript, Kotlin and Swift, <code>%</code> keeps the sign of the left side and would flip the
        phase.
      </Rule>

      <Panel title="Build a schedule" hint="Each control calls the editor operation the web app's schedule editor uses (setPattern, applyPreset, toggleWeekday, addSlot, removeSlot, setSlotTime).">
        <div className={styles.controls}>
          <Field label="Pattern">
            {({ id }) => (
              <Select id={id} value={s.pattern} onChange={(e) => setSchedule(setPattern(s, e.target.value as DosePattern, anchor))}>
                {PATTERN_OPTIONS.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Anchor date" hint="The day the pattern counts from.">
            {({ id, describedBy }) => (
              <TextInput id={id} type="date" value={anchor} aria-describedby={describedBy} onChange={(e) => setAnchor(e.target.value)} />
            )}
          </Field>
          {s.pattern === "weekdays" || s.pattern === "interval" || s.pattern === "monthly" ? (
            <Field label={s.pattern === "weekdays" ? "Every N weeks" : s.pattern === "interval" ? "Every N days" : "Every N months"}>
              {({ id }) => (
                <TextInput id={id} type="number" inputMode="numeric" value={numberValue(s.every)} onChange={(e) => setSchedule({ ...s, every: intOrNaN(e.target.value) })} />
              )}
            </Field>
          ) : null}
          {s.pattern === "monthly" ? (
            <Field label="Day of the month">
              {({ id }) => (
                <TextInput id={id} type="number" inputMode="numeric" value={numberValue(s.month_day)} onChange={(e) => setSchedule({ ...s, month_day: intOrNaN(e.target.value) })} />
              )}
            </Field>
          ) : null}
          {s.pattern === "cycle" ? (
            <>
              <Field label="Days on">
                {({ id }) => (
                  <TextInput id={id} type="number" inputMode="numeric" value={numberValue(s.cycle_on)} onChange={(e) => setSchedule({ ...s, cycle_on: intOrNaN(e.target.value) })} />
                )}
              </Field>
              <Field label="Days off">
                {({ id }) => (
                  <TextInput id={id} type="number" inputMode="numeric" value={numberValue(s.cycle_off)} onChange={(e) => setSchedule({ ...s, cycle_off: intOrNaN(e.target.value) })} />
                )}
              </Field>
            </>
          ) : null}
        </div>

        {s.pattern === "weekdays" ? (
          <fieldset className={styles.chips}>
            <legend className={styles.legend}>Days of the week</legend>
            {DAY_NAMES.map((name, d) => (
              <label key={name} className={styles.chip}>
                <input type="checkbox" checked={s.weekdays.includes(d)} onChange={() => setSchedule(toggleWeekday(s, d))} />
                <span>{name}</span>
              </label>
            ))}
          </fieldset>
        ) : null}

        {s.pattern !== "as_needed" ? (
          <div className={styles.slots}>
            <div className={styles.presetRow} role="group" aria-label="Quick picks for dose times">
              <span className={styles.legend} aria-hidden="true">
                Quick picks
              </span>
              {SCHEDULE_PRESETS.map((p) => (
                <Button key={p.key} variant="ghost" onClick={() => setSchedule(applyPreset(s, p.key))}>
                  {p.label}
                </Button>
              ))}
            </div>
            <ol className={styles.slotList} aria-label="Dose times">
              {s.slots.map((slot, i) => (
                <li key={i} className={styles.slotRow}>
                  <Field label={`Dose ${i + 1} time`} hint={slot.label ? slotLabelText(slot.label) : slot.time ? undefined : "Any time"}>
                    {({ id, describedBy }) => (
                      <TextInput id={id} type="time" value={slot.time ?? ""} aria-describedby={describedBy} onChange={(e) => setSchedule(setSlotTime(s, i, e.target.value || null))} />
                    )}
                  </Field>
                  <Button variant="ghost" aria-label={`Remove dose ${i + 1}`} disabled={removeSlot(s, i) === s} onClick={() => setSchedule(removeSlot(s, i))}>
                    Remove
                  </Button>
                </li>
              ))}
            </ol>
            <Button variant="secondary" disabled={s.slots.length >= MAX_SLOTS} onClick={() => setSchedule(addSlot(s))}>
              Add a time
            </Button>
          </div>
        ) : null}

        <div className={styles.inline}>
          <Segmented label="Clock style for describeSchedule" options={CLOCKS} value={clock as "h24" | "h12"} onChange={(v) => setClock(v)} />
        </div>
      </Panel>

      <Panel tone="focus" title="What describeSchedule says">
        <p className={styles.headline} aria-live="polite">
          {description}
        </p>
        {problem ? (
          <p className={styles.problem}>
            <Status tone="warn">Would not save</Status> <span>scheduleProblem: {problem}</span>
          </p>
        ) : null}
        <CallResult
          lines={[
            [`describeSchedule(schedule, formatClock)`, literal(description)],
            [`derivedFrequency(schedule)`, literal(derivedFrequency(s))],
          ]}
        />
      </Panel>

      <Panel
        title={`Four weeks of isDoseDay`}
        hint="Select a day to see the calls for it. Arrow keys move by day and week; Home and End go to the start and end of the week."
        actions={
          <>
            <Button variant="ghost" onClick={() => moveWindow(-WEEKS)}>
              Earlier
            </Button>
            <Button variant="ghost" onClick={() => moveWindow(WEEKS)}>
              Later
            </Button>
          </>
        }
      >
        <DayGrid
          caption={`${shortDay(first)} to ${shortDay(last)}`}
          weeks={weeks}
          selected={selected}
          onSelect={setSelected}
          cell={cell}
          bounds={[first, last]}
          summary={
            s.pattern === "as_needed"
              ? "As needed: expectedDoses returns null on every day, so there is nothing to count as taken or missed."
              : `${doseDays} of ${days.length} days are dose days, with ${doses} dose${doses === 1 ? "" : "s"} expected. Days before the anchor are shaded and the anchor is ringed.`
          }
        />
        <SelectedDay schedule={s} day={selected} anchor={anchor} />
      </Panel>

      <details className={styles.details}>
        <summary>The schedule object passed in</summary>
        <CallResult label="DoseSchedule" lines={[["schedule", objectLiteral(s as unknown as Record<string, unknown>)]]} />
      </details>

      <SourceLinks sources={DOSE_SCHEDULE} />
    </>
  );
}

function SelectedDay({ schedule: s, day, anchor }: { schedule: DoseSchedule; day: string; anchor: string }) {
  const offset = daysBetween(anchor, day);
  const lines: [string, string][] = [
    [`isDoseDay(schedule, ${literal(day)})`, literal(isDoseDay(s, day))],
    [`expectedDoses(schedule, ${literal(day)})`, literal(expectedDoses(s, day))],
  ];
  return (
    <div className={styles.selected}>
      <p className={styles.selectedTitle}>
        {longDay(day)}{" "}
        <span className={styles.muted}>
          ({offset === 0 ? "the anchor" : `${Math.abs(offset)} day${Math.abs(offset) === 1 ? "" : "s"} ${offset < 0 ? "before" : "after"} the anchor`})
        </span>
      </p>
      <CallResult lines={lines} />
      <ModuloNote schedule={s} offset={offset} />
    </div>
  );
}

/** Why a day before the anchor needs a floor-modulo, worked for the selected day. */
function ModuloNote({ schedule: s, offset }: { schedule: DoseSchedule; offset: number }) {
  if (s.pattern === "cycle") {
    const on = s.cycle_on ?? 1;
    const period = on + (s.cycle_off ?? 0);
    if (!Number.isFinite(period) || period <= 0) return null;
    const floor = floorMod(offset, period);
    const plain = offset % period;
    const differs = floor < on !== plain < on;
    return (
      <p className={styles.note}>
        A cycle day is an on day when the offset modulo {period} ({on} on + {s.cycle_off} off) is below {on}. Here{" "}
        <code>
          floorMod({offset}, {period}) = {floor}
        </code>
        , so it is {floor < on ? "an on day" : "an off day"}.
        {differs ? (
          <>
            {" "}
            A plain <code>%</code> gives{" "}
            <code>
              {offset} % {period} = {String(plain)}
            </code>
            , which is below {on}: it would have called this {plain < on ? "an on day" : "an off day"}, which is wrong.
          </>
        ) : null}
      </p>
    );
  }
  if (s.pattern === "interval") {
    if (!Number.isFinite(s.every) || s.every <= 0) return null;
    return (
      <p className={styles.note}>
        An every-{s.every}-days schedule doses when the offset modulo {s.every} is 0. Here{" "}
        <code>
          floorMod({offset}, {s.every}) = {floorMod(offset, s.every)}
        </code>
        .
      </p>
    );
  }
  return null;
}
