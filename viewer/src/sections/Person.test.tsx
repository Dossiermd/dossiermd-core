import { act, cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it } from "vitest";
import { ingest } from "~/data/loader";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import type { ArchiveManifest } from "~/data/contract";
import { FIXTURES } from "~/test/fixtures";
import { renderSection } from "~/test/render";
import { Person } from "./Person";

beforeEach(() => { resetArchive(); localStorage.clear(); deliverFixtureArchive(); });
afterEach(() => { cleanup(); resetArchive(); });

const WITHHELD = "Health-history questionnaires were not included because this export was not authorized to contain them.";
const EMPTY = "No health-history questionnaires are included in this archive.";

it.each([
  [4, { intake_submissions: "not_authorized" }, WITHHELD],
  [4, {}, EMPTY],
  [3, undefined, EMPTY],
  [4, { intake_submissions: "future-code-secret" }, "Some data was not included in this archive."],
])("explains empty intake using schema %s omission metadata %j", (schema, omissions, expected) => {
  resetArchive();
  const boot = fixtureBoot({}, new Set(["intake_submissions"]));
  deliverFixtureArchive({ manifest: {
    ...boot.manifest, schema_version: schema, dataset_omissions: omissions,
  } as ArchiveManifest }, ["intake_submissions"]);
  const member = FIXTURES.members[0];
  renderSection(<Person />, { route: `/people/${member.id}`, path: "/people/:id" });
  expect(screen.getByRole("heading", { name: "Health-history questionnaires" })).toBeTruthy();
  expect(screen.getByText(expected)).toBeTruthy();
  expect(screen.queryByText(/future-code-secret/)).toBeNull();
  expect(screen.queryByRole("columnheader", { name: "Answered" })).toBeNull();
  expect(screen.getByRole("heading", { name: "Records" })).toBeTruthy();
});

it("retains authorized questionnaire history in a schema-4 archive", () => {
  resetArchive();
  const boot = fixtureBoot();
  deliverFixtureArchive({ manifest: { ...boot.manifest, schema_version: 4, dataset_omissions: {} } as ArchiveManifest });
  const memberId = FIXTURES.intake_submissions[0].member_id;
  renderSection(<Person />, { route: `/people/${memberId}`, path: "/people/:id" });
  expect(screen.getByRole("columnheader", { name: "Answered" })).toBeTruthy();
  expect(screen.queryByText(WITHHELD)).toBeNull();
  expect(screen.queryByText(EMPTY)).toBeNull();
});

it("does not call an authorized questionnaire dataset empty while its shard is loading", () => {
  resetArchive();
  const boot = fixtureBoot();
  ingest(["boot", 0, { ...boot, manifest: { ...boot.manifest, schema_version: 4, dataset_omissions: {} } }]);
  ingest(["members", 0, { rows: FIXTURES.members }]);
  const memberId = FIXTURES.intake_submissions[0].member_id;
  renderSection(<Person />, { route: `/people/${memberId}`, path: "/people/:id" });
  expect(screen.queryByText(EMPTY)).toBeNull();
  act(() => ingest(["intake_submissions", 0, { rows: FIXTURES.intake_submissions }]));
  expect(screen.getByRole("columnheader", { name: "Answered" })).toBeTruthy();
});

it("shows custom document names on the person page while old files keep their filename", () => {
  const [doc] = FIXTURES.documents;
  ingest(["documents", 0, { rows: FIXTURES.documents.map((d) =>
    d.id === doc.id ? { ...d, display_name: "Sleep test results" } : d,
  ) }]);
  renderSection(<Person />, { route: `/people/${doc.member_id}`, path: "/people/:id" });
  expect(screen.getByRole("link", { name: /Sleep test results/ }).getAttribute("href")).toBe(`/documents/${doc.id}`);
  expect(screen.queryByRole("link", { name: new RegExp(doc.filename) })).toBeNull();
  const unnamed = FIXTURES.documents.find((d) => d.member_id === doc.member_id && d.id !== doc.id)!;
  expect(screen.getByRole("link", { name: new RegExp(unnamed.filename) })).toBeTruthy();
});

// Opened from family history, Back returns to that subject's family history.
it("returns to the pinned family history from a contextual person page", () => {
  deliverFixtureArchive();
  const [maya, theo] = FIXTURES.members;
  renderSection(<Person />, { route: `/people/${theo.id}?historySubject=${maya.id}`, path: "/people/:id" });
  const back = screen.getByRole("link", { name: `Back to ${maya.display_name}'s family history` });
  expect(back.getAttribute("href")).toBe(`/family-history?member=${maya.id}`);
  expect(localStorage.getItem("dmd.viewer.member")).toBeNull();
});

it("ignores a historySubject this archive doesn't list", () => {
  deliverFixtureArchive();
  const [, theo] = FIXTURES.members;
  renderSection(<Person />, { route: `/people/${theo.id}?historySubject=foreign`, path: "/people/:id" });
  expect(screen.getByRole("link", { name: "All people" })).toBeTruthy();
});

// A person's record rows state the typed onset; the reserved detail keys never
// surface as text.
it("shows a record's typed onset and never its reserved detail keys", () => {
  deliverFixtureArchive();
  const [maya] = FIXTURES.members;
  ingest(["records", 0, { rows: [{
    ...FIXTURES.records[0], onset_age_years: 42, onset_age_precision: "approximate",
    details: { onset_age_years: "42", onset_age_precision: "approximate" },
  }] }]);
  renderSection(<Person />, { route: `/people/${maya.id}`, path: "/people/:id" });
  expect(screen.getByText("Onset around age 42")).toBeTruthy();
  expect(screen.queryByText(/onset_age|Onset Age Years/)).toBeNull();
});

it("says when the person was born, or that it is not recorded, and never an age", () => {
  const [member] = FIXTURES.members;
  const show = (birth: { birth_date: string | null; birth_year: number | null }) => {
    ingest(["members", 0, { rows: [{ ...member, is_deceased: false, ...birth }] }]);
    renderSection(<Person />, { route: `/people/${member.id}`, path: "/people/:id" });
  };
  show({ birth_date: null, birth_year: 1986 });
  expect(screen.getByText(/Born in 1986/)).toBeTruthy();
  cleanup();
  show({ birth_date: null, birth_year: null });
  expect(screen.getByText(/Date of birth not recorded/)).toBeTruthy();
});
