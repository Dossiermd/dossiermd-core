import { useQuery } from "@tanstack/react-query";
import { GitFork, Info, List, Users } from "lucide-react";
import { lazy, Suspense, useId, useState } from "react";
import { Link } from "react-router-dom";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { LoadError, LoadingScreen } from "@/components/ui/feedback";
import { api, ApiError } from "@/lib/api";
import { relativeName } from "@/lib/linkedNames";
import { connectedTreeToGraphData, TREE_GROUP_COPY, treeGroup } from "@/lib/treeGraph";
import type { ConnectedTree, ConnectedTreeNode } from "@/lib/types";
import { cn, degreeLabel } from "@/lib/utils";

// Lazy-loaded (same chunk as the People-page tree graph) so the SVG layout stays out
// of the initial bundle.
const FamilyTreeGraph = lazy(() =>
  import("@/components/FamilyTreeGraph").then((m) => ({ default: m.FamilyTreeGraph })),
);

/** True when this unit is linked to at least one other (so a combined tree exists). */
export function isConnectedTree(t: ConnectedTree | undefined): t is ConnectedTree {
  return !!t && t.units.length >= 2;
}

/** True when a family-tree read (`/tree` or `/tree/connected`) genuinely failed. A 400 is the
 *  server's answer that the caller has no person record in this family to root the tree at
 *  (they joined through an invite that named nobody and haven't added themselves yet) — both
 *  reads answer it together. There is no tree for them, which is not a failed read and must not
 *  show an error a retry can never clear. */
export function treeReadFailed(q: { isError: boolean; error: unknown }): boolean {
  return q.isError && !(q.error instanceof ApiError && q.error.status === 400);
}

/** The combined tree is honest about being partial when the server hit its linked-family
 *  budget (`truncated`). One component for the Connections card and People & tree. Never a
 *  count of what was left out. */
export function ConnectedTreeLimitNote({ tree }: { tree: ConnectedTree }) {
  if (!tree.truncated) return null;
  return (
    <p role="note" className="mt-2 flex items-start gap-1.5 text-xs text-muted-foreground">
      <Info aria-hidden className="mt-0.5 size-3.5 shrink-0" />
      <span className="min-w-0">
        Only the closest linked families are shown, so some more distant relatives are missing
        from this tree.
      </span>
    </p>
  );
}

/** The degree-grouped chip list of linked relatives (used as the combined tree's "list" view). */
export function ConnectedFamilyList({ tree: t, familyId }: { tree: ConnectedTree; familyId: string }) {
  const headingId = useId();
  const unitName = (id: string) => t.units.find((u) => u.family_id === id)?.name ?? "another family";
  // No kinship label and no blood degree: "Other family" when a recorded path reaches them,
  // otherwise "Not yet connected" — never assume someone is an in-law.
  const headingOf = (n: ConnectedTreeNode) =>
    n.relation ??
    (n.degree != null
      ? degreeLabel(n.degree)
      : TREE_GROUP_COPY[treeGroup(n).kind === "family" ? "family" : "unlinked"].title);
  // Blood relatives nearest first, then degree-less family, then "Not yet connected" last
  // whatever order the server sends (the same order as the single-family List).
  const rank = (n: ConnectedTreeNode) => n.degree ?? (treeGroup(n).kind === "unlinked" ? 100 : 99);
  const relatives = t.nodes
    .filter((n) => n.logical_id !== t.root_logical_id)
    .sort((a, b) => rank(a) - rank(b));
  if (relatives.length === 0) {
    return (
      <p className="py-2 text-center text-sm text-muted-foreground">
        No linked relatives yet — confirm member links on a connection.
      </p>
    );
  }
  const groups = new Map<string, ConnectedTreeNode[]>();
  for (const n of relatives) {
    const key = headingOf(n);
    groups.set(key, [...(groups.get(key) ?? []), n]);
  }
  return (
    <div className="space-y-3">
      {[...groups.entries()].map(([heading, people], i) => (
        // A named region under a heading, like the single-family List's groups (FamilyTree).
        <section key={heading} aria-labelledby={`${headingId}-${i}`}>
          <h3 id={`${headingId}-${i}`} className="mb-1 text-xs font-semibold text-muted-foreground">{heading}</h3>
          <div className="flex flex-wrap gap-1.5">
            {people.map((n) => {
              const mine = n.representations.find((r) => r.family_id === familyId);
              const otherUnit = n.representations.find((r) => r.family_id !== familyId);
              // No representation at all = a blood relative in a farther household, whose
              // family the server never names: still "another family", never guessed.
              const badge = otherUnit ? unitName(otherUnit.family_id) : mine ? null : "another family";
              const className = cn(
                "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs",
                mine ? "border-border bg-card" : "border-dashed border-primary/50 bg-primary/5",
              );
              const content = (
                <>
                  {relativeName(n.display_name, badge)}
                  {n.birth_year ? <span className="text-muted-foreground">b.{n.birth_year}</span> : null}
                  {badge && n.display_name && (
                    <Badge variant="secondary" className="ml-0.5">
                      {badge}
                    </Badge>
                  )}
                </>
              );
              // Only a person with a record in THIS family has a page here — never build a
              // link from another unit's member id.
              return mine ? (
                <Link
                  key={n.logical_id}
                  to={`/people/${mine.member_id}`}
                  className={cn(
                    className,
                    "transition-colors hover:border-primary/50 hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background",
                  )}
                >
                  {content}
                </Link>
              ) : (
                <span key={n.logical_id} className={className}>
                  {content}
                </span>
              );
            })}
          </div>
        </section>
      ))}
    </div>
  );
}

/**
 * The combined cross-family tree as a standalone card (used on the Connections page).
 * On the People page the combined tree is folded directly into the single Generational
 * tree instead (see PeoplePage), so there's only ever ONE tree there.
 */
export function ConnectedFamilyCard({ familyId }: { familyId: string }) {
  const [view, setView] = useState<"graph" | "list">("graph");
  const tree = useQuery({
    queryKey: ["connected-tree", familyId],
    queryFn: () => api.connectedTree(familyId),
  });
  // A failed read must never look like "not connected" (no card) — say so and offer a retry.
  // Also over a tree loaded earlier: the refresh that failed may be the one that would drop a
  // family you've since disconnected from, so a stale combined tree is never kept on screen.
  if (treeReadFailed(tree)) {
    return (
      <LoadError
        variant="inline"
        title="Couldn't load the combined family tree"
        description="We couldn't fetch linked families just now."
        onRetry={() => void tree.refetch()}
        retrying={tree.isFetching}
      />
    );
  }
  const t = tree.data;
  if (!isConnectedTree(t)) return null;
  const hasRelatives = t.nodes.some((n) => n.logical_id !== t.root_logical_id);

  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="space-y-1">
            <CardTitle className="flex items-center gap-2">
              <Users className="size-4 text-muted-foreground" /> Connected family
            </CardTitle>
            <CardDescription>
              Relatives across {t.units.length} linked families. Add member links on a connection to
              grow this.
            </CardDescription>
          </div>
          {hasRelatives && (
            <div className="inline-flex rounded-md border p-0.5" role="group" aria-label="Connected tree view">
              <Button
                variant={view === "graph" ? "secondary" : "ghost"}
                size="sm"
                onClick={() => setView("graph")}
                aria-pressed={view === "graph"}
              >
                <GitFork /> Graph
              </Button>
              <Button
                variant={view === "list" ? "secondary" : "ghost"}
                size="sm"
                onClick={() => setView("list")}
                aria-pressed={view === "list"}
              >
                <List /> List
              </Button>
            </div>
          )}
        </div>
      </CardHeader>
      <CardContent>
        {!hasRelatives ? (
          <p className="py-2 text-center text-sm text-muted-foreground">
            No linked relatives yet — confirm member links on a connection.
          </p>
        ) : view === "graph" ? (
          <Suspense fallback={<LoadingScreen />}>
            <FamilyTreeGraph familyId={familyId} data={connectedTreeToGraphData(t, familyId)} />
          </Suspense>
        ) : (
          <ConnectedFamilyList tree={t} familyId={familyId} />
        )}
        <ConnectedTreeLimitNote tree={t} />
      </CardContent>
    </Card>
  );
}
