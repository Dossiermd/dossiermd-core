import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import axe from "axe-core";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CalendarEvent, EventDraft, Member } from "@/lib/types";
import { getFormatContext, setUserFormatPreferences } from "@/lib/utils";
import { AddEventDialog } from "./AddEventDialog";

const state = vi.hoisted(() => ({
  createEvent: vi.fn(), updateEvent: vi.fn(), toastError: vi.fn(), screeningOn: false,
}));

vi.mock("@/lib/featureFlags", async (original) => ({
  ...(await original<typeof import("@/lib/featureFlags")>()),
  useOptionalOperatorFlag: () => (key: string) => key === "screening" && state.screeningOn,
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: state.toastError } }));
vi.mock("@/lib/api", () => ({
  sessionEpoch: () => 0,
  LOCAL_PHI_CLEARED_EVENT: "dossiermd:local-phi-cleared",
  ApiError: class ApiError extends Error {},
  api: {
    createEvent: state.createEvent,
    updateEvent: state.updateEvent,
  },
}));

const members = [
  { id: "person-1", display_name: "Alice", is_self: true },
  { id: "person-2", display_name: "Bob", is_self: false },
] as Member[];

describe("AddEventDialog person context", () => {
  it("refreshes the event owner when a closed calendar dialog changes scope", async () => {
    state.createEvent.mockResolvedValue({});
    const queryClient = new QueryClient({
      defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
    });
    const view = render(
      <QueryClientProvider client={queryClient}>
        <AddEventDialog familyId="family-1" members={members} defaultMemberId="person-2" />
      </QueryClientProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Add event" }));
    expect((screen.getByLabelText("Person") as HTMLSelectElement).value).toBe("person-2");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    view.rerender(
      <QueryClientProvider client={queryClient}>
        <AddEventDialog familyId="family-1" members={members} defaultMemberId="person-1" />
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Add event" }));
    expect((screen.getByLabelText("Person") as HTMLSelectElement).value).toBe("person-1");

    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Eye test" } });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-09-20" } });
    fireEvent.click(screen.getByRole("button", { name: "Schedule" }));

    await waitFor(() =>
      expect(state.createEvent).toHaveBeenCalledWith(
        "family-1",
        expect.objectContaining({ member_id: "person-1", title: "Eye test" }),
        expect.objectContaining({ idempotencyKey: expect.any(String) }),
      ),
    );
  });
});

describe("AddEventDialog draft / collect mode (email in)", () => {
  const draft: EventDraft = {
    member_id: "person-2",
    scheduled_for: "2026-10-14",
    scheduled_time: "10:40",
    title: "Synthetic appointment",
    location: "Synthetic location",
  };

  beforeEach(() => {
    state.createEvent.mockReset();
    state.updateEvent.mockReset();
  });

  function renderDialog(props: Partial<React.ComponentProps<typeof AddEventDialog>>) {
    const queryClient = new QueryClient({
      defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
    });
    const dialog = (next: typeof props) => (
      <QueryClientProvider client={queryClient}>
        <AddEventDialog familyId="family-1" members={members} hideTrigger open {...next} />
      </QueryClientProvider>
    );
    const view = render(dialog(props));
    return { ...view, rerenderDialog: (next: typeof props) => view.rerender(dialog(next)) };
  }

  it("collects only the four editable fields without saving through the API", () => {
    const onSubmitDraft = vi.fn();
    const onOpenChange = vi.fn();
    renderDialog({ draft, onSubmitDraft, onOpenChange });

    expect(screen.getByRole("heading", { name: "Edit event" })).toBeDefined();
    expect((screen.getByLabelText("Title") as HTMLInputElement).value).toBe(draft.title);
    expect((screen.getByLabelText("Date") as HTMLInputElement).value).toBe(draft.scheduled_for);
    expect((screen.getByLabelText("Time") as HTMLInputElement).value).toBe(draft.scheduled_time);
    expect((screen.getByLabelText("Location") as HTMLInputElement).value).toBe(draft.location);
    expect(document.querySelectorAll("input, select, textarea")).toHaveLength(4);
    expect(screen.queryByLabelText("Person")).toBeNull();
    expect(screen.queryByLabelText("Type")).toBeNull();
    expect(screen.queryByText("Repeat & details")).toBeNull();

    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Edited appointment" } });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "11:00" } });
    fireEvent.change(screen.getByLabelText("Location"), { target: { value: "Edited location" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    expect(onSubmitDraft).toHaveBeenCalledWith({
      ...draft, title: "Edited appointment", scheduled_for: "2026-10-15",
      scheduled_time: "11:00", location: "Edited location",
    });
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(state.createEvent).not.toHaveBeenCalled();
    expect(state.updateEvent).not.toHaveBeenCalled();
  });

  it("returns explicit nulls when the user clears Time and Location", () => {
    const onSubmitDraft = vi.fn();
    renderDialog({ draft, onSubmitDraft });
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Location"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(onSubmitDraft).toHaveBeenCalledWith({ ...draft, scheduled_time: null, location: null });
    expect(state.createEvent).not.toHaveBeenCalled();
  });

  it("returns nonempty title and location exactly as edited", () => {
    const onSubmitDraft = vi.fn();
    renderDialog({ draft, onSubmitDraft });
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: " Edited appointment " } });
    fireEvent.change(screen.getByLabelText("Location"), { target: { value: " Edited location " } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(onSubmitDraft).toHaveBeenCalledWith({
      ...draft, title: " Edited appointment ", location: " Edited location ",
    });
  });

  it("keeps the four collect fields even with reminder and multi-person defaults", () => {
    renderDialog({ draft, onSubmitDraft: vi.fn(), defaultType: "measurement", allowMultipleMembers: true });
    expect(screen.getByRole("heading", { name: "Edit event" })).toBeDefined();
    expect(screen.getByLabelText("Date")).toBeDefined();
    expect(screen.getByLabelText("Time")).toBeDefined();
    expect(document.querySelectorAll("input, select, textarea")).toHaveLength(4);
    expect(screen.queryByLabelText("Measurement")).toBeNull();
    expect(screen.queryByLabelText("Remind me")).toBeNull();
    expect(screen.queryByLabelText("Notes")).toBeNull();
  });

  it("reseeds a mounted dialog on reopening without overwriting edits while open", () => {
    const onSubmitDraft = vi.fn();
    const view = renderDialog({ draft, onSubmitDraft, open: false });
    const nextDraft = { ...draft, member_id: "person-1", title: "Next appointment" };
    view.rerenderDialog({ draft: nextDraft, onSubmitDraft, open: true });
    expect((screen.getByLabelText("Title") as HTMLInputElement).value).toBe("Next appointment");
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Unsaved edit" } });
    view.rerenderDialog({ draft: { ...nextDraft }, onSubmitDraft, open: true });
    expect((screen.getByLabelText("Title") as HTMLInputElement).value).toBe("Unsaved edit");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    view.rerenderDialog({ draft: nextDraft, onSubmitDraft, open: false });
    view.rerenderDialog({ draft: nextDraft, onSubmitDraft, open: true });
    expect((screen.getByLabelText("Title") as HTMLInputElement).value).toBe("Next appointment");
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(onSubmitDraft).toHaveBeenCalledWith(nextDraft);
  });

  it("a draft without collect mode prefills the normal create form and uses a keyed API write", async () => {
    state.createEvent.mockResolvedValue({});
    renderDialog({ draft });
    expect((screen.getByLabelText("Person") as HTMLSelectElement).value).toBe("person-2");
    fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
    await waitFor(() => expect(state.createEvent).toHaveBeenCalledWith(
      "family-1", expect.objectContaining(draft),
      expect.objectContaining({ idempotencyKey: expect.any(String) }),
    ));
  });

  it("gives a reading reminder a time in the account's zone", async () => {
    const previous = getFormatContext();
    setUserFormatPreferences({ timezone: "Europe/London" });
    try {
      state.createEvent.mockResolvedValue({});
      renderDialog({ defaultType: "measurement" });
      fireEvent.change(screen.getByLabelText("Start date"), { target: { value: "2026-12-01" } });
      fireEvent.change(screen.getByLabelText("Time"), { target: { value: "08:15" } });
      fireEvent.click(screen.getByRole("button", { name: "Add reminder" }));
      await waitFor(() => expect(state.createEvent).toHaveBeenCalledWith(
        "family-1",
        expect.objectContaining({
          event_type: "measurement", scheduled_time: "08:15", timezone: "Europe/London", reminder_days_before: 0,
        }),
        expect.anything(),
      ));
    } finally {
      setUserFormatPreferences({ country: previous.country, date_style: previous.dateStyle, time_style: previous.timeStyle, timezone: previous.timezone });
    }
  });

  it("ignores draft and collect props when editing an existing event, including null fields", async () => {
    const onSubmitDraft = vi.fn();
    state.updateEvent.mockResolvedValue({});
    const event: CalendarEvent = {
      id: "event-1", member_id: "person-1", event_type: "appointment",
      scheduled_for: "2026-10-16", scheduled_time: null, title: "", location: null,
      record_id: null, status: "scheduled", completed_on: null,
      recurrence_interval: null, recurrence_unit: null, recurrence_weekdays: null,
      recurrence_until: null, recurrence_count: null, reminder_days_before: 7,
      notes: null, metric_type: null, custom_metric: null, questionnaire_key: null,
      created_at: "2026-10-01T00:00:00Z",
    };
    renderDialog({ event, draft, onSubmitDraft });
    expect((screen.getByLabelText("Title") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Date") as HTMLInputElement).value).toBe(event.scheduled_for);
    expect((screen.getByLabelText("Time") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Location") as HTMLInputElement).value).toBe("");
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Edited event" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(state.updateEvent).toHaveBeenCalledWith(
      "family-1", "event-1", expect.objectContaining({ title: "Edited event", scheduled_time: null, location: null }),
    ));
    expect(onSubmitDraft).not.toHaveBeenCalled();
    expect(state.createEvent).not.toHaveBeenCalled();
  });

  it("keeps the zone of an event from another one, and says so", async () => {
    state.updateEvent.mockResolvedValue({});
    const event = {
      id: "event-1", member_id: "person-1", event_type: "appointment", title: "Visit",
      scheduled_for: "2026-10-16", scheduled_time: "09:00", timezone: "Asia/Tokyo",
      status: "scheduled", reminder_days_before: 7,
    } as CalendarEvent;
    renderDialog({ event });
    expect(screen.getByText("Tokyo time")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "10:00" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(state.updateEvent).toHaveBeenCalledWith(
      "family-1", "event-1", expect.objectContaining({ scheduled_time: "10:00", timezone: "Asia/Tokyo" }),
    ));
  });

  it("keeps canonical formatted date/time inputs and an accessible collect dialog", async () => {
    const previous = getFormatContext();
    try {
      setUserFormatPreferences({ date_style: "dmy", time_style: "h12" });
      renderDialog({ draft, onSubmitDraft: vi.fn() });
      expect(screen.getByText("14/10/2026")).toBeDefined();
      expect(screen.getByText(/10:40\s*am/i)).toBeDefined();
      const { violations } = await axe.run(document.body, {
        rules: { "color-contrast": { enabled: false }, region: { enabled: false } },
      });
      expect(violations).toHaveLength(0);
    } finally {
      setUserFormatPreferences({ country: previous.country, date_style: previous.dateStyle, time_style: previous.timeStyle, timezone: previous.timezone });
    }
  });
});

describe("AddEventDialog partial booking", () => {
  const trio = [
    { id: "person-1", display_name: "Alice", is_self: true },
    { id: "person-2", display_name: "Bob", is_self: false },
    { id: "person-3", display_name: "Carol", is_self: false },
  ] as Member[];

  it("aPartialBookingKeepsTheFormAndNamesTheMissed", async () => {
    state.createEvent.mockReset();
    state.toastError.mockReset();
    // Bob's booking fails (the response is lost); Alice's and Carol's land.
    state.createEvent.mockImplementation(async (_fam: string, body: { member_id: string }) => {
      if (body.member_id === "person-2") throw new Error("offline");
      return { id: `event-${body.member_id}` };
    });
    const queryClient = new QueryClient({
      defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <AddEventDialog
          familyId="family-1"
          members={trio}
          defaultMemberId="person-1"
          defaultType="class"
          allowMultipleMembers
        />
      </QueryClientProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Add event" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Bob" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Carol" }));
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Spin class" } });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-09-30" } });
    fireEvent.click(screen.getByRole("button", { name: "Schedule" }));

    await waitFor(() => expect(state.createEvent).toHaveBeenCalledTimes(3));
    await screen.findByText("Booked for 2 of 3");
    expect(screen.getByText("Alice: Booked")).toBeDefined();
    expect(screen.getByText("Bob: Not confirmed")).toBeDefined();
    expect(screen.getByText("Carol: Booked")).toBeDefined();
    // Keep the captured selection locked; Retry targets only the unconfirmed child.
    await screen.findByRole("alert");
    for (const name of ["Alice (you)", "Bob", "Carol"]) {
      expect((screen.getByRole("checkbox", { name }) as HTMLInputElement).checked).toBe(true);
    }
    expect((screen.getByLabelText("Title") as HTMLInputElement).closest("fieldset")?.disabled).toBe(true);
    expect((screen.getByLabelText("Title") as HTMLInputElement).value).toBe("Spin class");

    // Every booking carried its own key; the retry books Bob only, under Bob's first key, so a
    // booking whose response was lost is answered from the first write, not made twice.
    const keyFor = (call: unknown[]) => (call[2] as { idempotencyKey?: string } | undefined)?.idempotencyKey;
    const first = state.createEvent.mock.calls;
    const bobKey = keyFor(first.find((c) => (c[1] as { member_id: string }).member_id === "person-2")!);
    expect(bobKey).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(new Set(first.map(keyFor)).size).toBe(3);

    state.createEvent.mockImplementation(async (_fam: string, body: { member_id: string }) => ({
      id: `event-${body.member_id}`,
    }));
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(state.createEvent).toHaveBeenCalledTimes(4));
    const retry = state.createEvent.mock.calls[3];
    expect((retry[1] as { member_id: string }).member_id).toBe("person-2");
    expect(keyFor(retry)).toBe(bobKey);
    // Everyone is booked now, so the dialog closes.
    await waitFor(() => expect(screen.queryByRole("button", { name: "Schedule" })).toBeNull());
  });

  it("anEventRetryReusesTheKeyAndANewFormGetsANewOne", async () => {
    state.createEvent.mockReset();
    state.createEvent.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "e1" });
    const queryClient = new QueryClient({
      defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <AddEventDialog familyId="family-1" members={members} defaultMemberId="person-1" />
      </QueryClientProvider>,
    );
    const book = async (n: number) => {
      fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? screen.getByRole("button", { name: "Schedule" }));
      await waitFor(() => expect(state.createEvent).toHaveBeenCalledTimes(n));
    };

    fireEvent.click(screen.getByRole("button", { name: "Add event" }));
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Eye test" } });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-09-20" } });
    await book(1);
    await screen.findByRole("button", { name: "Retry" });
    await book(2);
    const key = (i: number) =>
      (state.createEvent.mock.calls[i][2] as { idempotencyKey?: string }).idempotencyKey;
    expect(key(1)).toBe(key(0));

    // Saved: the next event is a new intent with a new key.
    await waitFor(() => expect(screen.queryByRole("button", { name: "Schedule" })).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Add event" }));
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Dentist" } });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-09-21" } });
    await book(3);
    expect(key(2)).not.toBe(key(0));
  });
});

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));


it("restarts only a reviewed parked booking and preserves confirmed people", async () => {
  state.createEvent.mockReset();
  state.createEvent.mockImplementation(async (_family, body) => {
    if (body.member_id === "person-2") throw { status: 409, isApiResponse: true };
    return { id: "booked-alice" };
  });
  render(<QueryClientProvider client={new QueryClient()}><AddEventDialog familyId="family-1" members={members}
    defaultMemberId="person-1" defaultType="class" allowMultipleMembers /></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Add event" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Bob" }));
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Spin class" } });
  fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-12-01" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
  fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
  expect(state.createEvent).toHaveBeenCalledTimes(2);
  expect(screen.getByText("Alice: Booked")).toBeDefined();
  state.createEvent.mockResolvedValue({ id: "booked-bob" });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(state.createEvent).toHaveBeenCalledTimes(3));
  const bobCalls = state.createEvent.mock.calls.filter((call) => call[1].member_id === "person-2");
  expect(bobCalls).toHaveLength(2);
  expect(bobCalls[1][2].idempotencyKey).not.toBe(bobCalls[0][2].idempotencyKey);
  expect(state.createEvent.mock.calls.filter((call) => call[1].member_id === "person-1")).toHaveLength(1);
});

describe("AddEventDialog screening choice", () => {
  const smear = {
    id: "event-1", member_id: "person-1", event_type: "screening", title: "See Dr Patel",
    scheduled_for: "2026-09-20", status: "scheduled", reminder_days_before: 7, screening_key: "cervical_smear",
  } as CalendarEvent;

  function open(props: Partial<React.ComponentProps<typeof AddEventDialog>>) {
    const queryClient = new QueryClient({
      defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <AddEventDialog familyId="family-1" members={members} defaultMemberId="person-1" hideTrigger open {...props} />
      </QueryClientProvider>,
    );
  }

  beforeEach(() => {
    state.screeningOn = true;
    state.createEvent.mockReset().mockResolvedValue({});
    state.updateEvent.mockReset().mockResolvedValue({});
  });
  afterEach(() => {
    state.screeningOn = false;
  });

  it("asks which screening only for that type, and sends the choice", async () => {
    open({});
    expect(screen.queryByLabelText("Which screening?")).toBeNull();
    fireEvent.change(screen.getByLabelText("Type"), { target: { value: "screening" } });
    fireEvent.change(screen.getByLabelText("Which screening?"), { target: { value: "bowel_screening" } });
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "FIT kit" } });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-09-20" } });
    fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
    await waitFor(() => expect(state.createEvent).toHaveBeenCalled());
    expect(state.createEvent.mock.calls[0][1]).toMatchObject({ event_type: "screening", screening_key: "bowel_screening" });
  });

  it.each([
    ["Which screening?", "", { event_type: "screening", screening_key: null }],
    ["Type", "appointment", { event_type: "appointment", screening_key: null }],
  ])("an edit of %s takes the choice away", async (label, value, sent) => {
    open({ event: smear });
    expect((screen.getByLabelText("Which screening?") as HTMLSelectElement).value).toBe("cervical_smear");
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(state.updateEvent).toHaveBeenCalled());
    expect(state.updateEvent.mock.calls[0][2]).toMatchObject(sent);
  });

  it("keeps the choice, unshown, while the Screening page is switched off", async () => {
    state.screeningOn = false;
    open({ event: smear });
    expect(screen.queryByLabelText("Which screening?")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(state.updateEvent).toHaveBeenCalled());
    expect(state.updateEvent.mock.calls[0][2]).toMatchObject({ screening_key: "cervical_smear" });
  });
});
