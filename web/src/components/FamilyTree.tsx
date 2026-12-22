import { CircleHelp } from "lucide-react";
import { useId } from "react";
import { Link } from "react-router-dom";
import { MemberAvatar } from "@/components/MemberAvatar";
import { EmptyState } from "@/components/ui/feedback";
import { Badge } from "@/components/ui/badge";
import { TREE_GROUP_COPY, treeGroup } from "@/lib/treeGraph";
import { degreeLabel } from "@/lib/utils";
import type { TreeNode, TreeResponse } from "@/lib/types";

function PersonChip({
  familyId,
  node,
  isRoot,
  unlinked,
}: {
  familyId: string;
  node: TreeNode;
  isRoot: boolean;
  unlinked: boolean;
}) {
  // Every person opens their profile; someone with no relationship recorded lands on
  // the Relationships section, where that's fixed. `node.id` is a member of THIS unit (the
  // single-unit /tree only returns the active family's people).
  return (
    <Link
      to={`/people/${node.id}${unlinked ? "#relationships" : ""}`}
      className={
        "flex min-w-0 items-center gap-3 rounded-lg border bg-card p-3 shadow-sm transition-colors " +
        "hover:border-primary/50 hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring " +
        "focus-visible:ring-offset-2 focus-visible:ring-offset-background " +
        (isRoot ? "border-primary/50 ring-1 ring-primary/30" : "")
      }
    >
      <MemberAvatar
        familyId={familyId}
        memberId={node.id}
        name={node.display_name}
        hasPhoto={node.has_photo}
        photoScanStatus={node.photo_scan_status}
        className="size-10 text-sm"
        decorative
      />
      <div className="min-w-0">
        <p className="truncate text-sm font-medium">
          {node.display_name}
          {node.is_deceased && <span className="ml-1 text-muted-foreground">†</span>}
        </p>
        <p className="truncate text-xs text-muted-foreground">
          {isRoot ? "You" : (node.relation ?? node.relationship_label ?? degreeLabel(node.degree))}
          {node.is_deceased ? " · dec." : node.birth_year != null ? ` · ${node.birth_year}` : ""}
        </p>
      </div>
    </Link>
  );
}

export function FamilyTree({ familyId, tree }: { familyId: string; tree: TreeResponse }) {
  const headingId = useId();
  if (tree.nodes.length <= 1) {
    return (
      <EmptyState
        icon={<CircleHelp />}
        title="Your tree is just getting started"
        description="Add relatives and connect them with relationships to see your family tree and degrees of relatedness."
      />
    );
  }

  // Blood relatives by degree (nearest first; degree 0 is "You"), then family a recorded path
  // reaches without a blood degree (partners, in-laws, step-relatives), then people with no
  // relationship recorded yet — never all filed together as "not connected".
  const blood = new Map<number, TreeNode[]>();
  const family: TreeNode[] = [];
  const unlinked: TreeNode[] = [];
  for (const n of tree.nodes) {
    const g = treeGroup(n);
    if (g.kind === "blood") blood.set(g.degree, [...(blood.get(g.degree) ?? []), n]);
    else (g.kind === "family" ? family : unlinked).push(n);
  }
  const sections: { key: string; title: string; note?: string; nodes: TreeNode[] }[] = [
    ...[...blood.entries()]
      .sort(([a], [b]) => a - b)
      .map(([degree, nodes]) => ({ key: `degree-${degree}`, title: degreeLabel(degree), nodes })),
    { key: "family", ...TREE_GROUP_COPY.family, nodes: family },
    { key: "unlinked", ...TREE_GROUP_COPY.unlinked, nodes: unlinked },
  ].filter((section) => section.nodes.length > 0);

  return (
    <div className="space-y-6">
      {sections.map(({ key, title, note, nodes }) => (
        <section key={key} aria-labelledby={`${headingId}-${key}`}>
          <div className="mb-2 flex items-center gap-2">
            <h3 id={`${headingId}-${key}`} className="text-sm font-semibold">
              {title}
            </h3>
            <Badge variant="secondary">{nodes.length}</Badge>
          </div>
          {note && <p className="mb-2 text-xs text-muted-foreground">{note}</p>}
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {nodes.map((n) => (
              <PersonChip
                key={n.id}
                familyId={familyId}
                node={n}
                isRoot={n.id === tree.root_member_id}
                unlinked={key === "unlinked"}
              />
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}
