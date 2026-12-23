import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactElement, ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { ApiError } from "@/lib/api";
import type { LabCatalog, Member } from "@/lib/types";
import { AddLabPanelDialog } from "./AddLabPanelDialog";
import { AddRecordDialog } from "./AddRecordDialog";
import { AddRelationshipDialog } from "./AddRelationshipDialog";
import { GiveLoginAccessDialog } from "./GiveLoginAccessDialog";
import { IntakeDialog } from "./IntakeDialog";
import { InviteUserDialog } from "./InviteUserDialog";
import { RelationshipsCard } from "./RelationshipsCard";

// With explicit Retry/review, every user-facing create sends an
// Idempotency-Key that lives exactly as long as the form's fields. A retry after a lost response
// (a NetworkError: timeout, dropped connection, proxy 502 after the server committed) carries the SAME key, so the server replays the first
// create instead of writing a second record / edge / panel / invite / intake; a new form after a
// success gets a new key.
//
// The other half: the key must NOT outlive the intent it was minted for. The server replays on the
// header alone (the body is not compared), so a key still held after the user has moved on — to
// another person or a reviewed new relationship — answers the NEXT create with the first
// one's receipt: "saved", and nothing stored. A definitive 404/409 (`dropsCreateKey`) means no
// retry under the key can get past the answer — a replay of a since-deleted resource, or a key
// already used for a different request — so the next submit gets a fresh key rather than the same
// 404 forever, after checking saved history and explicitly starting a new entry. Any other 4xx
// (422, 429, 408, 403) KEEPS it: the reservation rolls back with a failed request, so a kept key
// that wrote nothing is harmless, while dropping it after an earlier lost attempt that may have committed duplicates the create.

const creates = vi.hoisted(() => ({
  createRecord: vi.fn(),
  createRelationship: vi.fn(),
  submitIntake: vi.fn(),
  inviteMember: vi.fn(),
  createLabPanel: vi.fn(),
}));

const alice = { id: "person-a", display_name: "Alice", is_self: true } as Member;
const bob = { id: "person-b", display_name: "Bob", is_self: false } as Member;
const carol = { id: "person-c", display_name: "Carol", is_self: false } as Member;

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
// The wizard's own steps are not what this is about: a Finish that submits one answer set.
vi.mock("@/components/IntakeWizard", () => ({
  IntakeWizard: ({ onSubmit, editsLocked, renderContent }: {
    onSubmit: (answers: object) => void;
    editsLocked: boolean;
    renderContent: (content: ReactNode) => ReactNode;
  }) => renderContent(
    <button type="button" disabled={editsLocked} onClick={() => onSubmit({})}>
      Finish
    </button>,
  ),
}));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  api: {
    ...creates,
    unitUsage: vi.fn(async () => ({ default_private: false, preferred_taxonomy: "icd10" })),
    conditionCatalog: vi.fn(async () => ({ concepts: [] })),
    listRelationships: vi.fn(async () => []),
    listMembers: vi.fn(async () => [alice, bob, carol]),
    intakeCatalog: vi.fn(async () => ({ groups: [] })),
    getQuestionnaireCatalog: vi.fn(async () => ({ questionnaires: [] })),
  },
}));

function renderWith(ui: ReactElement) {
  const queryClient = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  const wrap = (el: ReactElement) => <QueryClientProvider client={queryClient}><ResolvedFlagFixture familyId="f1" userId="u1">{el}</ResolvedFlagFixture></QueryClientProvider>;
  const result = render(wrap(ui));
  // The same component instance with new props — a host page re-used for another person.
  return { ...result, rerenderWith: (next: ReactElement) => result.rerender(wrap(next)) };
}

/** The Idempotency-Key each call carried (it is always the trailing options argument). */
const keysOf = (fn: Mock) =>
  fn.mock.calls.map((c) => (c[c.length - 1] as { idempotencyKey?: string } | undefined)?.idempotencyKey);

const calledTimes = (fn: Mock, n: number) => waitFor(() => expect(fn).toHaveBeenCalledTimes(n));

/** Explicit Retry sends the original attempt, including lab panels. */
async function expectRetryReusesTheKey(fn: Mock, submit: () => void, explicitRetry = true) {
  fn.mockRejectedValueOnce(new Error("offline"));
  submit();
  await calledTimes(fn, 1);
  if (explicitRetry) {
    await screen.findByRole("button", { name: "Retry" });
    submit();
    expect(fn).toHaveBeenCalledTimes(1);
    await clickRetry();
  } else submit();
  await calledTimes(fn, 2);
  const [first, retry] = keysOf(fn);
  expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  expect(retry).toBe(first);
}

/** Two submits whose keys must differ — the second is a new create, never a replay. */
function expectDifferentKeys(fn: Mock) {
  const keys = keysOf(fn);
  expect(keys).toHaveLength(2);
  expect(keys[1]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  expect(keys[1]).not.toBe(keys[0]);
}

const clickRetry = async () => fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
const expireAttempt = async () => {
  vi.spyOn(Date, "now").mockReturnValue(Date.now() + 6 * 86_400_000);
  await clickRetry(); // Age parking must not send or allocate a replacement key.
};
const reviewNewEntry = async () => {
  const review = await screen.findByRole("button", { name: /^I've checked (saved history|invitations)$/ });
  fireEvent.click(review);
  fireEvent.click(screen.getByRole("button", {
    name: review.textContent === "I've checked invitations" ? "Start a new invite" : "Start a new entry",
  }));
};

/** A definitive 404 parks the attempt until the user reviews history and starts anew. */
async function expectAnAnswerDropsTheKey(fn: Mock, submit: () => void, refill?: () => void) {
  fn.mockRejectedValueOnce(new ApiError(404, "not found", undefined, true));
  submit();
  await calledTimes(fn, 1);
  if (refill) {
    await screen.findByRole("button", { name: /^I've checked (saved history|invitations)$/ });
    submit();
    expect(fn).toHaveBeenCalledTimes(1);
    await reviewNewEntry();
    refill();
  }
  submit();
  await calledTimes(fn, 2);
  expectDifferentKeys(fn);
}

const dialog = () => screen.getByRole("dialog");
// Submitted directly: jsdom's constraint validation would stop a click at a `required` field
// these tests leave blank.
const submitDialog = () => fireEvent.submit(dialog().querySelector("form")!);
const closed = () => waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

afterEach(() => vi.restoreAllMocks());

beforeEach(() => {
  for (const fn of Object.values(creates)) fn.mockReset();
});

describe("AddRecordDialog", () => {
  const fill = () => fireEvent.change(within(dialog()).getByLabelText("Title"), { target: { value: "Flu" } });
  const open = () => {
    fireEvent.click(screen.getByRole("button", { name: /add record/i }));
    fill();
  };
  const ui = <AddRecordDialog familyId="f1" member={alice} defaultType="note" allowedTypes={["note"]} />;

  it("aRecordRetryReusesTheKey", async () => {
    creates.createRecord.mockResolvedValue({ id: "r1" });
    renderWith(ui);
    open();
    await expectRetryReusesTheKey(creates.createRecord, submitDialog);
  });

  it("aNewRecordAfterASaveGetsANewKey", async () => {
    creates.createRecord.mockResolvedValue({ id: "r1" });
    renderWith(ui);
    open();
    submitDialog();
    await calledTimes(creates.createRecord, 1);
    await closed();
    open();
    submitDialog();
    await calledTimes(creates.createRecord, 2);
    const [first, second] = keysOf(creates.createRecord);
    expect(second).toBeTruthy();
    expect(second).not.toBe(first);
  });

  it("aRecordForAnotherPersonGetsANewKey", async () => {
    // PersonPage is re-used across people/:memberId, so this dialog (and its key) outlives the
    // person it was opened for. Alice's lost save must not answer Bob's record with Alice's.
    creates.createRecord.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "r1" });
    const { rerenderWith } = renderWith(ui);
    open();
    submitDialog();
    await calledTimes(creates.createRecord, 1);
    rerenderWith(
      <AddRecordDialog familyId="f1" member={bob} defaultType="note" allowedTypes={["note"]} />,
    );
    fill();
    submitDialog();
    await calledTimes(creates.createRecord, 2);
    expectDifferentKeys(creates.createRecord);
  });

  it("closingTheRecordDialogRetainsItsKeyUntilReviewedRestart", async () => {
    // Hiding retains an unknown attempt; expiry and explicit review allow a new key.
    creates.createRecord.mockRejectedValue(new Error("offline"));
    renderWith(ui);
    open();
    submitDialog();
    await calledTimes(creates.createRecord, 1);
    await screen.findByRole("button", { name: "Retry" });
    fireEvent.keyDown(dialog(), { key: "Escape" });
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    await closed();
    open();
    await expireAttempt();
    await reviewNewEntry();
    fill();
    submitDialog();
    await calledTimes(creates.createRecord, 2);
    expectDifferentKeys(creates.createRecord);
  });

  it("aDefinitiveAnswerDropsTheRecordKey", async () => {
    creates.createRecord.mockResolvedValue({ id: "r1" });
    renderWith(ui);
    open();
    await expectAnAnswerDropsTheKey(creates.createRecord, submitDialog, fill);
  });

  /** A non-definitive 4xx, then a successful retry: both calls carry the same key. */
  async function expectStatusKeepsTheRecordKey(status: number) {
    creates.createRecord
      .mockRejectedValueOnce(new ApiError(status, "bad", undefined, true))
      .mockResolvedValue({ id: "r1" });
    renderWith(ui);
    open();
    submitDialog();
    await calledTimes(creates.createRecord, 1);
    await screen.findByRole("alert");
    // A 422 unlocked the form, so its own button sends it again.
    if (status === 422) submitDialog(); else await clickRetry();
    await calledTimes(creates.createRecord, 2);
    const [first, retry] = keysOf(creates.createRecord);
    expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(retry).toBe(first);
  }

  it("a422KeepsTheKey", () => expectStatusKeepsTheRecordKey(422));

  it("a429KeepsTheKey", () => expectStatusKeepsTheRecordKey(429));

  it("aRateLimitedRetryKeepsTheKey", async () => {
    // The first Save's response is lost (it may have committed); the retry meets an edge 429 that
    // never looked at the key. A fresh key on the third Save would write the record twice.
    creates.createRecord
      .mockRejectedValueOnce(new Error("offline"))
      .mockRejectedValueOnce(new ApiError(429, "slow down"))
      .mockResolvedValue({ id: "r1" });
    renderWith(ui);
    open();
    submitDialog();
    await calledTimes(creates.createRecord, 1);
    await clickRetry();
    await calledTimes(creates.createRecord, 2);
    await clickRetry();
    await calledTimes(creates.createRecord, 3);
    const keys = keysOf(creates.createRecord);
    expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keys).toEqual([keys[0], keys[0], keys[0]]);
  });

  it("aServerErrorKeepsTheRecordKey", async () => {
    // A 5xx may have come after the commit — only an answer that stored nothing drops the key.
    creates.createRecord.mockRejectedValueOnce(new ApiError(500, "boom")).mockResolvedValue({ id: "r1" });
    renderWith(ui);
    open();
    submitDialog();
    await calledTimes(creates.createRecord, 1);
    await clickRetry();
    await calledTimes(creates.createRecord, 2);
    const [first, retry] = keysOf(creates.createRecord);
    expect(retry).toBe(first);
  });
});

describe("AddRelationshipDialog", () => {
  const fill = () => {
    fireEvent.change(dialog().querySelector("#rel-from")!, { target: { value: alice.id } });
    fireEvent.change(dialog().querySelector("#rel-to")!, { target: { value: bob.id } });
  };
  const open = () => { fireEvent.click(screen.getByRole("button", { name: /add relationship/i })); fill(); };
  const ui = <AddRelationshipDialog familyId="f1" members={[alice, bob]} />;

  it("aRelationshipRetryReusesTheKey", async () => {
    creates.createRelationship.mockResolvedValue({ id: "e1" });
    renderWith(ui);
    open();
    await expectRetryReusesTheKey(creates.createRelationship, submitDialog);
  });

  it("aNewRelationshipAfterASaveGetsANewKey", async () => {
    creates.createRelationship.mockResolvedValue({ id: "e1" });
    renderWith(ui);
    open();
    submitDialog();
    await calledTimes(creates.createRelationship, 1);
    await closed();
    open();
    submitDialog();
    await calledTimes(creates.createRelationship, 2);
    expectDifferentKeys(creates.createRelationship);
  });

  it("closingTheRelationshipDialogRetainsItsKeyUntilReviewedRestart", async () => {
    creates.createRelationship.mockRejectedValue(new Error("offline"));
    renderWith(ui);
    open();
    submitDialog();
    await calledTimes(creates.createRelationship, 1);
    await screen.findByRole("button", { name: "Retry" });
    fireEvent.keyDown(dialog(), { key: "Escape" });
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    await closed();
    open();
    await expireAttempt();
    await reviewNewEntry();
    fill();
    submitDialog();
    await calledTimes(creates.createRelationship, 2);
    expectDifferentKeys(creates.createRelationship);
  });

  it("aDefinitiveAnswerDropsTheRelationshipKey", async () => {
    creates.createRelationship.mockResolvedValue({ id: "e1" });
    renderWith(ui);
    open();
    await expectAnAnswerDropsTheKey(creates.createRelationship, submitDialog, fill);
  });
});

describe("RelationshipsCard", () => {
  it("aRelationshipRetryReusesTheKeyAndANewOneGetsANewKey", async () => {
    creates.createRelationship.mockResolvedValue({ id: "e1" });
    renderWith(<RelationshipsCard familyId="f1" member={alice} />);
    const person = await screen.findByRole("combobox", { name: "Person" });
    await waitFor(() => expect(within(person).queryByText("Bob")).not.toBeNull());
    const add = () => {
      fireEvent.change(person, { target: { value: bob.id } });
      fireEvent.click(screen.getByRole("button", { name: /^add$/i }));
    };
    await expectRetryReusesTheKey(creates.createRelationship, add);

    add(); // the retry above succeeded, so this is a new relationship
    await calledTimes(creates.createRelationship, 3);
    const keys = keysOf(creates.createRelationship);
    expect(keys[2]).toBeTruthy();
    expect(keys[2]).not.toBe(keys[1]);
  });

  /** The card's Person picker, once the members have loaded. */
  const personPicker = async () => {
    const person = await screen.findByRole("combobox", { name: "Person" });
    await waitFor(() => expect(within(person).queryByText("Bob")).not.toBeNull());
    return person;
  };
  const addWith = (person: HTMLElement, id: string) => {
    fireEvent.change(person, { target: { value: id } });
    fireEvent.click(screen.getByRole("button", { name: /^add$/i }));
  };

  it("aDifferentPersonIsANewRelationshipNotAReplay", async () => {
    // After Alice–Bob's lost response, expiry and history review permit a fresh edge to Carol.
    creates.createRelationship.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "e2" });
    renderWith(<RelationshipsCard familyId="f1" member={alice} />);
    const person = await personPicker();
    addWith(person, bob.id);
    await calledTimes(creates.createRelationship, 1);
    await expireAttempt();
    expect(creates.createRelationship).toHaveBeenCalledTimes(1);
    await reviewNewEntry();
    addWith(person, carol.id);
    await calledTimes(creates.createRelationship, 2);
    expectDifferentKeys(creates.createRelationship);
  });

  it("anotherPersonsCardGetsANewKey", async () => {
    // PersonPage keeps this card mounted across people/:memberId, picker state and all.
    creates.createRelationship.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "e2" });
    const { rerenderWith } = renderWith(<RelationshipsCard familyId="f1" member={alice} />);
    addWith(await personPicker(), bob.id);
    await calledTimes(creates.createRelationship, 1);
    rerenderWith(<RelationshipsCard familyId="f1" member={carol} />);
    addWith(await personPicker(), bob.id);
    await calledTimes(creates.createRelationship, 2);
    expectDifferentKeys(creates.createRelationship);
  });

  it("aDefinitiveAnswerDropsTheCardKey", async () => {
    creates.createRelationship.mockResolvedValue({ id: "e1" });
    renderWith(<RelationshipsCard familyId="f1" member={alice} />);
    const person = await personPicker();
    await expectAnAnswerDropsTheKey(creates.createRelationship, () => addWith(person, bob.id), () => {});
  });
});

describe("IntakeDialog", () => {
  const open = async () => {
    fireEvent.click(screen.getByRole("button", { name: /health-history intake/i }));
    return screen.findByRole("button", { name: "Finish" });
  };

  it("anIntakeRetryReusesTheKey", async () => {
    creates.submitIntake.mockResolvedValue({ id: "s1" });
    renderWith(<IntakeDialog familyId="f1" member={alice} />);
    const finish = await open();
    await expectRetryReusesTheKey(creates.submitIntake, () => fireEvent.click(finish));
  });

  it("closingTheIntakeRetainsItsKeyUntilReviewedRestart", async () => {
    // A hidden wizard retains its unknown attempt until expiry and saved-history review.
    creates.submitIntake.mockRejectedValue(new Error("offline"));
    renderWith(<IntakeDialog familyId="f1" member={alice} />);
    fireEvent.click(await open());
    await calledTimes(creates.submitIntake, 1);
    await screen.findByRole("button", { name: "Retry" });
    fireEvent.keyDown(dialog(), { key: "Escape" });
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    await closed();
    await open();
    await expireAttempt();
    expect(creates.submitIntake).toHaveBeenCalledTimes(1);
    await reviewNewEntry();
    fireEvent.click(screen.getByRole("button", { name: "Finish" }));
    await calledTimes(creates.submitIntake, 2);
    const [first, second] = keysOf(creates.submitIntake);
    expect(second).toBeTruthy();
    expect(second).not.toBe(first);
  });

  it("aDefinitiveAnswerDropsTheIntakeKey", async () => {
    creates.submitIntake.mockResolvedValue({ id: "s1" });
    renderWith(<IntakeDialog familyId="f1" member={alice} />);
    await open();
    await expectAnAnswerDropsTheKey(creates.submitIntake, () => fireEvent.click(screen.getByRole("button", { name: "Finish" })), () => {});
  });
});

describe("InviteUserDialog", () => {
  const fill = () => {
    fireEvent.change(within(dialog()).getByLabelText("Name"), { target: { value: "Sam" } });
    fireEvent.change(within(dialog()).getByLabelText("Email"), { target: { value: "sam@example.com" } });
  };
  const open = () => { fireEvent.click(screen.getByRole("button", { name: /invite user/i })); fill(); };

  it("anInviteRetryReusesTheKey", async () => {
    creates.inviteMember.mockResolvedValue({ id: "i1", email: "sam@example.com", token: "raw-token" });
    renderWith(<InviteUserDialog familyId="f1" />);
    open();
    await expectRetryReusesTheKey(creates.inviteMember, submitDialog);
  });

  it("aReplayedInviteSaysCreatedAndPointsAtResend", async () => {
    // A replay carries token=null: the server keeps only the token's hash, so it cannot hand the
    // link back. Leaving the form up read as "nothing happened" and invited a second attempt.
    // "Created", never "sent": whether the lost attempt's email went out is unknown, and the
    // invite result never claims delivery (C4 — InviteLinkResult).
    creates.inviteMember.mockResolvedValue({ id: "i1", email: "sam@example.com", token: null });
    renderWith(<InviteUserDialog familyId="f1" />);
    open();
    submitDialog();
    expect(await within(dialog()).findByText("Invite created")).not.toBeNull();
    expect(dialog().textContent).toMatch(/can['’]t be shown again/);
    expect(dialog().textContent).toMatch(/Resend/);
    expect(dialog().textContent).not.toMatch(/accept-invite#token=/);
  });

  it("aNewInviteAfterDoneGetsANewKey", async () => {
    creates.inviteMember.mockResolvedValue({ id: "i1", email: "sam@example.com", token: "raw-token" });
    renderWith(<InviteUserDialog familyId="f1" />);
    open();
    submitDialog();
    fireEvent.click(await within(dialog()).findByRole("button", { name: "Done" }));
    await closed();
    open();
    submitDialog();
    await calledTimes(creates.inviteMember, 2);
    const [first, second] = keysOf(creates.inviteMember);
    expect(second).toBeTruthy();
    expect(second).not.toBe(first);
  });

  it("aReplayedInviteNamesTheAddressItWentTo", async () => {
    // The replay ignores the retry's body: an address corrected after the lost response was not
    // the one emailed, so the confirmation must name the invite's own address.
    creates.inviteMember
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue({ id: "i1", email: "sam@exmaple.example.com", token: null });
    renderWith(<InviteUserDialog familyId="f1" />);
    open();
    fireEvent.change(within(dialog()).getByLabelText("Email"), { target: { value: "sam@exmaple.example.com" } });
    submitDialog();
    await calledTimes(creates.inviteMember, 1);
    fireEvent.change(within(dialog()).getByLabelText("Email"), { target: { value: "sam@example.com" } });
    await clickRetry();
    await within(dialog()).findByText("Invite created");
    expect(dialog().textContent).toContain("The invite for sam@exmaple.example.com");
    expect(dialog().textContent).not.toContain("sam@example.com");
  });

  it("aDefinitiveAnswerDropsTheInviteKey", async () => {
    creates.inviteMember.mockResolvedValue({ id: "i1", email: "sam@example.com", token: "raw-token" });
    renderWith(<InviteUserDialog familyId="f1" />);
    open();
    await expectAnAnswerDropsTheKey(creates.inviteMember, submitDialog, fill);
  });
});

describe("GiveLoginAccessDialog", () => {
  const fill = () => {
    fireEvent.change(within(dialog()).getByLabelText("Their email"), {
      target: { value: "bob@example.com" },
    });
  };
  const open = () => { fireEvent.click(screen.getByRole("button", { name: /give login access/i })); fill(); };

  it("aLoginInviteRetryReusesTheKey", async () => {
    creates.inviteMember.mockResolvedValue({ id: "i1", email: "bob@example.com", token: "raw-token" });
    renderWith(<GiveLoginAccessDialog familyId="f1" member={bob} />);
    open();
    await expectRetryReusesTheKey(creates.inviteMember, submitDialog);
  });

  it("aReplayedLoginInviteSaysCreatedAndPointsAtResend", async () => {
    creates.inviteMember.mockResolvedValue({ id: "i1", email: "bob@example.com", token: null });
    renderWith(<GiveLoginAccessDialog familyId="f1" member={bob} />);
    open();
    submitDialog();
    expect(await within(dialog()).findByText("Invite created")).not.toBeNull();
    expect(dialog().textContent).toMatch(/can['’]t be shown again/);
    expect(dialog().textContent).toMatch(/Resend/);
    expect(dialog().textContent).not.toMatch(/accept-invite#token=/);
  });

  it("aNewLoginInviteAfterDoneGetsANewKey", async () => {
    creates.inviteMember.mockResolvedValue({ id: "i1", email: "bob@example.com", token: "raw-token" });
    renderWith(<GiveLoginAccessDialog familyId="f1" member={bob} />);
    open();
    submitDialog();
    fireEvent.click(await within(dialog()).findByRole("button", { name: "Done" }));
    await closed();
    open();
    submitDialog();
    await calledTimes(creates.inviteMember, 2);
    expectDifferentKeys(creates.inviteMember);
  });

  it("aReplayedLoginInviteNamesTheAddressItWentTo", async () => {
    creates.inviteMember
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue({ id: "i1", email: "bob@exmaple.example.com", token: null });
    renderWith(<GiveLoginAccessDialog familyId="f1" member={bob} />);
    open();
    fireEvent.change(within(dialog()).getByLabelText("Their email"), {
      target: { value: "bob@exmaple.example.com" },
    });
    submitDialog();
    await calledTimes(creates.inviteMember, 1);
    fireEvent.change(within(dialog()).getByLabelText("Their email"), {
      target: { value: "bob@example.com" },
    });
    await clickRetry();
    await within(dialog()).findByText("Invite created");
    expect(dialog().textContent).toContain("The invite for bob@exmaple.example.com");
    expect(dialog().textContent).not.toContain("bob@example.com");
  });

  it("aDefinitiveAnswerDropsTheLoginInviteKey", async () => {
    creates.inviteMember.mockResolvedValue({ id: "i1", email: "bob@example.com", token: "raw-token" });
    renderWith(<GiveLoginAccessDialog familyId="f1" member={bob} />);
    open();
    await expectAnAnswerDropsTheKey(creates.inviteMember, submitDialog, fill);
  });
});

describe("AddLabPanelDialog", () => {
  const catalog = {
    panels: [{ key: "lipid", label: "Lipid panel", analytes: [] }],
    analytes: [],
  } as unknown as LabCatalog;

  const open = () => fireEvent.click(screen.getByRole("button", { name: /add results/i }));
  // A panel needs at least one result before it will send: a custom analyte with a value.
  const submitPanel = () => {
    const analyte = within(dialog()).getByLabelText("Analyte name");
    fireEvent.change(analyte, { target: { value: "Glucose" } });
    const texts = [...dialog().querySelectorAll<HTMLInputElement>("input[type=text]")];
    fireEvent.change(texts[texts.indexOf(analyte as HTMLInputElement) + 1], { target: { value: "5.1" } });
    submitDialog();
  };
  const ui = <AddLabPanelDialog familyId="f1" member={alice} catalog={catalog} />;

  it("aPanelRetryReusesTheKey", async () => {
    creates.createLabPanel.mockResolvedValue({ id: "p1" });
    renderWith(ui);
    open();
    await expectRetryReusesTheKey(creates.createLabPanel, submitPanel);
  });

  it("aNewPanelAfterASaveGetsANewKey", async () => {
    creates.createLabPanel.mockResolvedValue({ id: "p1" });
    renderWith(ui);
    open();
    submitPanel();
    await calledTimes(creates.createLabPanel, 1);
    await closed();
    open();
    submitPanel();
    await calledTimes(creates.createLabPanel, 2);
    expectDifferentKeys(creates.createLabPanel);
  });

  it("aDefinitiveAnswerDropsThePanelKey", async () => {
    creates.createLabPanel.mockResolvedValue({ id: "p1" });
    renderWith(ui);
    open();
    creates.createLabPanel.mockRejectedValueOnce(new ApiError(404, "not found", undefined, true));
    submitPanel(); await calledTimes(creates.createLabPanel, 1);
    fireEvent.click(await screen.findByRole("button", { name: "Start a new entry" }));
    fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
    expect(creates.createLabPanel).toHaveBeenCalledTimes(1);
    submitPanel(); await calledTimes(creates.createLabPanel, 2);
    expectDifferentKeys(creates.createLabPanel);
  });
});
