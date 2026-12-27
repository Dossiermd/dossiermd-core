/**
 * People — who this archive is about, and how they are related.
 *
 * The tree is the headline. An export has always carried `relationships`, but nothing has
 * ever drawn them offline: the app asks a server endpoint that walks the edges. `~/data/tree`
 * is that walk, ported, so web's own `FamilyTreeGraph` can render an archive unchanged —
 * generation rows, marriage lines, sibling brackets and all.
 *
 * Solo declutter mirrors the app (`@/lib/solo`): a one-seat, one-person unit has no people to
 * manage, so "People" is their own profile and this page steps out of the way.
 */
import { FamilyTreeGraph } from "@/components/FamilyTreeGraph";
import { MemberAvatar } from "@/components/MemberAvatar";
import { lifespan } from "@/lib/age";
import { soloMembers } from "@/lib/solo";
import { treeToGraphData } from "@/lib/treeGraph";
import { titleCase } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { Users } from "lucide-react";
import { useMemo } from "react";
import { Link, Navigate } from "react-router-dom";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import type { MemberRow } from "~/data/datasets";
import { useBoot, useDataset, useViewerContext } from "~/data/hooks";
import { buildTreeResponse } from "~/data/tree";

/** One line of who a person is — shared by this page, the Overview cards and the person
 *  page's header, which passes the full `birth` line. The deceased get their lifespan
 *  ("1938–2020"), never a running age. */
export function memberSummary(member: MemberRow, birth?: string): string {
  const born = birth ?? (member.birth_year ? `born ${member.birth_year}` : null);
  return [
    member.is_self ? "You" : member.relationship_label,
    member.sex ? titleCase(member.sex) : null,
    member.is_deceased ? (lifespan(member) ?? born) : born,
    member.blood_type,
    member.is_deceased ? "deceased" : null,
  ]
    .filter(Boolean)
    .join(" · ");
}

export function People() {
  const boot = useBoot();
  const ctx = useViewerContext();
  const { rows: members, status } = useDataset("members");
  const { rows: relationships } = useDataset("relationships");
  const { rows: records } = useDataset("records");
  const { rows: documents } = useDataset("documents");
  const { rows: panels } = useDataset("lab_panels");
  // Readings are counted from the DAY BUCKETS, which carry each day's exact `count` — the
  // honest number without reading (or loading) a single reading.
  const { rows: buckets } = useDataset("measurements_daily");

  const graph = useMemo(
    () => treeToGraphData(buildTreeResponse(members, relationships)),
    [members, relationships],
  );

  const self = members.find((m) => m.is_self) ?? members[0];
  if (soloMembers(ctx?.usage) && self) return <Navigate to={`/person/${self.id}`} replace />;

  const countFor = (memberId: string) => ({
    records: records.filter((r) => r.member_id === memberId).length,
    documents: documents.filter((d) => d.member_id === memberId).length,
    labs: panels.filter((p) => p.member_id === memberId).length,
    readings: buckets
      .filter((b) => b.member_id === memberId)
      .reduce((total, b) => total + b.count, 0),
  });

  return (
    <div className="mx-auto max-w-5xl">
      <PageHeader
        title="People"
        subtitle="Everyone tracked in this archive, and the family tree their relationships describe."
      />
      {members.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<Users />}
          loading="Loading people…"
          title="This archive lists no people"
        />
      ) : (
        <div className="space-y-8">
          <section aria-labelledby="people-cards">
            <h2 id="people-cards" className="sr-only">
              Everyone in this archive
            </h2>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {members.map((member) => (
                <PersonCard key={member.id} member={member} counts={countFor(member.id)} />
              ))}
            </div>
          </section>

          <section aria-labelledby="people-tree">
            <h2
              id="people-tree"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Family tree
            </h2>
            <p className="mt-1 text-sm text-muted-foreground">
              Rows are generations relative to {self?.display_name ?? "the archive's own person"};
              solid lines join partners, brackets join parents to their children.
            </p>
            <Card className="mt-3 overflow-hidden p-0">
              <FamilyTreeGraph
                familyId={boot?.manifest.family.id ?? ""}
                data={graph}
                personHref={(memberId) => `/person/${memberId}`}
              />
            </Card>
          </section>
        </div>
      )}
    </div>
  );
}

function PersonCard({
  member,
  counts,
}: {
  member: MemberRow;
  counts: { records: number; documents: number; labs: number; readings: number };
}) {
  const detail = memberSummary(member);
  const tally = [
    counts.records ? `${counts.records} record${counts.records === 1 ? "" : "s"}` : null,
    counts.readings ? `${counts.readings} reading${counts.readings === 1 ? "" : "s"}` : null,
    counts.labs ? `${counts.labs} panel${counts.labs === 1 ? "" : "s"}` : null,
    counts.documents ? `${counts.documents} file${counts.documents === 1 ? "" : "s"}` : null,
  ].filter(Boolean);
  return (
    <Card className="p-4 transition-colors hover:border-primary/40">
      <Link to={`/person/${member.id}`} className="flex items-start gap-3 hover:text-primary">
        <MemberAvatar memberId={member.id} name={member.display_name} className="size-11" decorative />
        <span className="min-w-0">
          <span className="block truncate font-semibold">{member.display_name}</span>
          {detail && <span className="block truncate text-xs text-muted-foreground">{detail}</span>}
          {tally.length > 0 && (
            <span className="mt-1 block truncate text-xs text-ink-3">{tally.join(" · ")}</span>
          )}
        </span>
      </Link>
    </Card>
  );
}
