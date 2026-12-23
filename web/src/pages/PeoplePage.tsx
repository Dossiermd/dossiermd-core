import { useQuery } from "@tanstack/react-query";
import { ChevronRight, GitFork, List, Network, Users } from "lucide-react";
import { lazy, Suspense, useState } from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { AddMemberDialog } from "@/components/AddMemberDialog";
import { AddRelationshipDialog } from "@/components/AddRelationshipDialog";
import {
  ConnectedFamilyList,
  ConnectedTreeLimitNote,
  isConnectedTree,
  treeReadFailed,
} from "@/components/ConnectedFamilyCard";
import { FamilyTree } from "@/components/FamilyTree";
import { MemberAvatar } from "@/components/MemberAvatar";
import { MemberStatusBadges } from "@/components/MemberStatusBadges";
import { PageSetup } from "@/components/PageSetup";
import { useShouldShowSetup } from "@/lib/onboarding";
import { useFeatureFlags } from "@/lib/featureFlags";
import { connectedTreeToGraphData, treeToGraphData } from "@/lib/treeGraph";

// Lazy-loaded so the tree graph (SVG layout) stays out of the initial bundle.
const FamilyTreeGraph = lazy(() =>
  import("@/components/FamilyTreeGraph").then((m) => ({ default: m.FamilyTreeGraph })),
);
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import { UnitSwitcher } from "@/components/UnitSwitcher";
import { WriteGate } from "@/components/WriteGate";
import { EmptyState, LoadError, LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { DividedList, ListRow, SectionCard, Segmented } from "@/components/ui/section";
import { ageInYears, formatAge, lifespan } from "@/lib/age";
import { api } from "@/lib/api";
import { useUnitCapabilities } from "@/lib/capabilities";
import { useDoIntent } from "@/lib/intent";
import type { Member } from "@/lib/types";
import { today } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/** Directory subtitle: "relation · age" (the design's secondary line) — a lifespan for the
 *  deceased ("1938–2020"), "about 77" for a year-only birth, nothing when unknown. Prefers
 *  the tree-DERIVED kinship (e.g. "Daughter", "Father-in-law") over the stale stored label. */
function directoryMeta(member: Member, isMe: boolean, derivedRelation?: string | null): string {
  const a = member.is_deceased ? null : ageInYears(member, today());
  const age = member.is_deceased ? lifespan(member) : a && formatAge(a);
  const relation = isMe ? "You" : (derivedRelation ?? member.relationship_label ?? "Relative");
  return [relation, age].filter(Boolean).join(" · ");
}

export function PeoplePage() {
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const navigate = useNavigate();
  const [treeView, setTreeView] = useState<"graph" | "list">("graph");
  const flag = useFeatureFlags();
  const [addOpen, setAddOpen] = useState(false);
  const familyId = activeUnit?.id;
  // Help-center "Add a person" action deep-links here with ?do=add-person.
  useDoIntent("add-person", () => setAddOpen(true));

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const tree = useQuery({
    queryKey: ["tree", familyId],
    queryFn: () => api.tree(familyId!),
    enabled: !!familyId,
  });
  // The combined cross-family tree (this unit + every unit reachable via confirmed links).
  // When the family is connected to others, this ONE tree replaces the single-family tree
  // so the page never shows two separate trees.
  const connected = useQuery({
    queryKey: ["connected-tree", familyId],
    queryFn: () => api.connectedTree(familyId!),
    enabled: !!familyId,
  });

  // First-run setup: a fresh family has only the "self" person and no relatives yet.
  const peopleEmpty = members.isSuccess && (members.data?.length ?? 0) <= 1;
  const peopleFirstRun = useShouldShowSetup("people", peopleEmpty);

  // Solo declutter: a 1-seat unit holding just one person has no list/tree to manage —
  // /people IS that person's page (the nav labels this entry "My profile").
  const { soloMembers: solo } = useUnitCapabilities();
  const onlyMember = members.data?.length === 1 ? members.data[0] : null;

  if (!activeUnit) return <LoadingScreen />;
  if (solo && onlyMember) return <Navigate to={`/people/${onlyMember.id}`} replace />;

  // Show the combined tree when ≥2 units are linked; otherwise the single-family tree. A failed
  // linked-families read shows this family's tree with a notice above it saying so — never a
  // stale combined tree, and never silently as if the family were linked to nobody.
  const combined = !connected.isError && isConnectedTree(connected.data) ? connected.data : null;
  const linkedFamiliesFailed = treeReadFailed(connected);
  // This family's own tree: the panel replaces it only when there is none to show — a failed
  // background refresh keeps the tree already on screen. A 400 (no person record for this login
  // yet) is not a failure: the card stays empty, as before.
  const treeUnavailable = treeReadFailed(tree) && !tree.data;
  // Derived kinship per member (Father / Daughter / Father-in-law …) from the tree, for the
  // directory subtitle — correct regardless of the stale stored relationship_label.
  const relById = new Map<string, string | null | undefined>(
    (tree.data?.nodes ?? []).map((n) => [n.id, n.relation]),
  );

  return (
    <div className="">
      <PageHeader
        eyebrow={/family|household/i.test(activeUnit.name) ? activeUnit.name : `${activeUnit.name} family`}
        title="People & tree"
        actions={
          <>
            <UnitSwitcher />
            <WriteGate>
              {members.data && members.data.length > 1 && (
                <AddRelationshipDialog familyId={activeUnit.id} members={members.data} />
              )}
              <AddMemberDialog
                familyId={activeUnit.id}
                members={members.data ?? []}
                open={addOpen}
                onOpenChange={setAddOpen}
              />
            </WriteGate>
          </>
        }
      />

      <PageSetup
        pageKey="people"
        icon={<Users />}
        title="Add a family member"
        description="Track a partner, child, parent — anyone whose health you follow. Your tree and directory fill in like the preview behind this."
        sample="list"
        empty={peopleEmpty}
        action={
          <AddMemberDialog
            familyId={activeUnit.id}
            members={members.data ?? []}
            trigger={<Button>Add a family member</Button>}
          />
        }
      />

      {!peopleFirstRun && (
      <div className="space-y-4">
        {/* Generational tree — full width so the DAG has room; the directory follows below.
            The connected-family graph (relatives in linked units) lives inside this same
            tree card, not a separate one. */}
        <SectionCard
          label={
            combined ? `Generational tree · ${combined.units.length} linked families` : "Generational tree"
          }
          action={
            combined || tree.data ? (
              <span className="flex flex-wrap items-center gap-2">
              {flag("family_history") && (
                <Button variant="outline" size="sm" onClick={() => navigate("/pedigree")}>
                  <Network /> Pedigree
                </Button>
              )}
              <Segmented
                size="sm"
                label="Tree view"
                value={treeView}
                onChange={setTreeView}
                options={[
                  {
                    value: "graph",
                    label: (
                      <span className="inline-flex items-center gap-1.5 [&_svg]:size-3.5">
                        <GitFork /> Graph
                      </span>
                    ),
                  },
                  {
                    value: "list",
                    label: (
                      <span className="inline-flex items-center gap-1.5 [&_svg]:size-3.5">
                        <List /> List
                      </span>
                    ),
                  },
                ]}
              />
              </span>
            ) : undefined
          }
        >
          {/* Only above this family's tree — the notice says that's what is showing. */}
          {linkedFamiliesFailed && tree.data && (
            <LoadError
              variant="inline"
              className="mb-3"
              title="Couldn't load linked families"
              description="Showing only this family's tree for now."
              onRetry={() => void connected.refetch()}
              retrying={connected.isFetching}
            />
          )}
          {tree.isLoading && !combined ? (
            <LoadingScreen />
          ) : combined ? (
            // One combined tree: your family + every linked relative, no second tree.
            <>
              {treeView === "graph" ? (
                <Suspense fallback={<LoadingScreen />}>
                  <FamilyTreeGraph
                    familyId={activeUnit.id}
                    data={connectedTreeToGraphData(combined, activeUnit.id)}
                  />
                </Suspense>
              ) : (
                <ConnectedFamilyList tree={combined} familyId={activeUnit.id} />
              )}
              <ConnectedTreeLimitNote tree={combined} />
            </>
          ) : treeUnavailable ? (
            // Never an empty card for a failed read. Both reads failed → one panel; its retry
            // re-asks for the linked families too.
            <LoadError
              title="Couldn't load your family tree"
              description="Your relatives are safe — we just couldn't fetch them."
              onRetry={() => {
                void tree.refetch();
                if (linkedFamiliesFailed) void connected.refetch();
              }}
              retrying={tree.isFetching}
            />
          ) : tree.data ? (
            treeView === "graph" ? (
              <Suspense fallback={<LoadingScreen />}>
                <FamilyTreeGraph familyId={activeUnit.id} data={treeToGraphData(tree.data)} />
              </Suspense>
            ) : (
              <FamilyTree familyId={activeUnit.id} tree={tree.data} />
            )
          ) : null}
        </SectionCard>

        <SectionCard label="Directory">
          {/* A failed refresh keeps the people already listed. */}
          {members.isError && (
            <LoadError
              variant="inline"
              className={members.data?.length ? "mb-3" : undefined}
              title="Couldn't load your people"
              description="Your relatives are safe — we just couldn't fetch them."
              onRetry={() => void members.refetch()}
              retrying={members.isFetching}
            />
          )}
          {members.isPending ? (
            <PageSkeleton kind="list" rows={5} />
          ) : members.data && members.data.length > 0 ? (
            <DividedList>
              {members.data.map((m) => {
                const isMe = !!user && m.user_id === user.id;
                return (
                  <ListRow
                    key={m.id}
                    onClick={() => navigate(`/people/${m.id}`)}
                    leading={
                      <MemberAvatar
                        familyId={activeUnit.id}
                        memberId={m.id}
                        name={m.display_name}
                        hasPhoto={m.has_photo}
                        photoScanStatus={m.photo_scan_status}
                        className="size-[42px] text-sm"
                        decorative
                      />
                    }
                    title={
                      <span className="inline-flex flex-wrap items-center gap-1.5">
                        {m.display_name}
                        <MemberStatusBadges member={m} isMe={isMe} />
                      </span>
                    }
                    subtitle={directoryMeta(m, isMe, relById.get(m.id))}
                    trailing={<ChevronRight className="size-5 shrink-0 text-ink-3" />}
                  />
                );
              })}
            </DividedList>
          ) : members.isError ? null : (
            <EmptyState
              icon={<Users />}
              title="No people yet"
              description="Add yourself or a relative to get started."
              action={
                <WriteGate>
                  <AddMemberDialog familyId={activeUnit.id} members={members.data ?? []} />
                </WriteGate>
              }
            />
          )}
        </SectionCard>
      </div>
      )}
    </div>
  );
}
