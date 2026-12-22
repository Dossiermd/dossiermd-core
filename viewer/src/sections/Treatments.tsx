import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Treatments — a cycle-based regimen, and where in it the person was.
 *
 * The CxDy maths is the app's (`@/lib/treatment`: `cycleStatus`, `cycleStartDate`,
 * `STATUS_LABEL`), evaluated AS OF THE EXPORT DATE rather than today. That is the whole
 * difference offline: "C3D8" is only true on one day, and an archive read a year later must
 * say where the person was when it was made, not pretend the cycle kept running.
 */
import {
  cycleSchedule,
  cycleStatus,
  OPEN_ENDED_CYCLES,
  STATUS_LABEL,
} from "@/lib/treatment";
import { formatDate } from "@/lib/utils";
import { Badge } from "@dossiermd/shared/ui/badge";
import { Card } from "@dossiermd/shared/ui/card";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { Cross } from "lucide-react";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import type { DatasetRows } from "~/data/datasets";
import { useBoot, useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

type TreatmentRow = DatasetRows["treatment_cycles"];

export function Treatments() {
  useFormatPreferences();
  const boot = useBoot();
  const { memberId, members } = useMemberScope();
  const { rows, status } = useMemberRows("treatment_cycles", memberId);
  const exportedOn = (boot?.manifest.created_at ?? "").slice(0, 10);
  const showMember = memberId == null && members.length > 1;
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";

  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader
        title="Treatment cycles"
        subtitle={
          exportedOn
            ? `Cycle regimens as they stood on ${formatDate(exportedOn)}, the day this archive was exported.`
            : "Cycle regimens as they stood when this archive was exported."
        }
      />
      {rows.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<Cross />}
          loading="Loading treatments…"
          title="No treatments in this archive"
          description="Cycle regimens recorded in the app appear here with their day count and schedule."
        />
      ) : (
        <div className="space-y-6">
          {[...rows]
            .sort((a, b) => b.started_on.localeCompare(a.started_on))
            .map((row) => (
              <TreatmentCard
                key={row.id}
                row={row}
                exportedOn={exportedOn}
                who={showMember ? name(row.member_id) : null}
              />
            ))}
        </div>
      )}
    </div>
  );
}

function TreatmentCard({
  row,
  exportedOn,
  who,
}: {
  row: TreatmentRow;
  exportedOn: string;
  who: string | null;
}) {
  useFormatPreferences();
  const at = exportedOn || row.started_on;
  const state = cycleStatus(row, at);
  const id = `treatment-${row.id}`;
  return (
    <section aria-labelledby={id}>
      <Card className="p-4">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <h2 id={id} className="font-semibold">
            {row.regimen}
          </h2>
          {who && <span className="text-xs text-muted-foreground">{who}</span>}
          <Badge variant={row.status === "active" ? "success" : "secondary"}>
            {STATUS_LABEL[row.status] ?? row.status}
          </Badge>
          <span className="flex-1" />
          <span className="font-serif text-xl font-semibold tabular-nums">{state.label}</span>
        </div>
        <p className="mt-1 text-sm text-muted-foreground">
          {row.cycle_length_days}-day cycles
          {row.cycles_planned != null ? ` · ${row.cycles_planned} planned` : ""} · started{" "}
          {formatDate(row.started_on)}
        </p>
        <p className="mt-1 text-xs text-ink-3">
          {state.notStarted
            ? "This regimen had not begun when the archive was exported."
            : state.complete
              ? "The planned cycles were finished by the export."
              : `Where this regimen stood on ${formatDate(at)}.`}
        </p>
        {row.notes && <p className="mt-2 text-sm text-muted-foreground">{row.notes}</p>}
      </Card>

      <div className="mt-3">
        <Table>
          <THead>
            <TR>
              <TH>Cycle</TH>
              <TH>Day 1</TH>
              <TH>Last day</TH>
              <TH>Where it stood</TH>
            </TR>
          </THead>
          <TBody>
            {cycleSchedule(row, at).map((r) => {
              const current = !state.notStarted && state.cycle === r.cycle;
              return (
                <TR key={r.cycle}>
                  <TD className={current ? "font-semibold" : undefined}>C{r.cycle}</TD>
                  <TD>{formatDate(r.firstDay)}</TD>
                  <TD>{formatDate(r.lastDay)}</TD>
                  <TD>
                    {current
                      ? state.complete
                        ? "Final cycle, completed"
                        : `Day ${state.day} at export`
                      : r.state === "upcoming"
                        ? "Not reached"
                        : "Done"}
                  </TD>
                </TR>
              );
            })}
          </TBody>
        </Table>
        {row.cycles_planned == null && (
          <p className="mt-2 text-xs text-ink-3">
            This regimen has no planned number of cycles, so the first {OPEN_ENDED_CYCLES} are
            listed.
          </p>
        )}
      </div>
    </section>
  );
}
