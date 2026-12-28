import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import type { Member } from "@/lib/types";
import { ClaimSelfDialog } from "./ClaimSelfDialog";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ refreshUser: vi.fn() }) }));
// Keep the real ApiError so the dialog's `instanceof` mapping is exercised as in production.
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, getMember: vi.fn(), claimSelf: vi.fn() } };
});

afterEach(() => vi.clearAllMocks());

const unclaimed: Member = {
  id: "mem_target",
  display_name: "Alex Doe",
  relationship_label: null,
  sex: null,
  birth_year: null,
  birth_date: null,
  is_deceased: false,
  deceased_on: null,
  deceased_on_approximate: false,
  blood_type: null,
  is_self: false,
  user_id: null,
  has_photo: false,
  linked_unit_name: null,
};

async function claimAndFail(serverMessage: string) {
  vi.mocked(api.getMember).mockResolvedValue(unclaimed);
  vi.mocked(api.claimSelf).mockRejectedValue(new ApiError(409, serverMessage));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ClaimSelfDialog familyId="fam_1" memberId="mem_target" open onOpenChange={vi.fn()} />
    </QueryClientProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Claim code"), { target: { value: "one-use-code" } });
  fireEvent.click(await screen.findByRole("button", { name: "Link my login" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
  return vi.mocked(toast.error).mock.calls[0][0];
}

describe("ClaimSelfDialog refusal copy", () => {
  // claiming a person whose journal is sealed to an earlier login is refused with the
  // server's machine-coded 409. The dialog must say what happened in plain language — never
  // show the code, never name the journal's author.
  it("explains a person_reserved refusal in plain language", async () => {
    const shown = await claimAndFail(
      "person_reserved: this person kept a private journal under their previous login, so only that login can be linked to them again",
    );
    expect(shown).toBe(
      "This person kept a private journal under their previous login, so only that login can be linked to them again.",
    );
    expect(String(shown)).not.toContain("person_reserved");
  });

  // claiming a person with a confirmed identity link (a MemberLink — "this person here IS
  // that person there") to their record in a connected family is refused with the server's
  // machine-coded 409 (app/services/units.py claim_self). The toast must say what happened in
  // plain language — never the `person_linked` code, never the "unit" jargon, and never
  // "someone", which would read as a different person.
  it("explains a person_linked refusal in plain language", async () => {
    const shown = await claimAndFail(
      "person_linked: this person is linked to another account — their record lives in the connected unit, so they can't be claimed here.",
    );
    expect(shown).toMatch(
      /^This person is linked to their record in a connected family, so they can['’]t be claimed here\.$/,
    );
    expect(String(shown)).not.toContain("person_linked");
    expect(String(shown)).not.toContain("unit");
  });

  // Guard: the existing mappings stay as they were.
  it("keeps the person_already_claimed mapping", async () => {
    const shown = await claimAndFail("person_already_claimed");
    expect(shown).toBe("That person is already linked to another login.");
  });
});


it("requires a code and sends it only in the claim body", async () => {
  vi.mocked(api.getMember).mockResolvedValue(unclaimed);
  vi.mocked(api.claimSelf).mockResolvedValue({ ...unclaimed, user_id: "claimant", is_self: true });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><ClaimSelfDialog familyId="fam_1" memberId="mem_target" open onOpenChange={vi.fn()} /></QueryClientProvider>);
  const submit = await screen.findByRole("button", { name: "Link my login" });
  expect((submit as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("Claim code"), { target: { value: "one-use-code" } });
  fireEvent.click(submit);
  await waitFor(() => expect(api.claimSelf).toHaveBeenCalledWith("fam_1", "mem_target", "one-use-code"));
  expect(client.getMutationCache().getAll().every(m => m.state.variables === undefined && m.state.data === undefined)).toBe(true);
});

it.each([
  [409, "claim_unavailable", "This claim permission is missing or no longer available. Ask a family owner or admin for a new code."],
  [409, "person_has_login", "That person is already linked to another login."],
  [404, "", "This person is no longer available."],
  [429, "claim_limit", "Too many claim attempts. Try again in a minute."],
  [503, "", "Security checks are temporarily unavailable. Try again in 5 seconds."],
] as const)("maps %s %s using the code without displaying server text", async (status, code, copy) => {
  vi.mocked(api.getMember).mockResolvedValue(unclaimed);
  vi.mocked(api.claimSelf).mockRejectedValue(new ApiError(status, "untrusted message", { code }));
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ClaimSelfDialog familyId="fam_1" memberId="mem_target" open onOpenChange={vi.fn()} /></QueryClientProvider>);
  fireEvent.change(await screen.findByLabelText("Claim code"), { target: { value: "code" } });
  fireEvent.click(screen.getByRole("button", { name: "Link my login" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(copy));
});

it("keeps a typed code, and finishes a claim, through live refreshes of the person", async () => {
  vi.mocked(api.getMember).mockResolvedValue(unclaimed);
  let answer: (m: Member) => void = () => {};
  vi.mocked(api.claimSelf).mockReturnValue(new Promise((resolve) => { answer = resolve; }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onOpenChange = vi.fn();
  render(<QueryClientProvider client={client}><ClaimSelfDialog familyId="fam_1" memberId="mem_target" open onOpenChange={onOpenChange} /></QueryClientProvider>);
  const field = await screen.findByLabelText("Claim code");
  fireEvent.change(field, { target: { value: "one-use-code" } });

  // A relative edits someone: the person is read again while the code is being typed.
  let read: (m: Member) => void = () => {};
  vi.mocked(api.getMember).mockReturnValueOnce(new Promise((resolve) => { read = resolve; }));
  void client.invalidateQueries({ queryKey: ["member", "fam_1"] });
  await waitFor(() => expect(client.isFetching()).toBe(1));
  expect(screen.getByLabelText("Claim code")).toBe(field);
  read(unclaimed);
  await waitFor(() => expect(client.isFetching()).toBe(0));
  // A refresh that fails takes nothing away either.
  vi.mocked(api.getMember).mockRejectedValueOnce(new ApiError(502, "bad gateway"));
  await client.invalidateQueries({ queryKey: ["member", "fam_1"] });
  expect((screen.getByLabelText("Claim code") as HTMLInputElement).value).toBe("one-use-code");

  // The refresh our own claim causes arrives before its answer.
  fireEvent.click(screen.getByRole("button", { name: "Link my login" }));
  vi.mocked(api.getMember).mockResolvedValue({ ...unclaimed, user_id: "claimant" });
  await client.invalidateQueries({ queryKey: ["member", "fam_1"] });
  expect(screen.queryByText("That person is already linked to another login.")).toBeNull();
  answer({ ...unclaimed, user_id: "claimant", is_self: true });
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Your login is now linked to Alex Doe."));
  expect(onOpenChange).toHaveBeenCalledWith(false);
});

it("says the login is linked when the claim worked but its answer was lost", async () => {
  vi.mocked(api.getMember).mockResolvedValueOnce(unclaimed).mockResolvedValue({ ...unclaimed, user_id: "me", is_self: true });
  vi.mocked(api.claimSelf).mockRejectedValue(new TypeError("Failed to fetch"));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><ClaimSelfDialog familyId="fam_1" memberId="mem_target" open onOpenChange={vi.fn()} /></QueryClientProvider>);
  fireEvent.change(await screen.findByLabelText("Claim code"), { target: { value: "code" } });
  fireEvent.click(screen.getByRole("button", { name: "Link my login" }));
  await client.invalidateQueries({ queryKey: ["member", "fam_1"] });
  expect(await screen.findByText("Your login is already linked to this person.")).toBeTruthy();
});

it("doesn't take a code when the check on opening failed, even with the person already loaded", async () => {
  vi.mocked(api.getMember).mockRejectedValue(new ApiError(502, "bad gateway"));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["member", "fam_1", "mem_target"], unclaimed, { updatedAt: Date.now() - 1000 });
  render(<QueryClientProvider client={client}><ClaimSelfDialog familyId="fam_1" memberId="mem_target" open onOpenChange={vi.fn()} /></QueryClientProvider>);
  expect(await screen.findByText(/Couldn't check this person/)).toBeTruthy();
  expect(screen.queryByLabelText("Claim code")).toBeNull();
});
