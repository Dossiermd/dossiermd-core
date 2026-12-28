import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Pregnancy — each pregnancy the archive carries, and everything logged during it.
 *
 * `@/lib/pregnancy` does the gestational maths (`gestationalAge`, `dueDate`, `lmpDate`,
 * `weekInfo`, `TRIMESTER_LABEL`, `kickStats`, `contractionStats`) — imported, so the weeks
 * count the same offline.
 *
 * `gestationalAge` takes "today" as a parameter, and a finished pregnancy already clamps to
 * its own `ended_on`, so passing the EXPORT date is what makes an archive honest: an active
 * pregnancy reads as it stood on export day, not as though the reader had opened the app.
 */
import {
  contractionStats,
  dueDate,
  gestationalAge,
  kickStats,
  lmpDate,
  TRIMESTER_LABEL,
  weekInfo,
} from "@/lib/pregnancy";
import type { Pregnancy as PregnancyItem, PregnancyLog } from "@/lib/types";
import { formatDate, formatDateTime, titleCase } from "@/lib/utils";
import { Badge } from "@dossiermd/shared/ui/badge";
import { Card } from "@dossiermd/shared/ui/card";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { Baby } from "lucide-react";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import { useBoot, useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

export function Pregnancy() {
  const boot = useBoot();
  const { memberId, members } = useMemberScope();
  const { rows, status } = useMemberRows("pregnancies", memberId);
  const { rows: logs } = useMemberRows("pregnancy_logs", memberId);
  const exportedOn = (boot?.manifest.created_at ?? "").slice(0, 10);
  const showMember = memberId == null && members.length > 1;
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";

  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader
        title="Pregnancy"
        subtitle="Each pregnancy in this archive, with its dates and everything logged along the way."
      />
      {rows.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<Baby />}
          loading="Loading pregnancies…"
          title="No pregnancies in this archive"
          description="A pregnancy tracked in the app appears here with its gestational timeline and logs."
        />
      ) : (
        <div className="space-y-10">
          {[...rows]
            .sort((a, b) => (b.started_on ?? "").localeCompare(a.started_on ?? ""))
            .map((row) => (
              <PregnancyCard
                key={row.id}
                pregnancy={row as PregnancyItem}
                logs={(logs as PregnancyLog[]).filter((l) => l.pregnancy_id === row.id)}
                exportedOn={exportedOn}
                who={showMember ? name(row.member_id) : null}
              />
            ))}
        </div>
      )}
    </div>
  );
}

function PregnancyCard({
  pregnancy,
  logs,
  exportedOn,
  who,
}: {
  pregnancy: PregnancyItem;
  logs: PregnancyLog[];
  exportedOn: string;
  who: string | null;
}) {
  useFormatPreferences();
  const at = exportedOn || pregnancy.ended_on || pregnancy.started_on || "";
  const age = at ? gestationalAge(pregnancy, at) : null;
  const edd = dueDate(pregnancy);
  const lmp = lmpDate(pregnancy);
  const week = age ? weekInfo(age.weeks) : null;
  // The library's kick/contraction helpers expect a NEWEST-FIRST list (`logs[0]` is "last").
  const newestFirst = [...logs].sort((a, b) => b.started_at.localeCompare(a.started_at));
  const kicks = kickStats(newestFirst);
  const contractions = contractionStats(newestFirst);
  const id = `pregnancy-${pregnancy.id}`;

  return (
    <section aria-labelledby={id}>
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h2 id={id} className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
          {edd ? `Due ${formatDate(edd)}` : "Pregnancy"}
        </h2>
        {who && <span className="text-xs text-muted-foreground">{who}</span>}
        <Badge variant={pregnancy.active ? "success" : "secondary"}>
          {pregnancy.active ? "Active at export" : "Ended"}
        </Badge>
        {pregnancy.exclude_from_processing && (
          <Badge variant="outline" className="shrink-0">
            Kept private
          </Badge>
        )}
      </div>

      <Card className="mt-3 p-4">
        {age ? (
          <p className="text-sm">
            <span className="font-serif text-xl font-semibold tabular-nums">
              {age.weeks}w {age.days}d
            </span>{" "}
            · {TRIMESTER_LABEL[age.trimester]}
            {pregnancy.active && age.daysUntilDue != null && (
              <> · {age.daysUntilDue} days to the due date at export</>
            )}
          </p>
        ) : (
          <p className="text-sm text-muted-foreground">
            This pregnancy carries neither a due date nor a last-period date, so there is no
            gestational timeline to draw.
          </p>
        )}
        <p className="mt-1 text-sm text-muted-foreground">
          {[
            lmp ? `Last period ${formatDate(lmp)}` : null,
            pregnancy.started_on ? `tracked from ${formatDate(pregnancy.started_on)}` : null,
            pregnancy.ended_on ? `ended ${formatDate(pregnancy.ended_on)}` : null,
          ]
            .filter(Boolean)
            .join(" · ")}
        </p>
        {week && (
          <p className="mt-2 text-sm">
            Around week {week.week} the baby is about the size of {/^[aeiou]/i.test(week.size) ? "an" : "a"} {week.size}. {week.note}
          </p>
        )}
        {pregnancy.notes && (
          <p className="mt-2 text-sm text-muted-foreground">{pregnancy.notes}</p>
        )}
      </Card>

      {(kicks.sessions > 0 || contractions.count > 0) && (
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          {kicks.sessions > 0 && (
            <Card className="p-4">
              <h3 className="text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">
                Kick counting
              </h3>
              <p className="mt-1 text-sm">
                {kicks.sessions} session{kicks.sessions === 1 ? "" : "s"}
                {kicks.lastCount != null && <> · last counted {kicks.lastCount} movements</>}
                {kicks.lastDurationMin != null && <> in {kicks.lastDurationMin} minutes</>}.
              </p>
            </Card>
          )}
          {contractions.count > 0 && (
            <Card className="p-4">
              <h3 className="text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">
                Contractions
              </h3>
              <p className="mt-1 text-sm">
                {contractions.count} in the last stretch logged
                {contractions.avgDurationSec != null && (
                  <> · about {contractions.avgDurationSec}s each</>
                )}
                {contractions.avgIntervalMin != null && (
                  <> · roughly {contractions.avgIntervalMin} minutes apart</>
                )}
                .
              </p>
            </Card>
          )}
        </div>
      )}

      {logs.length > 0 && (
        <div className="mt-3">
          <Table>
            <THead>
              <TR>
                <TH>Logged</TH>
                <TH>What</TH>
                <TH align="right">Count</TH>
                <TH>Intensity</TH>
                <TH>Notes</TH>
              </TR>
            </THead>
            <TBody>
              {newestFirst.map((log) => (
                <TR key={log.id}>
                  <TD>{formatDateTime(log.started_at)}</TD>
                  <TD>{titleCase(log.kind)}</TD>
                  <TD align="right" className="tabular-nums">
                    {log.count ?? "—"}
                  </TD>
                  <TD>{log.intensity != null ? String(log.intensity) : "—"}</TD>
                  <TD>{log.notes || "—"}</TD>
                </TR>
              ))}
            </TBody>
          </Table>
        </div>
      )}
    </section>
  );
}
