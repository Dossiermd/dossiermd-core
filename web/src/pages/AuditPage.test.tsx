import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { formatDateTime, titleCase } from "@/lib/utils";
import { AuditPage } from "./AuditPage";

vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "family-1" } }),
}));

afterEach(cleanup);

/**
 * At 320 px the "Date range" wrapper was a plain flex
 * item, so it grew to the chips' full width and TimeRangeChips' own scroll container never
 * engaged — the page widened instead. jsdom has no layout, so this pins the class contract; the
 * real acceptance is a browser check at 320 px.
 */
describe("AuditPage date-range filter on narrow screens", () => {
  it("bounds the date-range wrapper so the chips scroll inside it", () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { staleTime: Infinity, retry: false } },
    });
    // Seed the page's initial query so nothing is fetched.
    queryClient.setQueryData(
      ["audit", "family-1", { actor: "all", q: "", range: { preset: "all" }, limit: 100 }],
      [],
    );
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <AuditPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const wrapper = screen.getByText("Date range").parentElement!;
    expect(wrapper.classList.contains("min-w-0")).toBe(true);
    expect(wrapper.classList.contains("max-w-full")).toBe(true);
  });
});

it.each(["Action recorded.", "Legacy audit detail removed.", "2 key unwraps"])(
  "renders fixed audit reason through the activity page: %s",
  (reason) => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
    queryClient.setQueryData(
      ["audit", "family-1", { actor: "all", q: "", range: { preset: "all" }, limit: 100 }],
      [{ id: "safe-audit", action: "record_update", actor_type: "user", actor_label: "Alex", resource: null, reason, created_at: "2026-10-18T12:00:00Z" }],
    );
    render(<QueryClientProvider client={queryClient}><MemoryRouter><AuditPage /></MemoryRouter></QueryClientProvider>);
    expect(screen.getByText(reason, { exact: false })).toBeTruthy();
    expect(screen.getByText("Alex", { exact: false })).toBeTruthy();
    expect(screen.getByText(titleCase("record_update"))).toBeTruthy();
    expect(screen.getByText(formatDateTime("2026-10-18T12:00:00Z"), { exact: false })).toBeTruthy();
  },
);
