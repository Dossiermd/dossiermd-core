import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { ApiError, api } from "@/lib/api";
import { historyPageOf } from "@/lib/historyPage";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { CareTeamPage } from "./CareTeamPage";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const NEEDS = "An emergency contact needs a person, a name and a phone number.";
const contact = {
  id: "cp-1", member_id: "m1", name: "Mina Whitaker", phone: "555-0123", specialty: null, email: null, address: null,
  notes: null, record_ids: [], roles: ["care_provider", "emergency_contact"], contact_relationship: "Aunt",
  created_at: "2026-01-01T00:00:00Z",
} as never;

beforeEach(() => {
  vi.restoreAllMocks();
  vi.spyOn(api, "listMembers").mockResolvedValue([{ id: "m1", display_name: "Leo" }] as never);
  vi.spyOn(api, "listRecords").mockResolvedValue([]);
});

function mount(providers: never[]) {
  vi.spyOn(api, "listCareProviders").mockResolvedValue(historyPageOf(providers));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ResolvedFlagFixture familyId="f1" flags={{ care_team: true }}>
        <MemoryRouter><CareTeamPage /></MemoryRouter>
      </ResolvedFlagFixture>
    </QueryClientProvider>,
  );
}
const type = (label: RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const save = (name: string) => within(screen.getByRole("dialog")).getByRole("button", { name }) as HTMLButtonElement;

it("marks a new emergency contact, and saves nothing until it has a person, a name and a phone", async () => {
  const create = vi.spyOn(api, "createCareProvider").mockResolvedValue(contact);
  mount([]);
  fireEvent.click(await screen.findByRole("button", { name: "Add provider" }));
  expect(screen.queryByLabelText(/relationship/i)).toBeNull();
  type(/^name/i, "Mina Whitaker");
  fireEvent.click(screen.getByRole("switch", { name: "Emergency contact" }));
  expect(screen.getByText(NEEDS)).toBeTruthy();
  expect(save("Add provider").disabled).toBe(true);
  fireEvent.submit(save("Add provider").closest("form")!);
  expect(create).not.toHaveBeenCalled();

  await screen.findByRole("option", { name: "Leo" });
  type(/^mainly for/i, "m1");
  type(/^phone/i, " 555-0123 ");
  type(/^relationship/i, " Aunt ");
  expect(screen.queryByText(NEEDS)).toBeNull();
  fireEvent.click(save("Add provider"));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
  expect(create.mock.calls[0][1]).toMatchObject({
    member_id: "m1", name: "Mina Whitaker", phone: "555-0123",
    roles: ["care_provider", "emergency_contact"], contact_relationship: "Aunt",
  });
});

it("badges an emergency contact in the list, and unmarks it", async () => {
  const update = vi.spyOn(api, "updateCareProvider").mockResolvedValue(contact);
  mount([contact]);
  expect(await screen.findByText("Emergency contact")).toBeTruthy();
  expect(await screen.findByText("For Leo · Aunt")).toBeTruthy();
  fireEvent.click(await screen.findByRole("button", { name: "Edit Mina Whitaker" }));
  fireEvent.click(screen.getByRole("switch", { name: "Emergency contact" }));
  fireEvent.click(save("Save changes"));
  await waitFor(() => expect(update).toHaveBeenCalledTimes(1));
  expect(update.mock.calls[0][2]).toMatchObject({ roles: ["care_provider"], contact_relationship: "" });
});

it("leaves the roles alone when the switch did not move, and explains the server's refusal", async () => {
  const { toast } = await import("sonner");
  const update = vi.spyOn(api, "updateCareProvider").mockRejectedValue(
    new ApiError(422, "refused", { code: "invalid_emergency_contact" }, true));
  mount([contact]);
  fireEvent.click(await screen.findByRole("button", { name: "Edit Mina Whitaker" }));
  type(/^phone/i, "555-9999");
  fireEvent.click(save("Save changes"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(NEEDS));
  expect(update.mock.calls[0][2]).not.toHaveProperty("roles");
  expect(screen.getByRole("dialog")).toBeTruthy();
});
