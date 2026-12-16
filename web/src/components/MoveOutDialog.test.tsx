import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import type { Member } from "@/lib/types";
import { toast } from "sonner";
import { MoveOutDialog } from "./MoveOutDialog";
import { passwordHashAccount } from "@/test/accountMode";
// These suites describe a password-hash account: the form sends its password as before.
beforeEach(() => { passwordHashAccount(); });

// The signed-in login; each test sets whether it is the person moving out.
const auth = { user: { id: "user_admin" }, refreshUser: vi.fn() };
vi.mock("@/providers/AuthProvider", async (importOriginal) => ({ ...await importOriginal<typeof import("@/providers/AuthProvider")>(), useAuth: () => auth }));
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "fam", name: "Rivera family" } }),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, moveOutMember: vi.fn(), twofaStatus: vi.fn() } };
});

const PHRASE_WORDS = ["quasar", "nimbus", "falcon", "orchid", "lantern", "velvet"];

const alex: Member = {
  id: "mem_alex",
  display_name: "Alex Rivera",
  relationship_label: null,
  sex: null,
  birth_year: null,
  birth_date: null,
  is_deceased: false,
  deceased_on: null,
  deceased_on_approximate: false,
  blood_type: null,
  is_self: false,
  user_id: "user_alex",
  has_photo: false,
  linked_unit_name: null,
};

function renderDialog() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const tree = (member: Member) => (
    <QueryClientProvider client={client}>
      <MoveOutDialog familyId="fam" member={member} />
    </QueryClientProvider>
  );
  const { rerender } = render(tree(alex));
  fireEvent.click(screen.getByRole("button", { name: /move out to own family/i }));
  return (member: Member) => rerender(tree(member));
}

// Moving out takes the caller's password before the button enables.
async function enterPassword() {
  fireEvent.change(await screen.findByLabelText("Your password"), { target: { value: "password123" } });
}

async function moveOut() {
  const rerender = renderDialog();
  await enterPassword();
  fireEvent.click(await screen.findByRole("button", { name: /^move out$/i }));
  await waitFor(() => expect(api.moveOutMember).toHaveBeenCalledTimes(1));
  await screen.findByRole("heading", { name: /new family is ready/i });
  return rerender;
}

beforeEach(() => {
  // Cleared here, not after each test: unmounting the previous test's open result runs its
  // held-back refresh after that test ends.
  vi.clearAllMocks();
  auth.user = { id: "user_admin" };
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0 });
  vi.mocked(api.moveOutMember).mockResolvedValue({
    recovery_phrase: PHRASE_WORDS.join(" "),
    new_family_id: "fam_new",
    purged_counts: {},
  });
});

describe("MoveOutDialog result", () => {
  // An owner/admin who moved SOMEONE ELSE out must not see that person's recovery
  // phrase — it isn't theirs, and the server no longer accepts it for account recovery.
  it("never shows the phrase to an admin who moved someone else out", async () => {
    await moveOut();
    expect(
      screen.getByText(
        /^Alex Rivera now has their own family with a copy of their data\. Its recovery phrase isn['’]t shown to you, because it belongs to Alex Rivera: once they['’]ve signed in, they can create their own under Settings → Security\.$/,
      ),
    ).toBeTruthy();
    const html = document.body.innerHTML;
    for (const word of PHRASE_WORDS) expect(html).not.toContain(word);
    expect(document.body.textContent).not.toMatch(/only way/i);
  });

  // The mover's own phrase is shown once, without claiming it is the only way back in.
  it("shows the phrase to a person who moved themselves out", async () => {
    auth.user = { id: "user_alex" };
    await moveOut();
    for (const word of PHRASE_WORDS) expect(screen.getByText(word)).toBeTruthy();
    // The frozen self copy itself — RecoveryReveal says "reset it by email" too, so a
    // looser match would pass whatever this dialog said.
    expect(
      screen.getByText(
        /^You now have your own family with a copy of your data\. It has its own recovery phrase, shown once below — your last-resort key\. Forget just your password\? Reset it by email; you won['’]t need this\.$/,
      ),
    ).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/only way/i);
  });

  // Guard: the move detaches the login, so the refetched person arrives with no user_id while
  // the phrase is on screen. Who moved is decided when the move succeeds, not re-derived later.
  it("keeps a self mover's phrase on screen after their person is refetched", async () => {
    auth.user = { id: "user_alex" };
    const rerender = await moveOut();
    rerender({ ...alex, user_id: null });
    for (const word of PHRASE_WORDS) expect(screen.getByText(word)).toBeTruthy();
    expect(screen.queryByText(/isn['’]t shown to you/)).toBeNull();
  });
});

// Shaped like PersonPage: it renders MoveOutDialog only while the person still has a login
// (`canMoveOut`), so refetching them after the move — they come back without one — unmounts it.
let personOnServer: Member = alex;
function PersonPageShaped() {
  const person = useQuery({
    queryKey: ["member", "fam", "mem_alex"],
    queryFn: () => personOnServer,
  });
  if (!person.data) return null;
  if (!person.data.user_id) return <p>No login here any more</p>;
  return <MoveOutDialog familyId="fam" member={person.data} />;
}

async function moveOutOnPersonPage() {
  personOnServer = alex;
  vi.mocked(api.moveOutMember).mockImplementation(async () => {
    personOnServer = { ...alex, user_id: null };
    return { recovery_phrase: PHRASE_WORDS.join(" "), new_family_id: "fam_new", purged_counts: {} };
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <PersonPageShaped />
    </QueryClientProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: /move out to own family/i }));
  await enterPassword();
  fireEvent.click(await screen.findByRole("button", { name: /^move out$/i }));
  await screen.findByRole("heading", { name: /new family is ready/i });
  // Give any refetch the move set off time to land.
  await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
  return view;
}

describe("MoveOutDialog on the person page", () => {
  // Refreshing the moved person on success unmounted the dialog within a second, taking a self
  // mover's one-time phrase with it — the refresh now waits until the result is dismissed.
  it("keeps a self mover's phrase until they press Done, then refreshes them", async () => {
    auth.user = { id: "user_alex" };
    await moveOutOnPersonPage();
    for (const word of PHRASE_WORDS) expect(screen.getByText(word)).toBeTruthy();
    expect(auth.refreshUser).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(await screen.findByText("No login here any more")).toBeTruthy();
    expect(screen.queryByText("quasar")).toBeNull();
    expect(auth.refreshUser).toHaveBeenCalledTimes(1);
  });

  it("refreshes the person once an admin dismisses the result", async () => {
    await moveOutOnPersonPage();
    expect(screen.getByText(/isn['’]t shown to you/)).toBeTruthy();
    expect(auth.refreshUser).not.toHaveBeenCalled();
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(await screen.findByText("No login here any more")).toBeTruthy();
    expect(auth.refreshUser).toHaveBeenCalledTimes(1);
  });

  // Guard: leaving the page with the result still open must not skip the refresh.
  it("still refreshes if the page goes away with the result open", async () => {
    auth.user = { id: "user_alex" };
    const view = await moveOutOnPersonPage();
    view.unmount();
    expect(auth.refreshUser).toHaveBeenCalledTimes(1);
  });
});

describe("MoveOutDialog keep connected", () => {
  // Sending the request proposes a future link — say what it exposes.
  it("discloses the link scope for an admin, naming their new family", async () => {
    renderDialog();
    expect(await screen.findByText(/everyone in their new family/)).toBeTruthy();
  });

  it("names the family a self mover is leaving", async () => {
    auth.user = { id: "user_alex" };
    renderDialog();
    expect(await screen.findByText(/everyone in Rivera family/)).toBeTruthy();
  });

  it("drops the notice when keep-connected is switched off", async () => {
    renderDialog();
    await screen.findByText(/everyone in their new family/);
    fireEvent.click(screen.getByRole("switch", { name: "Send a connection request" }));
    expect(screen.queryByText(/everyone in their new family/)).toBeNull();
  });
});


it("shows the departure message from a structured person_has_login refusal", async () => {
  const message = "This person has their own login. They can leave this family from Settings → Families and choose what stays.";
  vi.mocked(api.moveOutMember).mockRejectedValueOnce(new ApiError(409, "raw server message", { code: "person_has_login", message }));
  renderDialog();
  await enterPassword();
  fireEvent.click(await screen.findByRole("button", { name: /^move out$/i }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(message));
  expect(auth.refreshUser).not.toHaveBeenCalled();
});

// ↔ Android BridgeAuthorityTest.kt / iOS BridgeAuthorityTests.swift.
describe("pending bridge ceremony", () => {
  it("asks to send a request and explains the two independent confirmations", () => {
    renderDialog();
    expect(screen.getByText("Send a connection request")).toBeTruthy();
    expect(screen.getByText("The other family must accept the request and confirm the person before sharing starts.")).toBeTruthy();
  });

  it("claims a request was sent only when the server returned a connection", async () => {
    vi.mocked(api.moveOutMember).mockResolvedValue({ recovery_phrase: PHRASE_WORDS.join(" "), new_family_id: "fam_new", connection_id: "c1", purged_counts: {} });
    await moveOut();
    expect(screen.getByText("Connection request sent. Sharing starts after both confirmations.")).toBeTruthy();
  });

  it("makes no connection claim for a move without a bridge", async () => {
    await moveOut();
    expect(screen.queryByText("Connection request sent. Sharing starts after both confirmations.")).toBeNull();
  });

  it("keeps the form and session on a local 409 without showing success", async () => {
    vi.mocked(api.moveOutMember).mockRejectedValue(new ApiError(409, "Connection request unavailable"));
    renderDialog();
    await enterPassword();
    fireEvent.click(screen.getByRole("button", { name: /^move out$/i }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(screen.queryByRole("heading", { name: /new family is ready/i })).toBeNull();
    expect(auth.refreshUser).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: /^move out$/i })).toBeTruthy();
  });
});
