import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import fixture from "../../../tests/fixtures/connection_scope_v1.json";
import { ConnectionScopeNotice, connectionScopeText } from "./ConnectionScopeNotice";

afterEach(cleanup);

// The frozen consent copy. It must match what the server
// actually does: a family is shown another's person only once they are offered (links.py) and the
// connected tree trims transitive households to close blood relatives IN BOTH DIRECTIONS
// (family_tree.py visible_logical_ids) — so the text is asserted verbatim.
// Android ui/ConnectionScopeTest.kt and iOS ConnectionScopeTests.swift read the same fixture.
const CONNECT = fixture.connect;
const link = (x: string) => fixture.link.replaceAll("{family}", x);

describe("connectionScopeText", () => {
  it("connect: states what connecting exposes exactly", () => {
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
    expect(connectionScopeText("link")).toBe(link(fixture.link_family_fallback));
    expect(connectionScopeText("link", null)).toContain("everyone in their family");
  });
});

describe("ConnectionScopeNotice", () => {
  it("renders the disclosure as a passive note", () => {
    render(<ConnectionScopeNotice stage="link" otherFamilyName="Smith family" />);
    expect(screen.getByRole("note").textContent).toBe(link("Smith family"));
  });
});
