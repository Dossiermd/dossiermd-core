import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { ApiError, NetworkError } from "@/lib/api";
import type { Member } from "@/lib/types";
import { AddMemberDialog } from "./AddMemberDialog";

const state = vi.hoisted(() => ({
  createMember: vi.fn(),
  createRelationship: vi.fn(),
  listRelationships: vi.fn(),
}));

vi.mock("@/lib/api", () => ({
  sessionEpoch: () => 0,
  LOCAL_PHI_CLEARED_EVENT: "test-phi-clear",
  ApiError: class ApiError extends Error {
    constructor(
      public status: number,
      message: string,
      public detail?: unknown,
      public isApiResponse = false,
    ) {
      super(message);
    }
  },
  NetworkError: class NetworkError extends Error {},
  api: {
    createMember: state.createMember,
    createRelationship: state.createRelationship,
    listRelationships: state.listRelationships,
  },
}));

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

// Adding a person and relating them took two
// requests, so a failed relationship still closed the dialog with "{name} added" and left an
// unlinked person behind; the form also forced a birth date or year on relatives nobody knows it
// for, and let impossible life dates through to the server.

const me = { id: "me", display_name: "Jamie", is_self: true } as Member;

function created(overrides: Partial<Member> = {}): Member {
  return {
    id: "new",
    display_name: "Pat",
    relationship_label: "Father",
    sex: "male",
    birth_year: 1950,
    birth_date: "1950-05-01",
    is_deceased: false,
    deceased_on: null,
    deceased_on_approximate: false,
    blood_type: null,
    is_self: false,
    user_id: null,
    has_photo: false,
    linked_unit_name: null,
    ...overrides,
  };
}

function openDialog(onCreated = vi.fn(), members: Member[] = [me]) {
  const qc = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={qc}>
      <AddMemberDialog familyId="f1" members={members} onCreated={onCreated} />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: /Add person/ }));
  return { dialog: screen.getByRole("dialog"), onCreated };
}

/** Nobody is preselected as "Of" — pick the first person unless the host anchored one. */
function chooseAnchor(dialog: HTMLElement, id = "me") {
  const of = within(dialog).getByLabelText("Of") as HTMLSelectElement;
  if (of.value === "") fireEvent.change(of, { target: { value: id } });
}

function fillFather(dialog: HTMLElement, birthDate = "1950-05-01") {
  fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Pat" } });
  fireEvent.change(within(dialog).getByLabelText("Relationship"), { target: { value: "Father" } });
  chooseAnchor(dialog);
  if (birthDate) {
    fireEvent.change(within(dialog).getByLabelText(/^Date of birth/), {
      target: { value: birthDate },
    });
  }
}

const submit = (dialog: HTMLElement) =>
  within(dialog).getByRole("button", { name: "Add person" }) as HTMLButtonElement;

beforeEach(() => {
  // The one-time "recording someone else's health data" acknowledgment is already given.
  localStorage.setItem("mm.managedPersonAck", "1");
  state.listRelationships.mockResolvedValue([]);
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  state.createMember.mockReset();
  state.createRelationship.mockReset();
  state.listRelationships.mockReset();
  vi.mocked(toast.success).mockReset();
  vi.mocked(toast.error).mockReset();
});

describe("AddMemberDialog", () => {
  it("creates the person and the relationship in ONE request", async () => {
    state.createMember.mockResolvedValue(created());
    const { dialog, onCreated } = openDialog();
    fillFather(dialog);
    fireEvent.click(submit(dialog));

    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    expect(state.createMember).toHaveBeenCalledTimes(1);
    const [familyId, body] = state.createMember.mock.calls[0];
    expect(familyId).toBe("f1");
    expect(body).toMatchObject({ display_name: "Pat", sex: "male", birth_date: "1950-05-01" });
    expect(body.relationship).toEqual({
      other_member_id: "me",
      relation_type: "parent",
      new_is_parent: true,
      link_shared_parents: true,
      half: false,
      biological: true,
    });
    expect(state.createRelationship).not.toHaveBeenCalled();
  });

  it("stays open and never claims success when the save fails; retry adds once", async () => {
    state.createMember
      .mockRejectedValueOnce(new ApiError(503, "Service unavailable"))
      .mockResolvedValueOnce(created());
    const { dialog, onCreated } = openDialog();
    fillFather(dialog);
    fireEvent.click(submit(dialog));

    const alert = await within(dialog).findByRole("alert");
    expect(alert.textContent).toContain("We couldn't confirm whether this was saved.");
    expect(toast.success).not.toHaveBeenCalled();
    expect(onCreated).not.toHaveBeenCalled();
    // Still open, with everything the user typed.
    expect(screen.getByRole("heading", { name: "Add a person" })).toBeTruthy();
    expect((within(dialog).getByLabelText("Name") as HTMLInputElement).value).toBe("Pat");

    fireEvent.click(within(dialog).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    expect(state.createMember).toHaveBeenCalledTimes(2);
    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(state.createRelationship).not.toHaveBeenCalled();
  });

  it("does not claim nothing was saved when the server cannot be reached", async () => {
    state.createMember.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    const { dialog, onCreated } = openDialog();
    fillFather(dialog);
    fireEvent.click(submit(dialog));

    const alert = await within(dialog).findByRole("alert");
    expect(alert.textContent).toMatch(
      /We couldn't confirm whether this was saved\./,
    );
    expect(onCreated).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("says it can't tell when the answer to a sent save was lost, not that nothing was saved", async () => {
    // request() reports a write whose answer never came as a NetworkError carrying the
    // unconfirmed-write copy; the kept Idempotency-Key makes the retry safe either way.
    const lost = "DossierMD didn't answer in time, so we can't tell whether this went through. Check before trying again.";
    state.createMember.mockRejectedValueOnce(new NetworkError(lost));
    const { dialog, onCreated } = openDialog();
    fillFather(dialog);
    fireEvent.click(submit(dialog));

    const alert = await within(dialog).findByRole("alert");
    expect(alert.textContent).toContain("We couldn't confirm whether this was saved.");
    expect(alert.textContent).not.toMatch(/nothing was saved/);
    expect(onCreated).not.toHaveBeenCalled();
  });

  it("still says what happened when the server's error carries no message", async () => {
    // Behind the production proxy (HTTP/2, so statusText is ""), an empty-body 502 while the API
    // restarts arrives as ApiError(502, ""). An empty alert renders nothing: the add would fail
    // with no word at all.
    state.createMember.mockRejectedValueOnce(new ApiError(502, ""));
    const { dialog, onCreated } = openDialog();
    fillFather(dialog);
    fireEvent.click(submit(dialog));

    const alert = await within(dialog).findByRole("alert");
    expect(alert.textContent).toMatch(
      /We couldn't confirm whether this was saved\./,
    );
    expect(onCreated).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("never re-labels a saved person as unsaved when remembering the acknowledgment fails", async () => {
    // Storage full (or refused) AFTER the server saved the person: the save still succeeded.
    const setItem = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("Storage is full", "QuotaExceededError");
    });
    try {
      state.createMember.mockResolvedValue(created());
      const { dialog, onCreated } = openDialog();
      fillFather(dialog);
      fireEvent.click(submit(dialog));

      await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
      expect(toast.success).toHaveBeenCalledTimes(1);
      expect(screen.queryByRole("alert")).toBeNull();
      expect(screen.queryByRole("dialog")).toBeNull();
    } finally {
      setItem.mockRestore();
    }
  });

  it("a reopened dialog retains the unconfirmed attempt", async () => {
    state.createMember.mockRejectedValueOnce(new ApiError(503, "Service unavailable"));
    const { dialog } = openDialog();
    fillFather(dialog);
    fireEvent.click(submit(dialog));
    await within(dialog).findByRole("alert");

    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: /Add person/ }));

    const reopened = screen.getByRole("dialog");
    expect(within(reopened).getByRole("alert").textContent).toContain("We couldn't confirm");
  });

  it("can't be closed while the save is in flight, so a retry can't add the person twice", async () => {
    // A slow server keeps the spinner up for up to REQUEST_TIMEOUT_MS. Closing and reopening
    // must not hand back an enabled "Add person" while the first POST is still running — both
    // would succeed and the person would exist twice.
    let settle!: (m: Member) => void;
    state.createMember.mockReturnValueOnce(new Promise<Member>((r) => (settle = r)));
    const { dialog, onCreated } = openDialog();
    fillFather(dialog);
    fireEvent.click(submit(dialog));
    const saving = () =>
      within(dialog).getByRole("button", { name: /Add person/ }) as HTMLButtonElement;
    await waitFor(() => expect(saving().disabled).toBe(true));

    // Close says so instead of looking active and doing nothing.
    expect((within(dialog).getByRole("button", { name: "Close" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
    fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));

    // Still open, with what was typed, and still saving.
    expect(screen.getByRole("dialog")).toBe(dialog);
    expect((within(dialog).getByLabelText("Name") as HTMLInputElement).value).toBe("Pat");
    expect(saving().disabled).toBe(true);

    settle(created());
    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    expect(state.createMember).toHaveBeenCalledTimes(1);
    expect(toast.success).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("still reports a save that fails after someone tried to close the dialog", async () => {
    let fail!: (e: unknown) => void;
    state.createMember.mockReturnValueOnce(new Promise<Member>((_, reject) => (fail = reject)));
    const { dialog, onCreated } = openDialog();
    fillFather(dialog);
    fireEvent.click(submit(dialog));
    await waitFor(() => expect(state.createMember).toHaveBeenCalledTimes(1));

    // Escape still offers a way out of a slow save.
    fireEvent.keyDown(dialog, { key: "Escape" });
    fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));
    fail(new ApiError(503, "Service unavailable"));

    // The outcome lands in the open dialog — never a silent "nothing happened".
    const alert = await within(dialog).findByRole("alert");
    expect(alert.textContent).toContain("We couldn't confirm whether this was saved.");
    expect(onCreated).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("offline, the save fails at once with the connection copy and the dialog can be closed", async () => {
    // With TanStack's default networkMode ("online") an offline browser PAUSES the mutation:
    // no request is made, the spinner never stops, no error shows, and the in-flight close
    // guard above then ignores Close / Escape / outside clicks — a keyboard trap until the
    // device reconnects, when the paused POST resumes with nobody watching.
    act(() => onlineManager.setOnline(false));
    try {
      state.createMember.mockRejectedValueOnce(new TypeError("Failed to fetch"));
      const { dialog, onCreated } = openDialog();
      fillFather(dialog);
      fireEvent.click(submit(dialog));

      await waitFor(() => expect(state.createMember).toHaveBeenCalledTimes(1));
      const alert = await within(dialog).findByRole("alert");
      expect(alert.textContent).toMatch(
        /We couldn't confirm whether this was saved\./,
      );
      expect(onCreated).not.toHaveBeenCalled();
      expect(toast.success).not.toHaveBeenCalled();

      fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
      fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

      // Reconnecting sends nothing more: no paused POST was left behind to resume unwatched.
      await act(async () => {
        onlineManager.setOnline(true);
        await new Promise((r) => setTimeout(r, 0));
      });
      expect(state.createMember).toHaveBeenCalledTimes(1);
    } finally {
      act(() => onlineManager.setOnline(true));
    }
  });

  it("sends the dialog's own Biological relative choice", async () => {
    state.createMember.mockResolvedValue(created());
    const { dialog, onCreated } = openDialog();
    fillFather(dialog);
    fireEvent.click(within(dialog).getByRole("switch", { name: "Biological relative" }));
    fireEvent.click(submit(dialog));

    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    const [, body] = state.createMember.mock.calls[0];
    expect(body.relationship).toMatchObject({ relation_type: "parent", biological: false });
  });

  it("sends a sister added without shared parents as a half-sibling", async () => {
    const mum = { id: "mum", display_name: "Alex", is_self: false } as Member;
    state.listRelationships.mockResolvedValue([
      { id: "r1", from_member_id: "mum", to_member_id: "me", relation_type: "parent" },
    ]);
    state.createMember.mockResolvedValue(created({ display_name: "Sam", sex: "female" }));
    const { dialog, onCreated } = openDialog(vi.fn(), [me, mum]);
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Sam" } });
    fireEvent.change(within(dialog).getByLabelText("Relationship"), {
      target: { value: "Sister" },
    });
    chooseAnchor(dialog);
    fireEvent.change(within(dialog).getByLabelText(/^Date of birth/), {
      target: { value: "1990-05-01" },
    });
    fireEvent.click(await within(dialog).findByRole("switch", { name: "Also a child of Alex" }));
    fireEvent.click(submit(dialog));

    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    const [, body] = state.createMember.mock.calls[0];
    expect(body.relationship).toEqual({
      other_member_id: "me",
      relation_type: "sibling",
      new_is_parent: true,
      link_shared_parents: false,
      half: true,
      biological: true,
    });
  });

  it("names only blood parents a new sibling will share, and none when more than two are recorded", async () => {
    const people = ["p1", "p2", "p3"].map((id) => ({ id, display_name: id.toUpperCase(), is_self: false }) as Member);
    const parent = (id: string, biological = true) =>
      ({ id: `r-${id}`, from_member_id: id, to_member_id: "me", relation_type: "parent", biological });
    const addSister = (dialog: HTMLElement) => {
      fireEvent.change(within(dialog).getByLabelText("Relationship"), { target: { value: "Sister" } });
      chooseAnchor(dialog);
    };
    state.listRelationships.mockResolvedValue([parent("p1"), parent("p2", false)]);
    const first = openDialog(vi.fn(), [me, ...people]);
    addSister(first.dialog);
    expect(await within(first.dialog).findByRole("switch", { name: "Also a child of P1" })).toBeTruthy();
    cleanup();

    state.listRelationships.mockResolvedValue(["p1", "p2", "p3"].map((id) => parent(id)));
    const second = openDialog(vi.fn(), [me, ...people]);
    addSister(second.dialog);
    expect(await within(second.dialog).findByRole("switch", { name: "Full sibling" })).toBeTruthy();
    cleanup();

    // Adoptive parents only: a half-sibling can still be recorded.
    state.listRelationships.mockResolvedValue([parent("p1", false)]);
    const third = openDialog(vi.fn(), [me, ...people]);
    addSister(third.dialog);
    expect(await within(third.dialog).findByRole("switch", { name: "Full sibling" })).toBeTruthy();
  });

  it("accepts an explicit Unknown birth and sends no birth date or year", async () => {
    state.createMember.mockResolvedValue(created({ birth_date: null, birth_year: null }));
    const { dialog, onCreated } = openDialog();
    fillFather(dialog, "");
    // A blank birth is not a choice: inventing a year must never be the easy way through.
    expect(submit(dialog).disabled).toBe(true);

    fireEvent.click(within(dialog).getByRole("tab", { name: "Unknown" }));
    expect(submit(dialog).disabled).toBe(false);
    fireEvent.click(submit(dialog));

    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    expect(state.createMember).toHaveBeenCalledWith(
      "f1",
      expect.objectContaining({ birth_date: null, birth_year: null }),
      expect.objectContaining({ idempotencyKey: expect.any(String) }),
    );
  });

  it("explains and blocks a date of passing before the date of birth", () => {
    const { dialog } = openDialog();
    fillFather(dialog, "2000-01-01");
    fireEvent.click(within(dialog).getByRole("switch", { name: "Deceased" }));
    const passing = within(dialog).getByLabelText(/Date of passing/) as HTMLInputElement;
    // The picker itself starts at the birth date.
    expect(passing.min).toBe("2000-01-01");
    fireEvent.change(passing, { target: { value: "1990-01-01" } });

    expect(within(dialog).getByRole("alert").textContent).toMatch(
      /Date of passing can['’]t be before the date of birth\./,
    );
    expect(submit(dialog).disabled).toBe(true);

    fireEvent.change(passing, { target: { value: "2020-01-01" } });
    expect(within(dialog).queryByRole("alert")).toBeNull();
    expect(submit(dialog).disabled).toBe(false);
  });
});

// A create whose response is lost — a timeout, a dropped connection, a proxy 502
// after the server committed — looks exactly like one that never ran, so the person presses
// "Add person" again. Without an Idempotency-Key that second press is a second person in the
// tree (and, for someone added as deceased, a second cause-of-death condition). With the SAME key
// the server replays the first create.

type Call = [string, Record<string, unknown>, { idempotencyKey?: string } | undefined];
const calls = () => state.createMember.mock.calls as Call[];

function renderDialog(queryClient = new QueryClient({
  defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
})) {
  return render(
    <QueryClientProvider client={queryClient}>
      <AddMemberDialog familyId="family-1" />
    </QueryClientProvider>,
  );
}

const openAndFill = (name: string) => {
  fireEvent.click(screen.getByRole("button", { name: /add person/i }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: name } });
  fireEvent.click(within(dialog).getByRole("radio", { name: "Female" }));
  fireEvent.change(dialog.querySelector("#bdf-input")!, { target: { value: "1990-04-01" } });
};

const submitAndWait = async (n: number) => {
  fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? within(screen.getByRole("dialog")).getByRole("button", { name: /add person/i }));
  await waitFor(() => expect(state.createMember).toHaveBeenCalledTimes(n));
};

describe("AddMemberDialog create key", () => {
  it("aMemberRetryAfterANetworkErrorReusesTheKey", async () => {
    state.createMember
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue({ id: "m-new", display_name: "Jane" });
    renderDialog();

    openAndFill("Jane");
    await submitAndWait(1);
    await submitAndWait(2);

    const [first, retry] = calls();
    expect(first[2]?.idempotencyKey).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(retry[2]?.idempotencyKey).toBe(first[2]?.idempotencyKey);
  });

  it("aNewPersonAfterASaveGetsANewKey", async () => {
    state.createMember.mockResolvedValue({ id: "m-new", display_name: "Jane" });
    renderDialog();

    openAndFill("Jane");
    await submitAndWait(1);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    openAndFill("Sam");
    await submitAndWait(2);

    const [first, second] = calls();
    expect(second[2]?.idempotencyKey).toBeTruthy();
    expect(second[2]?.idempotencyKey).not.toBe(first[2]?.idempotencyKey);
  });

  it("closingTheDialogRetainsTheUnconfirmedKeyAndFields", async () => {
    state.createMember.mockRejectedValue(new Error("offline"));
    renderDialog();

    openAndFill("Jane");
    await submitAndWait(1);
    // Hiding an unconfirmed form retains its original intent.
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    fireEvent.click(screen.getByRole("button", { name: /add person/i }));
    expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("Jane");
    await submitAndWait(2);

    const [first, second] = calls();
    expect(second[2]?.idempotencyKey).toBeTruthy();
    expect(second).toEqual(first);
  });

  it("aSpentAttemptNeedsExplicitHistoryReviewBeforeANewKey", async () => {
    // A 4xx stored nothing under the key (the request's transaction rolled back), or replayed a
    // person since deleted — a 404 that would otherwise answer every later Save.
    state.createMember
      .mockRejectedValueOnce(new ApiError(404, "member not found", undefined, true))
      .mockResolvedValue({ id: "m-new", display_name: "Jane" });
    renderDialog();

    openAndFill("Jane");
    await submitAndWait(1);
    await screen.findByRole("alert");
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "I've checked saved history" }));
    fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Jane" } });
    fireEvent.click(screen.getByRole("radio", { name: "Female" }));
    fireEvent.change(screen.getByRole("dialog").querySelector("#bdf-input")!, { target: { value: "1990-04-01" } });
    await submitAndWait(2);

    const [first, second] = calls();
    expect(second[2]?.idempotencyKey).toBeTruthy();
    expect(second[2]?.idempotencyKey).not.toBe(first[2]?.idempotencyKey);
  });

  it("a new entry in the same dialog never gets the last person's exact birth date", async () => {
    state.createMember.mockRejectedValueOnce(new ApiError(404, "member not found", undefined, true));
    renderDialog();
    openAndFill("Jane");
    fireEvent.click(screen.getByRole("tab", { name: "Year only" }));
    await submitAndWait(1);
    fireEvent.click(await screen.findByRole("button", { name: "I've checked saved history" }));
    fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));

    fireEvent.click(screen.getByRole("tab", { name: "Year only" }));
    fireEvent.change(screen.getByRole("dialog").querySelector("#bdf-input")!, { target: { value: "1990" } });
    fireEvent.click(screen.getByRole("tab", { name: "Exact date" }));
    expect((screen.getByRole("dialog").querySelector("#bdf-input") as HTMLInputElement).value).toBe("");
  });

  // A quota refusal stored nothing — fixed copy, values and key kept, never "spent".
  it.each([
    [409, "member_limit_reached", "This family has reached its person limit. Remove a person you no longer track, or ask your operator to raise the limit."],
    [429, "person_creation_limit", "You have reached today's limit of 20 new people. Try again in 3 hours."],
  ])("aQuota%sKeepsTheFormAndKey (%s)", async (status, code, message) => {
    state.createMember
      .mockRejectedValueOnce(new ApiError(status, message, { code, message: "server copy" }, true))
      .mockResolvedValue({ id: "m-new", display_name: "Jane" });
    renderDialog();

    openAndFill("Jane");
    await submitAndWait(1);
    expect((await screen.findByRole("alert")).textContent).toContain(message);
    expect(screen.queryByRole("button", { name: "I've checked saved history" })).toBeNull();
    expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("Jane");
    await submitAndWait(2);

    const [first, retry] = calls();
    expect(retry[2]?.idempotencyKey).toBe(first[2]?.idempotencyKey);
  });

  it("aReplayedPersonIsNotListedTwice", async () => {
    // A replay returns the person the lost attempt made — who SSE / a reconnect refetch has
    // usually put in the list already. Appending them again showed two Janes (one React key).
    const jane = { id: "m-new", display_name: "Jane" } as Member;
    const queryClient = new QueryClient({
      defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
    });
    queryClient.setQueryData<Member[]>(["members", "family-1"], [jane]);
    state.createMember.mockResolvedValue(jane);
    renderDialog(queryClient);

    openAndFill("Jane");
    await submitAndWait(1);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    expect(queryClient.getQueryData<Member[]>(["members", "family-1"])).toEqual([jane]);
  });
});

// One relationship choice contract — nothing is preselected, "No relationship recorded"
// is a deliberate choice that sends no edge, and the preview uses the shared possessive copy.
describe("AddMemberDialog relationship choice", () => {
  const tom = { id: "tom", display_name: "Tom", is_self: false } as Member;

  it("starts on a disabled placeholder and offers No relationship recorded", () => {
    const { dialog } = openDialog();
    const select = within(dialog).getByLabelText("Relationship") as HTMLSelectElement;
    expect(select.value).toBe("");
    const placeholder = within(select).getByRole("option", { name: "Choose" }) as HTMLOptionElement;
    expect(placeholder.disabled).toBe(true);
    expect(within(select).getByRole("option", { name: "No relationship recorded" })).toBeTruthy();
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Pat" } });
    fireEvent.change(within(dialog).getByLabelText(/^Date of birth/), { target: { value: "1950-05-01" } });
    fireEvent.click(within(dialog).getByRole("radio", { name: "Male" }));
    expect(submit(dialog).disabled).toBe(true);
  });

  it("saves a deliberate no-edge person with no relationship object", async () => {
    state.createMember.mockResolvedValue(created({ relationship_label: null }));
    const { dialog, onCreated } = openDialog();
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Pat" } });
    fireEvent.change(within(dialog).getByLabelText("Relationship"), { target: { value: "none" } });
    expect(within(dialog).getByText("Pat will be added with no relationship recorded")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("radio", { name: "Male" }));
    fireEvent.change(within(dialog).getByLabelText(/^Date of birth/), { target: { value: "1950-05-01" } });
    fireEvent.click(submit(dialog));
    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    const [, body] = state.createMember.mock.calls[0];
    expect(body.relationship).toBeUndefined();
    expect(body.relationship_label).toBeNull();
  });

  it("previews with the shared possessive copy", () => {
    const { dialog } = openDialog(vi.fn(), [me, tom]);
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Ana" } });
    fireEvent.change(within(dialog).getByLabelText("Relationship"), { target: { value: "Daughter" } });
    chooseAnchor(dialog);
    expect(within(dialog).getByText("Ana will be added as your daughter")).toBeTruthy();
    fireEvent.change(within(dialog).getByLabelText("Of"), { target: { value: "tom" } });
    expect(within(dialog).getByText("Ana will be added as Tom's daughter")).toBeTruthy();
  });

  it("preselects a validated caller anchor and takes the host's title and submit label", async () => {
    state.createMember.mockResolvedValue(created());
    const qc = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } });
    const onCreated = vi.fn();
    render(
      <QueryClientProvider client={qc}>
        <AddMemberDialog familyId="f1" members={[me, tom]} onCreated={onCreated} open hideTrigger
          defaultAnchorId="tom" title="Add a relative" submitLabel="Save relative" />
      </QueryClientProvider>,
    );
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByRole("heading", { name: "Add a relative" })).toBeTruthy();
    expect((within(dialog).getByLabelText("Relationship") as HTMLSelectElement).value).toBe("");
    expect((within(dialog).getByLabelText("Of") as HTMLSelectElement).value).toBe("tom");
    fillFather(dialog);
    fireEvent.click(within(dialog).getByRole("button", { name: "Save relative" }));
    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    expect(state.createMember.mock.calls[0][1].relationship.other_member_id).toBe("tom");
  });

  it("preselects nobody as the anchor: a direct relationship needs a deliberate Of", () => {
    const { dialog } = openDialog(vi.fn(), [me, tom]);
    const of = within(dialog).getByLabelText("Of") as HTMLSelectElement;
    expect(of.value).toBe("");
    expect((within(of).getByRole("option", { name: "Choose" }) as HTMLOptionElement).disabled).toBe(true);
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Pat" } });
    fireEvent.change(within(dialog).getByLabelText("Relationship"), { target: { value: "Father" } });
    fireEvent.change(within(dialog).getByLabelText(/^Date of birth/), { target: { value: "1950-05-01" } });
    expect(within(dialog).queryByText(/will be added as/)).toBeNull();
    expect(submit(dialog).disabled).toBe(true);
    fireEvent.change(of, { target: { value: "tom" } });
    expect(within(dialog).getByText("Pat will be added as Tom's father")).toBeTruthy();
    expect(submit(dialog).disabled).toBe(false);
  });

  it("starts Of on the only person there is", () => {
    const { dialog } = openDialog();
    expect((within(dialog).getByLabelText("Of") as HTMLSelectElement).value).toBe("me");
    fireEvent.change(within(dialog).getByLabelText("Relationship"), { target: { value: "Wife" } });
    expect(within(dialog).getByText("This person will be added as your wife")).toBeTruthy();
  });

  it("keeps the only person as Of when someone else is added meanwhile", () => {
    const qc = new QueryClient();
    const view = (members: Member[]) => (
      <QueryClientProvider client={qc}>
        <AddMemberDialog familyId="f1" members={members} open hideTrigger />
      </QueryClientProvider>
    );
    const { rerender } = render(view([me]));
    fireEvent.change(screen.getByLabelText("Relationship"), { target: { value: "Father" } });
    rerender(view([me, { id: "tom", display_name: "Tom" } as Member]));
    expect((screen.getByLabelText("Of") as HTMLSelectElement).value).toBe("me");
    // A chosen person who is gone is asked for again, never swapped for whoever is left.
    fireEvent.change(screen.getByLabelText("Of"), { target: { value: "tom" } });
    rerender(view([me]));
    expect((screen.getByLabelText("Of") as HTMLSelectElement).value).toBe("");
  });

  it("says the sex was pre-filled only while that is true", () => {
    const { dialog } = openDialog();
    expect(within(dialog).queryByText(/Pre-filled/)).toBeNull();
    fireEvent.change(within(dialog).getByLabelText("Relationship"), { target: { value: "Wife" } });
    expect(within(dialog).getByText(/Pre-filled from the relationship/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("radio", { name: "Intersex" }));
    expect(within(dialog).queryByText(/Pre-filled/)).toBeNull();
  });

  it("ignores a foreign caller anchor", () => {
    const qc = new QueryClient();
    render(
      <QueryClientProvider client={qc}>
        <AddMemberDialog familyId="f1" members={[me, tom]} open hideTrigger defaultAnchorId="foreign" />
      </QueryClientProvider>,
    );
    expect((screen.getByLabelText("Of") as HTMLSelectElement).value).toBe("");
  });

  it("opens when the browser blocks site data", () => {
    const blocked = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    try {
      const { dialog } = openDialog();
      expect(within(dialog).getByRole("checkbox")).toBeTruthy(); // asks for the acknowledgment again
    } finally {
      blocked.mockRestore();
    }
  });

  it.each([
    [new ApiError(422, "refused", undefined, true), /^Pat wasn't added\./],
    [new NetworkError("lost"), /^We couldn't confirm whether Pat was added\./],
  ])("says so when a save fails after its page has gone", async (failure, copy) => {
    let fail = (_: Error) => {};
    state.createMember.mockReturnValue(new Promise((_, reject) => { fail = reject; }));
    const { dialog } = openDialog();
    fillFather(dialog);
    fireEvent.click(submit(dialog));
    await waitFor(() => expect(state.createMember).toHaveBeenCalledTimes(1));
    cleanup();
    expect(toast.error).not.toHaveBeenCalled();
    await act(async () => fail(failure));
    expect(toast.error).toHaveBeenCalledTimes(1);
    expect(vi.mocked(toast.error).mock.calls[0][0]).toMatch(copy);
  });

  it("never says nothing was added when an earlier try went unanswered", async () => {
    let fail = (_: Error) => {};
    state.createMember
      .mockRejectedValueOnce(new NetworkError("lost"))
      .mockReturnValueOnce(new Promise((_, reject) => { fail = reject; }));
    const { dialog } = openDialog();
    fillFather(dialog);
    fireEvent.click(submit(dialog));
    fireEvent.click(await within(dialog).findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(state.createMember).toHaveBeenCalledTimes(2));
    cleanup();
    await act(async () => fail(new ApiError(429, "slow down", undefined, true)));
    expect(vi.mocked(toast.error).mock.calls[0][0]).toMatch(/^We couldn't confirm/);
  });
});
