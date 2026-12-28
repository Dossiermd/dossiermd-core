import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import { afterEach, expect, it, vi } from "vitest";
import { demoMe, demoUnit } from "../../.storybook/withApp";
import { api, ApiError } from "@/lib/api";
import { HUB_STAR_NEEDS_KEY } from "@/lib/useHubs";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { FavoriteHubButton } from "./FavoriteHubButton";

vi.mock("@/lib/api", async (original) => original<typeof import("@/lib/api")>());
afterEach(() => { cleanup(); vi.restoreAllMocks(); });
const record = "0a0b0101-0000-4000-8000-000000000101";
const virtual = `r:${record}:0`;
const saved = "8d0f5c2a-1111-4000-8000-000000000001";
function mount(hubId: string, ids: string[]) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  render(<QueryClientProvider client={qc}>
    <AuthContext.Provider value={{ user: { ...demoMe, favorite_hubs: ids }, loading: false, sessionUnverified: false,
      login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {} }}>
      <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
        <FavoriteHubButton hubId={hubId} />
      </UnitContext.Provider>
    </AuthContext.Provider>
  </QueryClientProvider>);
}

it.each([saved, virtual])("unfavourites every alias from %s, preserving unrelated pins", async (hubId) => {
  vi.spyOn(api, "getHub").mockImplementation(async (_family, id) => ({ id: id === "other" ? id : saved } as Awaited<ReturnType<typeof api.getHub>>));
  const write = vi.spyOn(api, "updateProfile").mockResolvedValue(demoMe);
  mount(hubId, [record, virtual, saved, "other"]);
  const button = await screen.findByRole("button", { name: "Remove from shortcuts" });
  await waitFor(() => expect(button.hasAttribute("disabled")).toBe(false));
  fireEvent.click(button);
  await waitFor(() => expect(write).toHaveBeenCalledWith({ favorite_hubs: ["other"] }));
});

it("waits for aliases to resolve before replacing the favorites list", async () => {
  vi.spyOn(api, "getHub").mockImplementation(() => new Promise(() => {}));
  const write = vi.spyOn(api, "updateProfile").mockResolvedValue(demoMe);
  mount(saved, [record, virtual]);
  const button = screen.getByRole("button");
  expect(button.hasAttribute("disabled")).toBe(true);
  fireEvent.click(button);
  expect(write).not.toHaveBeenCalled();
});

it("does not replace favorites after a refused alias read", async () => {
  vi.spyOn(api, "getHub").mockRejectedValue(new ApiError(403, "Refused"));
  const write = vi.spyOn(api, "updateProfile").mockResolvedValue(demoMe);
  mount(saved, [virtual]);
  fireEvent.click(await screen.findByRole("button", { name: "Try again to load shortcuts" }));
  expect(write).not.toHaveBeenCalled();
});

const refused = (code: string) => new ApiError(428, "Keys needed", { code }, true);
const privateHub = "r:0a0b0101-0000-4000-8000-000000000202:0";

it.each([[[privateHub, "other"], [privateHub, "other", saved]], [[privateHub, saved], [privateHub]]])(
  "stars and unstars beside a private hub this device can't open, and keeps its star (%j)", async (ids, next) => {
    vi.spyOn(api, "getHub").mockImplementation(async (_family, id) => {
      if (id === privateHub) throw refused("vault_private_key_required");
      return { id } as Awaited<ReturnType<typeof api.getHub>>;
    });
    const write = vi.spyOn(api, "updateProfile").mockResolvedValue(demoMe);
    mount(saved, ids);
    const button = await screen.findByRole("button", { name: ids.includes(saved) ? "Remove from shortcuts" : "Add to shortcuts" });
    await waitFor(() => expect(button.hasAttribute("disabled")).toBe(false));
    fireEvent.click(button);
    await waitFor(() => expect(write).toHaveBeenCalledWith({ favorite_hubs: next }));
  });

it.each([virtual, record])("does not star a hub that a private star of its condition may stand for (%s)", async (star) => {
  vi.spyOn(api, "getHub").mockImplementation(async (_family, id) => {
    if (id === star) throw refused("vault_private_key_required");
    return { id, record_id: record } as Awaited<ReturnType<typeof api.getHub>>;
  });
  const info = vi.spyOn(toast, "info");
  const write = vi.spyOn(api, "updateProfile").mockResolvedValue(demoMe);
  mount(saved, [star]);
  fireEvent.click(await screen.findByRole("button", { name: HUB_STAR_NEEDS_KEY }));
  expect(info).toHaveBeenCalledWith(HUB_STAR_NEEDS_KEY);
  expect(write).not.toHaveBeenCalled();
});

it("checks again on a click whether the key has arrived", async () => {
  let keyed = false;
  vi.spyOn(api, "getHub").mockImplementation(async (_family, id) => {
    if (id === virtual && !keyed) throw refused("vault_private_key_required");
    return { id: id === virtual ? "private" : id, record_id: record } as Awaited<ReturnType<typeof api.getHub>>;
  });
  mount(saved, [virtual]);
  const button = await screen.findByRole("button", { name: HUB_STAR_NEEDS_KEY });
  keyed = true;
  fireEvent.click(button);
  await screen.findByRole("button", { name: "Add to shortcuts" });
});

it("still unstars a hub beside a private star of its condition, and keeps that star", async () => {
  vi.spyOn(api, "getHub").mockImplementation(async (_family, id) => {
    if (id === virtual) throw refused("vault_private_key_required");
    return { id, record_id: record } as Awaited<ReturnType<typeof api.getHub>>;
  });
  const write = vi.spyOn(api, "updateProfile").mockResolvedValue(demoMe);
  mount(saved, [saved, virtual]);
  const button = await screen.findByRole("button", { name: "Remove from shortcuts" });
  await waitFor(() => expect(button.hasAttribute("disabled")).toBe(false));
  fireEvent.click(button);
  await waitFor(() => expect(write).toHaveBeenCalledWith({ favorite_hubs: [virtual] }));
});

it("does not star a private hub that can't be read itself", async () => {
  vi.spyOn(api, "getHub").mockRejectedValue(refused("vault_private_key_required"));
  const info = vi.spyOn(toast, "info");
  const write = vi.spyOn(api, "updateProfile").mockResolvedValue(demoMe);
  mount(saved, [virtual]);
  fireEvent.click(await screen.findByRole("button", { name: HUB_STAR_NEEDS_KEY }));
  expect(info).toHaveBeenCalledWith(HUB_STAR_NEEDS_KEY);
  expect(write).not.toHaveBeenCalled();
});

it("does not replace favorites after any other key refusal", async () => {
  vi.spyOn(api, "getHub").mockRejectedValue(refused("vault_locked"));
  const write = vi.spyOn(api, "updateProfile").mockResolvedValue(demoMe);
  mount(saved, [virtual]);
  fireEvent.click(await screen.findByRole("button", { name: "Try again to load shortcuts" }));
  expect(write).not.toHaveBeenCalled();
});
