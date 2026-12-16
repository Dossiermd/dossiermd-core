import { useState } from "react";
import { COUNTRIES } from "@/lib/countries";
import { resolveFormatContext, validZone, type AccountFormatPreferences, type DateStyle, type DisplayRuntime, type FormatContext, type TimeStyle } from "@/lib/utils";
import { Field, Lab, Panel, Select, Status, TextInput } from "../kit";
import { DATE_STYLES, FIXTURE_ZONES, FORMATTER, KINDS, PINNED, TIME_STYLES, kindOf, preferencesOf, render, row, runtimeOf, type FixtureRow, type Kind } from "./accountFormatModel";
import { ACCOUNT_FORMAT } from "./accountFormatSources";
import { literal, objectLiteral } from "./model";
import { CallResult, Rule, SourceLinks } from "./parts";
import styles from "./logic.module.css";
import own from "./accountFormat.module.css";

/** The form, as typed. An empty string is a preference left unset (null). */
type Form = {
  caseId: string;
  country: string;
  dateStyle: DateStyle | "";
  timeStyle: TimeStyle | "";
  timezone: string;
  locale: string;
  deviceZone: string;
  /** The short day renders the instant, so it has no value of its own. */
  values: Record<Exclude<Kind, "shortDay">, string>;
  now: string;
};

// The opening case and the default values all come from tests/fixtures/account_format_v1.json.
const OPENING = row("kathmandu");
const DEFAULT_VALUES: Form["values"] = {
  dateTime: OPENING.value ?? "",
  date: row("gb-auto-date").value ?? "",
  clock: row("gb-auto-clock").value ?? "",
};
const valueOf = (values: Form["values"], k: Kind) => values[k === "shortDay" ? "dateTime" : k];

function formOf(r: FixtureRow): Form {
  const p = preferencesOf(r);
  const kind = kindOf(r);
  const values = { ...DEFAULT_VALUES };
  if (kind) values[kind === "shortDay" ? "dateTime" : kind] = r.value ?? "";
  return {
    caseId: r.id,
    country: p.country ?? "",
    dateStyle: p.date_style ?? "",
    timeStyle: p.time_style ?? "",
    timezone: p.timezone ?? "",
    locale: r.runtime.locale,
    deviceZone: r.runtime.timezone,
    values,
    now: r.now,
  };
}

const START = formOf(OPENING);

const KIND_LABEL: Record<Kind, string> = {
  dateTime: "Instant",
  date: "Civil date",
  clock: "Wall-clock time",
  shortDay: "Short day",
};
const KIND_HINT: Record<Kind, string> = {
  dateTime: "A timestamp with Z or an offset.",
  date: "YYYY-MM-DD, no zone.",
  clock: "HH:mm, no date and no zone.",
  shortDay: "The instant again, without its year when it falls in the current year.",
};

export default function AccountFormatLab() {
  const [form, setForm] = useState<Form>(START);
  return (
    <Lab
      title="Dates and times by account"
      summary="Set an account's country, formats and time zone, and see how the real formatters in utils.ts render an instant, a civil date and a wall-clock time."
      onReset={() => setForm(START)}
    >
      {() => <AccountFormatBody form={form} setForm={setForm} />}
    </Lab>
  );
}

function AccountFormatBody({ form, setForm }: { form: Form; setForm: (f: Form) => void }) {
  const edit = (patch: Partial<Form>) => setForm({ ...form, ...patch, caseId: "" });
  const prefs: AccountFormatPreferences = {
    country: form.country || null,
    date_style: form.dateStyle || null,
    time_style: form.timeStyle || null,
    timezone: form.timezone || null,
  };
  const runtime: DisplayRuntime = { locale: form.locale, timezone: form.deviceZone };
  const context = resolveFormatContext(prefs, runtime);
  const pinned = PINNED.find((r) => r.id === form.caseId);
  const pinnedKind = pinned ? kindOf(pinned) : null;
  const results: Record<Kind, string> = {
    dateTime: render("dateTime", form.values.dateTime, context, form.now),
    date: render("date", form.values.date, context, form.now),
    clock: render("clock", form.values.clock, context, form.now),
    shortDay: render("shortDay", form.values.dateTime, context, form.now),
  };
  const shown = (s: string) => (s === "" ? "(empty)" : s);
  const countryKnown = form.country === "" || COUNTRIES.some((c) => c.code === form.country);
  const zoneOk = form.timezone === "" || validZone(form.timezone) !== undefined;

  // The same values, the same account, in every zone the fixture pins (and the account's own).
  const zones = [...new Set([context.timezone, ...FIXTURE_ZONES])];
  const byZone = zones.map((zone) => {
    const c = resolveFormatContext({ ...prefs, timezone: zone }, runtime);
    return { zone, dateTime: render("dateTime", form.values.dateTime, c, form.now), date: render("date", form.values.date, c, form.now), clock: render("clock", form.values.clock, c, form.now) };
  });
  const distinct = (k: "dateTime" | "date" | "clock") => new Set(byZone.map((z) => z[k])).size;
  const reads = (k: "dateTime" | "date" | "clock") => (distinct(k) === 1 ? "reads the same in every one" : `reads ${distinct(k)} different ways`);

  return (
    <>
      <Rule fn="resolveFormatContext(preferences, runtime) · formatDateTime · formatDate · formatClock · formatShortDay">
        The account decides how a date reads, not the device. Its country sets the Automatic date order and
        clock, an explicit style overrides either, and the device's language is read only when the account has
        no country. An instant is shown in the account's time zone. A civil date and a wall-clock time have no
        zone, so they never shift. A value the strict parser refuses reads Date unavailable or Time
        unavailable, never the raw text.
      </Rule>

      <Panel title="Pinned cases" hint="Every case is a row of tests/fixtures/account_format_v1.json, the vectors the web, Android, iOS and server suites all read.">
        <div className={styles.controls}>
          <div className={styles.wide}>
            <Field label="Pinned case">
              {({ id }) => (
                <Select id={id} value={form.caseId} onChange={(e) => {
                  const r = PINNED.find((x) => x.id === e.target.value);
                  if (r) setForm(formOf(r));
                }}>
                  <option value="" disabled>
                    Your own values
                  </option>
                  {PINNED.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.id}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          </div>
        </div>
      </Panel>

      <div className={styles.split}>
        <Panel title="Account" hint="What GET /me returns. Blank means the person has not set it.">
          <div className={styles.controls}>
            <Field label="Country" hint={countryKnown ? undefined : `${form.country} is not a country code: the United Kingdom's formats are used.`}>
              {({ id, describedBy }) => (
                <Select id={id} value={form.country} aria-describedby={describedBy} onChange={(e) => edit({ country: e.target.value })}>
                  <option value="">Not set</option>
                  {countryKnown ? null : <option value={form.country}>{form.country}</option>}
                  {COUNTRIES.map((c) => (
                    <option key={c.code} value={c.code}>
                      {c.name}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field label="Date format">
              {({ id }) => (
                <Select id={id} value={form.dateStyle} onChange={(e) => edit({ dateStyle: DATE_STYLES.find((s) => s === e.target.value) ?? "" })}>
                  {(["", ...DATE_STYLES] as const).map((s) => (
                    <option key={s} value={s}>
                      {`${s === "" ? "Not set" : s === "auto" ? "Automatic" : s} · ${render("date", DEFAULT_VALUES.date, resolveFormatContext({ ...prefs, date_style: s || null }, runtime), form.now)}`}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field label="Time format">
              {({ id }) => (
                <Select id={id} value={form.timeStyle} onChange={(e) => edit({ timeStyle: TIME_STYLES.find((s) => s === e.target.value) ?? "" })}>
                  {(["", ...TIME_STYLES] as const).map((s) => (
                    <option key={s} value={s}>
                      {`${s === "" ? "Not set" : s === "auto" ? "Automatic" : s} · ${render("clock", DEFAULT_VALUES.clock, resolveFormatContext({ ...prefs, time_style: s || null }, runtime), form.now)}`}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field
              label="Time zone"
              hint={form.timezone === "" ? "Blank: the device's zone is used." : zoneOk ? undefined : `validZone(${literal(form.timezone)}) → undefined: the device's zone is used.`}
            >
              {({ id, describedBy }) => (
                <>
                  <TextInput id={id} mono list={`${id}-zones`} value={form.timezone} aria-describedby={describedBy} onChange={(e) => edit({ timezone: e.target.value })} />
                  <datalist id={`${id}-zones`}>
                    {FIXTURE_ZONES.map((z) => (
                      <option key={z} value={z} />
                    ))}
                  </datalist>
                </>
              )}
            </Field>
          </div>
          <details className={styles.details}>
            <summary>The device, for what the account leaves unset</summary>
            <div className={styles.controls}>
              <Field label="Device language" hint="Read only when the account has no country.">
                {({ id, describedBy }) => <TextInput id={id} mono value={form.locale} aria-describedby={describedBy} onChange={(e) => edit({ locale: e.target.value })} />}
              </Field>
              <Field label="Device time zone" hint="Read only when the account's zone is blank or not valid.">
                {({ id, describedBy }) => <TextInput id={id} mono value={form.deviceZone} aria-describedby={describedBy} onChange={(e) => edit({ deviceZone: e.target.value })} />}
              </Field>
            </div>
          </details>
        </Panel>

        <Panel title="Values" hint="Type anything. The formatters parse strictly and say so when they cannot read a value.">
          <div className={styles.controls}>
            {(["dateTime", "date", "clock"] as const).map((k) => (
              <Field key={k} label={KIND_LABEL[k]} hint={KIND_HINT[k]}>
                {({ id, describedBy }) => (
                  <TextInput id={id} mono value={form.values[k]} aria-describedby={describedBy} onChange={(e) => edit({ values: { ...form.values, [k]: e.target.value } })} />
                )}
              </Field>
            ))}
            <Field label="Now" hint="The current instant, for the short day's year.">
              {({ id, describedBy }) => <TextInput id={id} mono value={form.now} aria-describedby={describedBy} onChange={(e) => edit({ now: e.target.value })} />}
            </Field>
          </div>
        </Panel>
      </div>

      <Panel tone="focus" title="How each value renders">
        <div aria-live="polite">
          {pinned && pinnedKind ? (
            <p className={styles.verdict}>
              <span className={styles.muted}>
                The fixture expects <code>{literal(pinned.expected)}</code> from {FORMATTER[pinnedKind]}
                {pinned.expected === results[pinnedKind] ? "; it agrees." : "; it disagrees."}
              </span>
            </p>
          ) : null}
          <div className={own.stackWrap}>
            <table className={own.stack}>
              <caption className={styles.srOnly}>Each value and what the account's formatter renders</caption>
              <thead>
                <tr>
                  <th scope="col">Value</th>
                  <th scope="col">Input</th>
                  <th scope="col">Renders as</th>
                </tr>
              </thead>
              <tbody>
                {KINDS.map((k) => (
                  <tr key={k} className={k === pinnedKind ? own.current : undefined}>
                    <th scope="row" data-label="Value">
                      {KIND_LABEL[k]}
                      <span className={own.fn}>{FORMATTER[k]}</span>
                    </th>
                    <td data-label="Input">
                      <code>{shown(valueOf(form.values, k))}</code>
                      {k === "shortDay" ? <span className={own.fn}>now: {shown(form.now)}</span> : null}
                    </td>
                    <td data-label="Renders as" className={own.result}>
                      <Rendered text={results[k]} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
        <CallResult
          lines={[
            ["resolveFormatContext(preferences, runtime)", objectLiteral(contextFields(context))],
            [`formatDateTime(${literal(form.values.dateTime)}, context)`, literal(results.dateTime)],
            [`formatDate(${literal(form.values.date)}, undefined, context)`, literal(results.date)],
            [`formatClock(${literal(form.values.clock)}, context)`, literal(results.clock)],
            [`formatShortDay(${literal(form.values.dateTime)}, ${literal(form.now)}, context)`, literal(results.shortDay)],
          ]}
        />
        <details className={styles.details}>
          <summary>The preferences and runtime passed in</summary>
          <CallResult
            label="AccountFormatPreferences, DisplayRuntime"
            lines={[
              ["preferences", objectLiteral({ ...prefs })],
              ["runtime", objectLiteral({ ...runtime })],
            ]}
          />
        </details>
      </Panel>

      <Panel title="The same values in other zones" hint="The account's formats, with only the time zone changed.">
        <div className={own.stackWrap}>
          <table className={own.stack}>
            <caption className={styles.srOnly}>The instant, the civil date and the wall-clock time in each zone</caption>
            <thead>
              <tr>
                <th scope="col">Time zone</th>
                <th scope="col">Instant</th>
                <th scope="col">Civil date</th>
                <th scope="col">Wall-clock time</th>
              </tr>
            </thead>
            <tbody>
              {byZone.map((z) => (
                <tr key={z.zone} className={z.zone === context.timezone ? own.current : undefined}>
                  <th scope="row" data-label="Time zone">
                    <code>{z.zone}</code>
                    {z.zone === context.timezone ? <span className={own.fn}>the account's zone</span> : null}
                  </th>
                  <td data-label="Instant" className={own.result}>
                    <Rendered text={z.dateTime} />
                  </td>
                  <td data-label="Civil date" className={own.result}>
                    <Rendered text={z.date} />
                  </td>
                  <td data-label="Wall-clock time" className={own.result}>
                    <Rendered text={z.clock} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className={styles.note}>
          Across these {zones.length} zones the instant {reads("dateTime")}, the civil date {reads("date")}, and the wall-clock time {reads("clock")}.
        </p>
      </Panel>

      <SourceLinks sources={ACCOUNT_FORMAT} />
    </>
  );
}

const UNAVAILABLE = /unavailable$/;

/** A rendered string, with the formatter's refusal marked as such rather than shown as data. */
function Rendered({ text }: { text: string }) {
  if (text === "") return <span className={styles.muted}>(empty: nothing to show)</span>;
  if (UNAVAILABLE.test(text)) return <Status tone="info">{text}</Status>;
  return <>{text}</>;
}

const contextFields = (c: FormatContext): Record<string, unknown> => ({
  country: c.country,
  dateStyle: c.dateStyle,
  timeStyle: c.timeStyle,
  dateOrder: c.dateOrder,
  hourCycle: c.hourCycle,
  timezone: c.timezone,
});
