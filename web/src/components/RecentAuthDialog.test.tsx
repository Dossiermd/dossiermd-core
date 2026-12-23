import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { useState } from "react";
import axe from "axe-core";
import { RecentAuthDialog } from "./RecentAuthDialog";
import { AuthContext } from "@/providers/AuthProvider";
import { RECENT_AUTH_CANCELLED, RECENT_AUTH_FAILED, RECENT_AUTH_REQUIRED } from "@/lib/recentAuth";
afterEach(cleanup);
function Harness({ factor = true, error = null, busy = false }: {
  factor?: boolean;
  error?: string | null;
  busy?: boolean;
}) { const [open, setOpen] = useState(false); return <><button onClick={() => setOpen(true)}>Download</button><RecentAuthDialog open={open} factorRequired={factor} busy={busy} error={error} onPassword={vi.fn()} onPasskey={vi.fn()} onCancel={() => setOpen(false)}/></>; }
it("dialog_labels_every_control", async () => { render(<Harness />); await userEvent.click(screen.getByRole("button", { name: "Download" })); expect(screen.getByRole("dialog", { name: "Confirm it's you" })).toBeTruthy(); expect(screen.getByLabelText("Current password")).toBeTruthy(); expect(screen.getByLabelText("Authenticator or recovery code")).toBeTruthy(); for (const name of ["Show password", "Confirm", "Use a passkey", "Cancel", "Close"])
  expect(screen.getByRole("button", { name })).toBeTruthy(); await userEvent.click(screen.getByRole("button", { name: "Show password" })); expect(screen.getByRole("button", { name: "Hide password" })).toBeTruthy(); });
it("focus_enters_and_returns_to_export_trigger", async () => { render(<Harness />); const trigger = screen.getByRole("button", { name: "Download" }); await userEvent.click(trigger); await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText("Current password"))); await userEvent.keyboard("{Escape}"); await waitFor(() => expect(document.activeElement).toBe(trigger)); });
it("errors_and_cancellations_are_announced", async () => { const r = render(<Harness error={RECENT_AUTH_FAILED}/>); await userEvent.click(screen.getByRole("button", { name: "Download" })); for (const error of [RECENT_AUTH_FAILED, RECENT_AUTH_REQUIRED, RECENT_AUTH_CANCELLED]) {
  r.rerender(<Harness error={error}/>);
  const live = screen.getByText(error);
  expect(live.closest('[aria-live="polite"][aria-atomic="true"]')).toBeTruthy();
} });
it.each([{}, { factor: false }, { error: RECENT_AUTH_FAILED }, { busy: true }])("dialog_has_no_axe_violations %j", async (props) => { render(<Harness {...props}/>); await userEvent.click(screen.getByRole("button", { name: "Download" })); expect((await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } })).violations).toEqual([]); });
it("returns focus after the real trigger becomes enabled following an admitted download", async () => {
  function Download() { const [open, setOpen] = useState(false); const [busy, setBusy] = useState(false); return <><button disabled={busy} onClick={() => { setOpen(true); setBusy(true); }}>Download</button><button onClick={() => setBusy(false)}>Finish body</button><RecentAuthDialog open={open} factorRequired={false} busy={false} error={null} onPassword={() => setOpen(false)} onPasskey={() => { }} onCancel={() => { setOpen(false); setBusy(false); }}/></>; }
  render(<Download />);
  const trigger = screen.getByRole("button", { name: "Download" });
  await userEvent.click(trigger);
  await userEvent.type(screen.getByLabelText("Current password"), "secret");
  await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
  await userEvent.click(screen.getByRole("button", { name: "Finish body" }));
  await waitFor(() => expect(document.activeElement).toBe(trigger));
});

it("keeps entered password and factor when admission refuses and clears them on close", async () => {
  const submit = vi.fn();
  const props = { open: true, factorRequired: true, busy: false, error: null, onPassword: submit, onPasskey: vi.fn(), onCancel: vi.fn() };
  const view = render(<RecentAuthDialog {...props} />);
  await userEvent.type(screen.getByLabelText("Current password"), "current password");
  await userEvent.type(screen.getByLabelText("Authenticator or recovery code"), "123456");
  await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
  view.rerender(<RecentAuthDialog {...props} error="Too many attempts. Try again in 1 minute." passwordDisabled />);
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", "current password");
  expect(screen.getByLabelText("Authenticator or recovery code")).toHaveProperty("value", "123456");
  expect(submit).toHaveBeenCalledTimes(1);
  view.rerender(<RecentAuthDialog {...props} open={false} />);
  view.rerender(<RecentAuthDialog {...props} />);
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", "");
});

it("tells a password manager which account it is for", () => {
  render(<AuthContext.Provider value={{ user: { email: "alex@example.test" } } as never}>
    <RecentAuthDialog open factorRequired={false} busy={false} error={null} onPassword={vi.fn()} onPasskey={vi.fn()} onCancel={vi.fn()} />
  </AuthContext.Provider>);
  expect(document.querySelector('input[autocomplete="username"]')).toHaveProperty("value", "alex@example.test");
});
