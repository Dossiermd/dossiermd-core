import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { completeHistoryOf } from "@/lib/historyPage";
import { CareTeamPage } from "./CareTeamPage";

vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "f1", name: "Doe", role: "viewer" } }),
}));

vi.mock("@/lib/useFeatureQuery", () => ({ useFeatureQuery: () => ({ data: [] }) }));

vi.mock("@/components/WriteGate", () => ({ WriteGate: () => null }));

it("names each provider once, not again on the avatar beside the name", () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(["members", "f1"], []);
  client.setQueryData(["care-providers", "f1"], completeHistoryOf([{ id: "p1", name: "Dr Reyes", specialty: "Cardiology" }]));
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <CareTeamPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(screen.getByText("Dr Reyes")).toBeTruthy();
  expect(screen.queryByRole("img", { name: "Dr Reyes" })).toBeNull();
});
