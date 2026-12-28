import { cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ingest } from "~/data/loader";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { FIXTURES, THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { Pregnancy } from "./Pregnancy";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<Pregnancy />, { route: "/pregnancy" });

describe("pregnancy", () => {
  it("counts a finished pregnancy to its own end, never to today", () => {
    deliverFixtureArchive();
    show();
    // LMP 2018-08-20 → ended 2019-06-01 is 285 days: 40 weeks and 5 days.
    expect(screen.getByText("40w 5d")).toBeTruthy();
    expect(screen.getByText("Ended")).toBeTruthy();
    expect(screen.getByText(/Third trimester/)).toBeTruthy();
  });

  it("names the due date and the week's development note", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByRole("heading", { name: /Due 27\/05\/2019/ })).toBeTruthy();
    expect(screen.getByText(/size of a/)).toBeTruthy();
  });

  it("writes the size with the article its first letter takes", () => {
    deliverFixtureArchive({}, ["pregnancies"]);
    // LMP 2018-08-20 → 2019-02-04 is 24 weeks: an ear of corn.
    ingest(["pregnancies", 0, { rows: [{ ...FIXTURES.pregnancies[0], ended_on: "2019-02-04" }] }]);
    show();
    expect(screen.getByText(/about the size of an ear of corn\./)).toBeTruthy();
  });

  it("summarises the kick sessions the archive logged", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByRole("heading", { name: "Kick counting" })).toBeTruthy();
    expect(screen.getByText(/last counted 10 movements/)).toBeTruthy();
    expect(screen.getByText("Kick session")).toBeTruthy();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["pregnancies"]);
    show();
    expect(screen.getByText("No pregnancies in this archive")).toBeTruthy();
  });

  it("marks a pregnancy that was kept private", () => {
    deliverFixtureArchive();
    show();
    expect(screen.queryByText("Kept private")).toBeNull();
    cleanup();
    resetArchive();
    deliverFixtureArchive({}, ["pregnancies"]);
    ingest(["pregnancies", 0, { rows: [{ ...FIXTURES.pregnancies[0], exclude_from_processing: true }] }]);
    show();
    expect(screen.getByText("Kept private")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByText("No pregnancies in this archive")).toBeTruthy();
  });
});
