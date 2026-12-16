import { useState } from "react";
import { occurrencesInRange } from "@/lib/schedule";
import { Button, Field, Lab, Panel, Select, TextInput } from "../kit";
import { addDays, isIsoDate, lastOfMonth, literal, monthTitle, monthWeeks, objectLiteral, shiftMonth, shortDay } from "./model";
import { CallResult, DayGrid, Rule, SourceLinks } from "./parts";
import { RECURRENCE_PRESETS, type RecurringEvent } from "./recurrencePresets";
import { RECURRENCE } from "./sources";
import styles from "./logic.module.css";

type Unit = "day" | "week" | "month" | "year";
const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const UNITS: { value: Unit | ""; label: string }[] = [
  { value: "", label: "Does not repeat" },
  { value: "day", label: "Day" },
  { value: "week", label: "Week" },
  { value: "month", label: "Month" },
  { value: "year", label: "Year" },
];
const LIST_LIMIT = 8;

const weekdaySet = (csv: string | null) =>
  (csv ?? "").split(",").filter((x) => x.trim() !== "").map(Number);

export default function RecurrenceLab() {
  const [presetKey, setPresetKey] = useState(RECURRENCE_PRESETS[0].key);
  const [event, setEvent] = useState<RecurringEvent>(RECURRENCE_PRESETS[0].event);
  const [month, setMonth] = useState(RECURRENCE_PRESETS[0].month);
  const [selected, setSelected] = useState(`${RECURRENCE_PRESETS[0].month}-28`);

  const choose = (key: string) => {
    const p = RECURRENCE_PRESETS.find((x) => x.key === key) ?? RECURRENCE_PRESETS[0];
    setPresetKey(p.key);
    setEvent(p.event);
    setMonth(p.month);
    setSelected(occurrencesInRange(p.event, `${p.month}-01`, lastOfMonth(p.month))[0] ?? `${p.month}-01`);
  };

  return (
    <Lab
      title="Calendar recurrence"
      summary="Expand a repeating event with the real occurrencesInRange and see which days it lands on, month by month."
      onReset={() => choose(RECURRENCE_PRESETS[0].key)}
    >
      {() => (
        <RecurrenceBody
          presetKey={presetKey}
          choose={choose}
          event={event}
          setEvent={(e) => {
            setPresetKey("");
            setEvent(e);
          }}
          month={month}
          setMonth={setMonth}
          selected={selected}
          setSelected={setSelected}
        />
      )}
    </Lab>
  );
}

function RecurrenceBody({
  presetKey,
  choose,
  event,
  setEvent,
  month,
  setMonth,
  selected,
  setSelected,
}: {
  presetKey: string;
  choose: (key: string) => void;
  event: RecurringEvent;
  setEvent: (e: RecurringEvent) => void;
  month: string;
  setMonth: (m: string) => void;
  selected: string;
  setSelected: (iso: string) => void;
}) {
  const first = `${month}-01`;
  const last = lastOfMonth(month);
  const inMonth = occurrencesInRange(event, first, last);
  const hits = new Set(inMonth);
  // The next occurrences from the start, over a year (plus a day for the yearly case).
  const listEnd = addDays(event.scheduled_for, 366);
  const upcoming = occurrencesInRange(event, event.scheduled_for, listEnd);
  const unit = (event.recurrence_unit ?? "") as Unit | "";
  const days = weekdaySet(event.recurrence_weekdays);

  const goMonth = (m: string, focus?: string) => {
    setMonth(m);
    setSelected(focus ?? `${m}-01`);
  };
  const toggleDay = (d: number) => {
    const next = days.includes(d) ? days.filter((x) => x !== d) : [...days, d].sort((a, b) => a - b);
    setEvent({ ...event, recurrence_weekdays: next.length ? next.join(",") : null });
  };

  return (
    <>
      <Rule fn="occurrencesInRange(event, start, end)">
        A monthly or yearly event clamps to the end of a short month, and the next step starts from that
        clamped date, not the original day: an event on 31 January falls on 28 February, then 28 March. A
        weekly event with chosen weekdays fills the rest of the current week, then jumps the interval from
        Monday. The server does the same in <code>add_interval</code>.
      </Rule>

      <Panel title="The event" hint="Pick a pinned case, or change any field.">
        <div className={styles.presetRow} role="group" aria-label="Pinned cases">
          {RECURRENCE_PRESETS.map((p) => (
            <Button key={p.key} variant={p.key === presetKey ? "primary" : "ghost"} aria-pressed={p.key === presetKey} onClick={() => choose(p.key)}>
              {p.label}
            </Button>
          ))}
        </div>
        <div className={styles.controls}>
          <Field label="First date">
            {({ id }) => (
              <TextInput
                id={id}
                type="date"
                value={event.scheduled_for}
                onChange={(e) => {
                  if (!isIsoDate(e.target.value)) return;
                  setEvent({ ...event, scheduled_for: e.target.value });
                  goMonth(e.target.value.slice(0, 7), e.target.value);
                }}
              />
            )}
          </Field>
          <Field label="Repeats every">
            {({ id }) => (
              <Select
                id={id}
                value={unit}
                onChange={(e) => {
                  const u = e.target.value as Unit | "";
                  setEvent({
                    ...event,
                    recurrence_unit: u || null,
                    recurrence_interval: u ? event.recurrence_interval ?? 1 : null,
                    recurrence_weekdays: u === "week" ? event.recurrence_weekdays : null,
                  });
                }}
              >
                {UNITS.map((u) => (
                  <option key={u.value} value={u.value}>
                    {u.label}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          {unit ? (
            <Field label="Interval" hint={`Every ${event.recurrence_interval ?? 1} ${unit}${(event.recurrence_interval ?? 1) === 1 ? "" : "s"}`}>
              {({ id, describedBy }) => (
                <TextInput
                  id={id}
                  type="number"
                  min={1}
                  inputMode="numeric"
                  aria-describedby={describedBy}
                  value={event.recurrence_interval ?? ""}
                  onChange={(e) => {
                    const n = Number.parseInt(e.target.value, 10);
                    setEvent({ ...event, recurrence_interval: Number.isFinite(n) && n > 0 ? n : 1 });
                  }}
                />
              )}
            </Field>
          ) : null}
          {unit ? (
            <Field label="Until (optional)" hint="Inclusive.">
              {({ id, describedBy }) => (
                <TextInput
                  id={id}
                  type="date"
                  aria-describedby={describedBy}
                  value={event.recurrence_until ?? ""}
                  onChange={(e) => setEvent({ ...event, recurrence_until: isIsoDate(e.target.value) ? e.target.value : null })}
                />
              )}
            </Field>
          ) : null}
          {unit ? (
            <Field label="Count (optional)" hint="Includes the first date.">
              {({ id, describedBy }) => (
                <TextInput
                  id={id}
                  type="number"
                  min={1}
                  inputMode="numeric"
                  aria-describedby={describedBy}
                  value={event.recurrence_count ?? ""}
                  onChange={(e) => {
                    const n = Number.parseInt(e.target.value, 10);
                    setEvent({ ...event, recurrence_count: Number.isFinite(n) && n > 0 ? n : null });
                  }}
                />
              )}
            </Field>
          ) : null}
        </div>
        {unit === "week" ? (
          <fieldset className={styles.chips}>
            <legend className={styles.legend}>On these days (none: the first date's weekday)</legend>
            {DAY_NAMES.map((name, d) => (
              <label key={name} className={styles.chip}>
                <input type="checkbox" checked={days.includes(d)} onChange={() => toggleDay(d)} />
                <span>{name}</span>
              </label>
            ))}
          </fieldset>
        ) : null}
      </Panel>

      <Panel
        title={monthTitle(month)}
        hint="Page Up and Page Down change the month. Arrow keys move by day and week."
        actions={
          <>
            <Button variant="ghost" onClick={() => goMonth(shiftMonth(month, -1))}>
              Previous month
            </Button>
            <Button variant="ghost" onClick={() => goMonth(shiftMonth(month, 1))}>
              Next month
            </Button>
          </>
        }
      >
        <DayGrid
          caption={`Occurrences in ${monthTitle(month)}`}
          weeks={monthWeeks(month)}
          selected={selected}
          onSelect={setSelected}
          bounds={[first, last]}
          onLeave={(iso) => goMonth(iso.slice(0, 7), iso)}
          cell={(iso) => {
            const on = hits.has(iso);
            const isFirst = iso === event.scheduled_for;
            return {
              mark: on ? "●" : "",
              meaning: on ? (isFirst ? "the first date" : "an occurrence") : "no occurrence",
              on,
              ringed: isFirst,
            };
          }}
          summary={
            inMonth.length
              ? `${inMonth.length} occurrence${inMonth.length === 1 ? "" : "s"} this month: ${inMonth.map(shortDay).join(", ")}.`
              : "No occurrences this month."
          }
        />
        <CallResult lines={[[`occurrencesInRange(event, ${literal(first)}, ${literal(last)})`, literal(inMonth)]]} />
      </Panel>

      <Panel title={`The next ${LIST_LIMIT} from the first date`} tone="sunken">
        {upcoming.length ? (
          <ol className={styles.occurrences}>
            {upcoming.slice(0, LIST_LIMIT).map((iso) => (
              <li key={iso}>
                <button type="button" className={styles.linkButton} onClick={() => goMonth(iso.slice(0, 7), iso)}>
                  {shortDay(iso)}
                </button>
              </li>
            ))}
          </ol>
        ) : (
          <p className={styles.note}>None within a year.</p>
        )}
        <CallResult
          lines={[[`occurrencesInRange(event, ${literal(event.scheduled_for)}, ${literal(listEnd)}).slice(0, ${LIST_LIMIT})`, literal(upcoming.slice(0, LIST_LIMIT))]]}
        />
      </Panel>

      <details className={styles.details}>
        <summary>The event object passed in</summary>
        <CallResult label="event" lines={[["event", objectLiteral(event as unknown as Record<string, unknown>)]]} />
      </details>

      <SourceLinks sources={RECURRENCE} />
    </>
  );
}
