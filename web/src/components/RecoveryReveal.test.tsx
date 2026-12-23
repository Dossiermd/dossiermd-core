/**
 * The recovery-phrase reveal (registration, invite accept, reissue, move-out). The server holds no
 * key that opens the family, so the copy must say a password reset needs this phrase, and never
 * promise an email reset without it. "Copied" only after a real copy.
 */
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { eeWeb } from "#extension/web";
import { RecoveryReveal } from "./RecoveryReveal";

const PHRASE = "zebra mosaic lantern orbit velvet quartz";

function stubClipboard(value: unknown) {
  Object.defineProperty(navigator, "clipboard", { value, configurable: true });
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  stubClipboard(undefined);
});

describe("RecoveryReveal", () => {
  it("says a forgotten password is reset with this phrase, never by email alone", () => {
    render(<RecoveryReveal code={PHRASE} onContinue={() => {}} />);
    expect(
      screen.getByText(/If you forget your password and have no other signed-in device, you need this phrase to reset it and keep your records\./),
    ).toBeTruthy();
    expect(screen.queryByText(/by email/i)).toBeNull();
  });

  it("mentions backups and new servers only to someone who runs their own", () => {
    const shipped = eeWeb.managedService;
    try {
      eeWeb.managedService = false;
      const own = render(<RecoveryReveal code={PHRASE} onContinue={() => {}} />);
      expect(own.container.textContent).toContain(
        "keep your records. It also restores your data from a backup or onto a new server. We can’t see it",
      );
      own.unmount();
      eeWeb.managedService = true;
      const managed = render(<RecoveryReveal code={PHRASE} onContinue={() => {}} />);
      expect(managed.container.textContent).toContain("keep your records. We can’t see it or recover it for you");
      expect(managed.container.textContent).not.toMatch(/backup|server/);
    } finally {
      eeWeb.managedService = shipped;
    }
  });

  it("a refused copy never says Copied and tells the user to write the words down", async () => {
    const writeText = vi.fn().mockRejectedValue(new Error("NotAllowedError"));
    stubClipboard({ writeText });
    render(<RecoveryReveal code={PHRASE} onContinue={() => {}} />);

    fireEvent.click(screen.getByRole("button", { name: /copy phrase/i }));

    const line = await screen.findByText(
      /^Couldn['’]t copy — write the words down from the list above\.$/,
    );
    // Visible, not screen-reader-only: a sighted user on a plain-http origin must see it.
    expect(line.className).not.toContain("sr-only");
    expect(writeText).toHaveBeenCalledWith(PHRASE);
    expect(screen.queryByText("Copied")).toBeNull();
    expect(screen.getByRole("button", { name: /copy phrase/i })).toBeTruthy();
  });

  it("a successful copy shows Copied and announces it, with no failure line", async () => {
    stubClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
    render(<RecoveryReveal code={PHRASE} onContinue={() => {}} />);

    fireEvent.click(screen.getByRole("button", { name: /copy phrase/i }));

    await waitFor(() => expect(screen.getByRole("button", { name: /copied/i })).toBeTruthy());
    // A label change on the focused button isn't reliably announced, so the status region says
    // it — the same "{label} copied" CopyRow uses. It names the label, never the phrase.
    const status = screen.getByText("Recovery phrase copied");
    expect(status.getAttribute("role")).toBe("status");
    expect(status.className).toContain("sr-only");
    expect(status.textContent).not.toContain("zebra");
    expect(screen.queryByText(/write the words down from the list/i)).toBeNull();
  });

  // Regression cover for the "Copied" timer that outlived its component. Copy flips the button to
  // "Copied" and schedules the flip back two seconds later. That timer was never cleared, so a
  // page that moved on inside those two seconds (registration continues straight into the app)
  // left it to fire into an unmounted component — and, in the test run, after jsdom's teardown,
  // where it failed RegisterPage.test.tsx intermittently with "window is not defined".
  it("theCopyTimerDiesWithTheComponent", async () => {
    // Only the timer calls, so the count below is RecoveryReveal's and nothing else's.
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard({ writeText });
    const { unmount } = render(<RecoveryReveal code="alpha bravo charlie" onContinue={() => {}} />);

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Copy phrase/ }));
    });
    expect(writeText).toHaveBeenCalledWith("alpha bravo charlie");
    expect(screen.getByRole("button", { name: /Copied/ })).toBeTruthy();

    unmount();

    expect(vi.getTimerCount()).toBe(0);
  });
});
