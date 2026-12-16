import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { QuestionnaireDef } from "@/lib/types";
import { IntakeWizard } from "./IntakeWizard";
import { TakeAssessmentDialog } from "./TakeAssessmentDialog";
import { INVALID_DECIMAL_FORMS, VALID_DECIMAL_FORMS } from "@/test/decimalForms";
import { DECIMAL_HINT } from "@/lib/utils";

const definitions: QuestionnaireDef[] = [
  ["auditc", "AUDIT-C", "US Department of Veterans Affairs AUDIT-C; Bush et al. (1998)."],
  ["findrisc", "FINDRISC", "Example Author; example association."],
].map(([key, name, attribution]) => ({
  key, name, short_name: name, attribution, category: "lifestyle", description: "Optional screener.",
  instructions: "Choose an answer.", disclaimer: "Screening aid.", citation: "Source paper.",
  sex: null, min_age: null, max_age: null, higher_is_worse: true, max_score: 1,
  questions: [{ id: "q1", text: `${name} question`, input: "choice", count_min: 0, count_max: 1,
    options: [{ label: "No", value: 0 }, { label: "Yes", value: 1 }] }],
  bands: [{ min: 0, max: 1, label: "Low risk", severity: "none", advice: "" }],
  item_flags: [],
}));
const catalog: import("@/lib/schema").Schemas["IntakeCatalogOut"] = { version: 1, groups: [
  { key: "lifestyle", label: "Lifestyle", description: "Optional screeners.", kind: "fields", questions: [],
    screeners: definitions.map((def) => def.key) },
] };

afterEach(() => { cleanup(); localStorage.clear(); });

describe("questionnaire source notices", () => {
  it("does not start unavailable AD8 from an intake screener or a direct take key", () => {
    const ad8 = { ...definitions[0], key: "ad8", name: "AD8", short_name: "AD8", available_for_new: false };
    const onSubmit = vi.fn();
    render(<IntakeWizard catalog={{ version: 1, groups: [{ ...catalog.groups[0], screeners: ["ad8"] }] }}
      screenerDefs={[ad8]} onSubmit={onSubmit} />);
    fireEvent.click(screen.getByRole("button", { name: "Review" }));
    expect(screen.queryByText("AD8")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Submit" }));
    expect(onSubmit.mock.calls[0][0].screeners).toBeUndefined();
    cleanup();

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    qc.setQueryData(["questionnaire-catalog", "fam_1"], { questionnaires: [ad8, definitions[0]] });
    render(<QueryClientProvider client={qc}>
      <TakeAssessmentDialog familyId="fam_1" memberId="mem_1" memberName="Jamie"
        defaultKey="ad8" open onOpenChange={() => {}} />
    </QueryClientProvider>);
    expect(screen.queryByRole("radiogroup")).toBeNull();
    expect(screen.queryByRole("button", { name: /save assessment/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /AD8/ })).toBeNull();
    expect(screen.getByRole("button", { name: /AUDIT-C/ })).toBeTruthy();
  });

  it("shows the catalog source alongside each embedded intake screener", () => {
    render(<IntakeWizard catalog={catalog} screenerDefs={definitions} onSubmit={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    for (const def of definitions) {
      expect(screen.getByText(`1. ${def.short_name} question`)).toBeTruthy();
      expect(screen.getByText(`Source: ${def.attribution}`)).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: def === definitions[definitions.length - 1] ? "Review" : "Next" }));
    }
  });

  it("skips the screeners in the public flow without definitions", () => {
    render(<IntakeWizard catalog={catalog} onSubmit={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Review" }));
    expect(screen.queryByText("1. AUDIT-C question")).toBeNull();
    expect(screen.queryByText("1. FINDRISC question")).toBeNull();
    expect(screen.queryByText(/^Source:/)).toBeNull();
  });

  it.each(definitions)("shows $short_name's source in the take dialog", (def) => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    qc.setQueryData(["questionnaire-catalog", "fam_1"], { questionnaires: [def] });
    render(<QueryClientProvider client={qc}>
      <TakeAssessmentDialog familyId="fam_1" memberId="mem_1" memberName="Jamie"
        defaultKey={def.key} open onOpenChange={() => {}} />
    </QueryClientProvider>);
    expect(screen.getByText(`Source: ${def.attribution}`)).toBeTruthy();
  });
});

// DECIMAL_FORM_CASE D09.dose
describe("intake decimal real submits", () => {
  const decimalCatalog: import("@/lib/schema").Schemas["IntakeCatalogOut"] = { version: 1, groups: [
    { key: "medications", label: "Medications", description: "", kind: "list", entry_fields: [
      { id: "name", group: "medications", label: "Name", kind: "text", optional: false },
      { id: "dose", group: "medications", label: "Dose", kind: "number", optional: true },
      { id: "dose_unit", group: "medications", label: "Unit", kind: "text", optional: true },
    ] },
    { key: "procedures", label: "Procedures", description: "", kind: "list", entry_fields: [
      { id: "name", group: "procedures", label: "Procedure", kind: "text", optional: false },
      { id: "year", group: "procedures", label: "Year", kind: "number", optional: true },
    ] },
  ] };
  function start(publicFill: boolean) {
    const submit = vi.fn();
    render(<IntakeWizard catalog={decimalCatalog} screenerDefs={publicFill ? undefined : definitions} onSubmit={submit} />);
    fireEvent.click(screen.getByRole("button", { name: "Add medication" }));
    fireEvent.change(screen.getByLabelText("Name *"), { target: { value: "Synthetic medicine" } });
    fireEvent.change(screen.getByLabelText("Unit"), { target: { value: "mg" } });
    return submit;
  }
  function finish() {
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    fireEvent.click(screen.getByRole("button", { name: "Add procedure" }));
    fireEvent.change(screen.getByLabelText("Procedure *"), { target: { value: "Synthetic procedure" } });
    fireEvent.change(screen.getByLabelText("Year"), { target: { value: "2020" } });
    fireEvent.click(screen.getByRole("button", { name: "Review" }));
    fireEvent.click(screen.getByRole("button", { name: "Submit" }));
  }
  for (const publicFill of [false, true]) {
    // No numeric prefills: both callers mount the same fresh wizard.
    it.each(VALID_DECIMAL_FORMS)(`${publicFill ? "public" : "local"} commaAndDotReachTheRealSave %j`, (raw, expected) => {
      const submit = start(publicFill);
      const field = screen.getByLabelText("Dose");
      expect(field).toHaveProperty("value", "");
      fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
      expect(field).toHaveProperty("value", raw);
      expect(document.getElementById(field.getAttribute("aria-describedby")!)?.textContent).toBe(DECIMAL_HINT);
      finish();
      expect(submit).toHaveBeenCalledTimes(1);
      expect(submit.mock.calls[0][0]).toMatchObject({ medications: [{ name: "Synthetic medicine", dose: expected, dose_unit: "mg" }],
        procedures: [{ name: "Synthetic procedure", year: 2020 }] });
    });
    it(`${publicFill ? "public" : "local"} malformedNonblankBlocksTheRealSave`, () => {
      const submit = start(publicFill);
      for (const [index, raw] of INVALID_DECIMAL_FORMS.entries()) {
        const field = screen.getByLabelText("Dose");
        fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
        expect(field).toHaveProperty("value", raw);
        expect(field.getAttribute("aria-invalid")).toBe("true");
        fireEvent.click(screen.getByRole("button", { name: "Next" }));
        if (index === 0) {
          fireEvent.click(screen.getByRole("button", { name: "Add procedure" }));
          fireEvent.change(screen.getByLabelText("Procedure *"), { target: { value: "Synthetic procedure" } });
          fireEvent.change(screen.getByLabelText("Year"), { target: { value: "2020" } });
        }
        fireEvent.click(screen.getByRole("button", { name: "Review" }));
        fireEvent.click(screen.getByRole("button", { name: "Submit" }));
        expect(submit).not.toHaveBeenCalled();
        expect(screen.getByRole("alert").textContent).toMatch(/dose/i);
        fireEvent.click(screen.getByRole("button", { name: "Back" }));
        fireEvent.click(screen.getByRole("button", { name: "Back" }));
      }
      fireEvent.change(screen.getByLabelText("Dose"), { target: { value: "6,2" } });
      fireEvent.click(screen.getByRole("button", { name: "Next" }));
      fireEvent.click(screen.getByRole("button", { name: "Review" }));
      fireEvent.click(screen.getByRole("button", { name: "Submit" }));
      expect(submit).toHaveBeenCalledTimes(1);
      expect(submit.mock.calls[0][0].medications[0]).toMatchObject({ name: "Synthetic medicine", dose: 6.2 });
    });
    it(`${publicFill ? "public" : "local"} refuses an invalid dose even in an unnamed row`, () => {
      const submit = start(publicFill);
      fireEvent.change(screen.getByLabelText("Name *"), { target: { value: "" } });
      fireEvent.change(screen.getByLabelText("Dose"), { target: { value: "1e3" } });
      finish();
      expect(submit).not.toHaveBeenCalled();
      expect(screen.getByRole("alert").textContent).toMatch(/dose/i);
    });
    it(`${publicFill ? "public" : "local"} blankKeepsExistingMeaning`, () => {
      const submit = start(publicFill); finish();
      expect(submit).toHaveBeenCalledTimes(1);
      expect(submit.mock.calls[0][0].medications[0]).not.toHaveProperty("dose");
    });
  }
});

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
