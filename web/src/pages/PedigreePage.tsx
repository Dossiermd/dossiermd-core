import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Printer } from "lucide-react";
import { useMemo } from "react";
import { Link } from "react-router-dom";
import { PageHeader } from "@/components/PageHeader";
import { buildLayout, type Layout, NODE_H, NODE_W } from "@/components/FamilyTreeGraph";
import { Button } from "@/components/ui/button";
import { LoadError, LoadingScreen } from "@/components/ui/feedback";
import { SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
import { HEREDITARY_RECORDS, PRIVATE_OMITTED_MESSAGE, usePrivateOmitted } from "@/lib/privateOmitted";
import { treeToGraphData, type GraphData, type GraphNode } from "@/lib/treeGraph";
import { useUnit } from "@/providers/UnitProvider";

/**
 * Clinician-grade pedigree — the family tree redrawn in standard genetics
 * notation: square = male, circle = female, diamond = unknown sex; a FILLED
 * symbol = has a hereditary-flagged condition in this unit's records; a slash =
 * deceased. Reuses the tree layout engine (`buildLayout`), so partners sit
 * adjacent and children hang from the couple's midpoint exactly as
 * geneticists draw it. Print via the browser to hand a copy to a genetic
 * counsellor. The completeness meter is Tier-0 arithmetic over the tree shape.
 *
 * A printed chart is read as complete, so it must never be printable while it might not be:
 * a failed tree read says so instead of asking the user to add relatives, and until every
 * hereditary record has loaded Print stays off and the chart carries a notice that also
 * prints (Ctrl+P bypasses the button).
 */
export function PedigreePage() {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";

  const tree = useQuery({
    queryKey: ["tree", familyId],
    queryFn: () => api.tree(familyId),
    enabled: !!familyId,
  });
  // Only hereditary records (a Tier-0 filter, so the server decrypts nothing else) — the
  // unfiltered read was the newest-first 2000-row page, which silently dropped old ones. Still
  // under the ["records", fid] prefix, so record edits invalidate it.
  const records = useFeatureQuery(["family_history"], {
    queryKey: ["records", familyId, { is_hereditary: true }],
    queryFn: ({ signal }) =>
      api.listRecords(familyId, { is_hereditary: true, limit: PEDIGREE_HEREDITARY_LIMIT }, signal),
    enabled: !!familyId,
  });
  // Private entries left out may be hereditary ones, so the chart counts as incomplete then.
  // A full page may have left records behind, so it counts as incomplete too.
  const privateLeftOut = usePrivateOmitted([HEREDITARY_RECORDS], null, familyId);
  const affectedComplete =
    records.isSuccess && !privateLeftOut && records.data.length < PEDIGREE_HEREDITARY_LIMIT;

  const data: GraphData | null = tree.data ? treeToGraphData(tree.data) : null;
  const layout = useMemo(() => (data ? buildLayout(data, { stemGap: STEM_GAP }) : null), [data]);

  // isPending, not isLoading: a read paused while the browser is offline is pending but not
  // fetching, and must not fall through to "Add relatives…" for a tree nobody has read yet.
  if (!activeUnit || tree.isPending) return <LoadingScreen />;
  // A cached tree of one after a failed refresh is no reason to ask for relatives either.
  if (tree.isError && (!data || data.nodes.length <= 1)) {
    return (
      <div className="">
        <Link
          to="/people"
          className="mb-3 inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="size-4" /> Back to family tree
        </Link>
        <PageHeader title="Pedigree" />
        <LoadError
          title="Couldn’t load your family tree"
          description="Your relatives are safe — we just couldn’t fetch them."
          onRetry={() => void tree.refetch()}
          retrying={tree.isFetching}
        />
      </div>
    );
  }
  if (!data || !layout || data.nodes.length <= 1) {
    return (
      <div className="">
        <Link
          to="/people"
          className="mb-3 inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="size-4" /> Back to family tree
        </Link>
        <PageHeader
          title="Pedigree"
          description="Add relatives and relationships on the People page first — the pedigree draws itself from the tree."
        />
      </div>
    );
  }

  // Affected = has at least one hereditary-flagged condition recorded in this unit. Data kept
  // from an earlier read still fills symbols after a failed refetch, under the notice below.
  const affected = new Set(
    (records.data ?? []).filter((r) => r.is_hereditary).map((r) => r.member_id),
  );

  const printable = affectedComplete && !tree.isError;

  return (
    <div className="">
      <div className="print:hidden">
        <Link
          to="/people"
          className="mb-3 inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="size-4" /> Back to family tree
        </Link>
        <PageHeader
          title="Pedigree"
          description="Your family tree in standard genetics notation — filled symbols carry a hereditary-flagged condition. Print it for a genetic counsellor."
          actions={
            <>
              {!printable && (
                // Names what Print is waiting for — not "complete", which the completeness
                // meter below means something else by.
                <span id="pedigree-print-off" className="text-xs text-muted-foreground">
                  {tree.isError
                    ? "Print is off because the family tree may be out of date."
                    : records.isSuccess
                    ? "Print is off because the chart may be missing some hereditary conditions."
                    : "Print is off until the hereditary conditions have loaded."}
                </span>
              )}
              <Button
                variant="outline"
                onClick={() => window.print()}
                disabled={!printable}
                aria-describedby={printable ? undefined : "pedigree-print-off"}
              >
                <Printer /> Print
              </Button>
            </>
          }
        />
      </div>

      <div className="space-y-4">
        <SectionCard label="Pedigree chart">
          {/* Deliberately NOT print:hidden — a Ctrl+P printout must carry the warning. */}
          {tree.isError && (
            <LoadError
              variant="inline"
              className="mb-2"
              title="Couldn’t refresh your family tree"
              description="This chart may be out of date. Don’t print or share it until it loads."
              onRetry={() => void tree.refetch()}
              retrying={tree.isFetching}
            />
          )}
          {records.isError ? (
            <LoadError
              variant="inline"
              title="Hereditary conditions couldn’t be loaded"
              description="Filled symbols may be missing. Don’t print or share this chart until it loads."
              onRetry={() => void records.refetch()}
              retrying={records.isFetching}
            />
          ) : records.isPending ? (
            <p role="status" className="text-sm text-muted-foreground">
              Loading hereditary conditions…
            </p>
          ) : !affectedComplete ? (
            // No retry: the same read would stop at the same limit.
            <LoadError
              variant="inline"
              title="This chart may be incomplete"
              description={privateLeftOut
                ? `${PRIVATE_OMITTED_MESSAGE} Some filled symbols may be missing.`
                : "There are more hereditary records than the chart can load at once, so some filled symbols may be missing."}
            />
          ) : null}
          <div className="overflow-x-auto py-2">
            <PedigreeChart layout={layout} affected={affected} />
          </div>
          <div className="flex flex-wrap items-center gap-4 border-t border-border px-1 pt-2 text-xs text-muted-foreground">
            <span className="flex items-center gap-1.5">
              <svg width="14" height="14" aria-hidden>
                <rect x="1" y="1" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="1.5" />
              </svg>
              Male
            </span>
            <span className="flex items-center gap-1.5">
              <svg width="14" height="14" aria-hidden>
                <circle cx="7" cy="7" r="6" fill="none" stroke="currentColor" strokeWidth="1.5" />
              </svg>
              Female
            </span>
            <span className="flex items-center gap-1.5">
              <svg width="14" height="14" aria-hidden>
                <path d="M7 1 L13 7 L7 13 L1 7 Z" fill="none" stroke="currentColor" strokeWidth="1.5" />
              </svg>
              Unknown
            </span>
            <span className="flex items-center gap-1.5">
              <svg width="14" height="14" aria-hidden>
                <rect x="1" y="1" width="12" height="12" fill="currentColor" />
              </svg>
              Hereditary condition recorded
            </span>
            <span className="flex items-center gap-1.5">
              <svg width="14" height="14" aria-hidden>
                <rect x="1" y="1" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="1.5" />
                <line x1="0" y1="14" x2="14" y2="0" stroke="currentColor" strokeWidth="1.5" />
              </svg>
              Deceased
            </span>
          </div>
        </SectionCard>

        <div className="print:hidden">
          <CompletenessMeter data={data} />
        </div>
      </div>
    </div>
  );
}

// The records read's page size. A read that fills it may have left hereditary records behind,
// so the chart is treated as incomplete.
const PEDIGREE_HEREDITARY_LIMIT = 2000;

const SYM = 26; // pedigree symbol size
// How far below its layout box a single parent's stem starts. The stem runs down the parent's
// centre line, through the hollow symbol and the labels under it; the lowest label, the birth
// year, has its baseline at cy + SYM/2 + 19, which is the box's bottom edge (cy + NODE_H/2), so
// the stem starts a few px further down to clear the year's glyphs.
const STEM_GAP = SYM / 2 + 19 - NODE_H / 2 + 4;

function PedigreeChart({ layout, affected }: { layout: Layout; affected: Set<string> }) {
  return (
    <svg
      width={layout.width}
      height={layout.height}
      role="img"
      aria-label="Pedigree chart — the family tree in standard genetics notation"
      className="text-ink-1"
    >
      <defs>
        <marker id="pedigree-arrow" viewBox="0 0 8 8" refX="6" refY="4" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M1,1 L7,4 L1,7 Z" fill="currentColor" />
        </marker>
      </defs>
      {layout.marriageLines.map((l, i) => (
        <line key={`m${i}`} x1={l.x1} y1={l.y1} x2={l.x2} y2={l.y2} stroke="currentColor" strokeWidth={1.5} />
      ))}
      {layout.siblingLines.map((l, i) => (
        <line key={`s${i}`} x1={l.x1} y1={l.y1} x2={l.x2} y2={l.y2} stroke="currentColor" strokeWidth={1} strokeDasharray="4 4" opacity={0.6} />
      ))}
      {layout.connectors.map((c, i) => (
        <g key={`c${i}`} fill="none" stroke="currentColor" strokeWidth={1.25}>
          <path d={`M${c.stemX},${c.stemTopY} L${c.stemX},${c.busY}`} />
          <path d={`M${c.busX1},${c.busY} L${c.busX2},${c.busY}`} />
          {c.children.map((ch, j) => (
            <path key={j} d={`M${ch.x},${c.busY} L${ch.x},${ch.y + NODE_H / 2 - SYM / 2 - 2}`} />
          ))}
        </g>
      ))}
      {layout.nodes.map(({ node, x, y }) => (
        <PedigreeSymbol
          key={node.id}
          node={node}
          cx={x + NODE_W / 2}
          cy={y + NODE_H / 2}
          isAffected={node.ownMemberId !== null && affected.has(node.ownMemberId)}
        />
      ))}
    </svg>
  );
}

function PedigreeSymbol({
  node,
  cx,
  cy,
  isAffected,
}: {
  node: GraphNode;
  cx: number;
  cy: number;
  isAffected: boolean;
}) {
  const half = SYM / 2;
  const fill = isAffected ? "currentColor" : "none";
  const label = `${node.display_name}${node.isDeceased ? " (deceased)" : ""}${isAffected ? " — hereditary condition recorded" : ""}`;
  return (
    <g aria-label={label}>
      {node.sex === "male" ? (
        <rect x={cx - half} y={cy - half - 6} width={SYM} height={SYM} fill={fill} stroke="currentColor" strokeWidth={1.5} />
      ) : node.sex === "female" ? (
        <circle cx={cx} cy={cy - 6} r={half} fill={fill} stroke="currentColor" strokeWidth={1.5} />
      ) : (
        <path
          d={`M${cx} ${cy - SYM - 6 + half} L${cx + half} ${cy - 6} L${cx} ${cy + half - 6} L${cx - half} ${cy - 6} Z`}
          fill={fill}
          stroke="currentColor"
          strokeWidth={1.5}
        />
      )}
      {node.isDeceased && (
        <line
          x1={cx - half - 4}
          y1={cy + half - 2}
          x2={cx + half + 4}
          y2={cy - half - 10}
          stroke="currentColor"
          strokeWidth={1.5}
        />
      )}
      {node.isRoot && (
        // Proband arrow (bottom-left), as geneticists mark the index person.
        <path
          d={`M${cx - half - 14} ${cy + half + 2} L${cx - half - 4} ${cy + half - 8}`}
          stroke="currentColor"
          strokeWidth={1.5}
          markerEnd="url(#pedigree-arrow)"
        />
      )}
      <text x={cx} y={cy + half + 8} textAnchor="middle" fontSize="10" fill="currentColor">
        {node.display_name}
      </text>
      {node.birthYear != null && (
        <text x={cx} y={cy + half + 19} textAnchor="middle" fontSize="9" fill="currentColor" opacity={0.7}>
          {node.isDeceased ? `${node.birthYear}–` : `b. ${node.birthYear}`}
        </text>
      )}
    </g>
  );
}

/** "You know nothing about your paternal side" — Tier-0 counts over the tree shape. */
function CompletenessMeter({ data }: { data: GraphData }) {
  const byId = new Map(data.nodes.map((n) => [n.id, n]));
  const parentsOf = new Map<string, string[]>();
  for (const e of data.edges) {
    if (e.relation_type === "parent") {
      parentsOf.set(e.to, [...(parentsOf.get(e.to) ?? []), e.from]);
    }
  }
  const root = byId.get(data.rootId);
  const rootParents = (parentsOf.get(data.rootId) ?? [])
    .map((id) => byId.get(id))
    .filter((n): n is GraphNode => !!n);
  const father = rootParents.find((n) => n.sex === "male");
  const mother = rootParents.find((n) => n.sex === "female");
  const grandparents = (side: GraphNode | undefined) =>
    side ? (parentsOf.get(side.id) ?? []).filter((id) => byId.has(id)).length : 0;

  const withSex = data.nodes.filter((n) => n.sex != null).length;
  const withYear = data.nodes.filter((n) => n.birthYear != null).length;

  const items: { label: string; done: boolean | null; detail: string }[] = [
    { label: "Mother recorded", done: !!mother, detail: mother?.display_name ?? "Not in the tree yet" },
    { label: "Father recorded", done: !!father, detail: father?.display_name ?? "Not in the tree yet" },
    {
      label: "Maternal grandparents",
      done: grandparents(mother) >= 2 ? true : grandparents(mother) >= 1 ? null : false,
      detail: `${grandparents(mother)} of 2`,
    },
    {
      label: "Paternal grandparents",
      done: grandparents(father) >= 2 ? true : grandparents(father) >= 1 ? null : false,
      detail: `${grandparents(father)} of 2`,
    },
    {
      label: "Sex recorded",
      done: withSex === data.nodes.length ? true : withSex > 0 ? null : false,
      detail: `${withSex} of ${data.nodes.length} people`,
    },
    {
      label: "Birth years recorded",
      done: withYear === data.nodes.length ? true : withYear > 0 ? null : false,
      detail: `${withYear} of ${data.nodes.length} people`,
    },
  ];
  if (!root) return null;

  return (
    <SectionCard
      label="How complete is your pedigree?"
      action={<span className="text-xs text-muted-foreground">A genetic counsellor asks about three generations — here's what's still missing</span>}
    >
      <dl className="divide-y divide-border">
        {items.map((item) => (
          <div key={item.label} className="flex items-center justify-between gap-3 py-2">
            <dt className="flex items-center gap-2 text-sm text-muted-foreground">
              <span
                aria-hidden
                className={`inline-block size-2 rounded-full ${
                  item.done === true
                    ? "bg-green-500"
                    : item.done === null
                      ? "bg-amber-400"
                      : "bg-red-400"
                }`}
              />
              {item.label}
            </dt>
            <dd className="text-sm font-medium text-ink-1">{item.detail}</dd>
          </div>
        ))}
      </dl>
    </SectionCard>
  );
}
