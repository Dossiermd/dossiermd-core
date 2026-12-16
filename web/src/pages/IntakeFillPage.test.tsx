import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
vi.unmock("@/lib/api");
import { LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { establishSession } from "@/lib/browserSession.apiTestSupport";
import { fetchUrl } from "@/test/fetchUrl";
import { dropCapability, landOn } from "@/test/capability";
import {
  INTAKE_INVALID_SUBMISSION_MESSAGE,
  INTAKE_LINK_UNAVAILABLE_MESSAGE,
  INTAKE_PENDING_LIMIT_MESSAGE,
} from "@/lib/intakeMessages";
import { IntakeFillPage } from "./IntakeFillPage";

const catalog = { version: 1, groups: [{ key: "demographics", label: "About you", kind: "fields", questions: [
  { id: "sex", group: "demographics", kind: "choice", label: "Sex at birth", optional: true, options: [{ value: "female", label: "Female" }] },
] }] };
let wire: Array<{ path: string; key: string | null; password: string | null; auth: string | null; body: string }>;
let rows: Set<string>;
let replies: Array<unknown | number | "loss" | { status: number; body: unknown }>;
let metaStatus: number | null;
let formStatus: number | null;
let pending: ((response: Response) => void) | undefined;
let hold: boolean;
const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });
function Navigator() {
  const navigate = useNavigate();
  // A second mailed link opened over the first: a fresh capture replaces the owner.
  return <><button onClick={() => { landOn("/intake#token=fictional-b"); navigate("/intake", { state: { other: true } }); }}>Other link</button><IntakeFillPage /></>;
}
function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const { cleanPath } = landOn("/intake#token=fictional-a");
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[cleanPath]}><Navigator /></MemoryRouter></QueryClientProvider>);
  return client;
}
async function open() {
  fireEvent.change(await screen.findByLabelText("Form password"), { target: { value: "fictional-password" } });
  fireEvent.click(screen.getByRole("button", { name: "Open form" }));
  await screen.findByLabelText("Sex at birth");
}
async function fillSubmit() {
  await open();
  fireEvent.change(screen.getByLabelText("Sex at birth"), { target: { value: "female" } });
  fireEvent.click(screen.getByRole("button", { name: /Review/ }));
  const submit = screen.getByRole("button", { name: "Submit" });
  fireEvent.click(submit);
  await waitFor(() => expect(wire).toHaveLength(1));
}
beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  await establishSession({ access_token: "fictional-access" });
  wire = []; rows = new Set(); replies = ["loss", { ok: true }]; hold = false; pending = undefined; metaStatus = null; formStatus = null;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = fetchUrl(input).pathname;
    if (!path.startsWith("/api/capabilities/intake/") || init?.method !== "POST") throw new Error(`Unexpected public request: ${path}`);
    if (path.endsWith("/meta") && metaStatus) return json({ detail: "Not found" }, metaStatus);
    if (path.endsWith("/catalog") && formStatus) return json({ detail: "Not found" }, formStatus);
    if (!path.endsWith("/submit")) return json(path.endsWith("/meta")
      ? { requires_password: true, person_name: "Fictional person", family_name: "Fictional family", expires_at: "2026-12-31T00:00:00Z" } : catalog);
    const headers = new Headers(init.headers);
    wire.push({ path, key: headers.get("Idempotency-Key"), password: headers.get("X-Share-Password"), auth: headers.get("Authorization"), body: String(init.body) });
    rows.add(`${path}/${wire[wire.length - 1].key ?? wire.length}`);
    if (hold) return new Promise<Response>((resolve) => { pending = resolve; });
    const reply = replies.length ? replies.shift() : { ok: true };
    if (reply === "loss") throw new TypeError("Fictional lost response after commit");
    if (reply && typeof reply === "object" && "status" in reply) {
      const structured = reply as unknown as { status: number; body: unknown };
      return json(structured.body, structured.status);
    }
    return typeof reply === "number" ? json({ detail: "Refused" }, reply) : json(reply);
  }));
});
afterEach(() => { cleanup(); dropCapability(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers(); localStorage.clear(); sessionStorage.clear(); });

// A busy verifier keeps the entered password; only an explicit Try again after the
// receipt deadline refetches the form, exactly once (re-submitting the same flag never did).
it("unchangedPasswordExplicitlyRefetchesAfterBusy", async () => {
  let formCalls = 0;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = fetchUrl(input).pathname;
    if (path.endsWith("/meta")) {
      return json({ requires_password: true, person_name: "Fictional person", family_name: "Fictional family", expires_at: "2026-12-31T00:00:00Z" });
    }
    formCalls += 1;
    expect(new Headers(init?.headers).get("X-Share-Password")).toBe("fictional-password");
    if (formCalls === 1) {
      return new Response(JSON.stringify({ detail: { code: "kdf_busy", message: "Security checks are busy. Try again in 1 second." } }), {
        status: 503, headers: { "Content-Type": "application/json", "Retry-After": "7" },
      });
    }
    return json(catalog);
  }));
  mount();
  fireEvent.change(await screen.findByLabelText("Form password"), { target: { value: "fictional-password" } });
  fireEvent.click(screen.getByRole("button", { name: "Open form" }));
  expect(await screen.findByText("This is busy. Try again in 7 seconds.")).toBeTruthy();
  expect((screen.getByRole("button", { name: "Try again" }) as HTMLButtonElement).disabled).toBe(true);
  vi.setSystemTime(new Date("2026-10-16T12:00:06Z"));
  expect(await screen.findByText("This is busy. Try again in 1 second.", undefined, { timeout: 3000 })).toBeTruthy();
  expect((screen.getByRole("button", { name: "Try again" }) as HTMLButtonElement).disabled).toBe(true);
  vi.setSystemTime(new Date("2026-10-16T12:00:07Z"));
  await waitFor(() => expect((screen.getByRole("button", { name: "Try again" }) as HTMLButtonElement).disabled).toBe(false), { timeout: 3000 });
  expect(formCalls).toBe(1); // expiry alone never calls
  const ready = screen.getByRole("button", { name: "Try again" });
  fireEvent.click(ready);
  fireEvent.click(ready);
  await screen.findByLabelText("Sex at birth");
  expect(formCalls).toBe(2);
});

it("people/public-intake-submit retries one committed draft with the same anonymous credentials", async () => {
  const client = mount(); await fillSubmit();
  expect((await screen.findByRole("alert")).textContent).toContain("We couldn't confirm whether this was saved. Your details are still here.");
  expect(screen.queryByText("Thank you")).toBeNull();
  expect((screen.getByRole("group", { name: "Health history answers" }) as HTMLFieldSetElement).disabled).toBe(true);
  expect((screen.getByRole("button", { name: "Submit" }) as HTMLButtonElement).closest("fieldset")?.disabled).toBe(true);
  expect(rows.size).toBe(1);
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await screen.findByText("Thank you");
  expect(wire).toHaveLength(2); expect(wire[1]).toEqual(wire[0]); expect(rows.size).toBe(1);
  expect(wire[0]).toMatchObject({ auth: null, password: "fictional-password" });
  expect(wire[0].key).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  expect(JSON.parse(wire[0].body)).toEqual({ answers: { demographics: { sex: "female" } } });
  expect(JSON.stringify(client.getQueryCache().getAll().map((q) => q.queryKey))).not.toMatch(/fictional-password|fictional-a/);
  expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toMatch(/fictional-password|female|fictional-a/);
});

it.each([{}, { ok: false }, { ok: "true" }, { ok: true, answers: {} }, null])("people/public-intake rejects malformed success %j", async (reply) => {
  replies = [reply, { ok: true }]; mount(); await fillSubmit();
  await screen.findByRole("alert"); expect(screen.queryByText("Thank you")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Retry" })); await screen.findByText("Thank you");
  expect(wire[1]).toEqual(wire[0]);
});
it.each([401, 429, 503])("people/public-intake retains identity and login on %i", async (status) => {
  replies = [status, { ok: true }]; const epoch = sessionEpoch(); mount(); await fillSubmit();
  await screen.findByRole("alert"); expect(sessionEpoch()).toBe(epoch);
  fireEvent.click(screen.getByRole("button", { name: "Retry" })); await screen.findByText("Thank you");
  expect(wire[1]).toEqual(wire[0]); expect(sessionEpoch()).toBe(epoch);
});
it.each([6 * 86400000, -1000])("people/public-intake parks unsafe capture age %i", async (delta) => {
  mount(); await fillSubmit(); await screen.findByRole("alert");
  vi.setSystemTime(Date.now() + delta); fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect((await screen.findByRole("alert")).textContent).toContain("sender");
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull(); expect(wire).toHaveLength(1);
  expect(screen.queryByText(/saved history/)).toBeNull();
});
it.each([false, true])("people/public-intake token replacement fences old state (in flight %s)", async (inFlight) => {
  hold = inFlight; mount(); await fillSubmit();
  if (!inFlight) await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Other link" }));
  expect((await screen.findByLabelText("Form password") as HTMLInputElement).value).toBe("");
  if (pending) await act(async () => { pending!(json({ ok: true })); });
  expect(screen.queryByText("Thank you")).toBeNull(); expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  await open(); expect((screen.getByLabelText("Sex at birth") as HTMLSelectElement).value).toBe(""); expect(wire).toHaveLength(1);
});
it("people/public-intake global clear discards credentials, answers and pending completion", async () => {
  hold = true; const client = mount(); await fillSubmit();
  await act(async () => { window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)); });
  expect((await screen.findByLabelText("Form password") as HTMLInputElement).value).toBe("");
  await act(async () => { pending!(json({ ok: true })); });
  expect(screen.queryByText("Thank you")).toBeNull();
  await open(); expect((screen.getByLabelText("Sex at birth") as HTMLSelectElement).value).toBe(""); expect(wire).toHaveLength(1);
  expect(client.getQueryCache().getAll().length).toBe(2);
});
it("people/public-intake revoked link offers sender review without a fresh submission", async () => {
  replies = ["loss", 404]; mount(); await fillSubmit(); await screen.findByRole("alert");
  const leave = new Event("beforeunload", { cancelable: true }); window.dispatchEvent(leave); expect(leave.defaultPrevented).toBe(true);
  expect(screen.getByText(/Ask the sender to check pending submissions/)).not.toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Retry" })).toBeNull());
  expect(screen.queryByText("Thank you")).toBeNull(); expect(rows.size).toBe(1);
});

it("people/public-intake excludes synchronous double activation", async () => {
  hold = true; mount(); await open(); fireEvent.click(screen.getByRole("button", { name: /Review/ }));
  const button = screen.getByRole("button", { name: "Submit" });
  act(() => { fireEvent.click(button); fireEvent.click(button); });
  await waitFor(() => expect(wire).toHaveLength(1));
  await act(async () => { pending!(json({ ok: true })); });
  await screen.findByText("Thank you");
});

// A full review queue or refused answers keep every answer, say the fixed sentence and
// never retry on their own; nothing reaches browser storage.
it.each([
  [{ status: 409, body: { detail: { code: "intake_pending_limit", message: INTAKE_PENDING_LIMIT_MESSAGE } } }, INTAKE_PENDING_LIMIT_MESSAGE],
  [{ status: 400, body: { detail: "invalid submission" } }, INTAKE_INVALID_SUBMISSION_MESSAGE],
])("people/public-intake keeps the answers after a refusal %#", async (reply, message) => {
  replies = [reply, { ok: true }]; mount(); await fillSubmit();
  expect((await screen.findByRole("alert")).textContent).toContain(message);
  expect(screen.queryByText("Thank you")).toBeNull();
  await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
  expect(wire).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: /Back/ }));
  expect((screen.getByLabelText("Sex at birth") as HTMLSelectElement).value).toBe("female");
  expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toMatch(/female|fictional-password/);
});

it("people/public-intake says the link is unavailable when the meta read is a 404", async () => {
  metaStatus = 404; mount();
  expect(await screen.findByText(INTAKE_LINK_UNAVAILABLE_MESSAGE)).toBeTruthy();
  expect(screen.queryByLabelText("Form password")).toBeNull();
});

it("people/public-intake never masks a 404 form read as the password gate", async () => {
  formStatus = 404; mount();
  fireEvent.change(await screen.findByLabelText("Form password"), { target: { value: "fictional-password" } });
  fireEvent.click(screen.getByRole("button", { name: "Open form" }));
  expect(await screen.findByText(INTAKE_LINK_UNAVAILABLE_MESSAGE)).toBeTruthy();
  expect(screen.queryByLabelText("Form password")).toBeNull();
});

it("people/public-intake disables Submit after a 404 on a filled form", async () => {
  replies = [404, { ok: true }]; mount(); await fillSubmit();
  expect(await screen.findByText(INTAKE_LINK_UNAVAILABLE_MESSAGE)).toBeTruthy();
  expect((screen.getByRole("button", { name: "Submit" }) as HTMLButtonElement).closest("fieldset")?.disabled).toBe(true);
  expect(screen.queryByText("Thank you")).toBeNull();
  expect(wire).toHaveLength(1);
});
