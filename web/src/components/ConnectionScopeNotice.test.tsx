import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { ConnectionScopeNotice, connectionScopeText } from "./ConnectionScopeNotice";

afterEach(cleanup);

// The frozen consent copy. It must match what the server
// actually does: the roster is owner/admin-only (links.py list_candidate_members) and the
// connected tree trims transitive households to close blood relatives IN BOTH DIRECTIONS
// (family_tree.py visible_logical_ids) — so the text is asserted verbatim.
const CONNECT =
  "Connecting shares no health records. Once the request is accepted, owners and admins in " +
  "each family can see the other family's list of people — names, sex, birth year, whether " +
  "they have died, and who holds the account — so relatives can be matched. Either family " +
  "can disconnect later, but what has already been seen can't be taken back.";

const link = (x: string) =>
  `While your families are linked, your family tree shows everyone in ${x} — names, sex, ` +
  `birth year, whether they've died and how they're related — and everyone with access to ` +
  `${x} sees everyone in yours. From families linked only through them, you see just the ` +
  `close blood relatives of people in your family, and families that ${x} is linked with, ` +
  `now or later, see the people in yours who are their close blood relatives. After linking, ` +
  `a hereditary condition recorded for someone can be shared automatically with a linked ` +
  `family that holds their parent, child or sibling, if the recording family's sharing ` +
  `settings allow it (they do by default). Records marked private are never shared.`;

describe("connectionScopeText", () => {
  it("connect: states the roster exposure exactly", () => {
    expect(connectionScopeText("connect")).toBe(CONNECT);
  });

  it("link: names the other family in every place and states both transitive directions", () => {
    const text = connectionScopeText("link", "Smith family");
    expect(text).toBe(link("Smith family"));
    expect(text).toContain("everyone in Smith family");
    expect(text).toContain("you see just the close blood relatives of people in your family");
    expect(text).toContain(
      "families that Smith family is linked with, now or later, see the people in yours who " +
        "are their close blood relatives",
    );
  });

  it("link: falls back to 'their family' when the name is unknown", () => {
    expect(connectionScopeText("link")).toBe(link("their family"));
    expect(connectionScopeText("link", null)).toContain("everyone in their family");
  });
});

describe("ConnectionScopeNotice", () => {
  it("renders the disclosure as a passive note", () => {
    render(<ConnectionScopeNotice stage="link" otherFamilyName="Smith family" />);
    expect(screen.getByRole("note").textContent).toBe(link("Smith family"));
  });
});
