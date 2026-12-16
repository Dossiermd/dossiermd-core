import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { InboxProposal } from "@/lib/inbox";
import { getUserTimeZone, setUserTimeZone } from "@/lib/utils";
import { ProposalCard } from "./ProposalCard";

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));

const priorZone = getUserTimeZone();
beforeEach(() => {
  setUserTimeZone(null);
  const resolvedOptions = Intl.DateTimeFormat.prototype.resolvedOptions;
  vi.spyOn(Intl.DateTimeFormat.prototype, "resolvedOptions").mockImplementation(function (this: Intl.DateTimeFormat) {
    return { ...resolvedOptions.call(this), timeZone: "Europe/London" };
  });
});
afterEach(() => { cleanup(); setUserTimeZone(priorZone); vi.restoreAllMocks(); });

function renderProposal() {
  const proposal: InboxProposal = {
    proposal_id: "proposal-1", kind: "new", date: "2026-10-14", time: "09:00", tz: "America/New_York",
    title: "Synthetic appointment", location: null, clinician: null,
    confidence: 1, source: "ics", end_time: null, match_event_id: null,
  };
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const card = (disabled: boolean) => (
    <QueryClientProvider client={qc}>
      <ProposalCard familyId="fam" members={[]} memberId="person" proposal={proposal}
        choice={{ action: "add" }} onChange={() => {}} disabled={disabled} />
    </QueryClientProvider>
  );
  const view = render(card(false));
  return { setDisabled: (disabled: boolean) => view.rerender(card(disabled)) };
}

describe("ProposalCard while the filing is private", () => {
  // A private filing adds no appointment: the editor closes (as on Android and iOS) rather than
  // hiding, so it doesn't reopen by itself once private is switched off.
  it("closes its editor when the card is disabled, and leaves it closed", async () => {
    const { setDisabled } = renderProposal();
    fireEvent.click(screen.getByRole("button", { name: "Edit event" }));
    await screen.findByRole("dialog");
    setDisabled(true);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    setDisabled(false);
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("ProposalCard device-local account zone", () => {
  it("labels a New York proposal against the effective device zone", () => {
    renderProposal();
    expect(screen.getByText(/New York time/)).toBeTruthy();
  });

  it("labels the wall-clock time in the canonical proposal edit dialog", async () => {
    renderProposal();
    fireEvent.click(screen.getByRole("button", { name: "Edit event" }));
    const dialog = within(await screen.findByRole("dialog"));
    const time = dialog.getByLabelText("Time") as HTMLInputElement;
    expect(time.value).toBe("09:00");
    expect(dialog.getByText("New York time")).toBeTruthy();
    expect(time.getAttribute("aria-describedby")).toBeTruthy();
    expect(document.getElementById(time.getAttribute("aria-describedby")!)?.textContent).toBe("New York time");
  });
});
