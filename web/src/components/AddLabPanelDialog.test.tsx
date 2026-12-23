import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { useState } from "react";
import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { demoLabPanels, demoMembers } from "../../.storybook/withApp";
import { api, NetworkError } from "@/lib/api";
import { createQueryClient } from "@/lib/queryClient";
import { AddLabPanelDialog } from "./AddLabPanelDialog";
import { MemoryRouter } from "react-router-dom";
import type { LabCatalog, LabPanel, Member } from "@/lib/types";
import { COLLECTION_DATE_NEEDED, FLAG_LABEL, LAB_DIALOG_INTRO, RANGE_UNREAD_NOTE, REPORT_FLAG_LABEL, REPORT_FLAG_NOT_MARKED, REPORT_FLAG_OPTIONS } from "@/lib/labs";
import { DECIMAL_HINT, formatDecimalInput } from "@/lib/utils";
import { INVALID_DECIMAL_FORMS, VALID_DECIMAL_FORMS } from "@/test/decimalForms";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("lab panel optional text", () => {
  // TWIN: Android LabPanelWriteRetryTest / iOS CreateFormWriteRetryTests.testClinicalLabSuccessReopensAsAFreshEntry.
  it("reopens an acknowledged create with fresh fields and a new key", async () => {
    const create = vi.spyOn(api, "createLabPanel").mockResolvedValue(demoLabPanels[0]);
    function Launcher() {
      const [open, setOpen] = useState(false);
      return <><button onClick={() => setOpen(true)}>Add lab panel</button>
        <AddLabPanelDialog familyId="fam_demo" member={demoMembers[0]} catalog={{ analytes: [], panels: [] }}
          open={open} onOpenChange={setOpen} /></>;
    }
    render(<QueryClientProvider client={createQueryClient()}><ResolvedFlagFixture familyId="fam_demo"><Launcher /></ResolvedFlagFixture></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Add lab panel" }));
    fireEvent.change(await screen.findByLabelText("Analyte name"), { target: { value: "Completed analyte" } });
    fireEvent.change(screen.getByLabelText("Completed analyte value"), { target: { value: "6.2" } });
    fireEvent.change(screen.getByLabelText("Collected on"), { target: { value: "2026-01-01" } });
    fireEvent.change(screen.getByLabelText("Lab / provider"), { target: { value: "Completed lab" } });
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "Completed notes" } });
    fireEvent.click(screen.getByRole("switch", { name: /^Keep private/ }));
    fireEvent.click(screen.getByRole("switch", { name: "Fasting sample" }));
    fireEvent.click(screen.getByRole("button", { name: "Save results" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Add lab panel" }));
    expect(await screen.findByRole("button", { name: "Save results" })).toHaveProperty("disabled", true);
    expect(screen.queryByLabelText("Completed analyte value")).toBeNull();
    expect(screen.getByLabelText("Notes")).toHaveProperty("value", "");
    expect(screen.getByLabelText("Lab / provider")).toHaveProperty("value", "");
    expect(screen.getByLabelText("Collected on")).not.toHaveProperty("value", "2026-01-01");
    expect(screen.getByRole("switch", { name: /^Keep private/ }).getAttribute("aria-checked")).toBe("false");
    expect(screen.getByRole("switch", { name: "Fasting sample" }).getAttribute("aria-checked")).toBe("false");
    fireEvent.submit(screen.getByRole("button", { name: "Save results" }).closest("form")!);
    expect(create).toHaveBeenCalledTimes(1);
    fireEvent.change(screen.getByLabelText("Analyte name"), { target: { value: "Fresh analyte" } });
    fireEvent.change(screen.getByLabelText("Fresh analyte value"), { target: { value: "7.5" } });
    fireEvent.click(screen.getByRole("button", { name: "Save results" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(2));
    expect(create.mock.calls[1][2]?.idempotencyKey).not.toBe(create.mock.calls[0][2]?.idempotencyKey);
    expect(create.mock.calls[0][1]).toMatchObject({ exclude_from_processing: true });
    // Untouched, the fresh entry leaves the flag to the unit's "Private by default".
    expect(create.mock.calls[1][1]).toMatchObject({ fasting: false, exclude_from_processing: null, results: [{ analyte: "fresh_analyte", value: 7.5 }] });
  });

  it.each([true, false])("seeds Keep private from Private by default (%s) and leaves only an untouched off to the server", async (defaultPrivate) => {
    vi.spyOn(api, "unitUsage").mockResolvedValue({ default_private: defaultPrivate } as Awaited<ReturnType<typeof api.unitUsage>>);
    const create = vi.spyOn(api, "createLabPanel").mockResolvedValue(demoLabPanels[0]);
    render(<QueryClientProvider client={createQueryClient()}><ResolvedFlagFixture familyId="fam_demo">
      <AddLabPanelDialog familyId="fam_demo" member={demoMembers[0]} catalog={{ analytes: [], panels: [] }} open onOpenChange={() => {}} />
    </ResolvedFlagFixture></QueryClientProvider>);
    const toggle = await screen.findByRole("switch", { name: /^Keep private/ });
    await waitFor(() => expect(toggle.getAttribute("aria-checked")).toBe(String(defaultPrivate)));
    fireEvent.change(screen.getByLabelText("Analyte name"), { target: { value: "Seeded analyte" } });
    fireEvent.change(screen.getByLabelText("Seeded analyte value"), { target: { value: "1.5" } });
    fireEvent.click(screen.getByRole("button", { name: "Save results" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(create.mock.calls[0][1]).toMatchObject({ exclude_from_processing: defaultPrivate || null });
  });

  it.each(["Escape", "X", "outside"])("blocks %s while a lab save is pending and keeps the failed draft", async (route) => {
    let reject!: (error: Error) => void;
    vi.spyOn(api, "updateLabPanel").mockReturnValue(new Promise((_, fail) => { reject = fail; }));
    const changed = vi.fn();
    render(<QueryClientProvider client={createQueryClient()}><ResolvedFlagFixture familyId="fam_demo"><AddLabPanelDialog familyId="fam_demo"
      member={demoMembers[0]} catalog={{ analytes: [], panels: [] }} panel={demoLabPanels[0]} open onOpenChange={changed}
    /></ResolvedFlagFixture></QueryClientProvider>);
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "Retained synthetic draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.getByRole("button", { name: /Save changes/ })).toHaveProperty("disabled", true));
    const dismiss = async () => {
      if (route === "Escape") fireEvent.keyDown(dialog, { key: "Escape" });
      else if (route === "outside") {
        await act(async () => {
          await new Promise((done) => setTimeout(done, 0));
          fireEvent.pointerDown(document.body, { button: 0, pointerType: "mouse" });
          fireEvent.click(document.body);
          await new Promise((done) => setTimeout(done, 0));
        });
      } else {
        const close = within(dialog).queryByRole("button", { name: "Close" });
        if (close) fireEvent.click(close);
      }
    };
    await dismiss();
    expect(changed).not.toHaveBeenCalled();
    expect(within(dialog).queryByRole("button", { name: "Close" })).toBeNull();
    await act(async () => { reject(new NetworkError()); });
    await waitFor(() => expect(screen.getByRole("button", { name: "Save changes" })).toHaveProperty("disabled", false));
    expect(screen.getByLabelText("Notes")).toHaveProperty("value", "Retained synthetic draft");
    await dismiss();
    expect(changed).toHaveBeenCalledWith(false);
  });

  it.each(["", "   "])("clears an edited lab name and notes with explicit nulls (%j)", async (blank) => {
    const panel = { ...demoLabPanels[0], lab_name: "Synthetic lab", notes: "Synthetic notes" };
    const update = vi.spyOn(api, "updateLabPanel").mockResolvedValue(panel);
    render(<QueryClientProvider client={createQueryClient()}><ResolvedFlagFixture familyId="fam_demo"><AddLabPanelDialog
      familyId="fam_demo" member={demoMembers[0]} catalog={{ analytes: [], panels: [] }} panel={panel} open
    /></ResolvedFlagFixture></QueryClientProvider>);
    fireEvent.change(screen.getByLabelText("Lab / provider"), { target: { value: blank } });
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: blank } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(update).toHaveBeenCalledWith("fam_demo", panel.id, expect.objectContaining({ lab_name: null, notes: null })));
  });

  it("omits blank optional text when creating a panel", async () => {
    const create = vi.spyOn(api, "createLabPanel").mockResolvedValue(demoLabPanels[0]);
    render(<QueryClientProvider client={createQueryClient()}><ResolvedFlagFixture familyId="fam_demo"><AddLabPanelDialog
      familyId="fam_demo" member={demoMembers[0]} catalog={{ analytes: [], panels: [] }} open
      seed={{ panelType: "other", collectedOn: "2026-08-14", results: [{ analyte: "synthetic", analyte_label: "Synthetic", value: 1, confidence: 1, context: "", range_unread: false, label: "", source: "regex" }] }}
    /></ResolvedFlagFixture></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Save results" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(JSON.parse(JSON.stringify(create.mock.calls[0][1]))).not.toHaveProperty("lab_name");
    expect(JSON.parse(JSON.stringify(create.mock.calls[0][1]))).not.toHaveProperty("notes");
  });
});

function review(unit: string, refHigh: number | null = null, catalogUnit = "%", catalogHigh = 5.7) {
  const create = vi.spyOn(api, "createLabPanel").mockResolvedValue({} as never);
  render(<QueryClientProvider client={createQueryClient()}><MemoryRouter>
    <ResolvedFlagFixture familyId="f1"><AddLabPanelDialog familyId="f1" member={{ id: "m1" } as Member}
      catalog={{ analytes: [{ key: "hba1c", label: "HbA1c", unit: catalogUnit, ref_low: null, ref_high: catalogHigh, category: "Diabetes" }],
        panels: [{ key: "custom", label: "Test results", analytes: [] }] } as LabCatalog}
      seed={{ panelType: "custom", documentId: "d1", collectedOn: "2026-08-14", results: [{ analyte: "hba1c",
        analyte_label: "HbA1c", value: 35, unit, ref_low: null, ref_high: refHigh }] as never }}
      open onOpenChange={() => {}} /></ResolvedFlagFixture>
  </MemoryRouter></QueryClientProvider>);
  return create;
}

describe("lab decimal prefills", () => {
  it.each(["edit", "extraction", "catalog"])("formats %s numbers without exponents", (source) => {
    const catalog = {
      analytes: [{ key: "synthetic", label: "Synthetic", unit: "widgets", ref_low: 1e-8, ref_high: 1e-6, category: "Other" }],
      panels: [{ key: "lipid", label: "Synthetic panel", analytes: ["synthetic"] }],
    } as LabCatalog;
    const panel = source === "edit" ? {
      ...demoLabPanels[0],
      results: [{ ...demoLabPanels[0].results[0], analyte: "synthetic", value: 1e-7, ref_low: 1e-8, ref_high: 1e-6 }],
    } : undefined;
    const seed = source === "extraction" ? {
      panelType: "lipid",
      results: [{ analyte: "synthetic", analyte_label: "Synthetic", value: 1e-7,
        confidence: 1, context: "", range_unread: false, label: "", source: "regex" }],
    } : undefined;
    render(<QueryClientProvider client={createQueryClient()}><MemoryRouter>
      <ResolvedFlagFixture familyId="f1"><AddLabPanelDialog familyId="f1" member={demoMembers[0]} catalog={catalog}
        panel={panel} seed={seed} open onOpenChange={() => {}} /></ResolvedFlagFixture>
    </MemoryRouter></QueryClientProvider>);
    if (source !== "catalog") expect(screen.getByLabelText("Synthetic value")).toHaveProperty("value", "0.0000001");
    expect(screen.getByLabelText("Synthetic reference low")).toHaveProperty("value", "0.00000001");
    expect(screen.getByLabelText("Synthetic reference high")).toHaveProperty("value", "0.000001");
  });
});

// DECIMAL_FORM_CASE D06.value
// DECIMAL_FORM_CASE D06.refLow
// DECIMAL_FORM_CASE D06.refHigh
describe("lab decimal real saves", () => {
  const fields = [["value", "value"], ["reference low", "ref_low"], ["reference high", "ref_high"]] as const;
  const descriptions = (field: HTMLElement) => (field.getAttribute("aria-describedby") ?? "").split(/\s+/)
    .filter(Boolean).map(id => document.getElementById(id));
  function synthetic(source = "extraction", value = 1) {
    const create = vi.spyOn(api, "createLabPanel").mockResolvedValue(demoLabPanels[0]);
    const update = vi.spyOn(api, "updateLabPanel").mockResolvedValue(demoLabPanels[0]);
    const catalog = { analytes: [{ key: "synthetic", label: "Synthetic", unit: "widgets",
      ref_low: 0, ref_high: 10, category: "Other" }],
      panels: [{ key: "lipid", label: "Synthetic panel", analytes: ["synthetic"] }] } as LabCatalog;
    render(<QueryClientProvider client={createQueryClient()}><ResolvedFlagFixture familyId="f1"><AddLabPanelDialog
      familyId="f1" member={demoMembers[0]} catalog={catalog} open
      panel={source === "edit" ? { ...demoLabPanels[0], results: [
        { ...demoLabPanels[0].results[0], analyte: "synthetic", value, ref_low: value, ref_high: value },
      ] } : undefined}
      seed={source === "extraction" ? { panelType: "lipid", collectedOn: "2026-08-14", results: [
        { analyte: "synthetic", analyte_label: "Synthetic", value, confidence: 1, context: "", range_unread: false, label: "", source: "regex" },
      ] } : undefined}
    /></ResolvedFlagFixture></QueryClientProvider>);
    return { create, update, save: () => fireEvent.click(screen.getByRole("button", { name: source === "edit" ? "Save changes" : "Save results" })) };
  }
  it("saves all three comma fields in the seeded dialog", async () => {
    const { create, save } = synthetic();
    fireEvent.change(screen.getByLabelText("Synthetic value"), { target: { value: "6,2" } });
    fireEvent.change(screen.getByLabelText("Synthetic reference low"), { target: { value: "4,2" } });
    fireEvent.change(screen.getByLabelText("Synthetic reference high"), { target: { value: "7,2" } });
    save();
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect((create.mock.calls[0][1].results as { value: number; ref_low: number; ref_high: number }[])[0]).toMatchObject({ value: 6.2, ref_low: 4.2, ref_high: 7.2 });
  });
  for (const source of ["edit", "extraction", "catalog"]) {
    it(`${source}: shares one visible decimal hint per numeric analyte row`, () => {
      synthetic(source);
      const hint = screen.getByText(DECIMAL_HINT);
      for (const [label] of fields) {
        expect(descriptions(screen.getByLabelText(`Synthetic ${label}`))).toEqual([hint]);
      }
      fireEvent.click(screen.getByRole("button", { name: "Add analyte" }));
      expect(screen.getAllByText(DECIMAL_HINT)).toHaveLength(2);
      const secondHint = descriptions(screen.getByLabelText("Analyte value"))[0];
      expect(secondHint).not.toBe(hint);
      expect(secondHint?.textContent).toBe(DECIMAL_HINT);
      for (const [label] of fields) {
        expect(descriptions(screen.getByLabelText(`Analyte ${label}`))).toEqual([secondHint]);
      }
      fireEvent.click(screen.getByRole("button", { name: "Add text result" }));
      expect(screen.getAllByText(DECIMAL_HINT)).toHaveLength(2);
      expect(descriptions(screen.getByLabelText("Analyte result"))).toEqual([]);
      fireEvent.click(screen.getAllByRole("button", { name: "Remove analyte" })[0]);
      expect(screen.getAllByText(DECIMAL_HINT)).toHaveLength(1);
      for (const [label] of fields) {
        expect(descriptions(screen.getByLabelText(`Analyte ${label}`))).toEqual([screen.getByText(DECIMAL_HINT)]);
      }
    });
    it.each(VALID_DECIMAL_FORMS)(`${source}: commaAndDotReachTheRealSave %j`, async (raw, expected) => {
      const { create, update, save } = synthetic(source);
      for (const [label] of fields) {
        const field = screen.getByLabelText(`Synthetic ${label}`);
        fireEvent.change(field, { target: { value: raw } });
        fireEvent.blur(field);
        expect(field).toHaveProperty("value", raw);
        expect(descriptions(field)).toEqual([screen.getByText(DECIMAL_HINT)]);
      }
      expect(screen.getByText("Normal")).toBeTruthy();
      save();
      const spy = source === "edit" ? update : create;
      await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
      const body = source === "edit" ? update.mock.calls[0][2] : create.mock.calls[0][1];
      expect(body.results).toEqual([expect.objectContaining({ value: expected, ref_low: expected, ref_high: expected })]);
    });
    it.each(fields)(`${source}: malformedNonblankBlocksTheRealSave %s`, async (label) => {
      const { create, update, save } = synthetic(source);
      fireEvent.change(screen.getByLabelText("Synthetic value"), { target: { value: "1" } });
      const field = screen.getByLabelText(`Synthetic ${label}`);
      for (const raw of INVALID_DECIMAL_FORMS) {
        fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field); save();
        expect(field).toHaveProperty("value", raw);
        expect(field.getAttribute("aria-invalid")).toBe("true");
        const hint = screen.getByText(DECIMAL_HINT);
        const error = screen.getByRole("alert");
        expect(error.textContent).toMatch(/Enter a number/);
        expect(descriptions(field)).toEqual([hint, error]);
        for (const [otherLabel] of fields.filter(([other]) => other !== label)) {
          expect(descriptions(screen.getByLabelText(`Synthetic ${otherLabel}`))).toEqual([hint]);
        }
        expect(create).not.toHaveBeenCalled(); expect(update).not.toHaveBeenCalled();
      }
      fireEvent.change(field, { target: { value: "6,2" } }); save();
      await waitFor(() => expect(source === "edit" ? update : create).toHaveBeenCalledTimes(1));
    });
  }
  it.each([0.0001, 1e-7, 6.2, 1e20, -0.5, -0, Number.MIN_VALUE])("prefillRoundTripsWithoutExponent %s", async (value) => {
    const { update, save } = synthetic("edit", value);
    for (const [label] of fields) expect(screen.getByLabelText(`Synthetic ${label}`)).toHaveProperty("value", formatDecimalInput(value));
    save();
    await waitFor(() => expect(update).toHaveBeenCalledTimes(1));
    expect(update.mock.calls[0][2].results).toEqual([expect.objectContaining({ value, ref_low: value, ref_high: value })]);
  });
  it("blankKeepsExistingMeaning for optional references and an unused new row", async () => {
    const { create, save } = synthetic();
    for (const label of ["reference low", "reference high"]) fireEvent.change(screen.getByLabelText(`Synthetic ${label}`), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Add analyte" }));
    save();
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(create.mock.calls[0][1].results).toEqual([expect.objectContaining({ value: 1, ref_low: undefined, ref_high: undefined })]);
  });
});

describe("lab review reference units", () => {
  it("leaves an unsupported catalog conversion blank and never flags 35 mmol/mol against 5.7 percent", async () => {
    const create = review("mmol/mol");
    expect((screen.getByLabelText("HbA1c reference high") as HTMLInputElement).value).toBe("");
    // The preview chip (a span); the report-flag <select> also lists a "High" option.
    expect(screen.queryByText("High", { selector: "span" })).toBeNull();
    expect(create).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Save results" }));
    await waitFor(() => expect(create).toHaveBeenCalledWith("f1", expect.objectContaining({
      results: [expect.objectContaining({ value: 35, unit: "mmol/mol", ref_high: undefined })],
    }), expect.any(Object)));
  });

  it("converts a catalog limit with the existing conversion factors", () => {
    review("%", null, "mmol/mol", 42);
    expect(Number((screen.getByLabelText("HbA1c reference high") as HTMLInputElement).value))
      .toBeCloseTo(42 / 10.929 + 2.15, 8);
  });

  it("preserves the report's printed range and same-unit catalog defaults", () => {
    review("mmol/mol", 41);
    expect((screen.getByLabelText("HbA1c reference high") as HTMLInputElement).value).toBe("41");
  });

  it("uses the catalog range when the units agree", () => {
    review("%");
    expect((screen.getByLabelText("HbA1c reference high") as HTMLInputElement).value).toBe("5.7");
  });
});

// Every row records where its range came from and the report's own
// flag. TWIN: Android/iOS AddLabPanelDialog row state (refSource / reportFlag).
describe("lab range sources and the report's flag", () => {
  const sourceCatalog = {
    analytes: [{ key: "potassium", label: "Potassium", unit: "mmol/L", ref_low: 3.5, ref_high: 5.1, category: "Renal" }],
    panels: [{ key: "lipid", label: "Electrolytes", analytes: ["potassium"] }],
  } as LabCatalog;
  function open(props: { panel?: LabPanel; catalog?: LabCatalog } = {}) {
    const create = vi.spyOn(api, "createLabPanel").mockResolvedValue(demoLabPanels[0]);
    const update = vi.spyOn(api, "updateLabPanel").mockResolvedValue(demoLabPanels[0]);
    render(<QueryClientProvider client={createQueryClient()}><ResolvedFlagFixture familyId="f1"><AddLabPanelDialog
      familyId="f1" member={demoMembers[0]} catalog={props.catalog ?? sourceCatalog} panel={props.panel} open
    /></ResolvedFlagFixture></QueryClientProvider>);
    const save = () => fireEvent.click(screen.getByRole("button", { name: props.panel ? "Save changes" : "Save results" }));
    const sent = async () => {
      const spy = props.panel ? update : create;
      await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
      // As the wire carries it: an undefined field is omitted, exactly as JSON drops it.
      const body = props.panel ? update.mock.calls[0][2] : create.mock.calls[0][1];
      return JSON.parse(JSON.stringify(body)).results as Record<string, unknown>[];
    };
    return { save, sent };
  }
  const flagSelect = () => screen.getByRole("combobox", { name: /Flag on the report/ }) as HTMLSelectElement;

  it("no longer promises automatic flagging in its intro", () => {
    open();
    expect(screen.getByText(`For ${demoMembers[0].display_name}. ${LAB_DIALOG_INTRO}`)).toBeTruthy();
  });

  it("sends a template row's untouched range as suggested", async () => {
    const { save, sent } = open();
    fireEvent.change(screen.getByLabelText("Potassium value"), { target: { value: "4.2" } });
    save();
    expect((await sent())[0]).toMatchObject({ ref_low: 3.5, ref_high: 5.1, ref_source: "suggested" });
  });

  it.each(["reference low", "reference high"])("sends a range the person typed into (%s) as user", async (field) => {
    const { save, sent } = open();
    fireEvent.change(screen.getByLabelText("Potassium value"), { target: { value: "4.2" } });
    fireEvent.change(screen.getByLabelText(`Potassium ${field}`), { target: { value: "3.6" } });
    save();
    expect((await sent())[0]).toMatchObject({ ref_source: "user" });
  });

  // Review 2026-11-15: a suggestion holds only in a unit it can be stated in. Retyping the unit
  // of a template row used to keep 3.5–5.1 (mmol/L) beside a mg/dL value, labelled ours, and the
  // server then flagged 95 mg/dL "high" against it.
  it("drops a suggested range when the unit changes to one it cannot be stated in", async () => {
    const { save, sent } = open();
    fireEvent.change(screen.getByLabelText("Potassium value"), { target: { value: "95" } });
    fireEvent.change(screen.getByLabelText("Potassium unit"), { target: { value: "mg/dL" } });
    expect((screen.getByLabelText("Potassium reference low") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Potassium reference high") as HTMLInputElement).value).toBe("");
    expect(screen.queryByText("High", { selector: "span" })).toBeNull();
    save();
    const [row] = await sent();
    expect(row).toMatchObject({ value: 95, unit: "mg/dL", ref_source: null });
    expect(row).not.toHaveProperty("ref_low");
    expect(row).not.toHaveProperty("ref_high");
  });

  it("restores the suggestion when the unit returns to the catalogue's", async () => {
    const { save, sent } = open();
    fireEvent.change(screen.getByLabelText("Potassium value"), { target: { value: "4.2" } });
    fireEvent.change(screen.getByLabelText("Potassium unit"), { target: { value: "mmol/" } });
    fireEvent.change(screen.getByLabelText("Potassium unit"), { target: { value: "mmol/l" } });
    save();
    expect((await sent())[0]).toMatchObject({ unit: "mmol/l", ref_low: 3.5, ref_high: 5.1, ref_source: "suggested" });
  });

  it("keeps a range the person typed when the unit changes", async () => {
    const { save, sent } = open();
    fireEvent.change(screen.getByLabelText("Potassium value"), { target: { value: "16" } });
    fireEvent.change(screen.getByLabelText("Potassium reference low"), { target: { value: "13" } });
    fireEvent.change(screen.getByLabelText("Potassium reference high"), { target: { value: "20" } });
    fireEvent.change(screen.getByLabelText("Potassium unit"), { target: { value: "mg/dL" } });
    save();
    expect((await sent())[0]).toMatchObject({ unit: "mg/dL", ref_low: 13, ref_high: 20, ref_source: "user" });
  });

  it("sends a null source for a row cleared of its range", async () => {
    const { save, sent } = open();
    fireEvent.change(screen.getByLabelText("Potassium value"), { target: { value: "4.2" } });
    fireEvent.change(screen.getByLabelText("Potassium reference low"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Potassium reference high"), { target: { value: "" } });
    save();
    const [row] = await sent();
    expect(row).toHaveProperty("ref_source", null);
  });

  it("records the report's own flag, previews it and offers the six choices in order", async () => {
    const { save, sent } = open();
    expect([...flagSelect().options].map((o) => [o.value, o.textContent])).toEqual([
      ["", REPORT_FLAG_NOT_MARKED],
      ...REPORT_FLAG_OPTIONS.map((f) => [f, FLAG_LABEL[f]]),
    ]);
    expect(flagSelect().value).toBe("");
    fireEvent.change(screen.getByLabelText("Potassium value"), { target: { value: "6.9" } });
    // The range alone says high — never critical from our catalogue.
    expect(screen.getByText("High", { selector: "span" })).toBeTruthy();
    fireEvent.change(flagSelect(), { target: { value: "critical_high" } });
    expect(screen.getByText("Critical high", { selector: "span" })).toBeTruthy();
    save();
    expect((await sent())[0]).toMatchObject({ flag: "critical_high" });
  });

  it("sends an Expected result the person typed on a text row as user", async () => {
    const { save, sent } = open();
    fireEvent.change(screen.getByLabelText("Potassium value"), { target: { value: "4.2" } });
    fireEvent.click(screen.getByRole("button", { name: "Add text result" }));
    fireEvent.change(screen.getByLabelText("Analyte name"), { target: { value: "Hep C antibody" } });
    fireEvent.change(screen.getByLabelText("Hep C antibody result"), { target: { value: "Non-reactive" } });
    fireEvent.change(screen.getByLabelText("Hep C antibody expected result"), { target: { value: "Non-reactive" } });
    save();
    const rows = await sent();
    expect(rows[1]).toMatchObject({ analyte: "hep_c_antibody", value_text: "Non-reactive", ref_text: "Non-reactive", ref_source: "user" });
  });

  it("sends no flag while the report's flag is not marked", async () => {
    const { save, sent } = open();
    fireEvent.change(screen.getByLabelText("Potassium value"), { target: { value: "6.9" } });
    save();
    expect((await sent())[0]).not.toHaveProperty("flag");
  });

  it("keeps a saved row's report flag and range source on an untouched save", async () => {
    const panel = { ...demoLabPanels[0], results: [{ ...demoLabPanels[0].results[0], analyte: "potassium",
      value: 6.9, unit: "mmol/L", ref_low: 3.6, ref_high: 5.2, flag: "high" as const,
      report_flag: "high" as const, ref_source: "report" as const }] };
    const { save, sent } = open({ panel });
    expect(flagSelect().value).toBe("high");
    save();
    expect((await sent())[0]).toMatchObject({ flag: "high", ref_low: 3.6, ref_high: 5.2, ref_source: "report" });
  });

  it.each(["normal", "indeterminate"] as const)("opens a stored %s report flag as Not marked", async (stored) => {
    const panel = { ...demoLabPanels[0], results: [{ ...demoLabPanels[0].results[0], analyte: "potassium",
      value: 4.2, unit: "mmol/L", ref_low: 3.5, ref_high: 5.1, flag: stored, report_flag: stored, ref_source: null }] };
    const { save, sent } = open({ panel });
    expect(flagSelect().value).toBe("");
    save();
    const [row] = await sent();
    expect(row).not.toHaveProperty("flag");
    // An old result's unknown source stays unknown — never guessed.
    expect(row).toHaveProperty("ref_source", null);
  });
});

describe("lab review range sources", () => {
  const firstResult = (create: ReturnType<typeof review>) =>
    (create.mock.calls[0][1] as { results: Record<string, unknown>[] }).results[0];
  it("sends a printed range as the report's", async () => {
    const create = review("mmol/mol", 41);
    fireEvent.click(screen.getByRole("button", { name: "Save results" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(firstResult(create)).toMatchObject({ ref_high: 41, ref_source: "report" });
  });

  it("sends the catalogue fallback as suggested", async () => {
    const create = review("%");
    fireEvent.click(screen.getByRole("button", { name: "Save results" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(firstResult(create)).toMatchObject({ ref_high: 5.7, ref_source: "suggested" });
  });

  // TWIN: Android LabRangeSourceEditorTest ↔ iOS LabDisplayRegressionTests.
  it.each([
    { read: { ref_text: "< 5" }, expected: "< 5", ref: { ref_text: "< 5", ref_source: "report" } },
    { read: { range_unread: true }, expected: "", ref: { ref_source: null } },
  ])("keeps a result printed only as a limit as text: $expected", async ({ read, expected, ref }) => {
    const create = vi.spyOn(api, "createLabPanel").mockResolvedValue({} as never);
    render(<QueryClientProvider client={createQueryClient()}><MemoryRouter>
      <ResolvedFlagFixture familyId="f1"><AddLabPanelDialog familyId="f1" member={{ id: "m1" } as Member}
        catalog={{ analytes: [{ key: "crp", label: "CRP", unit: "mg/L", ref_low: null, ref_high: 5, category: "Inflammation" }],
          panels: [{ key: "custom", label: "Test results", analytes: [] }] } as LabCatalog}
        seed={{ panelType: "custom", documentId: "d1", collectedOn: "2026-08-14", results: [{ analyte: "crp", analyte_label: "CRP",
          value: null, value_text: "< 0.5", unit: "mg/L", ...read }] as never }}
        open onOpenChange={() => {}} /></ResolvedFlagFixture>
    </MemoryRouter></QueryClientProvider>);
    expect((screen.getByLabelText("CRP result") as HTMLInputElement).value).toBe("< 0.5 mg/L");
    expect((screen.getByLabelText("CRP expected result") as HTMLInputElement).value).toBe(expected);
    expect(screen.getByText(FLAG_LABEL.indeterminate)).toBeTruthy();
    expect(screen.queryAllByText(RANGE_UNREAD_NOTE)).toHaveLength(expected ? 0 : 1);
    fireEvent.click(screen.getByRole("button", { name: "Save results" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(JSON.parse(JSON.stringify(create.mock.calls[0][1])).results).toEqual([{ analyte: "crp", value_text: "< 0.5 mg/L", ...ref }]);
  });

  it("asks for a report's unknown collection date instead of using today", async () => {
    const create = vi.spyOn(api, "createLabPanel").mockResolvedValue({} as never);
    render(<QueryClientProvider client={createQueryClient()}><MemoryRouter>
      <ResolvedFlagFixture familyId="f1"><AddLabPanelDialog familyId="f1" member={{ id: "m1" } as Member}
        catalog={{ analytes: [], panels: [{ key: "custom", label: "Test results", analytes: [] }] } as LabCatalog}
        seed={{ panelType: "custom", documentId: "d1", collectedOn: null, results: [{ analyte: "alt", analyte_label: "ALT",
          value: 30, unit: "U/L" }] as never }}
        open onOpenChange={() => {}} /></ResolvedFlagFixture>
    </MemoryRouter></QueryClientProvider>);
    const date = document.getElementById("lp-date") as HTMLInputElement;
    expect(date.value).toBe("");
    expect(screen.getByText(COLLECTION_DATE_NEEDED)).toBeTruthy();
    const save = screen.getByRole("button", { name: "Save results" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.change(date, { target: { value: "2026-08-14" } });
    expect(screen.queryByText(COLLECTION_DATE_NEEDED)).toBeNull();
    fireEvent.click(save);
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(JSON.parse(JSON.stringify(create.mock.calls[0][1])).collected_on).toBe("2026-08-14");
  });

  it("keeps a one-sided printed range whole and never borrows the catalogue's other side", async () => {
    const create = vi.spyOn(api, "createLabPanel").mockResolvedValue({} as never);
    render(<QueryClientProvider client={createQueryClient()}><MemoryRouter>
      <ResolvedFlagFixture familyId="f1"><AddLabPanelDialog familyId="f1" member={{ id: "m1" } as Member}
        catalog={{ analytes: [{ key: "alt", label: "ALT", unit: "U/L", ref_low: 7, ref_high: 56, category: "Liver" }],
          panels: [{ key: "custom", label: "Test results", analytes: [] }] } as LabCatalog}
        seed={{ panelType: "custom", documentId: "d1", collectedOn: "2026-08-14", results: [{ analyte: "alt", analyte_label: "ALT",
          value: 30, unit: "U/L", ref_low: null, ref_high: 41 }] as never }}
        open onOpenChange={() => {}} /></ResolvedFlagFixture>
    </MemoryRouter></QueryClientProvider>);
    expect((screen.getByLabelText("ALT reference low") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("ALT reference high") as HTMLInputElement).value).toBe("41");
    fireEvent.click(screen.getByRole("button", { name: "Save results" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    const [row] = JSON.parse(JSON.stringify(create.mock.calls[0][1])).results;
    expect(row).toMatchObject({ ref_high: 41, ref_source: "report" });
    expect(row).not.toHaveProperty("ref_low");
  });

  it.each([
    // The report's own marker is recorded; a printed range we couldn't read is never replaced by ours.
    { name: "a read flag", extra: { ref_high: 41, report_flag: "high" }, high: "41", flag: "high", source: "report" },
    { name: "an unread range", extra: { range_unread: true }, high: "", flag: undefined, source: null },
  ])("seeds $name from the report", async ({ extra, high, flag, source }) => {
    const create = vi.spyOn(api, "createLabPanel").mockResolvedValue({} as never);
    render(<QueryClientProvider client={createQueryClient()}><MemoryRouter>
      <ResolvedFlagFixture familyId="f1"><AddLabPanelDialog familyId="f1" member={{ id: "m1" } as Member}
        catalog={{ analytes: [{ key: "alt", label: "ALT", unit: "U/L", ref_low: 7, ref_high: 56, category: "Liver" }],
          panels: [{ key: "custom", label: "Test results", analytes: [] }] } as LabCatalog}
        seed={{ panelType: "custom", documentId: "d1", collectedOn: "2026-08-14", results: [{ analyte: "alt", analyte_label: "ALT",
          value: 52, unit: "U/L", ...extra }] as never }}
        open onOpenChange={() => {}} /></ResolvedFlagFixture>
    </MemoryRouter></QueryClientProvider>);
    expect((screen.getByLabelText("ALT reference low") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("ALT reference high") as HTMLInputElement).value).toBe(high);
    expect(screen.queryAllByText(RANGE_UNREAD_NOTE)).toHaveLength(extra.range_unread ? 1 : 0);
    if (extra.range_unread) {
      fireEvent.change(screen.getByLabelText(`ALT: ${REPORT_FLAG_LABEL}`), { target: { value: "low" } });
      expect(screen.queryByText(RANGE_UNREAD_NOTE)).toBeNull();
      fireEvent.change(screen.getByLabelText(`ALT: ${REPORT_FLAG_LABEL}`), { target: { value: "" } });
    }
    fireEvent.click(screen.getByRole("button", { name: "Save results" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    const [row] = JSON.parse(JSON.stringify(create.mock.calls[0][1])).results;
    expect(row.flag ?? undefined).toBe(flag);
    expect(row.ref_source).toBe(source);
  });

  it("sends no source when neither the report nor a convertible catalogue range filled the row", async () => {
    const create = review("mmol/mol");
    fireEvent.click(screen.getByRole("button", { name: "Save results" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(firstResult(create)).toHaveProperty("ref_source", null);
  });
});
