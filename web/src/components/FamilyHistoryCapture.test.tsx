import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import type { Member, Unit } from "@/lib/types";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { CAPTURE_COPY, FamilyHistoryCapture } from "./FamilyHistoryCapture";

// Two explicit saves through the canonical editors. A lost or failed condition save
// keeps the saved relative and retries only the condition, under the same key.
const state = vi.hoisted(() => ({
  createMember: vi.fn(), createRecord: vi.fn(), deleteMember: vi.fn(), createRelationship: vi.fn(),
  listRelationships: vi.fn(), unitUsage: vi.fn(), conditionCatalog: vi.fn(), listRecords: vi.fn(),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api", async (original) => ({ ...await original<typeof import("@/lib/api")>(), api: state }));

const alex = { id: "alex", display_name: "Alex", is_self: true } as Member;
const tom = { id: "tom", display_name: "Tom", is_self: false } as Member;

function show(role: Unit["role"] = "owner") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(
    <QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f1" role={role}>
      <FamilyHistoryCapture familyId="f1" subject={alex} members={[alex]} />
    </ResolvedFlagFixture></QueryClientProvider>,
  );
}

async function saveRelative() {
  fireEvent.click(screen.getByRole("button", { name: CAPTURE_COPY.action }));
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByRole("heading", { name: "Add a relative" })).toBeTruthy();
  fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Tom" } });
  fireEvent.change(within(dialog).getByLabelText("Relationship"), { target: { value: "Father" } });
  expect((within(dialog).getByLabelText("Of") as HTMLSelectElement).value).toBe("alex");
  fireEvent.click(within(dialog).getByRole("tab", { name: "Unknown" }));
  fireEvent.click(within(dialog).getByRole("button", { name: CAPTURE_COPY.saveRelative }));
  await waitFor(() => expect(state.createMember).toHaveBeenCalledTimes(1));
}

beforeEach(() => {
  localStorage.setItem("mm.managedPersonAck", "1");
  for (const fn of Object.values(state)) fn.mockReset();
  state.listRelationships.mockResolvedValue([]);
  state.unitUsage.mockResolvedValue({ preferred_taxonomy: "icd10", default_private: false });
  state.conditionCatalog.mockResolvedValue({ concepts: [] });
  state.listRecords.mockResolvedValue([]);
  state.createMember.mockResolvedValue(tom);
});
afterEach(() => { cleanup(); localStorage.clear(); });

it("saved_relative_condition_failure_retries_only_condition", async () => {
  show();
  await saveRelative();
  expect(state.createMember.mock.calls[0][1].relationship).toMatchObject({ other_member_id: "alex", relation_type: "parent" });
  expect(state.createMember.mock.calls[0][1]).toMatchObject({ birth_date: null, birth_year: null });

  const dialog = await screen.findByRole("dialog", { name: "Add a condition for Tom" });
  // The family-history flow alone starts "Relevant to blood relatives" on, with its section open.
  expect(within(dialog).getByRole("switch", { name: "Relevant to blood relatives" }).getAttribute("aria-checked")).toBe("true");
  expect(within(dialog).getByRole("switch", { name: "Keep private" }).getAttribute("aria-checked")).toBe("false");
  fireEvent.change(within(dialog).getByRole("combobox", { name: "Condition" }), { target: { value: "Glaucoma" } });
  const onset = within(dialog).getByRole("radiogroup", { name: "Age at onset" });
  fireEvent.click(within(onset).getByRole("radio", { name: "Approximate age" }));
  fireEvent.change(within(dialog).getByLabelText("Age in years"), { target: { value: "42" } });

  state.createRecord.mockRejectedValueOnce(new ApiError(503, "Service unavailable")).mockResolvedValueOnce({ id: "r1", exclude_from_processing: false });
  fireEvent.click(within(dialog).getByRole("button", { name: "Save record" }));
  expect(await within(dialog).findByText(CAPTURE_COPY.conditionFailed)).toBeTruthy();
  // Tom and the typed condition are still here.
  expect((within(dialog).getByRole("combobox", { name: "Condition" }) as HTMLInputElement).value).toBe("Glaucoma");
  fireEvent.click(within(dialog).getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(state.createRecord).toHaveBeenCalledTimes(2));
  const [first, second] = state.createRecord.mock.calls;
  expect(second).toEqual(first);
  expect(first[1]).toMatchObject({
    member_id: "tom", record_type: "condition", title: "Glaucoma", is_hereditary: true,
    onset_age_years: 42, onset_age_precision: "approximate",
  });
  expect(first[2].idempotencyKey).toBeTruthy();
  expect(state.createMember).toHaveBeenCalledTimes(1);
  expect(state.createRelationship).not.toHaveBeenCalled();
  expect(state.deleteMember).not.toHaveBeenCalled();
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

it("closing after the relative saved keeps them; cancelling before saves nothing", async () => {
  show();
  fireEvent.click(screen.getByRole("button", { name: CAPTURE_COPY.action }));
  fireEvent.keyDown(await screen.findByRole("dialog"), { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(state.createMember).not.toHaveBeenCalled();

  await saveRelative();
  fireEvent.keyDown(await screen.findByRole("dialog", { name: "Add a condition for Tom" }), { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(state.deleteMember).not.toHaveBeenCalled();
  expect(state.createRecord).not.toHaveBeenCalled();
});

it("a second condition after a finished capture gets a fresh key", async () => {
  state.createRecord.mockResolvedValue({ id: "r1", exclude_from_processing: false });
  show();
  for (const title of ["Glaucoma", "Gout"]) {
    state.createMember.mockClear();
    await saveRelative();
    const dialog = await screen.findByRole("dialog", { name: "Add a condition for Tom" });
    fireEvent.change(within(dialog).getByRole("combobox", { name: "Condition" }), { target: { value: title } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save record" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  }
  const [a, b] = state.createRecord.mock.calls;
  expect(a[2].idempotencyKey).not.toBe(b[2].idempotencyKey);
});

it("keeps the family's default privacy on the condition", async () => {
  state.unitUsage.mockResolvedValue({ preferred_taxonomy: "icd10", default_private: true });
  show();
  await saveRelative();
  const dialog = await screen.findByRole("dialog", { name: "Add a condition for Tom" });
  await waitFor(() =>
    expect(within(dialog).getByRole("switch", { name: "Keep private" }).getAttribute("aria-checked")).toBe("true"));
  expect(within(dialog).getByRole("switch", { name: "Relevant to blood relatives" }).getAttribute("aria-checked")).toBe("true");
});

it("offers no capture to a read-only viewer", () => {
  show("viewer");
  expect(screen.queryByRole("button", { name: CAPTURE_COPY.action })).toBeNull();
});
