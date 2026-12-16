import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Member } from "@/lib/types";
import { EmailInStep } from "./EmailInStep";

const role = vi.hoisted(() => ({ canEdit: true }));
const cardProps = vi.hoisted(() => ({ last: null as unknown }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: role.canEdit }) }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("@/components/settings/EmailInCard", () => ({
  EmailInCard: (props: unknown) => { cardProps.last = props; return <div>Email-in card</div>; },
}));

const self = { id: "self-1", display_name: "Jamie", is_self: true } as Member;
afterEach(() => { cleanup(); role.canEdit = true; cardProps.last = null; });

describe("EmailInStep", () => {
  it("renders the Settings card inline, without its Inbox link, and Done finishes the step", () => {
    const onDone = vi.fn();
    render(<EmailInStep familyId="f1" self={self} onDone={onDone} />);
    expect(screen.getByText("Email-in card")).toBeTruthy();
    expect(cardProps.last).toEqual({ showInboxLink: false });
    expect(screen.queryByText("Email-in is not available on this account.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("says email-in is not available (and still offers Done) when the person cannot edit", () => {
    role.canEdit = false;
    const onDone = vi.fn();
    render(<EmailInStep familyId="f1" self={self} onDone={onDone} />);
    expect(screen.queryByText("Email-in card")).toBeNull();
    expect(screen.getByText("Email-in is not available on this account.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(onDone).toHaveBeenCalledTimes(1);
  });
});
