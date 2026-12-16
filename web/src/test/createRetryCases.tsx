import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { AddMemberDialog } from "@/components/AddMemberDialog";
import { AddMeasurementDialog } from "@/components/AddMeasurementDialog";
import type { Member } from "@/lib/types";

import { committedCreateServer, type CreateRetryCase } from "./createRetrySupport";
export { normalizeWriteBody, type CreateRetryCase } from "./createRetrySupport";

function measurementCase(): CreateRetryCase {
  let server: ReturnType<typeof committedCreateServer>;
  let client: QueryClient;
  let mounted: ReturnType<typeof render>;
  const member = { id: "m1", display_name: "Fictional person", is_self: true } as Member;
  const view = (changed = false) => <QueryClientProvider client={client}><MemoryRouter>
    <AddMeasurementDialog familyId="f1" member={member} open hideTrigger defaultMetric={changed ? "height" : "weight"}
      knownCustom={changed ? ["Changed external default"] : []} />
  </MemoryRouter></QueryClientProvider>;
  return {
    id: "web:web/src/components/AddMeasurementDialog.tsx:AddMeasurementDialog:createMeasurement:1",
    group: "tracking",
    async mount() {
      client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
      server = committedCreateServer("/api/families/f1/measurements");
      server.install();
      mounted = render(view());
      await screen.findByLabelText("Value");
    },
    async fill() {
      fireEvent.change(screen.getByLabelText("Value"), { target: { value: "72.5" } });
      fireEvent.change(screen.getByLabelText(/Notes/), { target: { value: "Fictional café 🌱" } });
    },
    async submit() {
      fireEvent.click(screen.getByRole("button", { name: "Save" }));
      await waitFor(() => { if (server.wire().length !== 1) throw new Error("Waiting for the real create request"); });
    },
    async retry() {
      fireEvent.click(screen.getByRole("button", { name: "Retry" }));
      await waitFor(() => { if (server.wire().length !== 2) throw new Error("Waiting for the real retry request"); });
      await waitFor(() => { if (screen.queryByRole("alert")) throw new Error("Waiting for acknowledgement"); });
    },
    async changeLiveContext() {
      await act(async () => { mounted.rerender(view(true)); });
      if (!(screen.getByLabelText("Value") as HTMLInputElement).disabled) throw new Error("Submitted fields must remain locked");
    },
    submittedDraft: () => ({ value: (screen.getByLabelText("Value") as HTMLInputElement).value,
      notes: (screen.getByLabelText(/Notes/) as HTMLTextAreaElement).value }),
    wire: () => server.wire(), savedCount: () => server.savedCount(), lossAfterCommit: () => server.lossAfterCommit(),
  };
}

// A day-sheet row is its own keyed create (DayRowWriter), so its Retry must replay the
// row's frozen body under the row's key, not re-read the sheet.
function daySheetCase(): CreateRetryCase {
  let server: ReturnType<typeof committedCreateServer>;
  let client: QueryClient;
  let mounted: ReturnType<typeof render>;
  const member = { id: "m1", display_name: "Fictional person", is_self: true } as Member;
  const view = (changed = false) => <QueryClientProvider client={client}><MemoryRouter>
    <AddMeasurementDialog familyId="f1" member={member} open hideTrigger initialMode="day"
      defaultMetric={changed ? "height" : "heart_rate"} knownCustom={changed ? ["Changed external default"] : []} />
  </MemoryRouter></QueryClientProvider>;
  const row = () => within(screen.getByRole("group", { name: "Reading 1" }));
  return {
    id: "web:web/src/components/MeasurementDaySheet.tsx:DayRowWriter:createMeasurement:1",
    group: "tracking",
    async mount() {
      client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
      server = committedCreateServer("/api/families/f1/measurements");
      server.install();
      mounted = render(view());
      await screen.findByRole("group", { name: "Reading 1" });
    },
    async fill() {
      fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
      fireEvent.change(row().getByLabelText("Time"), { target: { value: "08:15" } });
      fireEvent.change(row().getByLabelText("Value"), { target: { value: "72" } });
      fireEvent.change(row().getByLabelText(/Notes/), { target: { value: "Fictional café 🌱" } });
    },
    async submit() {
      fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
      await waitFor(() => { if (server.wire().length !== 1) throw new Error("Waiting for the real row create"); });
    },
    async retry() {
      fireEvent.click(screen.getByRole("button", { name: "Retry" }));
      await waitFor(() => { if (server.wire().length !== 2) throw new Error("Waiting for the real row retry"); });
      await waitFor(() => { if (screen.queryByRole("alert")) throw new Error("Waiting for acknowledgement"); });
    },
    async changeLiveContext() {
      await act(async () => { mounted.rerender(view(true)); });
      if (!(row().getByLabelText("Value") as HTMLInputElement).disabled) throw new Error("Submitted row must remain locked");
    },
    submittedDraft: () => ({ time: (row().getByLabelText("Time") as HTMLInputElement).value,
      value: (row().getByLabelText("Value") as HTMLInputElement).value,
      notes: (row().getByLabelText(/Notes/) as HTMLTextAreaElement).value }),
    wire: () => server.wire(), savedCount: () => server.savedCount(), lossAfterCommit: () => server.lossAfterCommit(),
  };
}

function memberCase(): CreateRetryCase {
  let server: ReturnType<typeof committedCreateServer>;
  let client: QueryClient;
  let mounted: ReturnType<typeof render>;
  const view = (changed = false) => <QueryClientProvider client={client}><MemoryRouter>
    <AddMemberDialog familyId="f1" open hideTrigger members={changed ? [{ id: "m2", display_name: "Changed external default" } as Member] : []} />
  </MemoryRouter></QueryClientProvider>;
  return {
    id: "web:web/src/components/AddMemberDialog.tsx:AddMemberDialog:createMember:1", group: "people",
    async mount() {
      client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
      server = committedCreateServer("/api/families/f1/members", { "/api/families/f1/relationships": [] }, true);
      server.install(); mounted = render(view()); await screen.findByLabelText("Name");
    },
    async fill() {
      fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Fictional person" } });
      fireEvent.change(screen.getByLabelText("Sex at birth"), { target: { value: "female" } });
      fireEvent.change(screen.getByLabelText(/^Date of birth/), { target: { value: "1990-05-06" } });
      fireEvent.click(screen.getByRole("checkbox", { name: /I'm recording health information/ }));
    },
    async submit() {
      fireEvent.click(screen.getByRole("button", { name: "Add person" }));
      await waitFor(() => { if (server.wire().length !== 1) throw new Error("Waiting for real member create"); });
    },
    async retry() {
      fireEvent.click(screen.getByRole("button", { name: "Retry" }));
      await waitFor(() => { if (server.wire().length !== 2) throw new Error("Waiting for real member retry"); });
      await waitFor(() => { if (screen.queryByRole("alert")) throw new Error("Waiting for member acknowledgement"); });
    },
    async changeLiveContext() { await act(async () => { mounted.rerender(view(true)); }); },
    submittedDraft: () => ({ name: (screen.getByLabelText("Name") as HTMLInputElement).value,
      sex: (screen.getByLabelText("Sex at birth") as HTMLSelectElement).value }),
    wire: () => server.wire(), savedCount: () => server.savedCount(), lossAfterCommit: () => server.lossAfterCommit(),
  };
}

import { createRetryMeasurementPageCases } from "./createRetryMeasurementPageCases";
import { createRetryRegimenCases } from "./createRetryRegimenCases";
import { createRetryFoodCases } from "./createRetryFoodCases";
import { createRetryAssessmentCases } from "./createRetryAssessmentCases";
import { createRetryAdditionalPeopleCases } from "./createRetryAdditionalPeopleCases";
import { createRetryExerciseCases } from "./createRetryExerciseCases";
import { createRetryTrackingCases } from "./createRetryTrackingCases";
import { createRetryClinicalCases } from "./createRetryClinicalCases";
import { createRetryPeopleCases } from "./createRetryPeopleCases";
import { createRetryOnboardingStepCases } from "./createRetryOnboardingStepCases";

// Domain cases intentionally remain RED until their scheduled adoption jobs.
export const createRetryCases: CreateRetryCase[] = [measurementCase(), daySheetCase(), memberCase(), ...createRetryPeopleCases, ...createRetryClinicalCases, ...createRetryTrackingCases, ...createRetryExerciseCases, ...createRetryAssessmentCases, ...createRetryAdditionalPeopleCases, ...createRetryFoodCases, ...createRetryRegimenCases, ...createRetryMeasurementPageCases, ...createRetryOnboardingStepCases];
