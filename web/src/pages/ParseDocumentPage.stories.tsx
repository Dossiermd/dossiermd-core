import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, waitFor, within } from "storybook/test";
import { useQueryClient } from "@tanstack/react-query";
import { demoDocuments, demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import type { DocumentExtract } from "@/lib/types";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { ParseDocumentPage } from "./ParseDocumentPage";

// ParseDocumentPage identifies the document via a ?doc= search param (useSearchParams), not a
// route param — so no routePath is needed. It adopts a deep-linked/extracted document owner into
// the global person selection, so the ActiveMemberProvider must sit inside withApp's contexts.
// With no ?doc= the docId stays "", the ["extract", …] query is disabled, and `rows` stays null,
// so the page renders its "select a document" state. We seed the documents + members lists (both
// fire once familyId resolves) to [] so those enabled queries don't hit the network.
const withActiveMember: Decorator = (Story) => (
  <ActiveMemberProvider>
    <Story />
  </ActiveMemberProvider>
);

const meta = {
  title: "Pages/Parse Document",
  component: ParseDocumentPage,
  parameters: pageParameters,
  decorators: [
    withActiveMember,
    withApp((qc) => {
      qc.setQueryData(["documents", "fam_demo"], []);
      qc.setQueryData(["members", "fam_demo"], []);
    }),
  ],
} satisfies Meta<typeof ParseDocumentPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// A finished extraction for doc_1: two reviewable candidates the page turns into editable rows.
const extract: DocumentExtract = {
  member_id: "mem_self",
  text_preview:
    "Patient: Jane Doe\nWeight: 72.4 kg\nBlood pressure: 120/80 mmHg\nCollected 2026-06-15.",
  candidates: [
    {
      metric_type: "weight",
      value: 72.4,
      value2: null,
      unit: "kg",
      label: "72.4",
      context: "Weight: 72.4 kg",
      qualifier: null,
      // Both readers saw this one — the strongest signal the page can show.
      source: "both",
      conflict: null,
    measured_at: "2026-06-15T09:00:00Z",
    },
    {
      metric_type: "blood_pressure",
      value: 120,
      value2: 80,
      unit: "mmHg",
      label: "120/80",
      context: "Blood pressure: 120/80 mmHg",
      qualifier: null,
      source: "regex",
      conflict: null,
    measured_at: null,
    },
    // The two states the second reader introduces, so the badges + attention ordering are
    // covered by the story smoke/a11y run rather than only by hand.
    {
      metric_type: "blood_glucose",
      value: 5.6,
      value2: null,
      unit: "mmol/L",
      label: "5.6",
      context: "Glucose (fasting) 5.6 mmol/L",
      qualifier: null,
      source: "regex",
      conflict: "second reader read 56 mmol/L",
      measured_at: null,
    },
    {
      metric_type: "heart_rate",
      value: 68,
      value2: null,
      unit: "bpm",
      label: "68",
      context: "Resting pulse 68 bpm",
      qualifier: null,
      source: "llm",
      conflict: null,
      measured_at: null,
    },
  ],
};

// Seed the meta's EXISTING QueryClient (via useQueryClient — a second withApp would nest a second
// react-router <Router>, which throws) with a document + members + a finished extraction for
// doc_1, so that selecting that document surfaces the review rows. This composes inside the meta
// decorator's providers, overriding its empty documents/members seed.
const seedExtraction: Decorator = (Story) => {
  const qc = useQueryClient();
  qc.setQueryData(["documents", "fam_demo"], demoDocuments);
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["document", "fam_demo", "doc_1"], demoDocuments[0]);
  qc.setQueryData(["extract", "fam_demo", "doc_1", demoDocuments[0].member_id], extract);
  return <Story />;
};

// Drive the supervised-review flow end to end: pick the document (its extraction is served from
// the seeded cache, so both candidates become editable rows), SKIP one reading (a pure client
// toggle → the selected count drops), then IMPORT the rest — createMeasurement is a mocked
// mutation that resolves, so its onSuccess clears the review list. (Selecting the document also
// makes the page background-refetch the extraction with staleTime:0; that refetch is a QUERY and
// rejects in the harness, but React Query keeps the seeded data, so the rows stay put.)
export const Interactive: Story = {
  decorators: [seedExtraction],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);

    // Step 1 — choose the seeded document; the page auto-loads its extraction and renders all
    // four candidates as reviewable rows. Only THREE are set to import: the fixture's
    // second-reader-only row (source: "llm") starts excluded, because a reading the
    // deterministic parser never confirmed must be opted in, not opted out of.
    await userEvent.selectOptions(await canvas.findByLabelText("Document"), "doc_1");
    await canvas.findByText(/3 of 4 reading\(s\) will be imported/i);

    // Step 2 — skip the first reading: click its "Skip" button (an explicit Import/Skip choice);
    // the count drops (client-only state, no request).
    const skipButtons = await canvas.findAllByRole("button", { name: /skip/i });
    await userEvent.click(skipButtons[0]);
    await expect(
      await canvas.findByText(/2 of 4 reading\(s\) will be imported/i),
    ).toBeInTheDocument();

    // Step 3 — import what's left. The createMeasurement mutation is mocked (resolves), and
    // its onSuccess clears the rows, so the suggestion list disappears.
    await userEvent.click(canvas.getByRole("button", { name: /import 2 reading/i }));
    await waitFor(() => expect(canvas.queryByText(/reading\(s\) will be imported/i)).toBeNull());

    // Step 4 — importing never marks the document reviewed: the explicit review action
    // is still there for the person to choose.
    await expect(canvas.getByRole("button", { name: "Mark review complete" })).toBeInTheDocument();
  },
};
