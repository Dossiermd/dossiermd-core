import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { AddRecordDialog } from "./AddRecordDialog";
import type { ConditionConcept, Member, RecordType } from "@/lib/types";

const state = vi.hoisted(() => ({ unitUsage: vi.fn(), conditionCatalog: vi.fn(), createRecord: vi.fn(), listRecords: vi.fn() }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api", async original => ({
  ...await original<typeof import("@/lib/api")>(),
  ApiError: class extends Error {},
  api: state,
}));
const concept = (label: string, icd10 = "", snomed = "", category = "Condition"): ConditionConcept =>
  ({ label, icd10, snomed, loinc: "", category });
const mi = [concept("Myocardial infarction"), concept("Acute myocardial infarction", "I21.9"), concept("Previous myocardial infarction", "I25.2")];
const diabetes = concept("Type 2 diabetes mellitus", "E11", "44054006");
const allergies = [concept("Tree nut allergy", "Z91.018", "91934008", "Allergy"), concept("Milk allergy", "Z91.011", "", "Allergy"), concept("Peanut allergy", "Z91.010", "91935009", "Allergy")];
const failure = "Couldn't load coded suggestions. Try again, or save as free text.";
const member = { id: "m1", display_name: "Alex", is_self: true } as Member;
let qc: QueryClient;
function renderRecordDialog(extra: { familyId?: string; member?: Member; defaultType?: RecordType; defaultTitle?: string; allowedTypes?: RecordType[] } = {}) {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const view = (props = extra) => <QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f1"><AddRecordDialog familyId="f1" member={member} {...props} /></ResolvedFlagFixture></QueryClientProvider>;
  const rendered = render(view());
  fireEvent.click(screen.getByRole("button", { name: "Add record" }));
  return { ...rendered, switchScope: (props: typeof extra) => rendered.rerender(view(props)) };
}
const titleInput = () => screen.getByRole("combobox", { name: "Condition" });
const status = () => screen.getByRole("status", { name: "Coding status" });
async function choose(label = "Previous myocardial infarction", query = "heart attack", input = titleInput()) {
  fireEvent.change(input, { target: { value: query } });
  fireEvent.mouseDown(await screen.findByRole("option", { name: new RegExp(label) }));
}
// New records start with the date unknown; choosing "Date" reveals the account-format day input.
function date() {
  fireEvent.click(screen.getByRole("radio", { name: "Date" }));
  fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2020-04-03" } });
}
async function save() {
  date();
  fireEvent.click(screen.getByRole("button", { name: "Save record" }));
  await waitFor(() => expect(state.createRecord).toHaveBeenCalledTimes(1));
  return state.createRecord.mock.calls[0][1];
}
function uncoded(payload: Record<string, unknown>) {
  for (const key of ["code_system", "code", "code_display"]) expect(payload[key]).toBeUndefined();
}
async function accessible() {
  const { violations } = await axe.run(screen.getByRole("dialog"), { rules: { "color-contrast": { enabled: false }, region: { enabled: false } } });
  expect(violations.map(v => `${v.id}: ${v.help}`)).toEqual([]);
}
beforeEach(() => {
  state.unitUsage.mockReset().mockResolvedValue({ preferred_taxonomy: "icd10", default_private: false });
  state.conditionCatalog.mockReset().mockImplementation(async (_family, { q, category }) => ({ concepts: q === "heart attack" ? mi : category === "Allergy" ? allergies : q === "diabetes" ? [diabetes] : [] }));
  state.createRecord.mockReset().mockResolvedValue({ id: "r1" });
  state.listRecords.mockReset().mockResolvedValue([]);
});
afterEach(() => { cleanup(); qc?.clear(); axe.teardown(); });

it.each([undefined, false, true])("freezes the displayed privacy value through retry: %s", async privacy => {
  state.unitUsage.mockReturnValue(new Promise(() => {}));
  state.createRecord.mockRejectedValueOnce(new Error("response lost"));
  renderRecordDialog({ defaultTitle: "Frozen privacy" });
  if (privacy !== undefined) {
    await act(async () => { qc.setQueryData(["usage", "f1"], { default_private: privacy }); });
  }
  fireEvent.click(screen.getByRole("button", { name: "Hereditary & privacy" }));
  if (privacy !== undefined) await waitFor(() => expect(screen.getByRole("switch", { name: "Keep private" }).getAttribute("aria-checked")).toBe(String(privacy)));
  const first = await save();
  // An untouched "off" is left to the server, which applies the default as it is by then.
  expect(first.exclude_from_processing).toBe(privacy || undefined);
  if (!privacy) expect(JSON.parse(JSON.stringify(first))).not.toHaveProperty("exclude_from_processing");
  await screen.findByRole("button", { name: "Retry" });
  await act(async () => { qc.setQueryData(["usage", "f1"], { default_private: privacy !== true }); });
  expect(screen.getByRole("switch", { name: "Keep private" }).closest("fieldset")?.disabled).toBe(true);
  expect(screen.getByRole("switch", { name: "Keep private" }).getAttribute("aria-checked")).toBe(String(privacy === true));
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(state.createRecord).toHaveBeenCalledTimes(2));
  expect(state.createRecord.mock.calls[1]).toEqual(state.createRecord.mock.calls[0]);
});

it("names the save in text while the keyed write is on the wire", async () => {
  // Text on the disabled button, not just a spinner, so a screen reader announces the busy state.
  let land!: (value: { id: string }) => void;
  state.createRecord.mockReturnValueOnce(new Promise(resolve => { land = resolve; }));
  renderRecordDialog({ defaultTitle: "Busy label" });
  date();
  fireEvent.click(screen.getByRole("button", { name: "Save record" }));
  const busy = await screen.findByRole("button", { name: "Saving…" }) as HTMLButtonElement;
  expect(busy.disabled).toBe(true);
  expect(screen.queryByRole("button", { name: "Save record" })).toBeNull();
  await act(async () => { land({ id: "r1" }); });
});

it("keeps an explicit privacy choice when the family default arrives late", async () => {
  state.unitUsage.mockReturnValue(new Promise(() => {}));
  renderRecordDialog({ defaultTitle: "Explicit privacy" });
  fireEvent.click(screen.getByRole("button", { name: "Hereditary & privacy" }));
  const privacy = screen.getByRole("switch", { name: "Keep private" });
  fireEvent.click(privacy); fireEvent.click(privacy);
  await act(async () => { qc.setQueryData(["usage", "f1"], { default_private: true }); });
  expect(privacy.getAttribute("aria-checked")).toBe("false");
  expect((await save()).exclude_from_processing).toBe(false);
});

it("saves the chosen canonical heart-attack result rather than the alias", async () => {
  renderRecordDialog(); await choose();
  expect(await save()).toMatchObject({ title: mi[2].label, code_system: "icd10", code: "I25.2", code_display: mi[2].label, occurred_on: "2020-04-03" });
  expect(state.conditionCatalog).toHaveBeenCalledWith("f1", { q: "heart attack", category: "Condition" }, expect.any(AbortSignal));
});
it.each(["heart attack", "Myocardial infarction"])("aliasIsNotAnAutomaticChoice: %s", async (title) => {
  renderRecordDialog();
  if (title === "heart attack") { fireEvent.change(titleInput(), { target: { value: title } }); await screen.findByRole("option", { name: /Previous myocardial/ }); }
  else await choose(title);
  uncoded(await save());
});
it.each(mi.map(c => [c.label]))("snomedGenericChoice: %s", async label => {
  state.unitUsage.mockResolvedValue({ preferred_taxonomy: "snomed" }); renderRecordDialog(); await choose(label);
  expect(screen.getByRole("button", { name: "Save as free text" })).toBeTruthy(); uncoded(await save());
});
it("snomedSupportedChoice", async () => {
  state.unitUsage.mockResolvedValue({ preferred_taxonomy: "snomed" }); renderRecordDialog(); await choose(diabetes.label, "diabetes");
  expect(await save()).toMatchObject({ code_system: "snomed", code: "44054006", code_display: diabetes.label });
});
it.each(allergies)("treeNutMilkPeanutRemainDistinct: $label", async row => {
  renderRecordDialog({ defaultType: "allergy", allowedTypes: ["allergy"] });
  await choose(row.label, "allergy", screen.getByLabelText("Allergy"));
  date();
  fireEvent.click(screen.getByRole("button", { name: "Save record" }));
  await waitFor(() => expect(state.createRecord).toHaveBeenCalledTimes(1));
  expect(state.createRecord.mock.calls[0][1]).toMatchObject({ code: row.icd10, code_display: row.label });
});
it("failureAfterChoicePreservesCoding", async () => {
  state.conditionCatalog.mockImplementation(async (_f, { q }) => { if (q === mi[2].label) throw new Error("503"); return { concepts: mi }; });
  renderRecordDialog(); await choose();
  expect((await screen.findByRole("alert")).textContent).toBe(failure);
  expect(status().textContent).toContain("I25.2");
  expect(await save()).toMatchObject({ title: mi[2].label, code: "I25.2" });
});
it.each(["none", "loinc", "unknown"])("noneAndUnsupportedRemainFreeText: %s", async taxonomy => {
  state.unitUsage.mockResolvedValue({ preferred_taxonomy: taxonomy }); renderRecordDialog(); await choose();
  expect(screen.getByRole("button", { name: "Save as free text" })).toBeTruthy(); uncoded(await save());
});
it.each(["person", "family", "type", "taxonomy", "title"])("choiceDoesNotCrossScope: %s", async scope => {
  const view = renderRecordDialog(); await choose(); expect(status().textContent).toContain("I25.2");
  if (scope === "person") view.switchScope({ member: { ...member, id: "m2" } });
  if (scope === "family") view.switchScope({ familyId: "f2" });
  if (scope === "type") fireEvent.change(screen.getByLabelText("Type"), { target: { value: "procedure" } });
  if (scope === "taxonomy") await act(async () => { qc.setQueryData(["usage", "f1"], { preferred_taxonomy: "snomed" }); });
  if (scope === "title") fireEvent.change(titleInput(), { target: { value: "Another condition" } });
  if (scope !== "type") await waitFor(() => expect(status().textContent).not.toContain("I25.2"));
  // Return to the old scope: the previous choice cannot revive.
  if (scope === "person" || scope === "family") {
    view.switchScope({});
    fireEvent.change(titleInput(), { target: { value: "Another condition" } });
  }
  if (scope === "type") fireEvent.change(screen.getByLabelText("Type"), { target: { value: "condition" } });
  uncoded(await save());
});
it.each(["person", "taxonomy"])("choiceDoesNotCrossScope: ignores a late old-%s response and announcement", async scope => {
  const resolvers: Array<(data: { concepts: ConditionConcept[] }) => void> = [];
  state.conditionCatalog.mockImplementation((_f, { q }) => q === mi[2].label
    ? new Promise(resolve => { resolvers.push(resolve); }) : Promise.resolve({ concepts: mi }));
  const view = renderRecordDialog(); await choose();
  await waitFor(() => expect(resolvers).toHaveLength(1));
  const resolveOld = resolvers[0];
  if (scope === "person") view.switchScope({ member: { ...member, id: "m2" } });
  else await act(async () => { qc.setQueryData(["usage", "f1"], { preferred_taxonomy: "snomed" }); });
  await waitFor(() => expect(resolvers).toHaveLength(2));
  // Settle only the old scope. The new scope's request is still pending.
  await act(async () => resolveOld({ concepts: [mi[2]] }));
  expect(screen.queryByRole("option", { name: /Previous myocardial/ })).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(status().textContent).not.toContain("I25.2");
  if (scope === "person") fireEvent.change(titleInput(), { target: { value: "Another condition" } });
  uncoded(await save());
});
it.each(["  PREVIOUS   myocardial infarction  ", "PREVIOUS\u00a0myocardial infarction", "\ufeffPREVIOUS\u0085myocardial infarction"])("Unicode case and whitespace retain the same-scope choice: %s", async title => {
  renderRecordDialog(); await choose();
  fireEvent.change(titleInput(), { target: { value: title } });
  expect(status().textContent).toContain("I25.2"); expect(await save()).toMatchObject({ code: "I25.2", code_display: mi[2].label });
});
it.each([false, true])("deliberateFreeTextAfterFailure: selection=%s", async selected => {
  state.conditionCatalog.mockImplementation(async (_f, { q }) => { if (q === "heart attack") return { concepts: mi }; throw new Error("503"); });
  renderRecordDialog();
  if (selected) await choose(); else fireEvent.change(titleInput(), { target: { value: "Custom diagnosis" } });
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Try again" })); await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Save as free text" }));
  expect(status().textContent).toContain("Saved as free text"); uncoded(await save());
});

async function keyboardChoose(user: ReturnType<typeof userEvent.setup>) {
  await user.type(titleInput(), "heart attack");
  await screen.findByRole("option", { name: /Previous myocardial/ });
  await user.keyboard("{ArrowDown}{ArrowDown}");
  expect(screen.getByRole("option", { name: /Previous myocardial/ }).getAttribute("aria-selected")).toBe("true");
  await user.keyboard("{Enter}");
  expect(document.activeElement).toBe(titleInput());
  expect(titleInput()).toHaveProperty("value", mi[2].label);
  expect(state.createRecord).not.toHaveBeenCalled();
}
it("keyboardSelectionAnnouncesCoding", async () => {
  const user = userEvent.setup(); renderRecordDialog(); await keyboardChoose(user);
  expect(status().textContent).toContain("I25.2"); expect(await save()).toMatchObject({ code: "I25.2" });
});
it("keyboardRetryPreservesDraftAndAnnouncesFailure", async () => {
  let recovered = false;
  state.conditionCatalog.mockImplementation(async (_f, { q }) => { if (q === mi[2].label && !recovered) throw new Error("503"); return { concepts: mi }; });
  const user = userEvent.setup(); renderRecordDialog(); date(); await keyboardChoose(user);
  expect((await screen.findByRole("alert")).textContent).toBe(failure);
  await user.tab(); const retry = screen.getByRole("button", { name: "Try again" }); expect(document.activeElement).toBe(retry);
  const count = state.conditionCatalog.mock.calls.length;
  await user.keyboard("{Enter}");
  await waitFor(() => expect(state.conditionCatalog.mock.calls.length).toBe(count + 1));
  await screen.findByRole("alert"); expect(document.activeElement).toBe(retry);
  expect(state.conditionCatalog.mock.calls[state.conditionCatalog.mock.calls.length - 1].slice(0, 2)).toEqual(["f1", { q: mi[2].label, category: "Condition" }]);
  await user.tab(); expect(document.activeElement).toBe(screen.getByRole("button", { name: "Save as free text" }));
  await user.tab({ shift: true }); expect(document.activeElement).toBe(retry);
  expect(titleInput()).toHaveProperty("value", mi[2].label); expect(screen.getByLabelText("Date")).toHaveProperty("value", "2020-04-03");
  expect(status().textContent).toContain("I25.2"); expect(state.createRecord).not.toHaveBeenCalled();
  recovered = true; await user.keyboard("{Enter}");
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull()); expect(status().textContent).toContain("I25.2");
});
it("keyboardFreeTextClearsCodingAndAnnouncesStatus", async () => {
  state.conditionCatalog.mockImplementation(async (_f, { q }) => { if (q === mi[2].label) throw new Error("503"); return { concepts: mi }; });
  const user = userEvent.setup(); renderRecordDialog(); date(); await keyboardChoose(user); await screen.findByRole("alert");
  await user.tab(); await user.tab(); expect(document.activeElement).toBe(screen.getByRole("button", { name: "Save as free text" }));
  await user.keyboard(" "); expect(status().textContent).toContain("Saved as free text");
  expect(titleInput()).toHaveProperty("value", mi[2].label); expect(screen.getByLabelText("Date")).toHaveProperty("value", "2020-04-03");
  expect(state.createRecord).not.toHaveBeenCalled(); uncoded(await save());
});
it("errorAndCodingStatusHaveAnnouncementSemantics", async () => {
  let recovered = false;
  state.conditionCatalog.mockImplementation(async (_f, { q }) => { if (q === mi[2].label && !recovered) throw new Error("503"); return { concepts: mi }; });
  renderRecordDialog(); await choose(); await screen.findByRole("alert");
  const live = status(); expect(live.getAttribute("aria-live")).toBe("polite"); expect(live.getAttribute("aria-atomic")).toBe("true"); expect(live.textContent).toContain("I25.2");
  for (const name of ["Try again", "Save as free text"]) expect(screen.getByRole("button", { name }).getAttribute("type")).toBe("button");
  await accessible(); recovered = true; fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull()); expect(status()).toBe(live); expect(live.textContent).toContain("I25.2"); await accessible();
  fireEvent.click(screen.getByRole("button", { name: "Save as free text" })); expect(live.textContent).toContain("Saved as free text"); await accessible();
});

it("an exact canonical defaultTitle still offers a selectable result", async () => {
  state.conditionCatalog.mockResolvedValue({ concepts: [mi[2]] });
  renderRecordDialog({ defaultTitle: mi[2].label });
  const option = await screen.findByRole("option", { name: /Previous myocardial infarction/ });
  fireEvent.mouseDown(option);
  expect(await save()).toMatchObject({ code: "I25.2", title: mi[2].label, code_display: mi[2].label });
});

it("excludes the chosen coding from alternatives and restores it for a free-text draft", async () => {
  const current = concept("Type 2 diabetes", "E11.9");
  const sameCode = concept("Type 2 diabetes mellitus", "E11.9");
  const alternative = concept("Type 2 diabetes with retinopathy", "E11.3");
  state.conditionCatalog.mockResolvedValue({ concepts: [current, sameCode, alternative] });
  renderRecordDialog();
  fireEvent.change(titleInput(), { target: { value: "diabetes" } });
  fireEvent.mouseDown(await screen.findByRole("option", { name: /^Type 2 diabetes(?! mellitus| with)/ }));
  await waitFor(() => expect(state.conditionCatalog).toHaveBeenCalledWith("f1", { q: current.label, category: "Condition" }, expect.any(AbortSignal)));
  fireEvent.focus(titleInput());
  expect(await screen.findByRole("option", { name: /Type 2 diabetes with retinopathy/ })).toBeTruthy();
  expect(screen.queryByRole("option", { name: /^Type 2 diabetes(?! mellitus| with)/ })).toBeNull();
  expect(screen.queryByRole("option", { name: /Type 2 diabetes mellitus/ })).toBeNull();
  expect(status().textContent).toContain("Coded as ICD-10 E11.9");

  fireEvent.click(screen.getByRole("button", { name: "Save as free text" }));
  fireEvent.focus(titleInput());
  expect(status().textContent).toContain("Saved as free text");
  fireEvent.mouseDown(await screen.findByRole("option", { name: /^Type 2 diabetes(?! mellitus| with)/ }));
  expect(await save()).toMatchObject({ title: current.label, code_system: "icd10", code: "E11.9", code_display: current.label });
});

const held = (over: Record<string, unknown> = {}) => ({
  id: "held1", member_id: "m1", record_type: "condition", title: "Type 2 diabetes mellitus",
  body: null, occurred_on: null, ended_on: null, code_system: "icd10", code: "E11", code_display: null, ...over,
});

it("marks a condition the person already holds as Already added and refuses a repeat", async () => {
  state.listRecords.mockResolvedValue([held()]);
  renderRecordDialog();
  fireEvent.change(titleInput(), { target: { value: "diabetes" } });
  const option = await screen.findByRole("option", { name: /Type 2 diabetes mellitus/ });
  expect(option.textContent).toContain("Already added");
  fireEvent.mouseDown(option);
  expect(await screen.findByText("Alex already has this condition on their record.")).toBeTruthy();
  expect((screen.getByRole("button", { name: "Save record" }) as HTMLButtonElement).disabled).toBe(true);
  expect(state.listRecords).toHaveBeenCalledWith("f1", { member_id: "m1", record_type: "condition" }, expect.anything());
});

it("lets a resolved earlier episode be added again", async () => {
  state.listRecords.mockResolvedValue([held({ ended_on: "2020-01-01" })]);
  renderRecordDialog({ defaultTitle: "Type 2 diabetes mellitus" });
  await waitFor(() => expect(state.listRecords).toHaveBeenCalled());
  expect(screen.queryByText("Alex already has this condition on their record.")).toBeNull();
  expect((screen.getByRole("button", { name: "Save record" }) as HTMLButtonElement).disabled).toBe(false);
});

it("explains a server condition_exists refusal in plain words", async () => {
  state.createRecord.mockRejectedValueOnce(Object.assign(new Error("That condition is already on this person's record."), {
    status: 409, isApiResponse: true, detail: { code: "condition_exists", record_id: "held1" },
  }));
  renderRecordDialog({ defaultTitle: "Asthma" });
  await save();
  expect((await screen.findByRole("alert")).textContent).toContain("That condition is already on this person's record.");
});

it("allows a resolved episode next to an active one: the dialog's own end date decides", async () => {
  state.listRecords.mockResolvedValue([held({ title: "Depression", code_system: null, code: null })]);
  renderRecordDialog({ defaultTitle: "Depression" });
  expect(await screen.findByText("Alex already has this condition on their record.")).toBeTruthy();
  fireEvent.change(screen.getByLabelText(/Resolved/), { target: { value: "2015-06-01" } });
  await waitFor(() => expect(screen.queryByText("Alex already has this condition on their record.")).toBeNull());
  expect((screen.getByRole("button", { name: "Save record" }) as HTMLButtonElement).disabled).toBe(false);
});
