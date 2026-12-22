import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import type { TreeNode, TreeResponse } from "@/lib/types";
import { FamilyTree } from "./FamilyTree";

// The audit's blended family, as GET /tree returns it rooted at Jamie: Nora is Jamie's mother
// and Robin Jamie's child (blood); Alex is Jamie's partner, Taylor is Alex's child only (no
// kinship label — just the free-text "Child of Alex Vale") and Iris is Alex's late mother (all
// reached by recorded edges but no blood degree); Casey has no relationships recorded at all.
function node(
  id: string,
  display_name: string,
  degree: number | null,
  generation: number | null,
  extra: Partial<TreeNode> = {},
): TreeNode {
  return {
    id,
    display_name,
    relationship_label: null,
    sex: null,
    birth_year: null,
    birth_date: null,
    is_deceased: false,
    deceased_on: null,
    deceased_on_approximate: false,
    blood_type: null,
    is_self: false,
    user_id: null,
    has_photo: false,
    linked_unit_name: null,
    degree,
    generation,
    relation: null,
    ...extra,
  };
}

const tree: TreeResponse = {
  root_member_id: "jamie",
  nodes: [
    node("jamie", "Jamie Rivera", 0, 0, { is_self: true }),
    node("nora", "Nora Rivera", 1, -1, { relation: "Mother" }),
    node("robin", "Robin Rivera", 1, 1, { relation: "Son" }),
    node("alex", "Alex Vale", null, 0, { relation: "Partner" }),
    node("taylor", "Taylor Vale", null, 1, { relationship_label: "Child of Alex Vale" }),
    node("iris", "Iris Vale", null, -1, { relation: "Mother-in-law", is_deceased: true }),
    node("casey", "Casey Morgan", null, null),
  ],
  edges: [],
};

function renderTree(t: TreeResponse = tree) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <FamilyTree familyId="family-1" tree={t} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("FamilyTree list", () => {
  it("every person in the List opens their profile", () => {
    renderTree();
    expect(screen.getAllByRole("link")).toHaveLength(7);
    // Anchored: Taylor's chip also mentions "Child of Alex Vale".
    expect(screen.getByRole("link", { name: /^Alex Vale/ }).getAttribute("href")).toBe("/people/alex");
    expect(screen.getByRole("link", { name: /^Jamie Rivera/ }).getAttribute("href")).toBe(
      "/people/jamie",
    );
  });

  it("a link reads the person's name once: the avatar beside it is decorative", () => {
    renderTree();
    expect(screen.getByRole("link", { name: "Alex Vale Partner" })).toBeTruthy();
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("partners, in-laws and a partner's child with recorded edges are 'Other family', not 'Not yet connected'", () => {
    renderTree();
    const family = screen.getByRole("region", { name: "Other family" });
    for (const name of [/^Alex Vale/, /^Taylor Vale/, /^Iris Vale/]) {
      expect(within(family).getByRole("link", { name })).toBeTruthy();
    }
    expect(within(family).getAllByRole("link")).toHaveLength(3);

    const unlinked = screen.getByRole("region", { name: "Not yet connected" });
    const links = within(unlinked).getAllByRole("link");
    expect(links).toHaveLength(1);
    expect(links[0].textContent).toContain("Casey Morgan");
  });

  it("each non-blood group explains itself with its note", () => {
    renderTree();
    expect(
      within(screen.getByRole("region", { name: "Other family" })).getByText(
        /^In your tree, but not counted as blood relatives — so their conditions don['’]t change your hereditary picture\.$/,
      ),
    ).toBeTruthy();
    expect(
      within(screen.getByRole("region", { name: "Not yet connected" })).getByText(
        /^Not linked to you in the tree yet\. Open their profile to add how they['’]re related\.$/,
      ),
    ).toBeTruthy();
  });

  it("blood relatives are grouped by degree, nearest first, before the other groups", () => {
    // A grandparent listed BEFORE the 1st-degree relatives must still come after them.
    renderTree({
      ...tree,
      nodes: [node("gran", "Gran Rivera", 2, -2, { relation: "Grandmother" }), ...tree.nodes],
    });
    const headings = screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent);
    expect(headings).toEqual(["You", "1st degree", "2nd degree", "Other family", "Not yet connected"]);
  });

  it("an unlinked person's link lands on Relationships", () => {
    renderTree();
    expect(screen.getByRole("link", { name: /Casey Morgan/ }).getAttribute("href")).toBe(
      "/people/casey#relationships",
    );
  });

  it("each person link shows a keyboard focus ring", () => {
    renderTree();
    for (const link of screen.getAllByRole("link")) {
      expect(link.className).toContain("focus-visible:ring-2");
    }
  });

  // each link is a grid item, and a grid item's default min-width:auto lets a long name
  // (e.g. "Florence Fresh-Longname-Parent") size the column past a 320px screen instead of
  // truncating. min-w-0 lets the column stay the screen's width. jsdom has no layout, so this
  // checks the class.
  it("each person link can shrink below its content so a long name truncates on a phone", () => {
    renderTree({
      ...tree,
      nodes: [...tree.nodes, node("florence", "Florence Fresh-Longname-Parent", 1, -1)],
    });
    const links = screen.getAllByRole("link");
    expect(links).toHaveLength(8);
    for (const link of links) {
      expect(link.className.split(/\s+/)).toContain("min-w-0");
    }
  });
});
