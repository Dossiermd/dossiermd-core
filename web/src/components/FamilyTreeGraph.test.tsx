import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { buildLayout, FamilyTreeGraph, type Layout, NODE_H, NODE_W } from "@/components/FamilyTreeGraph";
import type { GraphData, GraphEdge, GraphNode } from "@/lib/treeGraph";
import type { TreeResponse } from "@/lib/types";
import { PedigreePage } from "@/pages/PedigreePage";

// The audit's blended family, on the graph's own shape: Jamie (root) and Alex are partners;
// who each child descends from is only what the PARENT edges record.
function person(id: string, generation: number, degree: number | null): GraphNode {
  return {
    id,
    display_name: id,
    generation,
    degree,
    relation: null,
    relationshipLabel: null,
    birthYear: null,
    sex: null,
    isDeceased: false,
    isRoot: id === "jamie",
    ownMemberId: id,
    hasPhoto: false,
    badge: null,
  };
}
const parent = (from: string, to: string): GraphEdge => ({ from, to, relation_type: "parent" });
const partnerEdge = (a: string, b: string): GraphEdge => ({ from: a, to: b, relation_type: "partner" });
const couple = partnerEdge("jamie", "alex");

/** `alexFirst` lists Alex before Jamie, which flips which partner the layout puts on the left. */
function graph(children: GraphNode[], edges: GraphEdge[], alexFirst = false): GraphData {
  const partners = [person("jamie", 0, 0), person("alex", 0, null)];
  return {
    rootId: "jamie",
    nodes: [...(alexFirst ? partners.reverse() : partners), ...children],
    edges: [couple, ...edges],
  };
}

const cx = (layout: Layout, id: string) => {
  const p = layout.nodes.find((n) => n.node.id === id);
  if (!p) throw new Error(`${id} was not laid out`);
  return p.x + NODE_W / 2;
};
/** The parent→children bracket that drops into `id`. */
const connectorOf = (layout: Layout, id: string) => {
  const p = layout.nodes.find((n) => n.node.id === id)!;
  const c = layout.connectors.find((k) =>
    k.children.some((ch) => ch.x === p.x + NODE_W / 2 && ch.y === p.y),
  );
  if (!c) throw new Error(`no bracket drops into ${id}`);
  return c;
};
const midpoint = (layout: Layout) => (cx(layout, "jamie") + cx(layout, "alex")) / 2;
const y = (layout: Layout, id: string) => layout.nodes.find((n) => n.node.id === id)!.y;
type Bracket = Layout["connectors"][number];

/** Every place a stem or drop runs through ANOTHER bracket's bus. Buses and drops are plain
 *  lines with no junction marks, so such a crossing looks exactly like a connection: a child
 *  would read as hanging from the other family's line. A stem runs down from the parents to its
 *  own lane (so it passes every higher lane); a drop runs down from its lane to the child. */
function busCrossings(layout: Layout) {
  const found: string[] = [];
  for (const c of layout.connectors) {
    for (const d of layout.connectors) {
      if (c === d) continue;
      const inside = (x: number) => x >= d.busX1 && x <= d.busX2;
      const bus = `bus [${d.busX1}, ${d.busX2}] at y=${d.busY}`;
      if (d.busY < c.busY && inside(c.stemX)) found.push(`stem x=${c.stemX} crosses ${bus}`);
      if (d.busY > c.busY) {
        for (const ch of c.children) if (inside(ch.x)) found.push(`drop x=${ch.x} crosses ${bus}`);
      }
    }
  }
  return found;
}

const kids = (...ids: [string, number | null][]) => ids.map(([id, degree]) => person(id, 1, degree));
const parentsOf = (child: string, ...ps: string[]) => ps.map((p) => parent(p, child));
// Robin: Jamie only; Sam + Sky: both; Taylor + Tove: Alex only. Robin's bus and the couple's
// joint bus overlap in x; on one shared height they drew as ONE line with two stems, so Robin
// read as the couple's child again (residual B2).
const blendedFive = {
  children: kids(["robin", 1], ["sam", 1], ["sky", 1], ["taylor", null], ["tove", null]),
  edges: [
    ...parentsOf("robin", "jamie"),
    ...parentsOf("sam", "jamie", "alex"),
    ...parentsOf("sky", "jamie", "alex"),
    ...parentsOf("taylor", "alex"),
    ...parentsOf("tove", "alex"),
  ],
};
// Robin + Rowan: Jamie only; Sam + Sky: both; Taylor: Alex only.
const blendedTwoOneSide = {
  children: kids(["robin", 1], ["rowan", 1], ["sam", 1], ["sky", 1], ["taylor", null]),
  edges: [
    ...parentsOf("robin", "jamie"),
    ...parentsOf("rowan", "jamie"),
    ...parentsOf("sam", "jamie", "alex"),
    ...parentsOf("sky", "jamie", "alex"),
    ...parentsOf("taylor", "alex"),
  ],
};

describe("buildLayout brackets follow the recorded parents", () => {
  it("a child recorded under ONE parent drops from that parent, not the couple", () => {
    const layout = buildLayout(
      graph(
        [person("robin", 1, 1), person("taylor", 1, null)],
        [parent("jamie", "robin"), parent("alex", "taylor")],
      ),
    );
    expect(connectorOf(layout, "robin").stemX).toBe(cx(layout, "jamie"));
    expect(connectorOf(layout, "taylor").stemX).toBe(cx(layout, "alex"));
  });

  it("half-siblings get separate brackets that never share a bus", () => {
    // Robin: Jamie only; Sam: both; Taylor: Alex only.
    const layout = buildLayout(
      graph(
        [person("robin", 1, 1), person("sam", 1, 1), person("taylor", 1, null)],
        [
          parent("jamie", "robin"),
          parent("jamie", "sam"),
          parent("alex", "sam"),
          parent("alex", "taylor"),
        ],
      ),
    );
    const brackets = ["robin", "sam", "taylor"].map((id) => connectorOf(layout, id));
    expect(new Set(brackets.map((c) => c.stemX)).size).toBe(3);
    for (let i = 0; i < brackets.length; i++) {
      for (let j = i + 1; j < brackets.length; j++) {
        const [a, b] = [brackets[i], brackets[j]];
        expect(a.busX2 < b.busX1 || b.busX2 < a.busX1).toBe(true);
      }
    }
  });

  // The lane order must not depend on which partner happens to be laid out on the left: the
  // mirrored family (Alex listed first) once put the joint bus on top, so Jamie's stem crossed
  // it and a joint child's drop crossed Robin's bus — two crossings that read as connections.
  it.each([
    ["the five-child blended family", blendedFive, false],
    ["the same family with the partners the other way round", blendedFive, true],
    ["two single-parent children on one side", blendedTwoOneSide, false],
    ["two single-parent children on one side, partners the other way round", blendedTwoOneSide, true],
  ])(
    "brackets whose buses would overlap get separate lanes, so no child hangs from another family's line: %s",
    (_name, family, alexFirst) => {
      const layout = buildLayout(graph(family.children, family.edges, alexFirst));
      const brackets = layout.connectors;
      expect(brackets).toHaveLength(3);
      const overlaps = (a: Bracket, b: Bracket) => !(a.busX2 < b.busX1 || b.busX2 < a.busX1);
      let overlapping = 0;
      for (let i = 0; i < brackets.length; i++) {
        for (let j = i + 1; j < brackets.length; j++) {
          const [a, b] = [brackets[i], brackets[j]];
          if (!overlaps(a, b)) continue;
          overlapping++;
          expect(a.busY).not.toBe(b.busY);
        }
      }
      // The fixture really does produce overlapping buses (otherwise this test proves nothing).
      expect(overlapping).toBeGreaterThan(0);

      // Every lane stays in the gap between the rows, clear of both.
      const parentBottom = y(layout, "jamie") + NODE_H;
      const childTop = y(layout, "robin");
      for (const c of brackets) {
        expect(c.busY).toBeGreaterThan(parentBottom + 8);
        expect(c.busY).toBeLessThan(childTop - 8);
      }

      // And no stem or drop runs through another bracket's bus on the way to its own lane.
      expect(busCrossings(layout)).toEqual([]);
    },
  );

  // Creation order Jamie, Alex, Sam (both), Taylor (Alex only), Pat (Sam's partner, no parents in
  // view). Pat's sort key was just their row index, and averaging it into Sam's couple key dragged
  // Sam right of Taylor, leaving Taylor under Jamie: the couple's stem then ran through Alex's bus,
  // and with no junction marks Taylor read as the couple's child again.
  it("a child's partner in the row does not drag a joint child past a single-parent child", () => {
    const layout = buildLayout(
      graph(
        [person("sam", 1, 1), person("taylor", 1, null), person("pat", 1, null)],
        [...parentsOf("sam", "jamie", "alex"), ...parentsOf("taylor", "alex"), partnerEdge("sam", "pat")],
      ),
    );
    expect(busCrossings(layout)).toEqual([]);
  });

  it(
    "no stem or drop crosses another bracket's bus — one couple with 0–2 Jamie-only, 1–3 joint and " +
      "0–2 Alex-only children, optionally one child's partner in the child row, listed either way " +
      "round (no sibling edges, no second partner for Jamie or Alex)",
    () => {
      // Either partner listed first, and the child row in either order — each changes which side
      // of the row a bracket lands on. The in-row partner has no parents in view, and goes on the
      // first child of one kind; reversing the row also lists them before the children.
      const range = (lo: number, hi: number) => Array.from({ length: hi - lo + 1 }, (_, i) => lo + i);
      const partnerKinds = ["none", "Jamie-only", "joint", "Alex-only"] as const;
      const cases = [false, true].flatMap((alexFirst) =>
        [false, true].flatMap((reversed) =>
          range(0, 2).flatMap((a) =>
            range(1, 3).flatMap((j) =>
              range(0, 2).flatMap((t) =>
                partnerKinds.map((partnerOn) => ({ alexFirst, reversed, a, j, t, partnerOn })),
              ),
            ),
          ),
        ),
      );
      const overlapping = { none: 0, "Jamie-only": 0, joint: 0, "Alex-only": 0 };
      let laidOut = 0;
      for (const { alexFirst, reversed, a, j, t, partnerOn } of cases) {
        const ids = (prefix: string, k: number) => range(1, k).map((i) => `${prefix}${i}`);
        const [jamieOnly, joint, alexOnly] = [ids("j", a), ids("s", j), ids("a", t)];
        const partnered = { none: [], "Jamie-only": jamieOnly, joint, "Alex-only": alexOnly }[partnerOn][0];
        if (partnerOn !== "none" && !partnered) continue; // no child of that kind to partner
        laidOut++;
        const row = kids(...[...jamieOnly, ...joint, ...alexOnly].map((id): [string, number] => [id, 1]));
        if (partnered) row.push(person("pat", 1, null));
        const layout = buildLayout(
          graph(
            reversed ? row.reverse() : row,
            [
              ...jamieOnly.flatMap((id) => parentsOf(id, "jamie")),
              ...joint.flatMap((id) => parentsOf(id, "jamie", "alex")),
              ...alexOnly.flatMap((id) => parentsOf(id, "alex")),
              ...(partnered ? [partnerEdge(partnered, "pat")] : []),
            ],
            alexFirst,
          ),
        );
        const label =
          `${a} Jamie-only, ${j} joint, ${t} Alex-only, in-row partner on ` +
          `${partnered ? `the first ${partnerOn} child` : "no child"}; alexFirst=${alexFirst}, reversed=${reversed}`;
        expect(busCrossings(layout), label).toEqual([]);
        for (const c of layout.connectors) {
          for (const d of layout.connectors) {
            if (c === d || c.busX2 < d.busX1 || d.busX2 < c.busX1) continue;
            overlapping[partnerOn]++;
            expect(c.busY, label).not.toBe(d.busY);
          }
        }
      }
      // 108 layouts with no partner, 72 each with the partner on a Jamie-only or an Alex-only
      // child, and 108 with the partner on a joint child.
      expect(laidOut).toBe(360);
      // Each kind of layout really exercises the lanes (otherwise it proves nothing).
      for (const k of partnerKinds) expect(overlapping[k], k).toBeGreaterThan(0);
    },
  );

  it("guard: a bracket that overlaps nothing keeps its bus halfway between the rows", () => {
    const layout = buildLayout(
      graph(
        [person("robin", 1, 1), person("taylor", 1, null)],
        [parent("jamie", "robin"), parent("alex", "taylor")],
      ),
    );
    const halfway = (y(layout, "jamie") + NODE_H + y(layout, "robin")) / 2;
    for (const c of layout.connectors) expect(c.busY).toBe(halfway);
  });

  it("guard: a child of BOTH partners still descends from the couple's midpoint", () => {
    const layout = buildLayout(
      graph([person("sam", 1, 1)], [parent("jamie", "sam"), parent("alex", "sam")]),
    );
    expect(connectorOf(layout, "sam").stemX).toBe(midpoint(layout));
  });

  it("guard: a step-parent recorded as a parent still joins the bracket (no biological flag on graph edges)", () => {
    // Pins today's behaviour: TreeEdge/ConnectedTreeEdge carry no `biological` flag, so a
    // step-parent recorded with a parent edge is indistinguishable here and Robin is drawn
    // from the Jamie–Alex midpoint. When the contract gains the flag (tracked as an issue),
    // this expectation should change to cx(jamie).
    const layout = buildLayout(
      graph([person("robin", 1, 1)], [parent("jamie", "robin"), parent("alex", "robin")]),
    );
    expect(connectorOf(layout, "robin").stemX).toBe(midpoint(layout));
  });
});

// Robin: Jamie only; Sam: both; Taylor: Alex only. Robin's and Taylor's stems each drop from ONE
// parent, straight down that parent's own centre line.
const withSingleParentStems = () =>
  graph(
    [person("robin", 1, 1), person("sam", 1, 1), person("taylor", 1, null)],
    [...parentsOf("robin", "jamie"), ...parentsOf("sam", "jamie", "alex"), ...parentsOf("taylor", "alex")],
  );
const singleParentStems = [
  ["robin", "jamie"],
  ["taylor", "alex"],
] as const;

describe("a single parent's stem starts below the parent, never through it", () => {
  it("graph: the stem leaves the bottom of the parent's card, not its centre", () => {
    // Starting at the card's centre was hidden only behind an opaque card: a cross-unit relative's
    // translucent card (bg-primary/5) showed the stem running through their name.
    const layout = buildLayout(withSingleParentStems());
    for (const [child, parentId] of singleParentStems) {
      const stem = connectorOf(layout, child);
      expect(stem.stemX).toBe(cx(layout, parentId));
      expect(stem.stemTopY, child).toBeGreaterThanOrEqual(y(layout, parentId) + NODE_H);
      expect(stem.stemTopY, child).toBeLessThan(stem.busY); // and it still reaches its bus
    }
  });

  // Two people linked only to each other have no path to the root, so /tree gives both generation
  // null and they share the one "not yet connected" row. Their bus then sits at the parent's
  // centre, ABOVE the point under the parent where a single parent's stem starts, and the stem ran
  // back up through the parent's card, and through the name and birth year on the pedigree.
  const unconnected = (id: string): GraphNode => ({ ...person(id, 0, null), generation: null });
  it.each([
    ["one parent and child", ["casey", "cody"], [parent("casey", "cody")], 1],
    // Interleaved, so the two buses overlap and get lanes above and below the row's centre.
    [
      "two interleaved parent-child pairs",
      ["casey", "dana", "cody", "ellis"],
      [parent("casey", "cody"), parent("dana", "ellis")],
      2,
    ],
  ] as const)(
    "a parent and child in one row get no stem running back up through the parent: %s",
    (_name, ids, edges, lanes) => {
      // 0 is the graph's gap; 4 is the pedigree's STEM_GAP.
      for (const stemGap of [0, 4]) {
        const layout = buildLayout(graph(ids.map(unconnected), [...edges]), { stemGap });
        expect(y(layout, ids[0])).toBe(y(layout, ids[ids.length - 1])); // they really share a row
        expect(new Set(layout.connectors.map((c) => c.busY)).size).toBe(lanes);
        for (const c of layout.connectors) {
          expect(c.stemTopY, `stemGap=${stemGap}`).toBeLessThanOrEqual(c.busY);
        }
      }
    },
  );

  // /tree's generations come from a first-visit BFS, so one misrecorded edge (a child also
  // recorded as the parent's sibling) can put the child a row ABOVE its parents. The bracket is
  // then drawn upward; it must still join the child to the parents it records.
  const aboveChild = (id: string): GraphNode => ({ ...person(id, -1, null) });
  it("a couple whose child sits a row above still has a stem from the marriage line", () => {
    for (const stemGap of [0, 4]) {
      const layout = buildLayout(
        graph([aboveChild("kid")], [parent("jamie", "kid"), parent("alex", "kid")]),
        { stemGap },
      );
      expect(y(layout, "kid")).toBeLessThan(y(layout, "jamie"));
      expect(connectorOf(layout, "kid").stemTopY, `stemGap=${stemGap}`).toBe(
        y(layout, "jamie") + NODE_H / 2,
      );
    }
  });

  it("a single parent whose child sits a row above has a stem from the top of its card", () => {
    for (const stemGap of [0, 4]) {
      const layout = buildLayout(graph([aboveChild("kid")], [parent("alex", "kid")]), { stemGap });
      const stem = connectorOf(layout, "kid");
      expect(stem.busY).toBeLessThan(y(layout, "alex")); // the bus is above the parent's card
      expect(stem.stemTopY, `stemGap=${stemGap}`).toBe(y(layout, "alex"));
    }
  });

  it("guard: a couple's stem still drops from the marriage line between their cards", () => {
    const layout = buildLayout(withSingleParentStems());
    expect(connectorOf(layout, "sam").stemTopY).toBe(y(layout, "jamie") + NODE_H / 2);
  });

  it("pedigree: the stem starts below the parent's symbol, name and birth year", () => {
    // The printed pedigree draws hollow symbols with the name and birth year centred under them, on
    // the same x as a single parent's stem. Rendered through the real page, so the check follows
    // whatever layout options and label positions the page uses.
    const data = withSingleParentStems();
    const tree = {
      root_member_id: data.rootId,
      nodes: data.nodes.map((n) => ({
        id: n.id,
        display_name: n.display_name,
        generation: n.generation,
        degree: n.degree,
        relation: null,
        relationship_label: null,
        birth_year: 1980, // the year line is the lowest label, so draw it
        sex: n.id === "jamie" ? "male" : null,
        is_deceased: false,
        has_photo: false,
      })),
      edges: data.edges.map((e) => ({
        from_member_id: e.from,
        to_member_id: e.to,
        relation_type: e.relation_type,
      })),
    } as unknown as TreeResponse;
    // Seeded and never stale, so the page renders this tree without a network call.
    const qc = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
    qc.setQueryData(["tree", "family-1"], tree);
    qc.setQueryData(["records", "family-1"], []);
    render(
      <QueryClientProvider client={qc}>
        <ResolvedFlagFixture familyId="family-1" flags={{ family_history: true }}>
          <MemoryRouter>
            <PedigreePage />
          </MemoryRouter>
        </ResolvedFlagFixture>
      </QueryClientProvider>,
    );
    const chart = screen.getByRole("img", { name: /pedigree chart/i });
    // Each bracket is an unlabelled <g> whose first path is its stem, "M x,top L x,bus".
    const stems = [...chart.querySelectorAll(":scope > g:not([aria-label]) > path:first-child")].map((p) => {
      const [x, top, , bus] = (p.getAttribute("d")!.match(/-?[\d.]+/g) ?? []).map(Number);
      return { x, top, bus };
    });
    for (const [, parentId] of singleParentStems) {
      const symbol = chart.querySelector(`g[aria-label="${parentId}"]`)!;
      const labels = [...symbol.querySelectorAll("text")];
      expect(labels.map((t) => t.textContent)).toEqual([parentId, "b. 1980"]);
      const x = Number(labels[0].getAttribute("x"));
      // The lowest ink of a label is its baseline plus the font's descent (under 0.3 em); the
      // symbol itself sits above the labels.
      const labelBottom = Math.max(
        ...labels.map((t) => Number(t.getAttribute("y")) + 0.3 * Number(t.getAttribute("font-size"))),
      );
      const stem = stems.find((s) => s.x === x);
      expect(stem, `${parentId}'s stem`).toBeDefined();
      expect(stem!.top, parentId).toBeGreaterThan(labelBottom);
      expect(stem!.top, parentId).toBeLessThan(stem!.bus); // and it still reaches its bus
    }
  });
});

describe("FamilyTreeGraph cards", () => {
  it("the root card shows a keyboard focus ring (its ring-1 highlight must not mask it)", () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <FamilyTreeGraph
            familyId="family-1"
            data={graph([person("robin", 1, 1)], [parent("jamie", "robin")])}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const root = screen.getByRole("link", { name: /jamie/ });
    expect(root.className).toContain("ring-1");
    expect(root.className).toContain("focus-visible:ring-2");
    expect(root.className).toContain("focus-visible:ring-ring");
  });
});

describe("FamilyTreeGraph legend", () => {
  const renderGraph = (data: GraphData) =>
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <FamilyTreeGraph familyId="family-1" data={data} />
        </MemoryRouter>
      </QueryClientProvider>,
    );

  it("names only the line kinds the tree draws (no Sibling key without a sibling line)", () => {
    renderGraph(graph([person("robin", 1, 1)], [parent("jamie", "robin"), parent("alex", "robin")]));
    expect(screen.getByText(/Parent → child/)).toBeTruthy();
    expect(screen.getByText(/Partners/)).toBeTruthy();
    expect(screen.queryByText(/Sibling/)).toBeNull();
  });

  it("keeps the Sibling key when a sibling line is drawn", () => {
    renderGraph(graph([person("robin", 0, 1)], [{ from: "jamie", to: "robin", relation_type: "sibling" }]));
    expect(screen.getByText(/Sibling/)).toBeTruthy();
    expect(screen.queryByText(/Parent → child/)).toBeNull();
  });
});
