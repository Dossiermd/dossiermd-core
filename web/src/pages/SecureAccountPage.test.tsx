import { vi } from "vitest";
vi.unmock("@/lib/api");
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import { clearRescueToken } from "@/bootstrap/capability";
import { RECOVERY_TOO_LATE } from "@/lib/recoveryEscrow";
import { api, ApiError, clearTokens, hasSession, NetworkError } from "@/lib/api";
import { establishSession } from "@/lib/browserSession.apiTestSupport";
import { landOn } from "@/test/capability";
import { SecureAccountPage } from "./SecureAccountPage";

const INVALID = "This link is no longer valid. If you're worried, sign in and review Settings → Security.";

afterEach(() => { cleanup(); clearRescueToken(); clearTokens(); vi.restoreAllMocks(); });

function open(url = "/secure-account#token=rescue-sentinel") {
  const landed = landOn(url);
  render(<MemoryRouter initialEntries={[landed.cleanPath]}><SecureAccountPage /></MemoryRouter>);
  return landed;
}
const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const press = () => userEvent.click(screen.getByRole("button", { name: "Secure my account" }));

it("clears the fragment before anything else and never opens a capability", () => {
  const fetchMock = vi.spyOn(globalThis, "fetch");
  const { replace, open: capabilityOpen, cleanPath } = open();
  expect(replace).toHaveBeenCalledWith(null, "", "/secure-account");
  expect(cleanPath).toBe("/secure-account");
  expect(capabilityOpen).not.toHaveBeenCalled();
  expect(fetchMock).not.toHaveBeenCalled();
});

it("posts nothing until the button is pressed, then exactly once", async () => {
  const rescue = vi.spyOn(api, "rescueAccount").mockResolvedValue({ outcome: "account_secured" });
  open();
  expect(rescue).not.toHaveBeenCalled();
  await press();
  expect(rescue).toHaveBeenCalledTimes(1);
  expect(rescue).toHaveBeenCalledWith("rescue-sentinel");
});

it.each([
  ["email_restored", "Your email is back and everyone has been signed out. Check it for a link to set a new password."],
  ["account_secured", "Everyone has been signed out. Check your email for a link to set a new password."],
  ["reset_cancelled", "The password reset was cancelled. Your password hasn't changed."],
  ["keys_released", RECOVERY_TOO_LATE.body],
] as const)("shows the %s outcome", async (outcome, copy) => {
  vi.spyOn(api, "rescueAccount").mockResolvedValue({ outcome });
  open();
  await press();
  expect((await screen.findByRole("status")).textContent).toBe(copy);
  expect(screen.queryByRole("button", { name: "Secure my account" })).toBeNull();
});

it.each([
  ["rescue_invalid", 400, INVALID, false],
  ["rescue_email_taken", 409, "That address is already in use.", true],
] as const)("shows the server's message for %s", async (code, status, message, keepsButton) => {
  vi.spyOn(api, "rescueAccount").mockRejectedValue(new ApiError(status, message, { code, message }, true));
  open();
  await press();
  expect((await screen.findByRole("alert")).textContent).toBe(message);
  expect(!!screen.queryByRole("button", { name: "Secure my account" })).toBe(keepsButton);
});

it("keeps the token for an explicit retry when the answer never came", async () => {
  const rescue = vi.spyOn(api, "rescueAccount").mockRejectedValueOnce(new NetworkError())
    .mockResolvedValueOnce({ outcome: "account_secured" });
  open();
  await press();
  await screen.findByText("Can't reach DossierMD. You may be offline.");
  expect(rescue).toHaveBeenCalledTimes(1);
  await press();
  await screen.findByRole("status");
  expect(rescue).toHaveBeenCalledTimes(2);
  expect(rescue.mock.calls[1][0]).toBe("rescue-sentinel");
});

it("a rate limit holds the button for the canonical wait", async () => {
  vi.spyOn(api, "rescueAccount").mockRejectedValue(new ApiError(429, "raw limit"));
  open();
  await press();
  await screen.findByText("Too many attempts. Try again in 1 minute.");
  expect(screen.getByRole("button", { name: "Secure my account" })).toHaveProperty("disabled", true);
});

it("works while signed in: the rescue that ends this session clears it", async () => {
  await establishSession({ access_token: "stolen-access", token_type: "bearer" });
  vi.spyOn(api, "rescueAccount").mockResolvedValue({ outcome: "account_secured" });
  vi.spyOn(globalThis, "fetch").mockImplementation(async () => reply({ detail: { code: "invalid", message: "Refused" } }, 401));
  open();
  await press();
  await screen.findByRole("status");
  expect(hasSession()).toBe(false);
});

it.each([
  ["another account's session", async () => reply({ id: "someone-else", email: "b@example.com", units: [] })],
  ["a session nobody could check", async () => { throw new TypeError("Failed to fetch"); }],
])("keeps %s and still shows the outcome", async (_name, answer) => {
  await establishSession({ access_token: "other-access", token_type: "bearer" });
  vi.spyOn(api, "rescueAccount").mockResolvedValue({ outcome: "email_restored" });
  const me = vi.spyOn(api, "me");
  vi.spyOn(globalThis, "fetch").mockImplementation(answer);
  open();
  await press();
  await screen.findByRole("status");
  expect(me).toHaveBeenCalledTimes(1);
  expect(hasSession()).toBe(true);
});

it("shows the outcome when the session check takes too long", async () => {
  await establishSession({ access_token: "slow-access", token_type: "bearer" });
  vi.spyOn(api, "rescueAccount").mockResolvedValue({ outcome: "account_secured" });
  vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise(() => {}));
  open();
  await press();
  expect(screen.queryByText(/^Everyone has been signed out/)).toBeNull();
  expect(await screen.findByText(/^Everyone has been signed out/, {}, { timeout: 8_000 })).toBeTruthy();
}, 15_000);

it("checks no session when nobody is signed in", async () => {
  vi.spyOn(api, "rescueAccount").mockResolvedValue({ outcome: "account_secured" });
  const me = vi.spyOn(api, "me");
  open();
  await press();
  await screen.findByRole("status");
  expect(me).not.toHaveBeenCalled();
});

it("cancelling a reset leaves this session alone", async () => {
  await establishSession({ access_token: "owner-access", token_type: "bearer" });
  vi.spyOn(api, "rescueAccount").mockResolvedValue({ outcome: "reset_cancelled" });
  vi.spyOn(globalThis, "fetch").mockImplementation(async () => reply({ detail: { code: "invalid", message: "Refused" } }, 401));
  open();
  await press();
  await screen.findByRole("status");
  expect(hasSession()).toBe(true);
});

it("a session ending on its own does not lose the link", async () => {
  await establishSession({ access_token: "expired-access", token_type: "bearer" });
  const rescue = vi.spyOn(api, "rescueAccount").mockResolvedValue({ outcome: "account_secured" });
  open();
  clearTokens();
  await press();
  expect(rescue).toHaveBeenCalledWith("rescue-sentinel");
});

it("without a token says to open the mail and offers nothing to press", () => {
  render(<MemoryRouter initialEntries={["/secure-account"]}><SecureAccountPage /></MemoryRouter>);
  expect(screen.getByText("Open the link from your email to continue.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Secure my account" })).toBeNull();
});

it.each([
  "/secure-account?token=rescue-sentinel",
  "/secure-account#token=one&token=two",
  "/secure-account#token=rescue-sentinel&extra=1",
  "/secure-account#token=%E0%A4%A",
])("clears %s without keeping any authority", (url) => {
  const { replace } = open(url);
  expect(replace).toHaveBeenCalledWith(null, "", "/secure-account");
  expect(screen.queryByRole("button", { name: "Secure my account" })).toBeNull();
});

// The rescue also ends what this login shared since the alert, and says so.
const ENDED = { document_links: 1, report_links: 2, intake_links: 0, connection_codes: 0, connection_requests: 1,
  claim_grants: 0, invitations: 3, schedules_paused: 1, emergency_grants: 0, emergency_requests: 0, incomplete: false,
  members_joined: 0, connections_made: 0 };

it("lists each ended share with its count, singular or plural, and the joined-logins note", async () => {
  vi.spyOn(api, "rescueAccount").mockResolvedValue({ outcome: "account_secured", shares_ended: ENDED });
  open();
  await press();
  expect(await screen.findByText("We also ended what was shared from your account since the alert:")).toBeTruthy();
  expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual([
    "1 document link", "2 report links", "1 request to connect with a family", "3 invitations", "1 scheduled report email (paused)",
  ]);
  expect(screen.getByText("Anyone who already joined your family through an invitation keeps their own sign-in. Check Users & access.")).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("says when it could not end everything, and lists nothing when nothing was shared", async () => {
  const none = { ...ENDED, document_links: 0, report_links: 0, connection_requests: 0, invitations: 0, schedules_paused: 0, incomplete: true };
  vi.spyOn(api, "rescueAccount").mockResolvedValue({ outcome: "email_restored", shares_ended: none });
  open();
  await press();
  expect((await screen.findByRole("alert")).textContent).toBe("We couldn't end everything. Sign in and check your shared links, invitations and emergency access in Settings.");
  expect(screen.queryByText("We also ended what was shared from your account since the alert:")).toBeNull();
  expect(screen.queryAllByRole("listitem")).toHaveLength(0);
});

it("says nothing about shares when a reset was cancelled", async () => {
  vi.spyOn(api, "rescueAccount").mockResolvedValue({ outcome: "reset_cancelled" });
  open();
  await press();
  await screen.findByRole("status");
  expect(screen.queryByText(/joined your family through an invitation/)).toBeNull();
});

// Left in place for the owner to review: a real relative may have joined.
it.each([
  [1, 1, "1 person joined your family through an invitation sent from your account. Check Users & access.", "1 family connection was made from your account. Check Connections."],
  [3, 2, "3 people joined your family through invitations sent from your account. Check Users & access.", "2 family connections were made from your account. Check Connections."],
])("names %i joined logins and %i connections left in place", async (members_joined, connections_made, joined, connected) => {
  vi.spyOn(api, "rescueAccount").mockResolvedValue({ outcome: "account_secured", shares_ended: { ...ENDED, members_joined, connections_made } as never });
  open();
  await press();
  expect(await screen.findByText(joined)).toBeTruthy();
  expect(screen.getByText(connected)).toBeTruthy();
});

it("says nothing about joined logins or connections when the fields are absent or zero", async () => {
  vi.spyOn(api, "rescueAccount").mockResolvedValue({ outcome: "account_secured", shares_ended: ENDED });
  open();
  await press();
  await screen.findByText("We also ended what was shared from your account since the alert:");
  expect(screen.queryByText(/joined your family through (an invitation|invitations) sent/)).toBeNull();
  expect(screen.queryByText(/Check Connections/)).toBeNull();
});
