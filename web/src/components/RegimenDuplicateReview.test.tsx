import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { type ReactNode, useState } from "react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AddSupplementDialog } from "@/components/AddSupplementDialog";
import { useRegimenRestart } from "@/components/RegimenDuplicateReview";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, NetworkError } from "@/lib/api";
import type { Supplement } from "@/lib/types";
import { addDaysIso, today } from "@/lib/utils";

vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { addSupplement: vi.fn(), updateSupplement: vi.fn(), searchSupplementCatalog: vi.fn(),
    unitUsage: vi.fn(), listMembers: vi.fn() } };
});
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));

const mocked = api as unknown as Record<string, ReturnType<typeof vi.fn>>;
const ramipril = { id: "s1", member_id: "m1", kind: "medication", name: "Ramipril", dose: 5, dose_unit: "mg",
  is_course: false, started_on: "2026-01-02", ended_on: null };
const conflict = (code: string, patch: object = {}) => new ApiError(409, "Review the current regimen entries before continuing.",
  { code, member_id: "m1", kind: "medication", candidates: [ramipril], review_version: "v1", ...patch }, true);
const required = conflict("regimen_duplicate_review_required");

function Where() { const l = useLocation(); return <output data-testid="where">{l.pathname + l.search}</output>; }
const wrap = (ui: ReactNode) => render(
  <MemoryRouter>
    <QueryClientProvider client={new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } })}>
      {ui}<Where />
    </QueryClientProvider>
  </MemoryRouter>,
);

beforeEach(() => {
  mocked.searchSupplementCatalog.mockResolvedValue({ items: [], scope: "full" });
  mocked.unitUsage.mockResolvedValue({ default_private: false });
  mocked.listMembers.mockResolvedValue([{ id: "m1", display_name: "Sam Rivera" }]);
});
afterEach(() => { cleanup(); vi.resetAllMocks(); });

const review = () => screen.findByRole("dialog", { name: "You already have Ramipril 5 mg. Add another?" });
const calls = () => mocked.addSupplement.mock.calls as [string, Record<string, unknown>, { idempotencyKey: string }][];

describe("adding a medication the person already has", () => {
  const onOpenChange = vi.fn();
  async function add(name = "Ramipril", also?: (user: ReturnType<typeof userEvent.setup>) => Promise<void>) {
    const user = userEvent.setup();
    wrap(<AddSupplementDialog familyId="f1" memberId="m1" kind="medication" open onOpenChange={onOpenChange} />);
    await user.click(screen.getByRole("tab", { name: "Custom" }));
    await user.type(screen.getByLabelText("Name"), name);
    await user.click(screen.getByLabelText("Dose not known"));
    await also?.(user);
    const button = screen.getByRole("button", { name: "Add medication" });
    await waitFor(() => expect(button).toHaveProperty("disabled", false));
    await user.click(button);
    return user;
  }

  it("lists the entry and adds another under the same key only after a tap", async () => {
    mocked.addSupplement.mockRejectedValueOnce(required).mockResolvedValueOnce({ id: "s2" });
    const user = await add();
    const dialog = await review();
    expect(await within(dialog).findByText("For Sam Rivera")).toBeTruthy();
    expect(within(dialog).getByText("5 mg")).toBeTruthy();
    expect(within(dialog).getByText("Use another entry for a different strength or course.")).toBeTruthy();
    expect(screen.queryByText(/can't be retried/)).toBeNull();
    expect(calls()).toHaveLength(1);

    await user.click(within(dialog).getByRole("button", { name: "Add another" }));
    await waitFor(() => expect(calls()).toHaveLength(2));
    const [first, second] = calls();
    expect(second[1]).toEqual({ ...first[1], confirm_duplicate: true, review_version: "v1" });
    expect(second[2]).toEqual(first[2]);
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  });

  it("goes back with what was typed, sends nothing, and the next save is not confirmed", async () => {
    mocked.addSupplement.mockRejectedValueOnce(required).mockResolvedValueOnce({ id: "s2" });
    const user = await add();
    await user.click(within(await review()).getByRole("button", { name: "Go back" }));
    const name = await screen.findByLabelText<HTMLInputElement>("Name");
    expect(name.value).toBe("Ramipril");
    expect(calls()).toHaveLength(1);
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: "Add medication" })));

    await user.type(name, " LA");
    await user.click(screen.getByRole("button", { name: "Add medication" }));
    await waitFor(() => expect(calls()).toHaveLength(2));
    expect(calls()[1][1]).toMatchObject({ name: "Ramipril LA" });
    expect(calls()[1][1]).not.toHaveProperty("confirm_duplicate");
    expect(calls()[1][2]).toEqual(calls()[0][2]);
  });

  it.each([
    ["ends the attempt with the dialog, so the next one opens empty", "Go back", ""],
    ["keeps what was typed while the person looks at the entry they have", "View existing", "Ramipril"],
  ])("%s", async (_, leave, kept) => {
    mocked.addSupplement.mockRejectedValueOnce(required);
    function Host() {
      const [open, setOpen] = useState(true);
      return <><button type="button" onClick={() => setOpen(true)}>Reopen</button>
        <AddSupplementDialog familyId="f1" memberId="m1" kind="medication" open={open} onOpenChange={setOpen} /></>;
    }
    const user = userEvent.setup();
    wrap(<Host />);
    await user.click(screen.getByRole("tab", { name: "Custom" }));
    await user.type(screen.getByLabelText("Name"), "Ramipril");
    await user.click(screen.getByLabelText("Dose not known"));
    const button = screen.getByRole("button", { name: "Add medication" });
    await waitFor(() => expect(button).toHaveProperty("disabled", false));
    await user.click(button);
    const dialog = await review();
    if (leave === "View existing") await user.click(within(dialog).getByRole("link", { name: /^View existing/ }));
    else {
      await user.click(within(dialog).getByRole("button", { name: "Go back" }));
      await user.click(screen.getByRole("button", { name: "Close" }));
    }
    await user.click(await screen.findByRole("button", { name: "Reopen" }));
    await user.click(await screen.findByRole("tab", { name: "Custom" }));
    expect((await screen.findByLabelText<HTMLInputElement>("Name")).value).toBe(kept);
  });

  it("asks again about a changed list instead of confirming it", async () => {
    mocked.addSupplement.mockRejectedValueOnce(required)
      .mockRejectedValueOnce(conflict("regimen_duplicate_review_changed", { candidates: [{ ...ramipril, dose: 10 }], review_version: "v2" }))
      .mockResolvedValueOnce({ id: "s2" });
    const user = await add();
    await user.click(await within(await review()).findByRole("button", { name: "Add another" }));
    const next = await screen.findByRole("dialog", { name: "You already have Ramipril 10 mg. Add another?" });
    expect(calls()).toHaveLength(2);
    await user.click(within(next).getByRole("button", { name: "Add another" }));
    await waitFor(() => expect(calls()).toHaveLength(3));
    expect(calls()[2][1]).toMatchObject({ confirm_duplicate: true, review_version: "v2" });
    expect(calls()[2][2]).toEqual(calls()[0][2]);
  });

  it("retries a confirmation whose answer was lost with the same body and key", async () => {
    mocked.addSupplement.mockRejectedValueOnce(required).mockRejectedValueOnce(new NetworkError()).mockResolvedValueOnce({ id: "s2" });
    const user = await add();
    const dialog = await review();
    await within(dialog).findByText("For Sam Rivera");
    await user.click(within(dialog).getByRole("button", { name: "Add another" }));
    await user.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(calls()).toHaveLength(3));
    expect(calls()[2].slice(1)).toEqual(calls()[1].slice(1));
  });

  it("keeps the catalogue copy with the entry across the review", async () => {
    mocked.addSupplement.mockRejectedValueOnce(required).mockResolvedValueOnce({ id: "s2" });
    const user = await add("Ramipril", (u) => u.click(screen.getByLabelText(/Save to my medications/)));
    const dialog = await review();
    await within(dialog).findByText("For Sam Rivera");
    await user.click(within(dialog).getByRole("button", { name: "Add another" }));
    await waitFor(() => expect(calls()).toHaveLength(2));
    for (const [, body] of calls()) expect(body).toMatchObject({ name: "Ramipril", save_to_catalog: true });
  });

  it("opens the exact entry, writing nothing", async () => {
    mocked.addSupplement.mockRejectedValueOnce(required);
    const user = await add();
    await user.click(within(await review()).getByRole("link", { name: "View existing: Ramipril 5 mg" }));
    expect(screen.getByTestId("where").textContent).toBe("/medications/m1?item=s1");
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(calls()).toHaveLength(1);
  });

  it("holds the confirmation while the person can't be named", async () => {
    mocked.listMembers.mockRejectedValue(new NetworkError());
    mocked.addSupplement.mockRejectedValueOnce(required);
    await add();
    const dialog = await review();
    expect(await within(dialog).findByText("Person unavailable. Try again.")).toBeTruthy();
    expect(within(dialog).getByRole("button", { name: "Add another" })).toHaveProperty("disabled", true);
  });

  it("drops the review with the session", async () => {
    mocked.addSupplement.mockRejectedValueOnce(required);
    await add();
    await review();
    act(() => { window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)); });
    await waitFor(() => expect(screen.queryByText("Add another")).toBeNull());
  });

  it("offers the saved entry when the attempt was already stored with other details", async () => {
    mocked.addSupplement.mockRejectedValueOnce(conflict("regimen_intent_changed", { resource_id: "s7" }));
    await add();
    expect(await screen.findByText(/This entry was already saved with different details\./)).toBeTruthy();
    expect(screen.getByRole("link", { name: "View existing" }).getAttribute("href")).toBe("/medications/m1?item=s7");
  });
});

describe("starting a stopped medication again", () => {
  const stopped = { ...ramipril, id: "s0", active: false } as unknown as Supplement;
  const onStarted = vi.fn(), onError = vi.fn();
  function Restart({ item = stopped }: { item?: Supplement }) {
    const restart = useRegimenRestart("f1", { onStarted, onError });
    return <><button type="button" onClick={() => restart.start(item)}>Start</button>{restart.dialog}</>;
  }

  it("asks before a second active entry, and sends the version it showed", async () => {
    mocked.updateSupplement.mockRejectedValueOnce(required).mockResolvedValueOnce({});
    const user = userEvent.setup();
    wrap(<Restart />);
    await user.click(screen.getByRole("button", { name: "Start" }));
    const dialog = await screen.findByRole("dialog", { name: "Start taking again?" });
    await within(dialog).findByText("For Sam Rivera");
    expect(onError).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "Start taking again" }));
    await waitFor(() => expect(onStarted).toHaveBeenCalledTimes(1));
    expect(mocked.updateSupplement.mock.calls.map((c) => c.slice(1))).toEqual([
      ["s0", { active: true }], ["s0", { active: true, confirm_duplicate: true, review_version: "v1" }]]);
  });

  describe("a finished course", () => {
    const course = { ...stopped, name: "Amoxicillin", is_course: true, started_on: "2026-01-02", ended_on: "2026-06-07",
      spans: [{ started_on: "2026-01-02", ended_on: "2026-01-08" }, { started_on: "2026-06-01", ended_on: "2026-06-07" }] } as unknown as Supplement;
    const length = () => screen.findByLabelText<HTMLInputElement>("Course length (days)");
    const start = () => screen.getByRole("button", { name: "Start taking again" });

    it("asks how long, from its last length, and ends the new period on that day", async () => {
      mocked.updateSupplement.mockRejectedValueOnce(required).mockResolvedValueOnce({});
      const user = userEvent.setup();
      wrap(<Restart item={course} />);
      await user.click(screen.getByRole("button", { name: "Start" }));
      const days = await length();
      expect(days.value).toBe("7");
      expect(mocked.updateSupplement).not.toHaveBeenCalled();
      await user.clear(days);
      expect(screen.getByText("Enter how many days the course lasts.")).toBeTruthy();
      expect(start()).toHaveProperty("disabled", true);
      await user.type(days, "10");
      await user.click(start());
      const body = { active: true, ended_on: addDaysIso(today(), 9) };
      // The duplicate review confirms the same length.
      const review = await screen.findByText("For Sam Rivera");
      await user.click(within(review.closest<HTMLElement>("[role=dialog]")!).getByRole("button", { name: "Start taking again" }));
      await waitFor(() => expect(onStarted).toHaveBeenCalledTimes(1));
      expect(mocked.updateSupplement.mock.calls.map((c) => c.slice(1))).toEqual([
        ["s0", body], ["s0", { ...body, confirm_duplicate: true, review_version: "v1" }]]);
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    });

    it("keeps the typed length when the start is refused", async () => {
      const refused = new ApiError(503, "Busy");
      mocked.updateSupplement.mockRejectedValueOnce(refused);
      const user = userEvent.setup();
      wrap(<Restart item={course} />);
      await user.click(screen.getByRole("button", { name: "Start" }));
      await user.clear(await length());
      await user.type(await length(), "3{Enter}");
      await waitFor(() => expect(onError).toHaveBeenCalledWith(refused));
      expect((await length()).value).toBe("3");
    });
  });

  it("goes back without writing", async () => {
    mocked.updateSupplement.mockRejectedValueOnce(required);
    const user = userEvent.setup();
    wrap(<Restart />);
    await user.click(screen.getByRole("button", { name: "Start" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Go back" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(mocked.updateSupplement).toHaveBeenCalledTimes(1);
    expect(onStarted).not.toHaveBeenCalled();
  });

  it("asks from the edit form when more course days start it again", async () => {
    mocked.updateSupplement.mockRejectedValueOnce(required).mockResolvedValueOnce({});
    const course = { ...ramipril, id: "s0", active: true, frequency: "daily", is_course: true, course_complete: true,
      started_on: "2026-01-02", ended_on: "2026-01-08", nutrients: {}, reminder_times: [] } as unknown as Supplement;
    const user = userEvent.setup();
    wrap(<AddSupplementDialog familyId="f1" memberId="m1" supplement={course} open onOpenChange={() => {}} />);
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    const dialog = await screen.findByRole("dialog", { name: "Start taking again?" });
    await within(dialog).findByText("For Sam Rivera");
    await user.click(within(dialog).getByRole("button", { name: "Start taking again" }));
    await waitFor(() => expect(mocked.updateSupplement).toHaveBeenCalledTimes(2));
    const [first, second] = mocked.updateSupplement.mock.calls;
    expect(second[2]).toEqual({ ...first[2], confirm_duplicate: true, review_version: "v1" });
  });

  it("sends a confirmed edit again under its key when the answer was lost", async () => {
    mocked.updateSupplement.mockRejectedValueOnce(required).mockRejectedValueOnce(new NetworkError()).mockResolvedValueOnce({});
    const course = { ...ramipril, id: "s0", active: true, frequency: "daily", is_course: true, course_complete: true,
      started_on: "2026-01-02", ended_on: "2026-01-08", nutrients: {}, reminder_times: [] } as unknown as Supplement;
    const user = userEvent.setup();
    wrap(<AddSupplementDialog familyId="f1" memberId="m1" supplement={course} open onOpenChange={() => {}} />);
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    const dialog = await screen.findByRole("dialog", { name: "Start taking again?" });
    await within(dialog).findByText("For Sam Rivera");
    await user.click(within(dialog).getByRole("button", { name: "Start taking again" }));
    await waitFor(() => expect(mocked.updateSupplement).toHaveBeenCalledTimes(2));
    await user.click(await screen.findByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(mocked.updateSupplement).toHaveBeenCalledTimes(3));
    const [, lost, again] = mocked.updateSupplement.mock.calls;
    expect(again.slice(2)).toEqual(lost.slice(2));
  });
});
