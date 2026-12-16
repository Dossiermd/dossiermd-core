/**
 * The one invite-result panel: a truthful delivery line, the accept-invite link as a
 * canonical CopyRow, caller-supplied extras, and Done. It renders INSIDE the caller's dialog.
 */
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { InviteLinkResult } from "./InviteLinkResult";

afterEach(cleanup);

describe("InviteLinkResult", () => {
  it("shows the title, the delivery message, the invite link, children and Done", () => {
    const onDone = vi.fn();
    render(
      <Dialog open>
        <DialogContent>
          <InviteLinkResult
            token="tok_1"
            email="robin@example.com"
            name="Robin"
            delivery="not_configured"
            onDone={onDone}
          >
            <p>Extra note from the caller</p>
          </InviteLinkResult>
        </DialogContent>
      </Dialog>,
    );

    expect(screen.getByRole("heading", { name: "Invite created" })).toBeTruthy();
    expect(
      screen.getByText(
        /^No email was sent to robin@example\.com\. Copy the link and share it with Robin\.$/,
      ),
    ).toBeTruthy();
    expect(screen.getByText("They'll need a code sent to the invited email address before they can accept.")).toBeTruthy();
    expect(screen.getByText("Extra note from the caller")).toBeTruthy();
    expect(screen.getByText(`${window.location.origin}/accept-invite#token=tok_1`)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Copy Invite link" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("wraps a long address inside the dialog rather than widening the grid", () => {
    const email = `${"robin".repeat(40)}@example.com`;
    render(<Dialog open><DialogContent><InviteLinkResult token="token" email={email} delivery="sent" onDone={() => {}} /></DialogContent></Dialog>);
    const description = screen.getByText(new RegExp(email));
    expect(description.parentElement!.className).toContain("min-w-0");
    expect(description.parentElement!.className).toContain("[overflow-wrap:anywhere]");
  });

  it("shows the whole invite link, wrapped rather than cut off with an ellipsis", () => {
    render(<Dialog open><DialogContent><InviteLinkResult token={"t".repeat(120)} email="x@example.com" onDone={() => {}} /></DialogContent></Dialog>);
    const link = screen.getByText(`${window.location.origin}/accept-invite#token=${"t".repeat(120)}`);
    expect(link.className).toContain("break-all");
    expect(link.className).not.toContain("truncate");
  });

  it("takes a custom title and URL-encodes the token", () => {
    render(
      <Dialog open>
        <DialogContent>
          <InviteLinkResult token="a b&c" email="x@example.com" title="New invite link" onDone={() => {}} />
        </DialogContent>
      </Dialog>,
    );
    expect(screen.getByRole("heading", { name: "New invite link" })).toBeTruthy();
    expect(screen.getByText("Copy the link and share it with them.")).toBeTruthy();
    expect(screen.getByText(`${window.location.origin}/accept-invite#token=a%20b%26c`)).toBeTruthy();
  });
});
