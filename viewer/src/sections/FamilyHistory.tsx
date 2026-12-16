/**
 * Family history — which hereditary conditions run in this family, and how close they are.
 *
 * This is the page the physician report deliberately leaves empty: the backend computes
 * hereditary risk with a relatedness walk (`app/services/tree.py`), and an archive carries the
 * edges but not the walk. The viewer ports that walk for the family tree (`~/data/tree`), so it
 * is available offline after all — and this page is where it earns its keep. The rows are
 * rendered by web's own `HereditaryConditions`, unchanged, disclaimer and all.
 *
 * `degree` is the relatedness the walk produced from whoever the shell is showing — blood
 * only, exactly as the backend counts it (a spouse's condition is not your family history),
 * so a person with no degree is left out. Tier-2 records are excluded: a record kept out of
 * every report and agent stays out here too.
 *
 * Both shards must have loaded before this page says anything: an unreadable `records` or
 * `relationships` shard is reported as such, never as "nothing marked hereditary".
 */
import { HereditaryConditions, type HereditaryItem } from "@/components/HereditaryConditions";
import { EmptyState, LoadError } from "@/components/ui/feedback";
import type { Relationship } from "@/lib/types";
import { degreeLabel } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { Heart } from "lucide-react";
import { useMemo } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { rosterSelector } from "@/lib/familyHistoryNavigation";
import { PageHeader } from "~/components/PageHeader";
import type { DatasetRows, MemberRow } from "~/data/datasets";
import { useDataset } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";
import { buildTreeResponse } from "~/data/tree";

export function FamilyHistory() {
  const { member, members } = useMemberScope();
  // `?member=<id>` pins the subject locally, validated against THIS archive's roster;
  // it never changes the shell's picker. An invalid selector is unavailable, not someone else.
  const [search] = useSearchParams();
  const pinned = rosterSelector(search, "member", members.map((m) => m.id));
  // Family history is about EVERYONE's records, read from one person's point of view — so
  // this page reads the family rather than the member scope's slice of it.
  const { rows: records, status: recordsStatus } = useDataset("records");
  const { rows: relationships, status: relationshipsStatus } = useDataset("relationships");
  const root =
    pinned.state === "valid"
      ? members.find((m) => m.id === pinned.id)
      : pinned.state === "invalid"
        ? undefined
        : (member ?? members.find((m) => m.is_self) ?? members[0]);
  // An archive that carries no relationships dataset at all (an older or partial export) can't
  // say who is a blood relative: keep every hereditary record and say why there are no degrees,
  // rather than hide records that may be the reader's family history.
  const relatednessKnown = relationshipsStatus !== "missing";
  const failed = recordsStatus === "error" || relationshipsStatus === "error";
  const pending = [recordsStatus, relationshipsStatus].some(
    (s) => s === "idle" || s === "loading",
  );

  const items = useMemo(
    () =>
      root ? hereditaryItems(root, members, relationships, records, relatednessKnown) : [],
    [root, members, relationships, records, relatednessKnown],
  );
  const anyHereditary = records.some(isListedHereditary);

  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader
        title="Family history"
        subtitle={
          // Without relationships every hereditary record is listed, partners included — so
          // don't promise "blood relatives, closest first" the page can't work out.
          !relatednessKnown
            ? "Conditions marked hereditary in this archive."
            : root
              ? `Conditions recorded for ${root.display_name}'s blood relatives, closest first.`
              : "Conditions recorded for blood relatives, closest first."
        }
      />
      {pinned.state === "invalid" && members.length > 0 ? (
        <EmptyState
          icon={<Heart />}
          title="This family history isn’t in this archive"
          description="The link names someone this archive doesn’t list."
        />
      ) : !root ? (
        <EmptyState icon={<Heart />} title="This archive lists no people" />
      ) : failed ? (
        // No retry: the viewer is offline, and reading the same file again won't change it.
        <LoadError
          icon={<Heart />}
          title="Couldn’t read part of this archive"
          description="Some of the files this family history is built from couldn’t be opened, so it can’t be shown completely."
        />
      ) : pending ? (
        <EmptyState icon={<Heart />} title="Working out the family history…" />
      ) : items.length === 0 ? (
        <EmptyState
          icon={<Heart />}
          title={
            anyHereditary
              ? `None among ${root.display_name}’s blood relatives`
              : "Nothing marked hereditary"
          }
          description={
            anyHereditary
              ? `The hereditary conditions in this archive are recorded for people who aren’t ${root.display_name}’s blood relatives on the family tree.`
              : "A record marked as hereditary in the app appears here, with how closely related the person is."
          }
        />
      ) : (
        <div className="space-y-4">
          {!relatednessKnown && (
            <p role="note" className="text-sm text-muted-foreground">
              This archive has no record of how people are related, so how close each person is
              to {root.display_name} couldn’t be worked out.
            </p>
          )}
          <HereditaryConditions
            items={items}
            emptyText="Nothing in this archive is marked as hereditary."
          />
          <Card className="p-4">
            <p className="text-sm text-muted-foreground">
              The relationships behind these degrees are drawn on the{" "}
              <Link to="/people" className="font-semibold text-primary hover:underline">
                family tree
              </Link>
              .
            </p>
          </Card>
        </div>
      )}
    </div>
  );
}

// --- helpers -------------------------------------------------------------------------

/** A record this page may list at all: marked hereditary, and not Tier-2. */
function isListedHereditary(r: DatasetRows["records"]): boolean {
  return r.is_hereditary && !r.exclude_from_processing;
}

/**
 * The hereditary records of the root and their blood relatives, as the app's row shape —
 * closest relative first. With `bloodOnly` false (relatedness unknown) every hereditary record.
 *
 * The root's OWN conditions are included (degree 0, labelled "(you)"): "runs in the family"
 * starts with the person reading it. The app's Family history page differs here — it lists
 * relatives only (degree 1 and up) and shows a person's own conditions on their profile.
 */
function hereditaryItems(
  root: MemberRow,
  members: MemberRow[],
  relationships: DatasetRows["relationships"][],
  records: DatasetRows["records"][],
  bloodOnly: boolean,
): HereditaryItem[] {
  const tree = buildTreeResponse(members, relationships as Relationship[], root.id);
  const nodes = new Map(tree.nodes.map((node) => [node.id, node]));
  return records
    .filter(isListedHereditary)
    // No degree = not a blood relative (a partner, an in-law) or not in the tree at all.
    .filter((r) => !bloodOnly || nodes.get(r.member_id)?.degree != null)
    .map((r) => {
      const node = nodes.get(r.member_id);
      return {
        key: r.id,
        title: r.title,
        relativeName:
          r.member_id === root.id
            ? `${root.display_name} (you)`
            : (node?.display_name ?? "Someone"),
        degree: node?.degree ?? null,
        pattern: r.inheritance_pattern ?? null,
        body: r.body ?? null,
        date: r.occurred_on ?? null,
        dateApproximate: r.occurred_on_approximate === true,
        datePrecision: r.date_precision ?? null,
        dateYear: r.occurred_year ?? null,
        // The typed onset, absent on older archives (unknown). Never from a DOB.
        onsetAgeYears: r.onset_age_years ?? null,
        onsetAgePrecision: r.onset_age_precision ?? "unknown",
        source:
          r.member_id === root.id
            ? "Recorded for you"
            : (node?.relation ?? degreeLabel(node?.degree)),
        // Opening a relative keeps whose history this is.
        href: `/person/${encodeURIComponent(r.member_id)}?historySubject=${encodeURIComponent(root.id)}`,
      };
    })
    // Blood relatives first (a degree at all), then closest, then by name.
    .sort(
      (a, b) =>
        (a.degree ?? 99) - (b.degree ?? 99) ||
        (a.relativeName ?? "").localeCompare(b.relativeName ?? ""),
    );
}
