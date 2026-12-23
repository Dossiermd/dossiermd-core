import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import {
  INTAKE_LINK_EXHAUSTED_MESSAGE,
  INTAKE_MAX_USES_INVALID_MESSAGE,
} from "@/lib/intakeMessages";
import type { Schemas } from "@/lib/schema";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { rememberShareRecipient } from "@/lib/shareRecipients";
import { IntakeLinkDialog } from "./IntakeLinkDialog";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.clearAllMocks(); localStorage.clear(); });

const member = { id: "person", display_name: "Example person" } as never;
const link = (over: Partial<Schemas["IntakeLinkOut"]> = {}): Schemas["IntakeLinkOut"] => ({
  id: "link_old", member_id: "person", created_at: "2026-10-01T00:00:00Z", expires_at: "2026-12-01T00:00:00Z",
  password_protected: false, use_count: 0, max_uses: 10, emailed: false, revoked_at: null, last_used_at: null,
  ...over,
} as Schemas["IntakeLinkOut"]);
const minted = { ...link({ id: "link_new", max_uses: 10 }), url: "https://example.com/intake#token=new", password: null };

function mount(links: Schemas["IntakeLinkOut"][] = []) {
  vi.spyOn(api, "listIntakeLinks").mockResolvedValue(links);
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <ResolvedFlagFixture familyId="family">
      <IntakeLinkDialog familyId="family" member={member} trigger={<button>Open</button>} />
    </ResolvedFlagFixture>
  </QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Open" }));
}
const limitField = async () => {
  fireEvent.click(await screen.findByRole("button", { name: "Advanced options" }));
  return screen.getByLabelText("Maximum submissions") as HTMLInputElement;
};
const sentLimit = (spy: { mock: { calls: unknown[][] } }) => (spy.mock.calls[spy.mock.calls.length - 1][2] as { max_uses?: unknown }).max_uses;

it("sends the default limit of 10 without opening the advanced options", async () => {
  const create = vi.spyOn(api, "createIntakeLink").mockResolvedValue(minted);
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Create link" }));
  await waitFor(() => expect(create).toHaveBeenCalledOnce());
  expect(sentLimit(create)).toBe(10);
});

it.each([1, 100])("sends a custom limit of %i and names it in the hint", async (n) => {
  const create = vi.spyOn(api, "createIntakeLink").mockResolvedValue(minted);
  mount();
  const field = await limitField();
  expect(field.value).toBe("10");
  expect(screen.getByText("This link can accept up to 10 submissions.")).toBeTruthy();
  fireEvent.change(field, { target: { value: String(n) } });
  expect(screen.getByText(n === 1 ? "This link can accept up to 1 submission." : "This link can accept up to 100 submissions.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Create link" }));
  await waitFor(() => expect(create).toHaveBeenCalledOnce());
  expect(sentLimit(create)).toBe(n);
});

it.each(["0", "101", "", "2.5"])("refuses limit %j before sending", async (value) => {
  const create = vi.spyOn(api, "createIntakeLink").mockResolvedValue(minted);
  mount();
  fireEvent.change(await limitField(), { target: { value } });
  expect(screen.getByText(INTAKE_MAX_USES_INVALID_MESSAGE)).toBeTruthy();
  expect((screen.getByRole("button", { name: "Create link" }) as HTMLButtonElement).disabled).toBe(true);
  expect(create).not.toHaveBeenCalled();
});

it("maps a server max_uses refusal, keeps every field and shows no link", async () => {
  const create = vi.spyOn(api, "createIntakeLink").mockRejectedValue(new ApiError(422, "Input should be <= 100",
    [{ type: "less_than_equal", loc: ["body", "max_uses"], msg: "Input should be <= 100", input: 55, ctx: { le: 100 } }], true));
  mount();
  fireEvent.change(await limitField(), { target: { value: "55" } });
  fireEvent.change(screen.getByLabelText(/Email to recipient/), { target: { value: "relative@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Create link" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledExactlyOnceWith(INTAKE_MAX_USES_INVALID_MESSAGE));
  expect(screen.getAllByText(INTAKE_MAX_USES_INVALID_MESSAGE).length).toBeGreaterThan(0);
  expect((screen.getByLabelText("Maximum submissions") as HTMLInputElement).value).toBe("55");
  expect((screen.getByLabelText(/Email to recipient/) as HTMLInputElement).value).toBe("relative@example.com");
  expect(screen.queryByText("Link created.")).toBeNull();
  expect(toast.success).not.toHaveBeenCalled();
  expect(create).toHaveBeenCalledOnce();
});

it("shows usage and, for an exhausted grandfathered link, the limit sentence with a new mint", async () => {
  const create = vi.spyOn(api, "createIntakeLink").mockResolvedValue(minted);
  const revoke = vi.spyOn(api, "revokeIntakeLink").mockResolvedValue(undefined);
  mount([link({ id: "link_live", use_count: 3, max_uses: 10 }), link({ id: "link_old", use_count: 150, max_uses: 150 })]);
  expect(await screen.findByText(/Used 3 of 10/)).toBeTruthy();
  expect(screen.getByText(/Used 150 of 150/)).toBeTruthy();
  expect(screen.getAllByText(INTAKE_LINK_EXHAUSTED_MESSAGE)).toHaveLength(1);
  expect(screen.getAllByRole("button", { name: "Revoke link" })).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: "Create new link" }));
  expect(await screen.findByText("Link created.")).toBeTruthy();
  // The whole link is readable: wrapped, never cut off with an ellipsis.
  expect(screen.getByText(minted.url).className).toContain("break-all");
  expect(screen.getByText(minted.url).className).not.toContain("truncate");
  expect(create).toHaveBeenCalledOnce();
  expect(create.mock.calls[0][1]).toBe("person");
  expect(sentLimit(create)).toBe(10);
  expect(screen.getByText("https://example.com/intake#token=new")).toBeTruthy();
  expect(revoke).not.toHaveBeenCalled();
});

it("offers recent addresses, and Escape closes them before the dialog", async () => {
  rememberShareRecipient("relative@example.com");
  rememberShareRecipient("other@example.com");
  mount();
  const user = userEvent.setup();
  const field = screen.getByLabelText(/Email to recipient/) as HTMLInputElement;
  await user.click(field);
  const suggestions = () => within(screen.getByRole("listbox")).getAllByRole("option").map((o) => o.textContent);
  expect(suggestions()).toEqual(["other@example.com", "relative@example.com"]);
  await user.type(field, "rel");
  expect(suggestions()).toEqual(["relative@example.com"]);

  await user.keyboard("{Escape}");
  expect(screen.queryByRole("listbox")).toBeNull();
  expect(screen.getByRole("dialog")).toBeTruthy();
  expect(field.value).toBe("rel");
  // Nothing left to dismiss: the next Escape closes the dialog as usual.
  await user.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

it("Enter never swaps a typed address for a recent one that contains it", async () => {
  rememberShareRecipient("joann@example.com");
  mount();
  const user = userEvent.setup();
  const field = screen.getByLabelText(/Email to recipient/) as HTMLInputElement;
  await user.type(field, "ann@example.com{Enter}");
  expect(field.value).toBe("ann@example.com");
});
