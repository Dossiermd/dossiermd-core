import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, DatabaseZap } from "lucide-react";
import { Link } from "react-router-dom";
import { PollReadError } from "@/components/PollReadError";
import { MemberAvatar } from "@/components/MemberAvatar";
import { PageHeader } from "@/components/PageHeader";
import { LoadingScreen } from "@/components/ui/feedback";
import { SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
import { allKnown, readState, sectionReadError } from "@/lib/readState";
import { formatDate } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

const DOMAIN_LABEL: Record<string, string> = {
  measurements: "Measurements",
  records: "Records",
  documents: "Documents",
  labs: "Labs",
  workouts: "Workouts",
  nutrition: "Nutrition",
  sleep: "Sleep",
  episodes: "Episodes",
};

/** Days since a date (local calendar). */
function daysSince(iso: string): number {
  const [y, m, d] = iso.split("-").map(Number);
  const then = new Date(y, m - 1, d);
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  return Math.max(0, Math.round((today.getTime() - then.getTime()) / 86_400_000));
}

function staleness(last: string | null | undefined): { label: string; stale: boolean } {
  if (!last) return { label: "never", stale: true };
  const days = daysSince(last);
  if (days === 0) return { label: "today", stale: false };
  if (days < 30) return { label: `${days} d ago`, stale: false };
  if (days < 365) return { label: `${Math.round(days / 30)} mo ago`, stale: true };
  return { label: `${formatDate(last)}`, stale: true };
}

/**
 * Data completeness & quality console. Built from Tier-0 metadata ONLY — the
 * endpoint never opens the crypto boundary, so this page is free to load often
 * and costs no key-unwrap audit noise. It answers: where are the holes?
 */
export function DataQualityPage() {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const quality = useQuery({
    queryKey: ["data-quality", familyId],
    queryFn: () => api.getDataQuality(familyId),
    enabled: !!familyId,
  });

  // Queries do not retry, so a REJECTED read is not loading: `if (!data) <LoadingScreen/>` spun
  // for good over a failed quality read. Both reads gate the page, because "Nothing needs
  // attention" is a claim about every person — a failed people read silently dropped each
  // per-person check and still made it.
  const report = readState(quality);
  const people = readState(members);
  if (!activeUnit || allKnown(report, people).state === "pending") return <LoadingScreen />;
  if (report.state !== "known" || people.state !== "known")
    return (
      <div className="">
        <PageHeader title="Data quality" />
        <PollReadError
          message={sectionReadError("the gaps in your records")}
          onRetry={() => {
            if (quality.isError) void quality.refetch();
            if (members.isError) void members.refetch();
          }}
          checking={false}
        />
      </div>
    );
  const data = report.value;

  const memberById = new Map(people.value.map((m) => [m.id, m]));
  const issues: { text: string; to?: string }[] = [];
  if (data.documents_failed > 0)
    issues.push({
      text: `${data.documents_failed} document${data.documents_failed === 1 ? "" : "s"} failed to parse`,
      to: "/documents",
    });
  if (data.documents_pending > 0)
    issues.push({
      text: `${data.documents_pending} document${data.documents_pending === 1 ? "" : "s"} still parsing`,
      to: "/documents",
    });
  if (data.documents_skipped > 0)
    issues.push({
      text: `${data.documents_skipped} scanned document${data.documents_skipped === 1 ? "" : "s"} with no readable text`,
      to: "/documents",
    });
  if (data.overdue_events > 0)
    issues.push({
      text: `${data.overdue_events} calendar event${data.overdue_events === 1 ? "" : "s"} past due with no outcome`,
      to: "/calendar",
    });
  for (const m of data.members) {
    const person = memberById.get(m.member_id);
    if (!person) continue;
    if (m.problems.includes("impossible_dates"))
      issues.push({
        text: `${person.display_name} has dates of birth or passing that can't be right`,
        to: `/people/${m.member_id}`,
      });
    if (m.problems.includes("ancestry_loop"))
      issues.push({
        text: `${person.display_name} is recorded as their own ancestor`,
        to: `/people/${m.member_id}`,
      });
    if (m.is_deceased) continue;
    if (m.missing_demographics.length > 0) {
      const what = m.missing_demographics
        .map((f) => (f === "sex" ? "sex at birth" : "birth year"))
        .join(" and ");
      issues.push({
        text: `${person.display_name} is missing ${what}`,
        to: `/people/${m.member_id}`,
      });
    }
  }

  return (
    <div className="">
      <PageHeader
        title="Data quality"
        description="Where the holes are — per person and per domain. Built entirely from unencrypted metadata: this page never touches your family key."
      />

      <div className="space-y-4">
        <SectionCard label="Needs attention">
          {issues.length === 0 ? (
            <p className="flex items-center gap-2 py-3 text-sm text-muted-foreground">
              <CheckCircle2 className="size-4 text-green-600" aria-hidden /> Nothing needs
              attention.
            </p>
          ) : (
            <ul className="divide-y divide-border">
              {issues.map((issue) => (
                <li key={issue.text} className="flex items-center gap-2 py-2.5 text-sm">
                  <AlertTriangle className="size-4 shrink-0 text-amber-500" aria-hidden />
                  {issue.to ? (
                    <Link to={issue.to} className="text-ink-1 hover:underline">
                      {issue.text}
                    </Link>
                  ) : (
                    <span className="text-ink-1">{issue.text}</span>
                  )}
                </li>
              ))}
            </ul>
          )}
        </SectionCard>

        <SectionCard
          label="Freshness by person"
          action={<span className="text-xs text-muted-foreground">Most recent entry per domain — em-dash = never tracked</span>}
        >
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] text-sm">
              <thead>
                <tr className="text-left text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                  <th className="py-2 pr-3 font-semibold">Person</th>
                  {Object.entries(DOMAIN_LABEL).map(([key, label]) => (
                    <th key={key} className="px-2 py-2 font-semibold">
                      {label}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {data.members.map((m) => {
                  const person = memberById.get(m.member_id);
                  if (!person) return null;
                  return (
                    <tr key={m.member_id}>
                      <td className="py-2 pr-3">
                        <Link
                          to={`/people/${m.member_id}`}
                          className="flex items-center gap-2 font-medium text-ink-1 hover:underline"
                        >
                          <MemberAvatar familyId={familyId} memberId={person.id} name={person.display_name} hasPhoto={person.has_photo} photoScanStatus={person.photo_scan_status} className="size-6 text-[10px]" decorative />
                          {person.display_name}
                          {m.is_deceased && (
                            <span className="text-xs text-muted-foreground">(deceased)</span>
                          )}
                        </Link>
                      </td>
                      {Object.keys(DOMAIN_LABEL).map((key) => {
                        const domain = m.domains[key];
                        if (!domain || domain.count === 0)
                          return (
                            <td key={key} className="px-2 py-2 text-muted-foreground">
                              —
                            </td>
                          );
                        const s = staleness(domain.last);
                        return (
                          <td key={key} className="px-2 py-2">
                            <span className={s.stale && !m.is_deceased ? "text-amber-600 dark:text-amber-400" : "text-ink-2"}>
                              {domain.count} · {s.label}
                            </span>
                          </td>
                        );
                      })}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </SectionCard>

        <p className="flex items-center gap-2 text-xs text-muted-foreground">
          <DatabaseZap className="size-3.5" aria-hidden />
          Counts and dates come from unencrypted scheduling metadata only — building this page
          never decrypts any health data.
        </p>
      </div>
    </div>
  );
}
