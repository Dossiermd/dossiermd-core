import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { Schemas } from "@/lib/schema";
import { ErasureStatusCard } from "./ErasureStatusCard";

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: { ...actual.api, getErasureRequest: vi.fn() } };
});

const accepted: Schemas["ErasureRequestOut"] = {
  id: "erase-request",
  scope: "family",
  status: "accepted",
  accepted_at: "2026-10-04T12:00:00Z",
  completed_at: null,
};
const completed: Schemas["ErasureRequestOut"] = {
  ...accepted,
  status: "completed",
  completed_at: "2026-10-04T12:00:03Z",
};
let client: QueryClient;

function renderCard(onCompleted?: () => void) {
  return render(
    <QueryClientProvider client={client}>
      <ErasureStatusCard requestId="erase-request" onCompleted={onCompleted} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.useFakeTimers();
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.mocked(api.getErasureRequest).mockReset().mockResolvedValue(accepted);
});
afterEach(() => {
  cleanup();
  client.clear();
  vi.useRealTimers();
});

describe("ErasureStatusCard", () => {
  it("announces deletion, polls every three seconds, and stops after completion", async () => {
    const onCompleted = vi.fn();
    vi.mocked(api.getErasureRequest)
      .mockResolvedValueOnce(accepted)
      .mockResolvedValue(completed);
    renderCard(onCompleted);
    expect(screen.getByRole("status").textContent).toBe("Deleting…");
    expect(screen.getByRole("status").getAttribute("aria-live")).toBe("polite");

    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(api.getErasureRequest).toHaveBeenCalledWith("erase-request");
    expect(api.getErasureRequest).toHaveBeenCalledTimes(1);
    expect(onCompleted).not.toHaveBeenCalled();
    await act(async () => { await vi.advanceTimersByTimeAsync(2998); });
    expect(api.getErasureRequest).toHaveBeenCalledTimes(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(2); });
    expect(screen.getByRole("status").textContent).toBe("Deleted");
    expect(api.getErasureRequest).toHaveBeenCalledTimes(2);
    expect(onCompleted).toHaveBeenCalledTimes(1);

    await act(async () => { await vi.advanceTimersByTimeAsync(9000); });
    expect(api.getErasureRequest).toHaveBeenCalledTimes(2);
    expect(onCompleted).toHaveBeenCalledTimes(1);
  });

  it("does not poll an already completed request", async () => {
    const onCompleted = vi.fn();
    vi.mocked(api.getErasureRequest).mockResolvedValue(completed);
    renderCard(onCompleted);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(screen.getByRole("status").textContent).toBe("Deleted");
    expect(onCompleted).toHaveBeenCalledTimes(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(9000); });
    expect(api.getErasureRequest).toHaveBeenCalledTimes(1);
  });

  it("stops polling when the card is closed", async () => {
    const view = renderCard();
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    view.unmount();
    await act(async () => { await vi.advanceTimersByTimeAsync(9000); });
    expect(api.getErasureRequest).toHaveBeenCalledTimes(1);
  });

  it("shows a failed status read and lets the user retry", async () => {
    vi.mocked(api.getErasureRequest)
      .mockRejectedValueOnce(new Error("Connection lost"))
      .mockResolvedValue(completed);
    renderCard();
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(screen.getByRole("alert").textContent).toContain("Couldn't check deletion status.");
    expect(screen.queryByText("Deleted")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(screen.getByRole("status").textContent).toBe("Deleted");
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
