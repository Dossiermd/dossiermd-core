import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api, ApiError, NetworkError } from "@/lib/api";
import { LeaveFamilyResultProvider, MOVE_OUT_UNCONFIRMED } from "@/providers/LeaveFamilyResultProvider";
import type { Member } from "@/lib/types";
import { toast } from "sonner";
import { MoveOutDialog } from "./MoveOutDialog";

vi.mock("@/lib/opaqueAccount", async (original) =>
  (await import("@/test/passwordProof")).withoutExchange(await original()));

// The server lets people move only themselves.
const setActiveUnitId = vi.fn();
const auth = { user: { id: "user_alex" }, refreshUser: vi.fn() };
vi.mock("@/providers/AuthProvider", async (importOriginal) => ({ ...await importOriginal<typeof import("@/providers/AuthProvider")>(), useAuth: () => auth }));
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "fam", name: "Rivera family" }, setActiveUnitId }),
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
  const tree = (mounted: boolean) => (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/people/mem_alex"]}>
        <LeaveFamilyResultProvider>
          <Routes>
            <Route path="/" element={<p>Home page</p>} />
            <Route path="/people/:id" element={mounted ? <MoveOutDialog familyId="fam" member={alex} /> : <p>Person not found</p>} />
          </Routes>
        </LeaveFamilyResultProvider>
      </MemoryRouter>
    </QueryClientProvider>
  );
  const { rerender } = render(tree(true));
  fireEvent.click(screen.getByRole("button", { name: /move out to own family/i }));
  return (mounted: boolean) => rerender(tree(mounted));
}

// Moving out takes the caller's password before the button enables.
async function enterPassword() {
  fireEvent.change(await screen.findByLabelText("Your password"), { target: { value: "password123" } });
}

async function sendMove() {
  const setMounted = renderDialog();
  await enterPassword();
  fireEvent.click(await screen.findByRole("button", { name: /^move out$/i }));
  await waitFor(() => expect(api.moveOutMember).toHaveBeenCalledTimes(1));
  return setMounted;
}

async function moveOut() {
  const setMounted = await sendMove();
  await screen.findByRole("heading", { name: /new family is ready/i });
  return setMounted;
}

beforeEach(() => {
  vi.clearAllMocks();
  auth.user = { id: "user_alex" };
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.mocked(api.moveOutMember).mockResolvedValue({
    recovery_phrase: PHRASE_WORDS.join(" "),
    new_family_id: "fam_new",
    purged_counts: {},
  });
});

describe("MoveOutDialog result", () => {
  it("shows the mover their new family's phrase, then opens that family's home", async () => {
    await moveOut();
    for (const word of PHRASE_WORDS) expect(screen.getByText(word)).toBeTruthy();
    expect(
      screen.getByText(
        "You now have your own family with a copy of your data. It has its own recovery phrase, shown once below.",
      ),
    ).toBeTruthy();
    // The phrase can't be dismissed by accident.
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(screen.getByText("quasar")).toBeTruthy();
    expect(auth.refreshUser).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(await screen.findByText("Home page")).toBeTruthy();
    expect(screen.queryByText("quasar")).toBeNull();
    expect(setActiveUnitId).toHaveBeenCalledWith("fam_new");
    expect(auth.refreshUser).toHaveBeenCalledTimes(1);
  });

  // #160: the moved person comes back without a login, so the page stops rendering this dialog.
  it("keeps the phrase when the page drops the dialog after a refetch", async () => {
    const setMounted = await moveOut();
    setMounted(false);
    expect(screen.queryByRole("button", { name: /move out to own family/i })).toBeNull();
    for (const word of PHRASE_WORDS) expect(screen.getByText(word)).toBeTruthy();
  });

  it("shows the phrase when the page drops the dialog before the answer arrives", async () => {
    let answer!: (value: Awaited<ReturnType<typeof api.moveOutMember>>) => void;
    vi.mocked(api.moveOutMember).mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    const setMounted = await sendMove();
    setMounted(false);
    await act(async () => answer({ recovery_phrase: PHRASE_WORDS.join(" "), new_family_id: "fam_new", purged_counts: {} }));
    for (const word of PHRASE_WORDS) expect(await screen.findByText(word)).toBeTruthy();
  });

  // #255
  it("ignores Escape and an outside click while the move is being sent", async () => {
    let answer!: (value: Awaited<ReturnType<typeof api.moveOutMember>>) => void;
    vi.mocked(api.moveOutMember).mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    await sendMove();
    fireEvent.keyDown(document.body, { key: "Escape" });
    fireEvent.pointerDown(document.body);
    fireEvent.click(document.body);
    expect(screen.getByRole("heading", { name: /move alex rivera out/i })).toBeTruthy();
    await act(async () => answer({ recovery_phrase: PHRASE_WORDS.join(" "), new_family_id: "fam_new", purged_counts: {} }));
    expect(await screen.findByText("quasar")).toBeTruthy();
  });

  it("never shows the phrase to a different login", async () => {
    let answer!: (value: Awaited<ReturnType<typeof api.moveOutMember>>) => void;
    vi.mocked(api.moveOutMember).mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    const setMounted = await sendMove();
    auth.user = { id: "user_other" };
    setMounted(false);
    await act(async () => answer({ recovery_phrase: PHRASE_WORDS.join(" "), new_family_id: "fam_new", purged_counts: {} }));
    expect(screen.queryByText("quasar")).toBeNull();
  });

  it("says where to make a phrase when the answer was lost", async () => {
    let refuse!: (error: Error) => void;
    vi.mocked(api.moveOutMember).mockReturnValue(new Promise((_, reject) => { refuse = reject; }));
    const setMounted = await sendMove();
    setMounted(false); // The page, and its form with it, went away while the move was sent.
    await act(async () => refuse(new NetworkError()));
    expect(await screen.findByText(MOVE_OUT_UNCONFIRMED)).toBeTruthy();
  });
});

describe("MoveOutDialog keep connected", () => {
  // Sending the request proposes a future link — say what it exposes.
  it("names the family the mover is leaving", async () => {
    renderDialog();
    expect(await screen.findByText(/everyone in Rivera family/)).toBeTruthy();
  });

  it("drops the notice when keep-connected is switched off", async () => {
    renderDialog();
    await screen.findByText(/everyone in Rivera family/);
    fireEvent.click(screen.getByRole("switch", { name: "Send a connection request" }));
    expect(screen.queryByText(/everyone in Rivera family/)).toBeNull();
  });
});


it("says that a damaged entry stops the move", async () => {
  const message = "A journal or cycle entry of this person is damaged and can't be moved. Replace or delete that entry, then try again.";
  vi.mocked(api.moveOutMember).mockRejectedValueOnce(new ApiError(409, message, { code: "unreadable_day", message }));
  renderDialog();
  await enterPassword();
  fireEvent.click(await screen.findByRole("button", { name: /^move out$/i }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(message));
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
