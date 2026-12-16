import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import {
  emptyRecordFormValue,
  RECORD_COPY,
  recordCreateBody,
  recordFormSavable,
  recordFormValue,
  recordUpdateBody,
  type RecordFormValue,
} from "@/lib/records";
import type { MedicalRecord, RecordType } from "@/lib/types";
import { RecordForm } from "./RecordForm";

const state = vi.hoisted(() => ({ unitUsage: vi.fn(), conditionCatalog: vi.fn(), searchSupplementCatalog: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({ ...await original<typeof import("@/lib/api")>(), api: state }));

const asthma = { label: "Asthma", icd10: "J45", snomed: "195967001", loinc: "", category: "Condition" };
const saved: MedicalRecord = {
  id: "r1", member_id: "m1", record_type: "condition", date_precision: "day", occurred_on: "2020-04-03",
  occurred_year: null, occurred_on_approximate: false, ended_on: null, title: "Type 2 diabetes", body: null,
  exclude_from_processing: false, is_hereditary: false, inheritance_pattern: null,
  code_system: "icd10", code: "E11", code_display: "Type 2 diabetes mellitus", details: null,
};

let current: RecordFormValue;
function Harness({ initial, existing, allowedTypes = ["condition", "procedure", "note"] }: {
  initial: RecordFormValue; existing?: MedicalRecord; allowedTypes?: RecordType[];
}) {
  const [value, setValue] = useState(initial);
  current = value;
  return <RecordForm familyId="f1" member={{ id: "m1" }} value={value} onChange={setValue} existing={existing}
    allowedTypes={allowedTypes} />;
}
function show(props: Parameters<typeof Harness>[0]) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f1">
    <Harness {...props} />
  </ResolvedFlagFixture></QueryClientProvider>);
}
const radio = (name: string) => screen.getByRole("radio", { name });
async function accessible() {
  const { violations } = await axe.run(document.body, { rules: { "color-contrast": { enabled: false }, region: { enabled: false } } });
  expect(violations.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

beforeEach(() => {
  state.unitUsage.mockReset().mockResolvedValue({ preferred_taxonomy: "icd10" });
  state.conditionCatalog.mockReset().mockImplementation(async (_f, { q }: { q: string }) => ({ concepts: q === "asth" ? [asthma] : [] }));
  state.searchSupplementCatalog.mockReset().mockResolvedValue([]);
});
afterEach(() => { cleanup(); axe.teardown(); });

it("starts a new record with the date unknown — never today", async () => {
  show({ initial: emptyRecordFormValue("condition") });
  expect(radio(RECORD_COPY.precisionUnknown).getAttribute("aria-checked")).toBe("true");
  expect(screen.getByRole("radiogroup", { name: "Diagnosed" })).toBeTruthy();
  expect(screen.queryByLabelText("Date")).toBeNull();
  expect(screen.queryByLabelText("Year")).toBeNull();
  expect(recordCreateBody(current, "m1")).toMatchObject({ date_precision: "unknown", occurred_on: null, occurred_year: null, occurred_on_approximate: false });
  await accessible();
});

it("moves between day, year and unknown, keeping what was typed in each mode", async () => {
  show({ initial: emptyRecordFormValue("condition", "Asthma") });
  fireEvent.click(radio("Date"));
  fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2020-04-03" } });
  fireEvent.click(radio("Year only"));
  const year = screen.getByLabelText("Year") as HTMLInputElement;
  expect(year.inputMode).toBe("numeric");
  fireEvent.change(year, { target: { value: "2015" } });
  fireEvent.click(screen.getByRole("switch", { name: "Approximate" }));
  expect(recordCreateBody(current, "m1")).toMatchObject({ date_precision: "year", occurred_year: 2015, occurred_on: null, occurred_on_approximate: true });
  fireEvent.click(radio("Date"));
  expect(screen.getByLabelText("Date")).toHaveProperty("value", "2020-04-03");
  expect(recordCreateBody(current, "m1")).toMatchObject({ date_precision: "day", occurred_on: "2020-04-03", occurred_year: null });
  fireEvent.click(radio(RECORD_COPY.precisionUnknown));
  expect(screen.queryByRole("switch", { name: "Approximate" })).toBeNull();
  expect(recordCreateBody(current, "m1")).toMatchObject({ date_precision: "unknown", occurred_on: null, occurred_year: null, occurred_on_approximate: false });
  fireEvent.click(radio("Year only"));
  expect(screen.getByLabelText("Year")).toHaveProperty("value", "2015");
});

it("announces an invalid year and holds Save", async () => {
  show({ initial: emptyRecordFormValue("note", "Questions") });
  fireEvent.click(radio("Year only"));
  fireEvent.change(screen.getByLabelText("Year"), { target: { value: "20.5" } });
  expect(screen.getByRole("alert").textContent).toBe(RECORD_COPY.invalidDate);
  expect(screen.getByLabelText("Year").getAttribute("aria-describedby")).toBeTruthy();
  expect(recordFormSavable(current)).toBe(false);
  await accessible();
  fireEvent.change(screen.getByLabelText("Year"), { target: { value: "2015" } });
  expect(screen.queryByRole("alert")).toBeNull();
  expect(recordFormSavable(current)).toBe(true);
});

it("names a note and a procedure in their own words", () => {
  show({ initial: emptyRecordFormValue("note") });
  expect(screen.getByLabelText("Title").getAttribute("placeholder")).toBe("e.g. Questions for my next appointment");
  expect(screen.getByRole("radiogroup", { name: "Note date" })).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Type"), { target: { value: "procedure" } });
  expect(screen.getByRole("radiogroup", { name: "Procedure date" })).toBeTruthy();
});

it("codes a new record only from the picked concept and drops it on a type change", async () => {
  show({ initial: emptyRecordFormValue("condition") });
  fireEvent.change(screen.getByRole("combobox", { name: "Condition" }), { target: { value: "asth" } });
  fireEvent.mouseDown(await screen.findByRole("option", { name: /Asthma/ }));
  await waitFor(() => expect(current.concept).toEqual({ code_system: "icd10", code: "J45", code_display: "Asthma" }));
  expect(recordCreateBody(current, "m1")).toMatchObject({ title: "Asthma", code: "J45" });
  fireEvent.change(screen.getByLabelText("Type"), { target: { value: "note" } });
  expect(current.concept).toBeNull();
  expect(recordCreateBody(current, "m1")).not.toHaveProperty("code");
});

it("a case-only edit keeps the saved code, even with the catalogue offline", async () => {
  state.conditionCatalog.mockRejectedValue(new Error("offline"));
  show({ initial: recordFormValue(saved), existing: saved });
  const input = screen.getByRole("combobox", { name: "Condition" });
  fireEvent.change(input, { target: { value: "type 2  DIABETES " } });
  expect(await screen.findByText(RECORD_COPY.codingError)).toBeTruthy();
  expect(current.coding).toBe("preserve");
  expect(screen.getByRole("status", { name: "Coding status" }).textContent).toContain("E11");
  const body = recordUpdateBody(current, saved);
  for (const key of ["code_system", "code", "code_display"]) expect(body).not.toHaveProperty(key);
});

it("a material rename asks for a choice that a catalogue failure never makes", async () => {
  state.conditionCatalog.mockRejectedValue(new Error("offline"));
  show({ initial: recordFormValue(saved), existing: saved });
  fireEvent.change(screen.getByRole("combobox", { name: "Condition" }), { target: { value: "Diabetes" } });
  expect(current.coding).toBe("choice_required");
  expect(recordFormSavable(current)).toBe(false);
  expect(screen.getByText(RECORD_COPY.codingChoiceRequired, { selector: "[role=alert]" })).toBeTruthy();
  await screen.findByText(RECORD_COPY.codingError);
  expect(current.coding).toBe("choice_required");
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: RECORD_COPY.chooseCode }));
  expect(document.activeElement).toBe(screen.getByRole("combobox", { name: "Condition" }));
  await user.click(screen.getByRole("button", { name: RECORD_COPY.saveFreeText }));
  expect(current.coding).toBe("clear");
  expect(recordUpdateBody(current, saved)).toMatchObject({ code_system: null, code: null, code_display: null });
});

it("picking a new concept for a saved record replaces its code", async () => {
  show({ initial: recordFormValue(saved), existing: saved });
  fireEvent.change(screen.getByRole("combobox", { name: "Condition" }), { target: { value: "asth" } });
  expect(current.coding).toBe("choice_required");
  fireEvent.mouseDown(await screen.findByRole("option", { name: /Asthma/ }));
  await waitFor(() => expect(current.coding).toBe("replace"));
  expect(recordUpdateBody(current, saved)).toMatchObject({ title: "Asthma", code_system: "icd10", code: "J45", code_display: "Asthma" });
});

it("ignores a late catalogue answer for another person", async () => {
  let answer!: (value: { concepts: typeof asthma[] }) => void;
  state.conditionCatalog.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = (memberId: string) => <QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f1">
    <Scoped memberId={memberId} />
  </ResolvedFlagFixture></QueryClientProvider>;
  function Scoped({ memberId }: { memberId: string }) {
    const [value, setValue] = useState(() => emptyRecordFormValue("condition"));
    current = value;
    return <RecordForm familyId="f1" member={{ id: memberId }} value={value} onChange={setValue} allowedTypes={["condition"]} />;
  }
  const rendered = render(view("m1"));
  fireEvent.change(screen.getByRole("combobox", { name: "Condition" }), { target: { value: "asth" } });
  await waitFor(() => expect(state.conditionCatalog).toHaveBeenCalled());
  rendered.rerender(view("m2"));
  answer({ concepts: [asthma] });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.queryByRole("option", { name: /Asthma/ })).toBeNull();
  expect(current.concept).toBeNull();
});

// Age at onset and the "Relevant to blood relatives" control are canonical fields.
it("captures an approximate age at onset without inventing a date", async () => {
  show({ initial: emptyRecordFormValue("condition", "Asthma") });
  fireEvent.click(screen.getByRole("button", { name: "Hereditary & privacy" }));
  const onset = screen.getByRole("radiogroup", { name: "Age at onset" });
  const within = (name: string) => [...onset.querySelectorAll('[role="radio"]')].find((r) => r.textContent === name)!;
  expect(within("I don't know").getAttribute("aria-checked")).toBe("true");
  expect(screen.queryByLabelText("Age in years")).toBeNull();
  fireEvent.click(within("Approximate age"));
  expect(recordFormSavable(current)).toBe(false);
  fireEvent.change(screen.getByLabelText("Age in years"), { target: { value: "131" } });
  expect(screen.getByRole("alert").textContent).toBe("Enter an age from 0 to 130, or choose unknown.");
  fireEvent.change(screen.getByLabelText("Age in years"), { target: { value: "42" } });
  expect(screen.queryByRole("alert")).toBeNull();
  expect(recordFormSavable(current)).toBe(true);
  const body = recordCreateBody(current, "m1");
  expect(body).toMatchObject({ onset_age_years: 42, onset_age_precision: "approximate", date_precision: "unknown", occurred_on: null });
  fireEvent.click(within("I don't know"));
  expect(screen.queryByLabelText("Age in years")).toBeNull();
  expect(recordCreateBody(current, "m1")).not.toHaveProperty("onset_age_years");
  await accessible();
});

it("names the hereditary control and keeps Keep private independent", () => {
  show({ initial: emptyRecordFormValue("condition", "Asthma") });
  fireEvent.click(screen.getByRole("button", { name: "Hereditary & privacy" }));
  const hereditary = screen.getByRole("switch", { name: "Relevant to blood relatives" });
  expect(hereditary.getAttribute("aria-checked")).toBe("false");
  expect(screen.getByText(
    "This can help blood relatives understand their family history. Keep private still controls whether it can be shared.",
  )).toBeTruthy();
  fireEvent.click(hereditary);
  const priv = screen.getByRole("switch", { name: "Keep private" }) as HTMLButtonElement;
  expect(priv.disabled).toBe(false);
  fireEvent.click(priv);
  expect(current).toMatchObject({ hereditary: true, priv: true });
});

it("edits a stored onset and clears it deliberately", () => {
  const stored = { ...saved, onset_age_years: 42, onset_age_precision: "years" as const,
    details: { onset_age_years: "42", onset_age_precision: "years" } };
  show({ initial: recordFormValue(stored), existing: stored });
  fireEvent.click(screen.getByRole("button", { name: "Hereditary & privacy" }));
  expect((screen.getByLabelText("Age in years") as HTMLInputElement).value).toBe("42");
  const onset = screen.getByRole("radiogroup", { name: "Age at onset" });
  fireEvent.click([...onset.querySelectorAll('[role="radio"]')].find((r) => r.textContent === "I don't know")!);
  const body = JSON.parse(JSON.stringify(recordUpdateBody(current, stored)));
  expect(body).toMatchObject({ onset_age_years: null, onset_age_precision: "unknown" });
  expect(body.details).toEqual({});
});
