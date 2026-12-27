import { CircleHelp, Maximize2, Minus, Plus } from "lucide-react";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { GeneratedAvatar } from "@/components/GeneratedAvatar";
import { MemberAvatar } from "@/components/MemberAvatar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/feedback";
import type { GraphData, GraphNode } from "@/lib/treeGraph";
import { cn, degreeLabel } from "@/lib/utils";

export const NODE_W = 184;
export const NODE_H = 64;
const COL_W = NODE_W + 28;
const ROW_H = NODE_H + 72;
const PAD = 24;

interface Positioned {
  node: GraphNode;
  x: number; // top-left
  y: number;
}
interface FamilyConnector {
  stemX: number; // x of the drop from the parent(s)
  stemTopY: number; // y where the stem starts — a couple's marriage line, or below a single parent
  busY: number; // y of the horizontal sibling bus
  busX1: number;
  busX2: number;
  children: { x: number; y: number }[]; // child top-centre points
}
export interface Layout {
  width: number;
  height: number;
  nodes: Positioned[];
  connectors: FamilyConnector[]; // parent(s) → children brackets
  marriageLines: { x1: number; y1: number; x2: number; y2: number }[];
  siblingLines: { x1: number; y1: number; x2: number; y2: number }[];
}

/**
 * Classic genealogical layout: people sit on a row by `generation` relative to
 * the root (0 = your level — partners & siblings; -1 parents; -2 grandparents;
 * +1 children). Partners are kept **adjacent** with a marriage line. A couple's
 * JOINT children (both recorded as parents) **descend from the couple's midpoint**
 * through a horizontal sibling bus — the bracketed look of a hand-drawn family tree;
 * a child recorded under ONE parent drops from that parent alone, and brackets whose
 * buses would overlap get separate lanes, so no two families share one bus line (the
 * lanes stack in whichever order crosses fewer stems and drops). Within a row, units are
 * ordered by the barycentre of their parents to keep children under parents, and
 * every row is centred, so the whole tree is balanced around the middle.
 *
 * `stemGap` is how far below a single parent's box its stem starts: 0 where the box is the
 * whole drawing (the graph's cards); a surface that draws labels under the box (the pedigree)
 * passes what they need.
 */
export function buildLayout(data: GraphData, { stemGap = 0 }: { stemGap?: number } = {}): Layout {
  const byId = new Map(data.nodes.map((n) => [n.id, n]));
  const parentsOf = new Map<string, string[]>(); // child -> [parent ids]
  const partnerOf = new Map<string, string>(); // one partner per node (first seen)
  const siblingEdges: [string, string][] = [];
  for (const e of data.edges) {
    const a = e.from;
    const b = e.to;
    if (!byId.has(a) || !byId.has(b)) continue;
    if (e.relation_type === "parent") {
      parentsOf.set(b, [...(parentsOf.get(b) ?? []), a]);
    } else if (e.relation_type === "partner") {
      if (!partnerOf.has(a)) partnerOf.set(a, b);
      if (!partnerOf.has(b)) partnerOf.set(b, a);
    } else if (e.relation_type === "sibling") {
      siblingEdges.push([a, b]);
    }
  }

  // Bucket by generation; unconnected (null) nodes drop to a row below everyone.
  const connected = data.nodes.filter((n) => n.generation != null);
  const maxGen = connected.length ? Math.max(...connected.map((n) => n.generation as number)) : 0;
  const genOf = (n: GraphNode) => (n.generation == null ? maxGen + 1 : n.generation);

  const byGen = new Map<number, GraphNode[]>();
  for (const n of data.nodes) byGen.set(genOf(n), [...(byGen.get(genOf(n)) ?? []), n]);
  const gens = [...byGen.keys()].sort((a, b) => a - b); // top (parents) -> bottom

  // Child index, restricted to in-graph nodes.
  const childrenOf = new Map<string, string[]>();
  for (const [child, ps] of parentsOf) {
    if (!byId.has(child)) continue;
    for (const p of ps) {
      if (byId.has(p)) childrenOf.set(p, [...(childrenOf.get(p) ?? []), child]);
    }
  }

  // Column ordering: minimise edge crossings by iterating the per-row order BOTH
  // ways — pull each row toward the barycentre of its parents (down sweep) and its
  // children (up sweep) — keeping couples adjacent. A single top→down pass left an
  // upper-row node (e.g. an in-law grandparent) stranded away from its only child,
  // crossing the lines; sweeping up pulls it back over that child.
  const avg = (xs: number[]) => xs.reduce((s, v) => s + v, 0) / xs.length;
  const order = gens.map((g) => byGen.get(g)!.map((n) => n.id));
  const indexIn = (gi: number, id: string) => order[gi].indexOf(id);
  // Same-row "keep close" adjacency = partners + siblings. Clustering a person with their
  // spouse AND their siblings keeps the marriage and sibling connectors short, so neither
  // ever runs across a third person's card.
  const mate = new Map<string, Set<string>>();
  const addMate = (a: string, b: string) => {
    if (!mate.has(a)) mate.set(a, new Set());
    mate.get(a)!.add(b);
  };
  for (const [a, b] of partnerOf) {
    addMate(a, b);
    addMate(b, a);
  }
  for (const [a, b] of siblingEdges) {
    addMate(a, b);
    addMate(b, a);
  }
  // Order a row so each same-row cluster (a couple plus their siblings) is contiguous and laid
  // out as a PATH — the linking person (who has both a spouse and a sibling) ends up in the
  // MIDDLE, so both their marriage line and their sibling line meet an adjacent card instead of
  // jumping across the row through someone else's node.
  const pullPartnersAdjacent = (list: string[]) => {
    const inList = new Set(list);
    const placed = new Set<string>();
    const res: string[] = [];
    for (const seed of list) {
      if (placed.has(seed)) continue;
      // Gather the connected cluster within this row (BFS over partner + sibling edges).
      const comp: string[] = [];
      const inComp = new Set<string>([seed]);
      const stack = [seed];
      while (stack.length) {
        const id = stack.pop()!;
        comp.push(id);
        for (const m of mate.get(id) ?? []) {
          if (inList.has(m) && !inComp.has(m)) {
            inComp.add(m);
            stack.push(m);
          }
        }
      }
      // Walk the cluster as a path from a leaf so internal (higher-degree) people sit between
      // their neighbours rather than at an end.
      const degIn = (id: string) => [...(mate.get(id) ?? [])].filter((m) => inComp.has(m)).length;
      const start = comp.find((id) => degIn(id) === 1) ?? comp[0];
      const seen = new Set<string>();
      const ordered: string[] = [];
      const dfs = (id: string) => {
        seen.add(id);
        ordered.push(id);
        for (const m of mate.get(id) ?? []) if (inComp.has(m) && !seen.has(m)) dfs(m);
      };
      dfs(start);
      for (const id of comp) if (!seen.has(id)) ordered.push(id); // any cyclic leftovers
      for (const id of ordered) {
        res.push(id);
        placed.add(id);
      }
    }
    return res;
  };
  const reorder = (gi: number, nbrGi: number, neighborsOf: (id: string) => string[]) => {
    if (nbrGi < 0 || nbrGi >= order.length) return;
    const row = order[gi];
    const base = new Map<string, number>();
    const anchored = new Set<string>(); // got a base from real neighbours, not their own index
    row.forEach((id, i) => {
      const ks = neighborsOf(id)
        .map((nid) => indexIn(nbrGi, nid))
        .filter((k) => k >= 0);
      if (ks.length) anchored.add(id);
      base.set(id, ks.length ? avg(ks) : i);
    });
    // Couples share one key so they sort (and stay) together: the average of both bases, or,
    // when only one partner has neighbours in view, that partner's base. An in-law's own row
    // index is arbitrary, and averaging it in dragged a joint child past a single-parent
    // half-sibling, so a couple's stem crossed the other parent's bus.
    const key = new Map<string, number>();
    for (const id of row) {
      const p = partnerOf.get(id);
      if (!p || !row.includes(p)) key.set(id, base.get(id)!);
      else if (anchored.has(id) === anchored.has(p)) key.set(id, (base.get(id)! + base.get(p)!) / 2);
      else key.set(id, base.get(anchored.has(id) ? id : p)!);
    }
    const sorted = [...row].sort(
      (a, b) => key.get(a)! - key.get(b)! || indexIn(gi, a) - indexIn(gi, b),
    );
    order[gi] = pullPartnersAdjacent(sorted);
  };
  for (let iter = 0; iter < 8; iter++) {
    for (let gi = 1; gi < order.length; gi++) {
      reorder(gi, gi - 1, (id) => parentsOf.get(id) ?? []); // parents are the row above
    }
    for (let gi = order.length - 2; gi >= 0; gi--) {
      reorder(gi, gi + 1, (id) => childrenOf.get(id) ?? []); // children are the row below
    }
  }
  const rows = order;

  // Barycentre coordinate assignment: start contiguous, then repeatedly pull each
  // node toward the centre of its parents (down) and its children (up), keeping
  // row order + a minimum gap. This makes parents sit over their children and the
  // whole tree balance around the middle — instead of each row floating on its own.
  const x = new Map<string, number>();
  rows.forEach((row) => row.forEach((id, i) => x.set(id, i * COL_W)));
  const place = (row: string[], desired: Map<string, number>) => {
    if (!row.length) return;
    const xs: number[] = [];
    for (let i = 0; i < row.length; i++) {
      let want = desired.get(row[i]) ?? x.get(row[i])!;
      if (i > 0) want = Math.max(want, xs[i - 1] + COL_W);
      // Keep couples tight: a partner immediately following its mate snaps adjacent, so the
      // marriage line stays a short connector instead of stretching when one partner is pulled
      // toward their parents and the other toward their children.
      if (i > 0 && partnerOf.get(row[i]) === row[i - 1]) want = xs[i - 1] + COL_W;
      xs[i] = want;
    }
    // Re-centre the laid-out block on the mean target so it stays balanced.
    const shift = avg(row.map((id) => desired.get(id) ?? x.get(id)!)) - avg(xs);
    row.forEach((id, i) => x.set(id, xs[i] + shift));
  };
  // A node with no parents/children in view (e.g. a sibling or in-law with no tracked
  // parent) is pulled toward the centre of its same-row mates (siblings + partner) so it sits
  // beside its family instead of drifting to the row's edge with a long connector.
  const mateDesired = (row: string[], desired: Map<string, number>) => {
    for (const id of row) {
      if (desired.has(id)) continue;
      const ms = [...(mate.get(id) ?? [])].filter((m) => x.has(m));
      if (ms.length) desired.set(id, avg(ms.map((m) => x.get(m)!)));
    }
  };
  for (let iter = 0; iter < 8; iter++) {
    for (let r = 1; r < rows.length; r++) {
      const desired = new Map<string, number>();
      for (const id of rows[r]) {
        const ps = (parentsOf.get(id) ?? []).filter((p) => x.has(p));
        if (ps.length) desired.set(id, avg(ps.map((p) => x.get(p)!)));
      }
      mateDesired(rows[r], desired);
      place(rows[r], desired);
    }
    for (let r = rows.length - 2; r >= 0; r--) {
      const desired = new Map<string, number>();
      for (const id of rows[r]) {
        const ch = childrenOf.get(id) ?? [];
        if (ch.length) desired.set(id, avg(ch.map((c) => x.get(c)!)));
      }
      mateDesired(rows[r], desired);
      place(rows[r], desired);
    }
  }

  const allX = [...x.values()];
  const minX = allX.length ? Math.min(...allX) : 0;
  for (const [id, v] of x) x.set(id, v - minX + PAD);
  const width = (allX.length ? Math.max(...[...x.values()]) : PAD) + NODE_W + PAD;
  const height = gens.length * ROW_H - (ROW_H - NODE_H) + PAD * 2;

  const pos = new Map<string, Positioned>();
  const nodes: Positioned[] = [];
  gens.forEach((_g, rowIdx) => {
    for (const id of rows[rowIdx]) {
      const p = { node: byId.get(id)!, x: x.get(id)!, y: PAD + rowIdx * ROW_H };
      pos.set(id, p);
      nodes.push(p);
    }
  });

  const cx = (id: string) => pos.get(id)!.x + NODE_W / 2;
  const top = (id: string) => pos.get(id)!.y;
  const bottom = (id: string) => pos.get(id)!.y + NODE_H;
  const cy = (id: string) => pos.get(id)!.y + NODE_H / 2;

  // Group children by their exact set of parents → one bracket per family.
  const families = new Map<string, { parents: string[]; children: string[] }>();
  for (const [child, parents] of parentsOf) {
    const present = parents.filter((p) => pos.has(p));
    if (!present.length || !pos.has(child)) continue;
    const key = [...present].sort().join("|");
    const fam = families.get(key) ?? { parents: present, children: [] };
    fam.children.push(child);
    families.set(key, fam);
  }

  const connectors: FamilyConnector[] = [];
  const singleParentTop = new Map<FamilyConnector, number>(); // bracket → its parent's card top
  for (const { parents, children } of families.values()) {
    // Anchor on the child's RECORDED parents only — a parent's partner who is not a
    // recorded parent must not join the bracket (blended families, half-siblings).
    const anchorIds = new Set(parents);
    const anchorXs = [...anchorIds].map(cx);
    const anchorX = (Math.min(...anchorXs) + Math.max(...anchorXs)) / 2;
    const parentBottom = Math.max(...[...anchorIds].map(bottom));
    const childTop = Math.min(...children.map(top));
    const busY = (parentBottom + childTop) / 2;
    const childXs = children.map(cx);
    // A couple's stem drops from the marriage line (the parents' centre height), in the gap
    // between their cards. A single parent's stem runs down that parent's own centre line, so it
    // starts below the parent (the card's bottom edge plus `stemGap`): from the centre it showed
    // through a translucent cross-unit card, and on the pedigree it struck through the name.
    const stemTopY =
      anchorIds.size > 1 ? Math.min(...[...anchorIds].map(cy)) : parentBottom + stemGap;
    const connector: FamilyConnector = {
      stemX: anchorX,
      stemTopY,
      busY,
      busX1: Math.min(anchorX, ...childXs),
      busX2: Math.max(anchorX, ...childXs),
      children: children.map((ch) => ({ x: cx(ch), y: top(ch) })),
    };
    connectors.push(connector);
    if (anchorIds.size === 1) singleParentTop.set(connector, top(parents[0]));
  }

  // Brackets between the same two rows share one bus height, so two whose buses overlap would
  // draw as ONE line and a child would read as the other bracket's (a single-parent child beside
  // the couple's joint children). Each run of overlapping buses gets its own lanes, centred on
  // that height; a bus that overlaps nothing keeps it. Stem and drops follow their bracket's
  // lane because they are drawn to `busY`.
  const LANE_GAP = 8;
  const MAX_LANE_SPREAD = ROW_H - NODE_H - 24; // every lane stays ≥ 12px clear of both rows
  const byBusY = new Map<number, FamilyConnector[]>();
  for (const c of connectors) byBusY.set(c.busY, [...(byBusY.get(c.busY) ?? []), c]);
  for (const row of byBusY.values()) {
    row.sort((a, b) => a.busX1 - b.busX1);
    for (let i = 0; i < row.length; ) {
      let end = row[i].busX2;
      let j = i + 1;
      while (j < row.length && row[j].busX1 <= end) end = Math.max(end, row[j++].busX2);
      const run = row.slice(i, j);
      // Greedy interval colouring: the first lane whose last bus ends before this one starts.
      const laneEnds: number[] = [];
      const lanes = run.map((c) => {
        const free = laneEnds.findIndex((e) => e < c.busX1);
        if (free >= 0) {
          laneEnds[free] = c.busX2;
          return free;
        }
        return laneEnds.push(c.busX2) - 1;
      });
      const n = laneEnds.length;
      // Which lane goes on top decides whether a stem or drop crosses another bracket's bus, and
      // with no junction marks a crossing reads as a connection. Greedy order suits only one
      // orientation (mirror the family and it crosses), so keep whichever of it and its mirror
      // crosses less; a tie keeps the greedy order.
      const crossings = (ls: number[]) => {
        let k = 0;
        run.forEach((c, a) =>
          run.forEach((d, b) => {
            const inside = (x: number) => x >= d.busX1 && x <= d.busX2;
            if (ls[b] < ls[a] && inside(c.stemX)) k++; // c's stem passes d's higher lane
            if (ls[b] > ls[a]) k += c.children.filter((ch) => inside(ch.x)).length; // c's drops
          }),
        );
        return k;
      };
      const mirrored = lanes.map((l) => n - 1 - l);
      const chosen = crossings(mirrored) < crossings(lanes) ? mirrored : lanes;
      const step = n > 1 ? Math.min(LANE_GAP, MAX_LANE_SPREAD / (n - 1)) : 0;
      run.forEach((c, k) => (c.busY += (chosen[k] - (n - 1) / 2) * step));
      i = j;
    }
  }
  // A single parent's stem starts below the card, so when the child's row is not below the
  // parent's (a shared row — people with no path to the root all sit in the unconnected row — or
  // first-visit generations putting the child a row above) the bus is at or above that start and
  // the stem would climb back through the card and, on the pedigree, the name and birth year. Stop
  // it at the bus, or, when the bus is above the card, run it up from the card's top edge. A
  // couple's stem already starts at the marriage line between their cards, so it is left alone.
  for (const [c, parentTop] of singleParentTop) {
    c.stemTopY = c.busY <= parentTop ? parentTop : Math.min(c.stemTopY, c.busY);
  }

  // Marriage lines between partners (dedup); the couple's JOINT children hang from their
  // midpoint (a single-parent child drops from that parent). Drawn from the left card's right
  // edge to the right card's left edge so it's just the connector in the gap — never a long
  // segment running under the cards.
  const marriageLines: Layout["marriageLines"] = [];
  const seenCouple = new Set<string>();
  for (const [a, b] of partnerOf) {
    if (!pos.has(a) || !pos.has(b)) continue;
    const key = [a, b].sort().join("|");
    if (seenCouple.has(key)) continue;
    seenCouple.add(key);
    const [l, r] = pos.get(a)!.x <= pos.get(b)!.x ? [a, b] : [b, a];
    marriageLines.push({
      x1: pos.get(l)!.x + NODE_W,
      y1: cy(l),
      x2: pos.get(r)!.x,
      y2: cy(r),
    });
  }

  // Sibling links only where siblings DON'T already share a parent bracket.
  const siblingLines: Layout["siblingLines"] = [];
  for (const [a, b] of siblingEdges) {
    if (!pos.has(a) || !pos.has(b)) continue;
    const pa = new Set(parentsOf.get(a) ?? []);
    const shares = (parentsOf.get(b) ?? []).some((p) => pa.has(p));
    if (shares) continue;
    siblingLines.push({ x1: cx(a), y1: cy(a), x2: cx(b), y2: cy(b) });
  }

  return { width, height, nodes, connectors, marriageLines, siblingLines };
}

/** Trailing "· <year>" (or "· dec." for the deceased) appended to a tree node's relation line. */
function lifeSuffix(node: { isDeceased: boolean; birthYear: number | null }): string {
  if (node.isDeceased) return " · dec.";
  return node.birthYear != null ? ` · ${node.birthYear}` : "";
}

/** Where a node's card links. The app's person page is `/people/:memberId`; a reuser whose
 *  person route differs (the offline archive viewer) passes its own. */
export type PersonHref = (memberId: string) => string;

const APP_PERSON_HREF: PersonHref = (memberId) => `/people/${memberId}`;

function NodeCard({
  familyId,
  node,
  personHref,
}: {
  familyId: string;
  node: GraphNode;
  personHref: PersonHref;
}) {
  const isRoot = node.isRoot;
  const inner = (
    <>
      {node.ownMemberId ? (
        <MemberAvatar
          familyId={familyId}
          memberId={node.ownMemberId}
          name={node.display_name}
          hasPhoto={node.hasPhoto}
          className={cn(
            "size-9 text-xs",
            isRoot && !node.hasPhoto && "bg-primary text-primary-foreground",
          )}
          decorative
        />
      ) : (
        // A relative who lives only in another unit — no photo we can fetch here.
        <GeneratedAvatar name={node.display_name} className="size-9 text-xs" decorative />
      )}
      <div className="min-w-0">
        <p className="truncate text-sm font-medium leading-tight">
          {node.display_name}
          {node.isDeceased && <span className="ml-1 text-muted-foreground">†</span>}
        </p>
        <p className="flex items-center gap-1 truncate text-xs text-muted-foreground">
          <span className="truncate">
            {isRoot ? "You" : (node.relation ?? node.relationshipLabel ?? degreeLabel(node.degree))}
            {lifeSuffix(node)}
          </span>
          {node.badge && (
            <Badge variant="secondary" className="shrink-0">
              {node.badge}
            </Badge>
          )}
        </p>
      </div>
    </>
  );
  const className =
    "flex size-full items-center gap-2.5 rounded-lg border px-3 shadow-sm transition-colors " +
    // The base-layer :focus-visible ring loses to the root card's ring-1 utility, so the
    // card restates it as focus-visible utilities (which win over the plain ring-1).
    "focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background " +
    (isRoot ? "border-primary/60 ring-1 ring-primary/30 " : "") +
    (node.ownMemberId
      ? "bg-card hover:border-primary/50 hover:bg-accent"
      : // cross-unit person with no page in this unit: tinted, not a link
        "border-dashed border-primary/40 bg-primary/5");
  // Only people who exist in the viewing unit have a person page to link to.
  return node.ownMemberId ? (
    <Link to={personHref(node.ownMemberId)} className={className}>
      {inner}
    </Link>
  ) : (
    <div className={className}>{inner}</div>
  );
}

export function FamilyTreeGraph({
  familyId,
  data,
  personHref = APP_PERSON_HREF,
}: {
  familyId: string;
  data: GraphData;
  personHref?: PersonHref;
}) {
  const [zoom, setZoom] = useState(1);
  const layout = useMemo(() => buildLayout(data), [data]);
  const scrollRef = useRef<HTMLDivElement>(null);
  // Mouse drag-to-pan: translate scrollLeft/Top while the pointer is down. Touch is left to
  // native scroll (pinch/momentum). `justDragged` suppresses the click that ends a drag so a
  // pan never navigates into a node; a clean click (no movement) still opens the person.
  const dragRef = useRef<{ x: number; y: number; left: number; top: number; moved: boolean } | null>(null);
  const justDragged = useRef(false);
  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.pointerType !== "mouse" || e.button !== 0) return;
    const el = scrollRef.current;
    if (!el) return;
    dragRef.current = { x: e.clientX, y: e.clientY, left: el.scrollLeft, top: el.scrollTop, moved: false };
  };
  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current;
    const el = scrollRef.current;
    if (!d || !el) return;
    const dx = e.clientX - d.x;
    const dy = e.clientY - d.y;
    if (!d.moved && Math.hypot(dx, dy) > 4) {
      d.moved = true;
      el.setPointerCapture(e.pointerId);
      el.classList.add("cursor-grabbing", "select-none");
    }
    if (d.moved) {
      el.scrollLeft = d.left - dx;
      el.scrollTop = d.top - dy;
    }
  };
  const endDrag = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current;
    const el = scrollRef.current;
    if (d?.moved) justDragged.current = true;
    el?.classList.remove("cursor-grabbing", "select-none");
    if (el?.hasPointerCapture?.(e.pointerId)) el.releasePointerCapture(e.pointerId);
    dragRef.current = null;
  };
  const onClickCapture = (e: React.MouseEvent<HTMLDivElement>) => {
    if (justDragged.current) {
      e.preventDefault();
      e.stopPropagation();
      justDragged.current = false;
    }
  };

  // Open the view centred on the current user (the root node), so a large tree starts
  // focused on "you" rather than the top-left corner. Runs before paint to avoid a jump.
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const root = layout.nodes.find((n) => n.node.isRoot) ?? layout.nodes[0];
    if (!root) return;
    const PAD_PX = 8; // the scroll container's p-2
    el.scrollLeft = Math.max(0, PAD_PX + (root.x + NODE_W / 2) * zoom - el.clientWidth / 2);
    el.scrollTop = Math.max(0, PAD_PX + (root.y + NODE_H / 2) * zoom - el.clientHeight / 2);
    // Re-centre only when the tree itself changes (not on zoom), so zooming stays put.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [layout]);

  if (data.nodes.length <= 1) {
    return (
      <EmptyState
        icon={<CircleHelp />}
        title="Your tree is just getting started"
        description="Add relatives and connect them with relationships to see the family tree."
      />
    );
  }

  return (
    <div className="relative rounded-lg">
      <div className="absolute right-3 top-3 z-10 flex items-center gap-1 rounded-md border bg-card/90 p-1 shadow-sm backdrop-blur">
        <Button variant="ghost" size="icon" className="size-8" aria-label="Zoom out" onClick={() => setZoom((z) => Math.max(0.5, +(z - 0.1).toFixed(2)))}>
          <Minus />
        </Button>
        <Button variant="ghost" size="icon" className="size-8" aria-label="Reset zoom" onClick={() => setZoom(1)}>
          <Maximize2 />
        </Button>
        <Button variant="ghost" size="icon" className="size-8" aria-label="Zoom in" onClick={() => setZoom((z) => Math.min(1.6, +(z + 0.1).toFixed(2)))}>
          <Plus />
        </Button>
      </div>

      <div
        ref={scrollRef}
        className="cursor-grab overflow-auto p-2 pt-14 sm:pt-2"
        style={{ maxHeight: "70vh" }}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onClickCapture={onClickCapture}
      >
        {/* Spacer drives scrollbars at the current zoom. `mx-auto` centres the tree in
            the canvas when it's narrower than the viewport; when wider, the auto margins
            collapse to 0 so it stays left-aligned and scrollable. */}
        <div className="mx-auto" style={{ width: layout.width * zoom, height: layout.height * zoom }}>
          <div
            className="relative"
            style={{ width: layout.width, height: layout.height, transform: `scale(${zoom})`, transformOrigin: "top left" }}
          >
            <svg
              width={layout.width}
              height={layout.height}
              className="absolute inset-0"
              role="img"
              aria-label="Family tree diagram"
            >
              <defs>
                {/* Arrowhead for parent → child drops (points into the child). */}
                <marker
                  id="tree-arrow"
                  viewBox="0 0 8 8"
                  refX="4"
                  refY="4"
                  markerWidth="5"
                  markerHeight="5"
                  orient="auto"
                >
                  <path d="M1,1 L7,4 L1,7 Z" fill="hsl(var(--muted-foreground))" />
                </marker>
              </defs>
              {/* Marriage lines between partners (joint children descend from the midpoint). */}
              {layout.marriageLines.map((l, i) => (
                <line
                  key={`m${i}`}
                  x1={l.x1}
                  y1={l.y1}
                  x2={l.x2}
                  y2={l.y2}
                  stroke="hsl(var(--primary))"
                  strokeWidth={2}
                  opacity={0.7}
                />
              ))}
              {/* Sibling links only where there's no shared-parent bracket. */}
              {layout.siblingLines.map((l, i) => (
                <line
                  key={`s${i}`}
                  x1={l.x1}
                  y1={l.y1}
                  x2={l.x2}
                  y2={l.y2}
                  stroke="hsl(var(--muted-foreground))"
                  strokeWidth={1.5}
                  strokeDasharray="4 4"
                  opacity={0.6}
                />
              ))}
              {/* Parent → children brackets: a stem from the recorded parent(s) — the couple's
                  midpoint for joint children, the one parent otherwise — a sibling bus, drops.
                  Three orthogonal segments give the classic right-angled look. */}
              {layout.connectors.map((c, i) => (
                <g
                  key={`c${i}`}
                  fill="none"
                  stroke="hsl(var(--muted-foreground))"
                  strokeWidth={1.75}
                  strokeLinecap="round"
                  opacity={0.9}
                >
                  <path d={`M${c.stemX},${c.stemTopY} L${c.stemX},${c.busY}`} />
                  <path d={`M${c.busX1},${c.busY} L${c.busX2},${c.busY}`} />
                  {c.children.map((ch, j) => (
                    // The drop ends a few px above the card so the arrowhead sits clear of it.
                    <path key={j} d={`M${ch.x},${c.busY} L${ch.x},${ch.y - 4}`} markerEnd="url(#tree-arrow)" />
                  ))}
                </g>
              ))}
            </svg>
            {layout.nodes.map(({ node, x, y }) => (
              <div key={node.id} className="absolute" style={{ left: x, top: y, width: NODE_W, height: NODE_H }}>
                <NodeCard familyId={familyId} node={node} personHref={personHref} />
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* The legend names only the line kinds this tree actually draws. */}
      {(layout.connectors.length > 0 || layout.marriageLines.length > 0 || layout.siblingLines.length > 0) && (
        <div className="flex items-center gap-4 border-t px-3 py-2 text-xs text-muted-foreground">
          {layout.connectors.length > 0 && (
            <span className="flex items-center gap-1.5">
              <span
                className="inline-block h-0.5 w-5"
                style={{ background: "hsl(var(--muted-foreground))" }}
              />{" "}
              Parent → child
            </span>
          )}
          {layout.marriageLines.length > 0 && (
            <span className="flex items-center gap-1.5">
              <span className="inline-block h-0.5 w-5" style={{ background: "hsl(var(--primary))" }} /> Partners
            </span>
          )}
          {layout.siblingLines.length > 0 && (
            <span className="flex items-center gap-1.5">
              <span className="inline-block h-0 w-5 border-t-2 border-dashed" style={{ borderColor: "hsl(var(--muted-foreground))" }} /> Sibling
            </span>
          )}
        </div>
      )}
    </div>
  );
}
