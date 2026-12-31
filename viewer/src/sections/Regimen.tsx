import { useFormatPreferences } from "@/lib/formatPreferences";
import { useOriginalTarget } from "~/data/useOriginalTarget";
import { SavedExplanationLinks } from "./RecordExplanations";
/**
 * Medications & supplements — one regimen subsystem, two doors, exactly as the app splits it.
 *
 * `Supplement.kind` is the discriminator (`"medication"` vs `"supplement"`), so both pages are
 * the same component with a different `kind` — the app's own arrangement, not a second
 * implementation. Every label is imported (`@/lib/supplements`: `doseLabel`,
 * `intakeTimingLabel`, `regimenClassLabel`, `classifySupplement`, the legacy time of day's
 * `SUPPLEMENT_TIMES_OF_DAY`; the schedule line is
 * `@/lib/doseSchedule`'s `describeSchedule`, read through `scheduleOf` so an archive written
 * before rows carried a `schedule` falls back to the one its `frequency` means).
 *
 * **"Keep private" rows are shown.** `exclude_from_processing` keeps a row out of reports,
 * shares and the assistant — but this archive IS the user's
 * own copy, and a copy of record that silently omitted someone's contraception would be
 * lying about their regimen. The row renders normally, marked so the reader knows it never
 * leaves.
 *
 * **Adherence mirrors the server's, over the archive's own window.** The number web's
 * `AdherenceRing` shows is `SupplementOut.adherence_30d`, which the server computes in
 * `app/services/supplement.py compute_adherence` as `doses logged / Σ expectedDoses(day)` over
 * its scored days (no pause, no day under an older schedule). An archive carries no server-derived field and has no
 * "last 30 days" against a live clock, so {@link adherenceOver} re-derives that same ratio over
 * the regimen's EXPORTED window (start → export date). Same formula, honest window — including
 * the server's minimum-history floors, or an archive covering three days would show 100% where
 * the live app says it cannot tell yet.
 */
import { RegimenDaySheet } from "@/components/RegimenDaySheet";
import { AdherenceRing } from "@/components/AdherenceRing";
import {
  describeSchedule,
  nextDue,
  nextDueLabel,
  todayIn,
  scheduleOf,
  slotsCarryWhen,
  timingConflicts,
  timingWarning,
} from "@/lib/doseSchedule";
import {
  adherenceOver,
  ADHERENCE_BUILDING,
  ADHERENCE_MIN_ACTIVE_DAYS,
  ADHERENCE_MIN_EXPECTED_DOSES,
  ADHERENCE_NO_HISTORY,
  classifySupplement,
  doseLabel,
  intakeTimingLabel,
  SUPPLEMENT_TIMES_OF_DAY,
  regimenClassLabel,
  regimenVocabulary,
  isTaken,
  scoredDoses,
} from "@/lib/supplements";
import { stockEventLine, SUPPLY_COPY, supplyLine } from "@/lib/supply";
import { formatClock, formatDate, formatDateTime } from "@/lib/utils";
import { Badge } from "@dossiermd/shared/ui/badge";
import { Card } from "@dossiermd/shared/ui/card";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { Pill, Tablets } from "lucide-react";
import { useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import type { DatasetRows } from "~/data/datasets";
import { useBoot, useDataset, useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

type SupplementRow = DatasetRows["supplements"];
type IntakeRow = DatasetRows["supplement_intakes"];

export const Medications = () => <Regimen kind="medication" />;
export const Supplements = () => <Regimen kind="supplement" />;

function Regimen({ kind }: { kind: "medication" | "supplement" }) {
  const boot = useBoot();
  const { memberId, members } = useMemberScope();
  const { rows: all, status } = useMemberRows("supplements", memberId);
  const { rows: archiveRows } = useDataset("supplements");
  const { rows: intakes, status: intakeStatus, truncated: intakesTruncated } = useMemberRows("supplement_intakes", memberId);
  const { rows: doses } = useMemberRows("doses", memberId);

  const medication = kind === "medication";
  const exportedOn = (boot?.manifest.created_at ?? "").slice(0, 10);
  const rows = useMemo(
    () =>
      all
        .filter((s) => (s.kind ?? "supplement") === kind)
        .sort((a, b) => Number(b.active) - Number(a.active) || a.name.localeCompare(b.name)),
    [all, kind],
  );
  const [params] = useSearchParams();
  const itemId = params.get("item");
  const selected = rows.find(row => row.id === itemId);
  const itemInArchive = itemId != null && archiveRows.some(row => row.id === itemId);
  const missing = itemId != null && status === "ready" && !itemInArchive;
  useOriginalTarget("item", status === "ready" && selected != null);
  const showMember = memberId == null && members.length > 1;
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";
  const title = medication ? "Medications" : "Supplements";

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title={title}
        subtitle={
          medication
            ? "Everything prescribed or taken as medicine, as the regimen stood when this archive was exported."
            : "Vitamins, minerals and everything else taken alongside medicine."
        }
      />
      {missing && <p role="status">This item is no longer available.</p>}
      {rows.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={medication ? <Tablets /> : <Pill />}
          loading="Loading the regimen…"
          title={`No ${medication ? "medications" : "supplements"} in this archive`}
          description={`${title} recorded in the app appear here with dose, schedule and what was actually taken.`}
        />
      ) : (
        <div className="space-y-8">
          <section aria-labelledby="regimen-list">
            <h2 id="regimen-list" className="sr-only">
              {title}
            </h2>
            <div className="space-y-3">
              {rows.map((row) => (
                <RegimenCard
                  key={row.id}
                  row={row}
                  selected={row.id === selected?.id}
                  intakes={intakes.filter((i) => i.supplement_id === row.id)}
                  exportedOn={exportedOn}
                  exportedAt={boot?.manifest.created_at ?? ""}
                  intakesKnown={intakeStatus === "ready" && !intakesTruncated}
                  who={showMember ? name(row.member_id) : null}
                />
              ))}
            </div>
          </section>

          {(itemId == null || selected || itemInArchive) && <IntakeHistory key={`${memberId}:${kind}:${itemId}`} rows={selected ? [selected] : rows} selectedId={selected?.id} intakes={intakes} name={name} known={intakeStatus === "ready" && !intakesTruncated} />}
          {medication && <DoseLog doses={doses} showMember={showMember} name={name} />}
        </div>
      )}
    </div>
  );
}

function RegimenCard({
  row,
  selected,
  intakes,
  exportedOn,
  exportedAt,
  intakesKnown,
  who,
}: {
  row: SupplementRow;
  selected: boolean;
  intakes: IntakeRow[];
  exportedOn: string;
  exportedAt: string;
  intakesKnown: boolean;
  who: string | null;
}) {
  useFormatPreferences();
  const dose = doseLabel(row.dose ?? null, row.dose_unit ?? null);
  // Old archives predate `intake_timing` and carry only the boolean it replaced.
  const timing = intakeTimingLabel(row.intake_timing ?? (row.with_food ? "with_food" : null));
  const klass = row.supplement_class || (row.kind === "medication" ? "other" : classifySupplement(row.name));
  const schedule = useMemo(() => scheduleOf(row, exportedOn), [row, exportedOn]);
  const at = new Date(exportedAt);
  // The item's own day at export, as the live app's figure uses.
  const lastDay = Number.isFinite(at.getTime()) && schedule.tz ? todayIn(schedule.tz, at) : exportedOn;
  const adherence = useMemo(
    () => exportedOn && intakesKnown ? adherenceOver(schedule, row, intakes.filter(isTaken).map((i) => i.taken_on), null, lastDay, lastDay) : null,
    [schedule, row, intakes, exportedOn, lastDay, intakesKnown],
  );
  // Why there is no figure, from the archive's OWN window (its start to the export),
  // never the live API field and never a future promise — an insufficient archive states the
  // days and expected doses it covers, identically however long after export it is opened.
  const frozenHistory = useMemo(() => {
    if (!exportedOn) return ADHERENCE_BUILDING;
    const window = scoredDoses(schedule, row, intakes.filter(isTaken).map((i) => i.taken_on), null, lastDay, lastDay);
    const enough = window.days >= ADHERENCE_MIN_ACTIVE_DAYS && window.expected >= ADHERENCE_MIN_EXPECTED_DOSES;
    const status = !row.started_on ? "start_unknown" : enough ? "available" : "too_sparse";
    return ADHERENCE_NO_HISTORY({ status }, window) ?? ADHERENCE_BUILDING;
  }, [schedule, row, intakes, exportedOn, lastDay]);
  const nextText = row.active && !["daily", "as_needed"].includes(schedule.pattern) && intakesKnown && Number.isFinite(at.getTime())
    ? nextDueLabel(nextDue(schedule, row.started_on, row.ended_on ?? null, at,
        intakes.filter(i => i.taken_on === todayIn(schedule.tz ?? "UTC", at)).length, "UTC",
        todayIn(schedule.tz ?? "UTC", at)),
        schedule.tz ?? "UTC", "Next scheduled at export") : null;
  return (
    <Card id={`item-${row.id}`} tabIndex={-1} aria-current={selected ? "true" : undefined} className={`flex flex-col sm:flex-row items-start gap-4 p-4 [overflow-wrap:anywhere]${selected ? " ring-2 ring-primary" : ""}`}>
      <div className="min-w-0 flex-1">
        <SavedExplanationLinks source={{ kind: "supplement", id: row.id }} />
        <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
          <span className="font-semibold">{row.name}</span>
          {row.brand && <span className="text-sm text-muted-foreground">{row.brand}</span>}
          {!row.active && (
            <Badge variant="secondary" className="shrink-0">
              {regimenVocabulary(row.kind).stopped}
            </Badge>
          )}
          {row.exclude_from_processing && (
            <Badge variant="outline" className="shrink-0">
              Kept private
            </Badge>
          )}
        </div>
        <p className="mt-1 text-sm text-muted-foreground">
          {[
            dose,
            describeSchedule(schedule, formatClock),
            // A pre-schedule time of day, only while no dose says when itself, in the app's
            // words ("Morning", not the stored "morning").
            slotsCarryWhen(schedule) || !row.timing
              ? null
              : (SUPPLEMENT_TIMES_OF_DAY.find((t) => t.value === row.timing)?.label ?? row.timing),
            timing,
            row.form,
            row.route,
          ]
            .filter(Boolean)
            .join(" · ")}
        </p>
        <p className="mt-1 text-xs text-ink-3">
          {[
            regimenClassLabel(row.kind, klass),
            row.started_on ? `from ${formatDate(row.started_on)}` : null,
            row.ended_on ? `to ${formatDate(row.ended_on)}` : null,
            row.prescriber,
            row.unii_display ? `UNII ${row.unii_code}` : null,
            who,
          ]
            .filter(Boolean)
            .join(" · ")}
        </p>
        {nextText && <p className="mt-1 text-sm text-muted-foreground">{nextText}</p>}
        {/* A label saved with another time is shown as saved, with the review
            sentence — the archive is read-only, so it offers no way to change it. */}
        {timingConflicts(schedule).map((c) => (
          <p key={c.slot_index} className="mt-1 text-sm font-medium">
            {timingWarning(c.label, c.time)}
          </p>
        ))}
        {row.notes && <p className="mt-1 text-sm text-muted-foreground">{row.notes}</p>}
        <SupplyBlock row={row} />
        {row.exclude_from_processing && (
          <p className="mt-1 text-xs text-ink-3">
            Marked &ldquo;keep private&rdquo;: it is in your own copy, but it never rode a
            report, a share or the assistant.
          </p>
        )}
      </div>
      {/* Mirrors web's `AdherencePill`: a regimen with no schedule to measure against keeps a
          muted pill rather than a ring that would read 100% for a single dose — and so does a
          SCHEDULED regimen this archive covers for too few days to score. Two different
          statements; saying "As needed" for the second would call a daily medication as-needed,
          and drawing nothing at all would leave the reader to guess. Doses this page could not
          read are a third: scoring them would draw a 0% ring. */}
      {schedule.pattern === "as_needed" || !adherence ? (
        <span className="self-start rounded-2xl bg-muted px-2.5 py-1 text-[11px] font-semibold text-muted-foreground sm:max-w-[16rem] [overflow-wrap:anywhere]">
          {schedule.pattern === "as_needed" ? "As needed" : intakesKnown ? frozenHistory : "Dose history unavailable"}
        </span>
      ) : (
        <AdherenceRing
          value={adherence.ratio}
          label={`${row.name}: ${Math.round(adherence.ratio * 100)}% of the doses expected over the ${
            adherence.days
          } day${adherence.days === 1 ? "" : "s"} this archive covers were logged`}
        />
      )}
    </Card>
  );
}

/** The ledger's kinds (`app/models/supplement.py` STOCK_EVENT_KINDS), each worded by `stockEventLine`. */
const LEDGER_KINDS: ReadonlySet<unknown> = new Set(["count", "refill", "dose_size", "rebase"]);

/**
 * The item's supply as the archive froze it. The server computed every figure at export; the line
 * is worded by the shared `supplyLine` and prefixed with the export day, because this page has no
 * live clock and must never read as "now". The ledger lists newest first (same instant: by kind),
 * each entry in the unit it was recorded in — an entry from before a unit change must not be
 * relabelled — falling back to the item's own unit only for an archive older than that.
 */
function SupplyBlock({ row }: { row: SupplementRow }) {
  // A malformed archive must not take the whole section down. A supply is stated only with a
  // number on hand, or as unknown when it needs a count ("NaN doses left" otherwise); a
  // non-array ledger is empty, and an entry without one of the four ledger kinds, a quantity or
  // a readable instant is skipped (an unknown kind would render an empty row).
  const raw = row.supply ?? null;
  const supply = raw && (typeof raw.on_hand === "number" && Number.isFinite(raw.on_hand)
    || (raw.on_hand == null && raw.status === "needs_count")) ? raw : null;
  const events = (Array.isArray(row.stock_events) ? row.stock_events : []).filter(
    (e) =>
      e != null &&
      LEDGER_KINDS.has(e.kind) &&
      typeof e.quantity === "number" &&
      Number.isFinite(e.quantity) &&
      typeof e.recorded_at === "string" &&
      Number.isFinite(Date.parse(e.recorded_at)),
  );
  if (!supply && events.length === 0) return null;
  // Instants, not strings: "…09:00:00+00:00" and "…09:00:00.500000+00:00" (isoformat drops a zero
  // fraction) or a "Z" suffix do not order as text.
  const sorted = [...events].sort(
    (a, b) => Date.parse(b.recorded_at) - Date.parse(a.recorded_at) || a.kind.localeCompare(b.kind),
  );
  return (
    <>
      {supply && (
        <p className="mt-1 text-sm text-muted-foreground" data-testid={`supply-line-${row.id}`}>
          {SUPPLY_COPY.archive_prefix.replace("{date}", formatDate(supply.as_of)) +
            supplyLine(supply, supply.enough_until ? formatDate(supply.enough_until) : null)}
        </p>
      )}
      {sorted.length > 0 && (
        <details className="mt-1 text-sm" data-testid={`supply-history-${row.id}`}>
          <summary className="cursor-pointer text-muted-foreground">{SUPPLY_COPY.history_title}</summary>
          <p className="mt-1 text-xs text-ink-3">{SUPPLY_COPY.history_note}</p>
          <ul className="mt-1 space-y-0.5">
            {sorted.map((e, i) => (
              <li key={`${e.recorded_at}:${e.kind}:${i}`}>
                {stockEventLine(e.kind, e.quantity, typeof e.unit === "string" ? e.unit : (supply?.unit ?? "dose"))} · {formatDateTime(e.recorded_at)}
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}

/** Every logged intake, newest first — the "did I actually take it?" record. */
function IntakeHistory({ rows, selectedId, intakes, name, known }: { rows: SupplementRow[]; selectedId?: string; intakes: IntakeRow[]; name: (id: string) => string; known: boolean }) {
  useFormatPreferences();
  const [selected, setSelected] = useState<IntakeRow | null>(null);
  const selectedRow = rows.find(r => r.id === selected?.supplement_id);
  if (!known) return <p role="status">Dose history is unavailable. Try again.</p>;
  const names = new Map(rows.map((r) => [r.id, r.name]));
  const mine = intakes.filter((i) => names.has(i.supplement_id));
  if (mine.length === 0) return null;
  return (
    <section aria-labelledby="regimen-intakes" data-testid={selectedId ? `regimen-history-${selectedId}` : undefined}>
      <h2
        id="regimen-intakes"
        className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
      >
        Dose history
      </h2>
      <div className="mt-3">
        <Table>
          <THead>
            <TR>
              <TH>What</TH>
              <TH>When</TH>
              <TH>Dose</TH>
              <TH>Logged by</TH>
            </TR>
          </THead>
          <TBody>
            {[...mine]
              .sort((a, b) => (b.taken_at ?? b.taken_on).localeCompare(a.taken_at ?? a.taken_on))
              .map((intake) => (
                <TR key={intake.id}>
                  <TD>{names.get(intake.supplement_id)}</TD>
                  <TD>
                    <button type="button" className="min-h-11 underline focus-visible:outline focus-visible:outline-2" aria-label={`Inspect ${names.get(intake.supplement_id)} · ${name(intake.member_id)} · ${formatDate(intake.taken_on)}`} onClick={() => setSelected(intake)}>
                      {intake.taken_at ? formatDateTime(intake.taken_at) : formatDate(intake.taken_on)}
                    </button>
                  </TD>
                  <TD>{isTaken(intake) ? intake.dose ?? "Usual dose" : "Skipped"}</TD>
                  <TD>{intake.source}</TD>
                </TR>
              ))}
          </TBody>
        </Table>
      </div>
      {selected && selectedRow && <RegimenDaySheet open onOpenChange={v => { if (!v) setSelected(null); }} date={selected.taken_on}
        personName={name(selectedRow.member_id)} supplement={selectedRow} history={{state: "known", value: intakes.filter(i => i.supplement_id === selectedRow.id)}} canEdit={false} />}
    </section>
  );
}

/** One-off doses — the "took a painkiller" log, which is a separate record from a regimen. */
function DoseLog({
  doses,
  showMember,
  name,
}: {
  doses: DatasetRows["doses"][];
  showMember: boolean;
  name: (id: string) => string;
}) {
  useFormatPreferences();
  if (doses.length === 0) return null;
  return (
    <section aria-labelledby="regimen-doses">
      <h2
        id="regimen-doses"
        className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
      >
        One-off doses
      </h2>
      <p className="mt-1 text-sm text-muted-foreground">
        Things taken as needed rather than on a schedule — a painkiller, a rescue inhaler.
      </p>
      <div className="mt-3">
        <Table>
          <THead>
            <TR>
              {showMember && <TH>Person</TH>}
              <TH>What</TH>
              <TH align="right">Amount</TH>
              <TH>When</TH>
              <TH>Notes</TH>
            </TR>
          </THead>
          <TBody>
            {[...doses]
              .sort((a, b) => b.taken_at.localeCompare(a.taken_at))
              .map((dose) => (
                <TR key={dose.id}>
                  {showMember && <TD>{name(dose.member_id)}</TD>}
                  <TD>{dose.name}</TD>
                  <TD align="right" className="tabular-nums">
                    {doseLabel(dose.amount ?? null, dose.unit ?? null) || "—"}
                  </TD>
                  <TD>{formatDateTime(dose.taken_at)}</TD>
                  <TD>{dose.notes || "—"}</TD>
                </TR>
              ))}
          </TBody>
        </Table>
      </div>
    </section>
  );
}
