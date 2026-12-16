/**
 * CopyRow is the canonical copy cell for every capability link (share / report / intake /
 * referral / invite). It must never tick "copied" when the clipboard refused — on a
 * plain-http origin that's every copy — and it must then leave the user a way to copy by hand.
 */
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CopyRow } from "./copy-row";

const VALUE = "https://dossier.example/accept-invite?token=tok_1234567890abcdefghijklmnop";

function stubClipboard(value: unknown) {
  Object.defineProperty(navigator, "clipboard", { value, configurable: true });
}

afterEach(() => {
  cleanup();
  stubClipboard(undefined);
});

describe("CopyRow", () => {
  it("can shrink inside a dialog grid while keeping the copy button visible", () => {
    render(<CopyRow label="Invite link" value={VALUE.repeat(10)} />);
    const row = screen.getByRole("button", { name: "Copy Invite link" }).parentElement!;
    expect(row.parentElement!.className).toContain("min-w-0");
    expect(row.className).toContain("min-w-0");
    expect(screen.getByRole("button", { name: "Copy Invite link" }).className).toContain("shrink-0");
  });

  it("wrap shows the whole value across lines, never an ellipsis, with the button staying put", () => {
    render(<CopyRow label="Invite link" value={VALUE} wrap />);
    const code = screen.getByText(VALUE);
    expect(code.className).toContain("break-all");
    expect(code.className).not.toContain("truncate");
    expect(screen.getByRole("button", { name: "Copy Invite link" }).className).toContain("shrink-0");
  });

  it("without wrap a long value truncates (keeps one-line rows compact)", () => {
    render(<CopyRow label="Share link" value={VALUE} />);
    expect(screen.getByText(VALUE).className).toContain("truncate");
  });

  it("on a refused copy: no 'copied' claim, a visible manual-copy line and the full value", async () => {
    const writeText = vi.fn().mockRejectedValue(new Error("NotAllowedError"));
    stubClipboard({ writeText });
    render(<CopyRow label="Invite link" value={VALUE} />);

    fireEvent.click(screen.getByRole("button", { name: "Copy Invite link" }));

    const line = await screen.findByText(
      /^Couldn['’]t copy automatically — select the invite link above and copy it yourself\.$/,
    );
    // Visible, not screen-reader-only: a sighted user on a plain-http origin must see it.
    expect(line.className).not.toContain("sr-only");
    expect(writeText).toHaveBeenCalledWith(VALUE);
    expect(screen.queryByText(/copied/i)).toBeNull();
    // No success tick on the button (the Check icon is the only `text-success` child).
    const button = screen.getByRole("button", { name: "Copy Invite link" });
    expect(button.querySelector(".text-success")).toBeNull();
    // The whole value must be readable (not truncated) so it can be selected by hand.
    const code = screen.getByText(VALUE);
    expect(code.className).toContain("break-all");
    expect(code.className).not.toContain("truncate");
    expect(code.className).toContain("select-all");
  });

  it("on a missing clipboard API it also shows the manual-copy line", async () => {
    stubClipboard(undefined);
    render(<CopyRow label="Link" value={VALUE} />);

    fireEvent.click(screen.getByRole("button", { name: "Copy Link" }));

    const line = await screen.findByText(
      /^Couldn['’]t copy automatically — select the link above and copy it yourself\.$/,
    );
    expect(line.className).not.toContain("sr-only");
    expect(screen.queryByText(/copied/i)).toBeNull();
  });

  it("on success: a screen-reader status names what was copied, and no failure line", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard({ writeText });
    render(<CopyRow label="Invite link" value={VALUE} />);

    fireEvent.click(screen.getByRole("button", { name: "Copy Invite link" }));

    const status = await screen.findByText("Invite link copied");
    expect(status.getAttribute("role")).toBe("status");
    expect(status.className).toContain("sr-only");
    expect(screen.queryByText(/copy it yourself/i)).toBeNull();
    expect(
      screen.getByRole("button", { name: "Copy Invite link" }).querySelector(".text-success"),
    ).not.toBeNull();
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(VALUE));
  });
});
