import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import type { Member } from "@/lib/types";
import { StarterDirtyContext, StarterRecapContext } from "./contexts";
import { RelativesStep } from "./RelativesStep";

const api = vi.hoisted(() => ({ createMember: vi.fn(), unitUsage: vi.fn() }));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api,
}));
vi.mock("@/providers/AuthProvider", async (original) => ({
  ...(await original<typeof import("@/providers/AuthProvider")>()),
  useAuth: () => ({ user: { id: "u1" } }),
}));

const self = { id: "self-1", display_name: "Jamie", is_self: true } as Member;
const LIMIT = "Your plan has reached its limit for people. You can remove someone or upgrade from Settings.";
const LIMIT_NO_BILLING =
  "This family has reached its limit for people. You can remove someone, or ask whoever runs this server to raise the limit.";

function setup() {
  const onDone = vi.fn();
  const addRecap = vi.fn();
  const setDirty = vi.fn();
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <StarterDirtyContext.Provider value={setDirty}>
        <StarterRecapContext.Provider value={addRecap}>
          <RelativesStep familyId="f1" self={self} onDone={onDone} />
        </StarterRecapContext.Provider>
      </StarterDirtyContext.Provider>
    </QueryClientProvider>,
  );
  return { onDone, addRecap, setDirty };
}

const name = () => screen.getByRole("textbox", { name: "Their name" });
const save = () => screen.getByRole("button", { name: /^(Save|Loading)/ });

beforeEach(() => {
  api.createMember.mockReset();
  api.unitUsage.mockReset().mockResolvedValue({ billing_enabled: true, plan_summary: { mode: "billing" } });
});
afterEach(cleanup);

describe("RelativesStep", () => {
  it("offers Mother, Father, Sister, Brother first and disables Save until a name is typed", () => {
    setup();
    const options = Array.from(
      (screen.getByLabelText("Relationship to you") as HTMLSelectElement).options,
    ).map((o) => o.value);
    // Nothing is preselected — a disabled "Choose relationship" placeholder first.
    expect(options.slice(0, 5)).toEqual(["", "Mother", "Father", "Sister", "Brother"]);
    expect(options).toContain("none");
    expect(options).not.toContain("Wife");
    expect((save() as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(name(), { target: { value: "  " } });
    expect((save() as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(name(), { target: { value: "Ann" } });
    expect((save() as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Relationship to you"), { target: { value: "Mother" } });
    expect((save() as HTMLButtonElement).disabled).toBe(false);
  });

  it("creates the person and the link in one request, then reports it to the recap", async () => {
    api.createMember.mockResolvedValue({ id: "m-9", display_name: "Ann" });
    const { addRecap } = setup();
    fireEvent.change(name(), { target: { value: " Ann " } });
    fireEvent.change(screen.getByLabelText("Relationship to you"), { target: { value: "Sister" } });
    fireEvent.change(screen.getByLabelText(/Birth year/), { target: { value: "1985" } });
    fireEvent.click(save());
    await waitFor(() => expect(api.createMember).toHaveBeenCalledTimes(1));
    const [fid, body, opts] = api.createMember.mock.calls[0];
    expect(fid).toBe("f1");
    expect(body).toEqual({
      display_name: "Ann",
      sex: "female",
      birth_year: 1985,
      relationship: {
        other_member_id: "self-1",
        relation_type: "sibling",
        new_is_parent: true,
        link_shared_parents: true,
        half: false,
        biological: true,
      },
    });
    expect(opts.idempotencyKey).toBeTruthy();
    await waitFor(() =>
      expect(addRecap).toHaveBeenCalledWith({ kind: "relative", id: "m-9", label: "Ann", href: "/people/m-9" }),
    );
  });

  it("omits the birth year when blank and sends a parent link for Mother", async () => {
    api.createMember.mockResolvedValue({ id: "m-1" });
    setup();
    fireEvent.change(name(), { target: { value: "Rose" } });
    fireEvent.change(screen.getByLabelText("Relationship to you"), { target: { value: "Mother" } });
    fireEvent.click(save());
    await waitFor(() => expect(api.createMember).toHaveBeenCalled());
    const body = api.createMember.mock.calls[0][1];
    expect(body).not.toHaveProperty("birth_year");
    expect(body.relationship).toMatchObject({ relation_type: "parent", new_is_parent: true });
    expect(body.sex).toBe("female");
  });

  it("Add another resets the form and keeps the step open; each relative reaches the recap; Done finishes", async () => {
    api.createMember
      .mockResolvedValueOnce({ id: "m-1" })
      .mockResolvedValueOnce({ id: "m-2" });
    const { addRecap, onDone } = setup();
    fireEvent.change(name(), { target: { value: "Rose" } });
    fireEvent.change(screen.getByLabelText("Relationship to you"), { target: { value: "Mother" } });
    fireEvent.click(save());
    fireEvent.click(await screen.findByRole("button", { name: "Add another" }));
    expect(onDone).not.toHaveBeenCalled();
    expect((name() as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Relationship to you") as HTMLSelectElement).value).toBe("");
    fireEvent.change(name(), { target: { value: "Tom" } });
    fireEvent.change(screen.getByLabelText("Relationship to you"), { target: { value: "Brother" } });
    fireEvent.click(save());
    await waitFor(() => expect(api.createMember).toHaveBeenCalledTimes(2));
    expect(api.createMember.mock.calls[1][2].idempotencyKey).not.toBe(
      api.createMember.mock.calls[0][2].idempotencyKey,
    );
    await waitFor(() => expect(addRecap.mock.calls.map((c) => c[0].label)).toEqual(["Rose", "Tom"]));
    fireEvent.click(await screen.findByRole("button", { name: "Done" }));
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  const rejectAtLimit = () => api.createMember.mockRejectedValue(
    new ApiError(409, "This family has reached its person limit. Remove a person you no longer track, or ask your operator to raise the limit.",
      { code: "member_limit_reached", message: "This family has reached its person limit." }, true),
  );

  it("names no upgrade at the person limit when the server sells no plans", async () => {
    api.unitUsage.mockResolvedValue({ billing_enabled: false, plan_summary: { mode: "self_hosted" } });
    rejectAtLimit();
    setup();
    fireEvent.change(name(), { target: { value: "Rose" } });
    fireEvent.change(screen.getByLabelText("Relationship to you"), { target: { value: "Mother" } });
    fireEvent.click(save());
    expect((await screen.findByRole("alert")).textContent).toBe(LIMIT_NO_BILLING);
  });

  it("shows a plain sentence, no error code, at the person limit and keeps the typed name", async () => {
    rejectAtLimit();
    const { addRecap } = setup();
    fireEvent.change(name(), { target: { value: "Rose" } });
    fireEvent.change(screen.getByLabelText("Relationship to you"), { target: { value: "Mother" } });
    fireEvent.click(save());
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe(LIMIT));
    expect(document.body.textContent).not.toMatch(/409|member_limit_reached|operator/i);
    expect((name() as HTMLInputElement).value).toBe("Rose");
    expect(addRecap).not.toHaveBeenCalled();
  });

  it("shows another 4xx's plain message inline and keeps the typed values", async () => {
    api.createMember.mockRejectedValue(new ApiError(409, "That person already exists.", undefined, true));
    setup();
    fireEvent.change(name(), { target: { value: "Rose" } });
    fireEvent.change(screen.getByLabelText("Relationship to you"), { target: { value: "Mother" } });
    fireEvent.click(save());
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("That person already exists.");
    expect((name() as HTMLInputElement).value).toBe("Rose");
  });

  it("disables Save while the save is pending", async () => {
    let release: (v: unknown) => void = () => {};
    api.createMember.mockReturnValue(new Promise((r) => { release = r; }));
    setup();
    fireEvent.change(name(), { target: { value: "Rose" } });
    fireEvent.change(screen.getByLabelText("Relationship to you"), { target: { value: "Mother" } });
    fireEvent.click(save());
    await waitFor(() => expect((save() as HTMLButtonElement).disabled).toBe(true));
    fireEvent.click(save());
    expect(api.createMember).toHaveBeenCalledTimes(1);
    release({ id: "m-1" });
    await screen.findByRole("button", { name: "Done" });
  });

  it("reports typed input as dirty and clears it after a save", async () => {
    api.createMember.mockResolvedValue({ id: "m-1" });
    const { setDirty } = setup();
    fireEvent.change(name(), { target: { value: "Rose" } });
    fireEvent.change(screen.getByLabelText("Relationship to you"), { target: { value: "Mother" } });
    await waitFor(() => expect(setDirty).toHaveBeenLastCalledWith(true));
    fireEvent.click(save());
    await screen.findByRole("button", { name: "Done" });
    // The step reports it from an effect, which can run after the button is on screen.
    await waitFor(() => expect(setDirty).toHaveBeenLastCalledWith(false));
  });
});
