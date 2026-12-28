import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { Member } from "@/lib/types";
import { AddRelationshipDialog } from "./AddRelationshipDialog";

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, createRelationship: vi.fn() } };
});

afterEach(cleanup);

it("refreshes hereditary risk, which follows who is related to whom", async () => {
  vi.mocked(api.createRelationship).mockResolvedValue(
    {} as Awaited<ReturnType<typeof api.createRelationship>>,
  );
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  client.setQueryData(["hereditary-risk", "f1", "m1"], []);
  client.setQueryData(["hereditary-risk", "f2", "m9"], []);
  const members = [
    { id: "m1", display_name: "Jamie" },
    { id: "m2", display_name: "Pat" },
  ] as Member[];
  render(
    <QueryClientProvider client={client}>
      <AddRelationshipDialog familyId="f1" members={members} />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Add relationship" }));
  const [from, to] = screen.getAllByLabelText("Person");
  fireEvent.change(from, { target: { value: "m1" } });
  fireEvent.change(to, { target: { value: "m2" } });
  fireEvent.submit(from.closest("form") as HTMLFormElement);

  await waitFor(() =>
    expect(client.getQueryState(["hereditary-risk", "f1", "m1"])?.isInvalidated).toBe(true),
  );
  expect(client.getQueryState(["hereditary-risk", "f2", "m9"])?.isInvalidated).toBe(false);
});
