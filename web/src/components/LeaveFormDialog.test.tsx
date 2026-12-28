import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DialogClose, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { GuardedDialog, type GuardedWrite } from "./LeaveFormDialog";

afterEach(cleanup);

const idle: GuardedWrite = { busy: false, unconfirmed: false };
const sending: GuardedWrite = { busy: true, unconfirmed: true };
const lost: GuardedWrite = { busy: false, unconfirmed: true };

function show(...writes: GuardedWrite[]) {
  const onOpenChange = vi.fn();
  const view = (now: GuardedWrite[]) => (
    <GuardedDialog open onOpenChange={onOpenChange} writes={now}>
      <DialogContent aria-describedby={undefined}><DialogTitle>Form</DialogTitle><DialogClose>Cancel</DialogClose></DialogContent>
    </GuardedDialog>
  );
  const { rerender } = render(view(writes));
  return { onOpenChange, update: (...now: GuardedWrite[]) => rerender(view(now)) };
}
const cancel = () => fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
const question = () => screen.queryByRole("button", { name: "Leave form" });

it("closes at once when nothing was sent", () => {
  const { onOpenChange } = show(idle);
  cancel();
  expect(onOpenChange).toHaveBeenCalledExactlyOnceWith(false);
});

it("neither closes nor asks while a save is on the wire", () => {
  const { onOpenChange } = show(idle, sending);
  cancel();
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  expect(question()).toBeNull();
  expect(onOpenChange).not.toHaveBeenCalled();
});

it("asks over a lost answer, and stops asking once the save is settled", () => {
  const { onOpenChange, update } = show(lost, idle);
  cancel();
  expect(question()).not.toBeNull();
  update(idle, idle);
  expect(question()).toBeNull();
  expect(onOpenChange).not.toHaveBeenCalled();
  update(lost, idle);
  cancel();
  fireEvent.click(question()!);
  expect(onOpenChange).toHaveBeenCalledExactlyOnceWith(false);
});

it("shows a hidden save again before it asks about it, but not over one on screen", () => {
  const reveal = vi.fn(), { update } = show(idle, { ...lost, reveal });
  cancel();
  expect(question()).not.toBeNull();
  expect(reveal).toHaveBeenCalledOnce();
  update(idle);
  update(lost, { ...lost, reveal });
  cancel();
  expect(reveal).toHaveBeenCalledOnce();
});
