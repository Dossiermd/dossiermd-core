import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Menstrual cycle — the logged days, and what the app made of them.
 *
 * `@/lib/cycle` does all of the thinking (`analyzeCycles`, `classifyDay`, `phaseOfDay`,
 * `symptomPhasePatterns`, the flow/phase label maps), and web's own `MonthGrid` draws the
 * calendar — the same element the app's cycle page uses.
 *
 * Two archive-specific choices, both about "when is now":
 *
 * * **`analyzeCycles` is evaluated as of the EXPORT date**, which it takes as a parameter. A
 *   prediction relative to today would drift further from the truth every year the archive
 *   sits on a disk; relative to the export it stays exactly what the app said.
 * * **The calendar opens on the last logged month**, not the current one, so the page opens
 *   on the data instead of on an empty grid.
 *
 * The person's declared expectations (`cycle_preferences`) are honoured exactly as online —
 * they seed the prediction until enough cycles are logged to measure the real averages.
 */
import { StatCard } from "@/components/StatCard";
import { MonthGrid } from "@/components/MonthGrid";
import {
  ACTIVITY_LABEL,
  analyzeCycles,
  classifyDay,
  cycleOptionsFor,
  FLOW_LABEL,
  MUCUS_LABEL,
  PHASE_LABEL,
  symptomPhasePatterns,
  type CervicalMucus,
  type DayMark,
  type Flow,
  type SexualActivity,
} from "@/lib/cycle";
import { unreadableNote } from "@/lib/journal";
import type { CycleLog } from "@/lib/types";
import { cn, formatDate, titleCase } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { DropletIcon } from "lucide-react";
import { useMemo, useState } from "react";
import { PageHeader } from "~/components/PageHeader";
import { combinedStatus, SectionEmpty } from "~/components/SectionEmpty";
import { monthOf } from "~/data/display";
import { useBoot, useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

/** How a classified day is tinted + what a screen reader is told about it. Matches the
 *  app's own calendar vocabulary. */
const MARKS: Record<Exclude<DayMark, null>, { tint: string; label: string }> = {
  period: { tint: "bg-clay-tint", label: "period" },
  "predicted-period": { tint: "bg-clay-tint/50", label: "period predicted" },
  fertile: { tint: "bg-sage-tint", label: "fertile window" },
  ovulation: { tint: "bg-primary/20", label: "ovulation predicted" },
  logged: { tint: "bg-muted", label: "logged" },
};

export function Cycle() {
  useFormatPreferences();
  const boot = useBoot();
  const { memberId, member } = useMemberScope();
  const { rows, status } = useMemberRows("cycle_logs", memberId);
  const { rows: prefs, status: prefsStatus } = useMemberRows("cycle_preferences", memberId);
  const { rows: pregnancies, status: pregnanciesStatus } = useMemberRows("pregnancies", memberId);

  const logs = rows as CycleLog[];
  const exportedOn = (boot?.manifest.created_at ?? "").slice(0, 10);
  const pref = prefs[0];
  // Until both are read there is no phase and no prediction: an unreadable pregnancy file is not
  // "not pregnant". Pausing as for a pregnancy keeps the measured averages.
  const basis = combinedStatus(prefsStatus, pregnanciesStatus);
  const stats = useMemo(
    () =>
      analyzeCycles(
        logs,
        exportedOn || undefined,
        basis === "settled" ? cycleOptionsFor(pregnancies, pref) : { pregnant: true },
      ),
    [logs, exportedOn, pregnancies, pref, basis],
  );
  const byDay = useMemo(() => new Map(logs.map((log) => [log.logged_on, log])), [logs]);
  const patterns = useMemo(
    () => (basis === "settled" ? symptomPhasePatterns(logs, stats) : []),
    [logs, stats, basis],
  );

  const last = stats.lastPeriodStart ?? logs[logs.length - 1]?.logged_on ?? exportedOn;
  const [month, setMonth] = useState(() => monthOf(last));

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Cycle"
        subtitle={
          member
            ? `${member.display_name}'s logged days, and what they averaged out to.`
            : "Logged cycle days, and what they averaged out to."
        }
      />
      {logs.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<DropletIcon />}
          loading="Loading cycle days…"
          title="No cycle days in this archive"
          description="Days logged in the app appear here on a calendar, with the averages they produce."
        />
      ) : (
        <div className="space-y-6">
          <section aria-labelledby="cycle-summary">
            <h2 id="cycle-summary" className="sr-only">
              Cycle at a glance
            </h2>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <StatCard label="Days logged" value={String(stats.loggedDays)} />
              <StatCard
                label="Cycle length"
                value={stats.avgCycleLength != null ? `${stats.avgCycleLength} d` : "—"}
              />
              <StatCard
                label="Period length"
                value={stats.avgPeriodLength != null ? `${stats.avgPeriodLength} d` : "—"}
              />
              <StatCard label="Regularity" value={titleCase(stats.regularity)} />
            </div>
          </section>

          <Card className="p-4">
            <p className="text-sm">
              {stats.lastPeriodStart
                ? `Last period started ${formatDate(stats.lastPeriodStart)}.`
                : "No period start was detected in this archive."}{" "}
              {basis === "error" &&
                "The pregnancies or cycle settings in this archive couldn't be read, so no phase or prediction is shown."}
              {basis === "settled" && stats.phase !== "unknown" && (
                <>
                  At export this was the <strong>{PHASE_LABEL[stats.phase].toLowerCase()}</strong>{" "}
                  phase
                  {stats.currentCycleDay != null ? `, day ${stats.currentCycleDay}` : ""}.
                </>
              )}
            </p>
            {stats.nextPeriod && (
              <p className="mt-1 text-sm text-muted-foreground">
                The next period was expected around {formatDate(stats.nextPeriod)}
                {stats.nextPeriodRange
                  ? ` (${formatDate(stats.nextPeriodRange[0])} – ${formatDate(
                      stats.nextPeriodRange[1],
                    )})`
                  : ""}
                {stats.predictionIsEstimate ? " — an estimate, from too few logged cycles" : ""}.
              </p>
            )}
            {stats.insight && <p className="mt-1 text-sm text-muted-foreground">{stats.insight}</p>}
            <p className="mt-2 text-xs text-ink-3">
              Predictions are as of the export{exportedOn ? ` (${formatDate(exportedOn)})` : ""} —
              an archive has no today.
            </p>
          </Card>

          <section aria-labelledby="cycle-calendar">
            <h2
              id="cycle-calendar"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Calendar
            </h2>
            <div className="mt-3">
              <MonthGrid
                month={month}
                onMonthChange={setMonth}
                dayLabel={(_date, { dIso }) => {
                  const mark = classifyDay(dIso, byDay, stats);
                  const flow = byDay.get(dIso)?.flow;
                  return [mark && MARKS[mark].label, flow && (FLOW_LABEL[flow as Flow] ?? flow)].filter(Boolean).join(", ");
                }}
                cellClassName={(_date, ctx) => {
                  const mark = classifyDay(ctx.dIso, byDay, stats);
                  return mark ? MARKS[mark].tint : undefined;
                }}
                renderDay={(_date, ctx) => {
                  const log = byDay.get(ctx.dIso);
                  const mark = classifyDay(ctx.dIso, byDay, stats);
                  if (!log?.flow && !mark) return null;
                  return (
                    <>
                      {/* The tint is the only cue a sighted reader gets; say it out loud too
                          (the cells are not clickable here, so there is no button label to
                          hang it on). */}
                      {mark && <span className="sr-only">{MARKS[mark].label}</span>}
                      {log?.flow && (
                        <span className="block text-[10px] font-medium text-muted-foreground">
                          {FLOW_LABEL[log.flow as Flow] ?? log.flow}
                        </span>
                      )}
                    </>
                  );
                }}
                footer={
                  <div className="flex flex-wrap gap-3 border-t p-3 text-xs text-muted-foreground">
                    {Object.entries(MARKS).map(([key, mark]) => (
                      <span key={key} className="flex items-center gap-1.5">
                        <span className={cn("size-3 rounded", mark.tint)} aria-hidden />
                        {mark.label}
                      </span>
                    ))}
                  </div>
                }
              />
            </div>
          </section>

          {patterns.length > 0 && (
            <section aria-labelledby="cycle-symptoms">
              <h2
                id="cycle-symptoms"
                className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
              >
                Where symptoms fell
              </h2>
              <div className="mt-3">
                <Table>
                  <THead>
                    <TR>
                      <TH>Symptom</TH>
                      <TH align="right">Logged</TH>
                      <TH>Mostly in</TH>
                    </TR>
                  </THead>
                  <TBody>
                    {patterns.map((pattern) => (
                      <TR key={pattern.symptom}>
                        <TD>{titleCase(pattern.symptom)}</TD>
                        <TD align="right" className="tabular-nums">
                          {pattern.total}
                        </TD>
                        <TD>{pattern.topPhase ? PHASE_LABEL[pattern.topPhase] : "—"}</TD>
                      </TR>
                    ))}
                  </TBody>
                </Table>
              </div>
            </section>
          )}

          <section aria-labelledby="cycle-days">
            <h2
              id="cycle-days"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Logged days
            </h2>
            <div className="mt-3">
              <Table>
                <THead>
                  <TR>
                    <TH>Day</TH>
                    <TH>Flow</TH>
                    <TH>Symptoms</TH>
                    <TH>Mood</TH>
                    <TH align="right">BBT</TH>
                    {/* The archive has always carried the fertility-awareness fields; the
                        viewer just never rendered them, so they were present offline and
                        invisible. */}
                    <TH>LH</TH>
                    <TH>Mucus</TH>
                    <TH>Intimacy</TH>
                    <TH>Notes</TH>
                  </TR>
                </THead>
                <TBody>
                  {[...logs]
                    .sort((a, b) => b.logged_on.localeCompare(a.logged_on))
                    .map((log) => (
                      <TR key={log.id}>
                        <TD>
                          {formatDate(log.logged_on)}
                          {log.exclude_from_processing && (
                            <span className="ml-1.5 text-xs text-muted-foreground">(private)</span>
                          )}
                        </TD>
                        {log.unreadable ? (
                          <TD colSpan={8} className="italic text-muted-foreground">{unreadableNote(log)}</TD>
                        ) : (
                        <>
                        <TD>{log.flow ? (FLOW_LABEL[log.flow as Flow] ?? log.flow) : "—"}</TD>
                        <TD>{(log.symptoms ?? []).join(", ") || "—"}</TD>
                        <TD>{log.mood ? titleCase(log.mood) : "—"}</TD>
                        <TD align="right" className="tabular-nums">
                          {log.bbt ?? "—"}
                        </TD>
                        <TD>
                          {log.lh_test ? (log.lh_test === "positive" ? "Positive" : "Negative") : "—"}
                        </TD>
                        <TD>
                          {log.cervical_mucus
                            ? (MUCUS_LABEL[log.cervical_mucus as CervicalMucus] ??
                              log.cervical_mucus)
                            : "—"}
                        </TD>
                        <TD>
                          {log.sexual_activity && log.sexual_activity !== "none"
                            ? (ACTIVITY_LABEL[log.sexual_activity as SexualActivity] ??
                              log.sexual_activity)
                            : "—"}
                        </TD>
                        <TD>{log.notes || "—"}</TD>
                        </>
                        )}
                      </TR>
                    ))}
                </TBody>
              </Table>
            </div>
          </section>
        </div>
      )}
    </div>
  );
}
