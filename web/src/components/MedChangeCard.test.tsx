import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { setUserTimeZone } from "@/lib/utils";
import { MedChangeCard } from "./MedChangeCard";

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u" } }) }));

afterEach(() => { cleanup(); setUserTimeZone(null); vi.restoreAllMocks(); });

// TWIN: Android EpisodeCaptureWorkflowTest.kt, iOS EpisodeWindowTests.swift.
it.each([["Pacific/Auckland", "2026-09-07T00:00:00.000Z"], ["Pacific/Honolulu", "2026-09-07T22:00:00.000Z"]])(
  "stamps a dose change at midday in the account zone %s", async (zone, startedAt) => {
    setUserTimeZone(zone);
    vi.spyOn(api, "getTriggerAnalysis").mockResolvedValue({ status: "locked", findings: [] } as never);
    const save = vi.spyOn(api, "createEpisode").mockResolvedValue({} as never);
    render(<QueryClientProvider client={new QueryClient()}><MedChangeCard familyId="f" memberId="m" /></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Log a change" }));
    fireEvent.change(screen.getByLabelText("Medication"), { target: { value: "Fictional medicine" } });
    fireEvent.change(screen.getByLabelText("Date of change"), { target: { value: "2026-09-07" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][1]).toMatchObject({ kind: "dose_change", started_at: startedAt });
  },
);

it("names a metric that the comparison left out", async () => {
  vi.spyOn(api, "getTriggerAnalysis").mockResolvedValue({ status: "ready", findings: [], features_unavailable: ["hrv"] } as never);
  render(<QueryClientProvider client={new QueryClient()}><MedChangeCard familyId="f" memberId="m" /></QueryClientProvider>);
  expect(await screen.findByText("HRV (RMSSD) had too many readings to include in this analysis.")).toBeTruthy();
});
