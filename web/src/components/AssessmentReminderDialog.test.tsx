import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api, NetworkError } from "@/lib/api";
import { createQueryClient } from "@/lib/queryClient";
import { clearPrivateOmitted, notePrivateOmitted, PRIVATE_OMITTED_MESSAGE } from "@/lib/privateOmitted";
import type { CalendarEvent, QuestionnaireCatalog } from "@/lib/types";
import { AssessmentReminderDialog } from "./AssessmentReminderDialog";

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "user_fixture" } }) }));

const catalog: QuestionnaireCatalog = {
  questionnaires: [{ key: "fixture", name: "Fixture questionnaire", short_name: "Fixture",
    category: "general", available_for_new: true, description: "Synthetic questionnaire.",
    instructions: "Choose an answer.", disclaimer: "Synthetic screening aid.", citation: "Fixture",
    higher_is_worse: true, sex: null, min_age: null, max_age: null, max_score: 1,
    questions: [], bands: [], item_flags: [] }],
  crisis_resources: { country: null, emergency_hint: "Synthetic guidance.", fallback_url: "https://example.test/help", lines: [] },
};
const event = { id: "event_fixture", event_type: "assessment", questionnaire_key: "fixture",
  status: "scheduled", recurrence_interval: 1, recurrence_unit: "month" } as CalendarEvent;

function mount() {
  const qc = createQueryClient();
  render(<QueryClientProvider client={qc}><AssessmentReminderDialog familyId="fam_fixture"
    memberId="mem_fixture" memberName="Robin" trigger={<button>Reminders</button>} /></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Reminders" }));
  return qc;
}

afterEach(() => { cleanup(); vi.restoreAllMocks(); clearPrivateOmitted(); });

it("says when a private reminder was left out, before a second one is set", async () => {
  vi.spyOn(api, "getQuestionnaireCatalog").mockResolvedValue(catalog);
  vi.spyOn(api, "listEvents").mockImplementation(async () => {
    notePrivateOmitted("/families/fam_fixture/events?member_id=mem_fixture", true);
    return [];
  });
  const qc = mount();
  const dialog = await screen.findByRole("dialog", { name: "Assessment reminders" });
  expect(await within(dialog).findByText(PRIVATE_OMITTED_MESSAGE)).toBeTruthy();
  qc.clear();
});

it.each(["Escape", "X", "outside"])("blocks %s during a held reminder create and retains the retry key", async (route) => {
  vi.spyOn(api, "getQuestionnaireCatalog").mockResolvedValue(catalog);
  vi.spyOn(api, "listEvents").mockResolvedValue([]);
  let reject!: (error: Error) => void;
  const write = vi.spyOn(api, "createEvent").mockReturnValueOnce(new Promise((_, fail) => { reject = fail; }))
    .mockResolvedValue(event);
  const qc = mount();
  const dialog = await screen.findByRole("dialog", { name: "Assessment reminders" });
  fireEvent.click(await within(dialog).findByRole("button", { name: /Fixture questionnaire/ }));
  fireEvent.click(within(dialog).getByRole("button", { name: /Every month/ }));
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(within(dialog).getByRole("button", { name: /Choose a different questionnaire/ })).toHaveProperty("disabled", true));
  const dismiss = async () => {
    if (route === "Escape") fireEvent.keyDown(dialog, { key: "Escape" });
    else if (route === "X") {
      const close = within(dialog).queryByRole("button", { name: "Close" });
      if (close) fireEvent.click(close);
    } else await act(async () => {
      await new Promise((done) => setTimeout(done, 0));
      fireEvent.pointerDown(document.body, { button: 0, pointerType: "mouse" });
      fireEvent.click(document.body);
      await new Promise((done) => setTimeout(done, 0));
    });
  };
  await dismiss();
  expect(screen.getByRole("dialog", { name: "Assessment reminders" })).toBe(dialog);
  expect(within(dialog).queryByRole("button", { name: "Close" })).toBeNull();
  await act(async () => { reject(new NetworkError()); });
  await within(dialog).findByRole("button", { name: "Retry" });
  expect(within(dialog).getByRole("button", { name: /Every month/ })).toHaveProperty("disabled", true);
  expect(within(dialog).getByRole("button", { name: "Close" })).toBeTruthy();
  fireEvent.click(within(dialog).getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(write).toHaveBeenCalledTimes(2));
  expect(write.mock.calls[1][2]?.idempotencyKey).toBe(write.mock.calls[0][2]?.idempotencyKey);
  expect(write.mock.calls[1]).toEqual(write.mock.calls[0]);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  qc.clear();
});

it.each(["questionnaires", "this person's events"])("blocks reminders after a failed %s read and retries that read", async (subject) => {
  const catalogue = vi.spyOn(api, "getQuestionnaireCatalog").mockResolvedValue(catalog);
  const events = vi.spyOn(api, "listEvents").mockResolvedValue([event]);
  const create = vi.spyOn(api, "createEvent");
  if (subject === "questionnaires") catalogue.mockRejectedValueOnce(new NetworkError());
  else events.mockRejectedValueOnce(new NetworkError());
  const qc = mount();
  const dialog = await screen.findByRole("dialog", { name: "Assessment reminders" });
  const message = `We can't tell you about ${subject} yet — this didn't load. Nothing has been lost.`;
  expect((await within(dialog).findByRole("alert")).textContent).toBe(message);
  expect(within(dialog).queryByText(/No questionnaire matches/)).toBeNull();
  expect(within(dialog).queryByRole("button", { name: /Fixture questionnaire/ })).toBeNull();
  fireEvent.click(within(dialog).getByRole("button", { name: "Try again", description: message }));
  fireEvent.click(await within(dialog).findByRole("button", { name: "Edit schedule" }));
  expect(await within(dialog).findByRole("button", { name: "Remove reminder" })).toBeTruthy();
  expect(catalogue).toHaveBeenCalledTimes(subject === "questionnaires" ? 2 : 1);
  expect(events).toHaveBeenCalledTimes(subject === "questionnaires" ? 1 : 2);
  expect(create).not.toHaveBeenCalled();
  qc.clear();
});

it("blocks a selected cadence after the events refresh fails, even with cached events", async () => {
  vi.spyOn(api, "getQuestionnaireCatalog").mockResolvedValue(catalog);
  const events = vi.spyOn(api, "listEvents").mockResolvedValue([]);
  const create = vi.spyOn(api, "createEvent");
  const qc = mount();
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(await within(dialog).findByRole("button", { name: /Fixture questionnaire/ }));
  expect(within(dialog).getByRole("button", { name: /Every month/ })).toBeTruthy();
  events.mockRejectedValueOnce(new NetworkError());
  await act(async () => { await qc.refetchQueries({ queryKey: ["events", "fam_fixture", "mem_fixture"] }); });
  expect(await within(dialog).findByRole("alert")).toBeTruthy();
  expect(within(dialog).queryByRole("button", { name: /Every month/ })).toBeNull();
  expect(create).not.toHaveBeenCalled();
  events.mockResolvedValue([event]);
  fireEvent.click(within(dialog).getByRole("button", { name: "Try again" }));
  expect(await within(dialog).findByRole("button", { name: "Remove reminder" })).toBeTruthy();
  qc.clear();
});

it("waits for a held events refresh before offering reminder choices", async () => {
  vi.spyOn(api, "getQuestionnaireCatalog").mockResolvedValue(catalog);
  const events = vi.spyOn(api, "listEvents").mockResolvedValue([]);
  const qc = mount();
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(await within(dialog).findByRole("button", { name: /Fixture questionnaire/ }));
  let resolve!: (events: CalendarEvent[]) => void;
  events.mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  let refresh!: Promise<void>;
  await act(async () => { refresh = qc.refetchQueries({ queryKey: ["events", "fam_fixture", "mem_fixture"] }); });
  await waitFor(() => expect(within(dialog).queryByRole("button", { name: /Every month/ })).toBeNull());
  expect(within(dialog).getByRole("status")).toBeTruthy();
  await act(async () => { resolve([event]); await refresh; });
  expect(await within(dialog).findByRole("button", { name: "Remove reminder" })).toBeTruthy();
  qc.clear();
});

it("changes an off reminder's schedule by turning that one on", async () => {
  vi.spyOn(api, "getQuestionnaireCatalog").mockResolvedValue(catalog);
  vi.spyOn(api, "listEvents").mockResolvedValue([{ ...event, remind: false }]);
  const create = vi.spyOn(api, "createEvent");
  const update = vi.spyOn(api, "updateEvent").mockResolvedValue(event);
  mount();
  const dialog = await screen.findByRole("dialog", { name: "Assessment reminders" });
  expect(await within(dialog).findByText(/Reminder off/)).toBeTruthy();
  fireEvent.click(within(dialog).getByRole("button", { name: "Edit schedule" }));
  fireEvent.click(within(dialog).getByRole("button", { name: /Every month/ }));
  await waitFor(() => expect(update).toHaveBeenCalledWith("fam_fixture", "event_fixture", expect.objectContaining({ remind: true })));
  expect(create).not.toHaveBeenCalled();
});

it("shows the reminder that is on, not another one that is off", async () => {
  vi.spyOn(api, "getQuestionnaireCatalog").mockResolvedValue(catalog);
  vi.spyOn(api, "listEvents").mockResolvedValue([{ ...event, remind: true }, { ...event, id: "event_off", remind: false }]);
  mount();
  const dialog = await screen.findByRole("dialog", { name: "Assessment reminders" });
  expect(await within(dialog).findByText(/Reminder set/)).toBeTruthy();
});
