import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GeneticsCard } from "./GeneticsCard";
import { api, ApiError } from "@/lib/api";
import { cleanupFlagHarness, deferred, memberFixture, renderFlagHarness } from "@/test/featureFlagHarness";
import { historyPageOf } from "@/lib/historyPage";

afterEach(cleanupFlagHarness);

describe("compact genetics admission", () => {
  it("does not read a retained card for the previous family", async () => {
    vi.spyOn(api, "featureFlags").mockResolvedValue({ genetics: true });
    const read = vi.spyOn(api, "listGeneticVariants").mockResolvedValue(historyPageOf([]));
    renderFlagHarness(<GeneticsCard familyId="family-a" member={memberFixture} />, { familyId: "family-b" });
    await act(async () => {});
    expect(read).not.toHaveBeenCalled();
  });
  it.each(["pending", "error", "off", "hidden"])("starts no read while %s", async (state) => {
    const flags = deferred<Record<string, boolean>>();
    vi.spyOn(api, "featureFlags").mockReturnValue(flags.promise);
    const read = vi.spyOn(api, "listGeneticVariants").mockResolvedValue(historyPageOf([]));
    renderFlagHarness(<GeneticsCard familyId="family-a" member={memberFixture} />, {
      hidden: state === "hidden" ? ["genetics"] : [],
    });
    await act(async () => {
      if (state === "error") flags.reject(new Error("Unavailable"));
      else if (state !== "pending") flags.resolve({ genetics: state !== "off" });
    });
    expect(read).not.toHaveBeenCalled();
  });

  it("gates a card mounted outside its parent, then reads once", async () => {
    const flags = deferred<Record<string, boolean>>();
    vi.spyOn(api, "featureFlags").mockReturnValue(flags.promise);
    const read = vi.spyOn(api, "listGeneticVariants").mockResolvedValue(historyPageOf([]));
    renderFlagHarness(<GeneticsCard familyId="family-a" member={memberFixture} />);
    expect(read).not.toHaveBeenCalled();
    await act(async () => flags.resolve({ genetics: true }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
    expect(read.mock.calls[0].slice(0, 2)).toEqual(["family-a", { member_id: "member-a" }]);
    expect(screen.queryByText("Couldn't load genetics information")).toBeNull();
  });

  it.each([503, 404])("shows and retries an enabled %s failure without treating it as empty", async (status) => {
    const flags = vi.spyOn(api, "featureFlags").mockResolvedValue({ genetics: true });
    const read = vi.spyOn(api, "listGeneticVariants")
      .mockRejectedValueOnce(new ApiError(status, status === 404 ? "feature not available" : "Unavailable"))
      .mockResolvedValue(historyPageOf([]));
    renderFlagHarness(<GeneticsCard familyId="family-a" member={memberFixture} />);
    expect(await screen.findByText("Couldn't load genetics information")).toBeTruthy();
    if (status === 404) await waitFor(() => expect(flags).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByText("Couldn't load genetics information")).toBeNull());
  });

  it("conceals cached variants and drops a late response after hiding", async () => {
    vi.spyOn(api, "featureFlags").mockResolvedValue({ genetics: true });
    const response = deferred<Awaited<ReturnType<typeof api.listGeneticVariants>>>();
    const read = vi.spyOn(api, "listGeneticVariants").mockReturnValue(response.promise);
    const view = renderFlagHarness(<GeneticsCard familyId="family-a" member={memberFixture} />);
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
    view.rerenderScope({ hidden: ["genetics"] });
    expect(read.mock.calls[0][2]?.signal?.aborted).toBe(true);
    await act(async () => response.resolve(historyPageOf([{ id: "variant-a", gene: "Retired gene" } as Awaited<ReturnType<typeof api.listGeneticVariants>>["items"][number]])));
    expect(screen.queryByText("Retired gene")).toBeNull();
    expect(view.client.getQueryData(["genetics", "family-a", "member-a"])).toBeUndefined();
  });
});
