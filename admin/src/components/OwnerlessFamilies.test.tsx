import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { toast } from "@/components/Toast";
import { ApiError, api } from "@/lib/api";
import { OwnerlessFamilies } from "./OwnerlessFamilies";

vi.mock("@/components/Toast", () => ({ toast: vi.fn() }));
const stepUp = vi.hoisted(() => vi.fn());
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => stepUp }));

const member = {
  membership_id: "membership-ben",
  user_id: "user-ben",
  display_name: "Ben",
  email: "ben@example.com",
  role: "member" as const,
  blocker: null,
};
const family = {
  family_id: "family-1",
  members: [
    member,
    {
      ...member,
      membership_id: "membership-anna",
      display_name: "Anna",
      email: "anna@example.com",
      blocker: "member_has_no_key" as const,
    },
  ],
};

let container: HTMLDivElement;
let root: Root;
const button = () => container.querySelector<HTMLButtonElement>("button");

async function render() {
  await act(async () => root.render(<OwnerlessFamilies refresh={null} />));
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  stepUp.mockImplementation((_purpose, _target, _action, mutate) => mutate("receipt-1"));
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.restoreAllMocks();
  stepUp.mockReset();
  vi.mocked(toast).mockClear();
});

it("draws nothing while every family has an owner", async () => {
  vi.spyOn(api, "ownerlessFamilies").mockResolvedValue([]);
  await render();
  expect(container.textContent).toBe("");
});

it("offers only members who can own the family, and says why others can't", async () => {
  vi.spyOn(api, "ownerlessFamilies").mockResolvedValue([family]);
  await render();
  expect(container.querySelectorAll("button")).toHaveLength(1);
  expect(button()?.getAttribute("aria-label")).toBe("Make Ben the owner");
  expect(container.textContent).toContain("They can't open the family's records yet");
});

it("confirms the exact membership, then assigns and reloads", async () => {
  const list = vi.spyOn(api, "ownerlessFamilies").mockResolvedValueOnce([family]).mockResolvedValue([]);
  const assign = vi
    .spyOn(api, "assignFamilyOwner")
    .mockResolvedValue({ family_id: "family-1", user_id: "user-ben" });
  await render();
  await act(async () => button()!.click());
  expect(stepUp.mock.calls[0].slice(0, 3)).toEqual([
    "destructive",
    "membership-ben",
    "make Ben (ben@example.com) the owner of family family-1",
  ]);
  expect(assign).toHaveBeenCalledWith("family-1", "membership-ben", "receipt-1");
  expect(toast).toHaveBeenCalledWith("Ben is now the owner");
  expect(list).toHaveBeenCalledTimes(2);
  expect(container.textContent).toBe("");
});

it("changes nothing when the confirmation is cancelled", async () => {
  vi.spyOn(api, "ownerlessFamilies").mockResolvedValue([family]);
  const assign = vi.spyOn(api, "assignFamilyOwner");
  stepUp.mockResolvedValue(undefined);
  await render();
  await act(async () => button()!.click());
  expect(assign).not.toHaveBeenCalled();
  expect(toast).not.toHaveBeenCalled();
});

it("shows the server's reason for a refusal", async () => {
  vi.spyOn(api, "ownerlessFamilies").mockResolvedValue([family]);
  vi.spyOn(api, "assignFamilyOwner").mockRejectedValue(
    new ApiError(409, "Request failed (409)", true, "family_has_owner", "This family already has an owner."),
  );
  await render();
  await act(async () => button()!.click());
  expect(toast).toHaveBeenCalledWith("This family already has an owner.", "error");
});

it("says when the check failed instead of looking clear", async () => {
  vi.spyOn(api, "ownerlessFamilies").mockRejectedValue(new ApiError(503, "Try again."));
  await render();
  expect(container.querySelector('[role="alert"]')?.textContent).toContain("Try again.");
});

it("pages past the first 50 families, so stuck ones never hide a newer one", async () => {
  const full = Array.from({ length: 50 }, (_, i) => ({ family_id: `stuck-${i}`, members: [] }));
  let arrive!: (page: (typeof family)[]) => void;
  const nextPage = new Promise<(typeof family)[]>((resolve) => (arrive = resolve));
  const list = vi
    .spyOn(api, "ownerlessFamilies")
    .mockImplementation((_limit, offset) => (offset === 0 ? Promise.resolve(full) : nextPage));
  await render();
  const named = (name: string) =>
    [...container.querySelectorAll("button")].find((b) => b.textContent === name)!;
  await act(async () => named("Next families").click());
  // A second click while the page loads must not skip a page.
  expect(named("Next families").disabled).toBe(true);
  await act(async () => arrive([family]));
  expect(list).toHaveBeenLastCalledWith(50, 50);
  expect(container.textContent).toContain("Family family-1");
  expect(named("Next families").disabled).toBe(true);
  await act(async () => named("Previous families").click());
  expect(container.textContent).toContain("Family stuck-0");
});
