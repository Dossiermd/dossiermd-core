import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Hub } from "@/lib/hubTypes";
import { HubLifecycleActions } from "./HubLifecycleActions";

import { api, ApiError } from "@/lib/api";
import { useHub } from "@/lib/useHubs";
import { toast } from "sonner";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("HubLifecycleActions", () => {
  it.each([
    ["virtual", true, false, false, "asthma", "rec", ["Hide this hub"]],
    ["custom template", false, true, true, "asthma", "rec", ["Hide this hub", "Revert to template"]],
    ["ended condition", false, true, false, "asthma", "rec", ["Hide this hub", "Delete hub"]],
    ["unlinked template", false, true, false, "asthma", null, ["Hide this hub", "Delete hub"]],
    ["fork", false, true, false, null, "rec", ["Delete hub"]],
    ["blank linked hub", false, true, false, null, "rec", ["Delete hub"]],
    ["hidden dismissal", false, false, true, "asthma", "rec", ["Hide this hub"]],
  ])("offers the safe actions for a %s", (_name, is_virtual, customized, template_restorable, template_key, record_id, labels) => {
    const hub = { id: "hub", is_virtual, customized, template_restorable, template_key, record_id } as Hub;
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter><HubLifecycleActions familyId="family" hub={hub} /></MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.getAllByRole("button").map((b) => b.textContent)).toEqual(labels);
  });
});


describe("Revert requests", () => {
  const hub = { id: "hub", record_id: "rec", is_virtual: false, customized: true,
    template_restorable: true, template_key: "asthma", title: "My hub" } as Hub;

  async function confirmRevert() {
    fireEvent.click(screen.getByRole("button", { name: "Revert to template" }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Revert to template" }));
  }

  it("sends revert=true only for the Revert action", async () => {
    const remove = vi.spyOn(api, "deleteHub").mockResolvedValue(undefined);
    render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
      <HubLifecycleActions familyId="family" hub={hub} />
    </MemoryRouter></QueryClientProvider>);
    await confirmRevert();
    await waitFor(() => expect(remove).toHaveBeenCalledWith("family", "hub", true));
  });

  it("keeps the hub, shows the server message and reloads safe actions after a stale Revert", async () => {
    const message = "This hub can no longer go back to its template. You can delete it instead.";
    vi.spyOn(api, "deleteHub").mockRejectedValue(new ApiError(409, message, { code: "hub_not_restorable", message }));
    const get = vi.spyOn(api, "getHub").mockResolvedValueOnce(hub)
      .mockResolvedValue({ ...hub, template_restorable: false });
    const showError = vi.spyOn(toast, "error");
    function LoadedHub() {
      const h = useHub("family", "hub").data;
      return h && <><p>{h.title}</p><HubLifecycleActions familyId="family" hub={h} /></>;
    }
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter><LoadedHub /></MemoryRouter>
    </QueryClientProvider>);
    await screen.findByRole("button", { name: "Revert to template" });
    await confirmRevert();
    await waitFor(() => expect(showError).toHaveBeenCalledWith(message));
    await screen.findByRole("button", { name: "Delete hub" });
    expect(screen.getByText("My hub")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Revert to template" })).toBeNull();
    expect(get).toHaveBeenCalledTimes(2);
  });
});
