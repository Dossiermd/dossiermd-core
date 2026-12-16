import { cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { Episodes } from "./Episodes";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<Episodes />, { route: "/episodes" });

describe("episodes", () => {
  it("names the kind with the app's own label, and how long it lasted", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getAllByText("Migraine").length).toBeGreaterThan(0);
    // 05:40 → 16:10 is 10 h 30 m, via `episodeDuration`.
    expect(screen.getByText("10 h 30 m")).toBeTruthy();
    expect(screen.getByText("severity 7/10")).toBeTruthy();
    expect(screen.getByText("Aura first, light sensitivity all morning.")).toBeTruthy();
  });

  it("says what it cannot say, rather than colouring a guess", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText(/comparison is computed on the server/)).toBeTruthy();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["episodes"]);
    show();
    expect(screen.getByText("No episodes in this archive")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByText("No episodes in this archive")).toBeTruthy();
  });
});
