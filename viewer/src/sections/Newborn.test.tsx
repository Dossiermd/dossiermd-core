import { cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { MAYA } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { Newborn } from "./Newborn";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<Newborn />, { route: "/newborn" });

describe("the newborn log", () => {
  it("totals a day with the app's own summary, and lines up each entry", () => {
    deliverFixtureArchive();
    // The log belongs to the baby, so the page is read with him selected.
    showMember(null);
    show();
    expect(screen.getByRole("heading", { name: "02/06/2019" })).toBeTruthy();
    expect(screen.getByText(/1 feed · 90 ml bottle/)).toBeTruthy();
    expect(screen.getByText(/Bottle · 90 ml · 25 m/)).toBeTruthy();
    expect(screen.getByText("Took it all.")).toBeTruthy();
  });

  it("measures the feed gap to the end of the logged day, not to now", () => {
    deliverFixtureArchive();
    showMember(null);
    show();
    expect(screen.getByText(/Last feed of the day started .* the end of it\./)).toBeTruthy();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["newborn_logs"]);
    show();
    expect(screen.getByText("No newborn log in this archive")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(MAYA);
    show();
    expect(screen.getByText("No newborn log in this archive")).toBeTruthy();
  });
});
