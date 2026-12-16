import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, waitFor, within } from "storybook/test";
import { useRef, useState } from "react";
import { DialogFocusScope } from "@dossiermd/shared/ui/focus";
import { Button } from "./button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "./dialog";

const meta = {
  title: "UI/Dialog",
  component: Dialog,
  tags: ["autodocs"],
} satisfies Meta<typeof Dialog>;

export default meta;
type Story = StoryObj<typeof meta>;

/** The canonical modal: a trigger opens a portaled DialogContent that always carries a
 * DialogTitle + DialogDescription (Radix wires them as the dialog's accessible name/desc)
 * plus explicit close affordances. */
export const Default: Story = {
  render: () => (
    <Dialog>
      <DialogTrigger asChild>
        <Button>Add reminder</Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add a reminder</DialogTitle>
          <DialogDescription>
            Schedule a nudge to log this measurement. You can adjust the time later.
          </DialogDescription>
        </DialogHeader>
        <div className="flex justify-end gap-2">
          <DialogClose asChild>
            <Button variant="outline">Cancel</Button>
          </DialogClose>
          <DialogClose asChild>
            <Button>Save</Button>
          </DialogClose>
        </div>
      </DialogContent>
    </Dialog>
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: /add reminder/i }));
    // DialogContent renders in a PORTAL on document.body — query there, not the story root.
    const body = within(document.body);
    await expect(body.getByRole("dialog")).toBeVisible();
    await expect(body.getByText(/add a reminder/i)).toBeVisible();
    await expect(body.getByText(/schedule a nudge/i)).toBeVisible();
    // Close it and confirm the portal tears down.
    await userEvent.click(body.getByRole("button", { name: /cancel/i }));
    await expect(body.queryByRole("dialog")).toBeNull();
  },
};

/** Rendered open so the docs preview and axe both exercise the content without a click. */
export const Open: Story = {
  render: () => (
    <Dialog defaultOpen>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Delete this record?</DialogTitle>
          <DialogDescription>
            This permanently removes the condition and its linked documents. This cannot be undone.
          </DialogDescription>
        </DialogHeader>
        <div className="flex justify-end gap-2">
          <DialogClose asChild>
            <Button variant="outline">Keep it</Button>
          </DialogClose>
          <DialogClose asChild>
            <Button variant="destructive">Delete</Button>
          </DialogClose>
        </div>
      </DialogContent>
    </Dialog>
  ),
};

/** Controlled via useState (open/onOpenChange) — the pattern app dialogs use so a parent
 * owns the open state. */
export const Controlled: Story = {
  render: () => {
    const [open, setOpen] = useState(false);
    return (
      <>
        <Button onClick={() => setOpen(true)}>Share with doctor</Button>
        <Dialog open={open} onOpenChange={setOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>Share a profile report</DialogTitle>
              <DialogDescription>
                Generate a read-only link for your physician. The link expires in 14 days.
              </DialogDescription>
            </DialogHeader>
            <div className="flex justify-end gap-2">
              <DialogClose asChild>
                <Button variant="outline">Cancel</Button>
              </DialogClose>
              <Button onClick={() => setOpen(false)}>Create link</Button>
            </div>
          </DialogContent>
        </Dialog>
      </>
    );
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: /share with doctor/i }));
    const body = within(document.body);
    await expect(body.getByText(/share a profile report/i)).toBeVisible();
  },
};

function FocusReturnExample({ mode }: { mode: "triggerless" | "detached" | "nested" | "chained" }) {
  const launcher = useRef<HTMLButtonElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const [step, setStep] = useState(0);
  const [launched, setLaunched] = useState(false);
  return <DialogFocusScope returnFocusRef={launcher} fallbackFocusRef={heading}>
    <h1 ref={heading} tabIndex={-1}>Health record</h1>
    {(mode !== "detached" || !launched) && <Button ref={launcher} onClick={() => {
      setLaunched(true); setStep(1);
    }}>Open record</Button>}
    <Dialog open={step === 1} onOpenChange={open => setStep(open ? 1 : 0)}>
      <DialogContent aria-describedby={undefined} onCloseAutoFocus={event => {
        if (mode === "chained" && step === 2) event.preventDefault();
      }}>
        <DialogHeader><DialogTitle>Record details</DialogTitle></DialogHeader>
        <label>Note<input aria-label="Note" autoFocus /></label>
        {mode === "nested" && <Dialog>
          <DialogTrigger asChild><Button>Show original</Button></DialogTrigger>
          <DialogContent aria-describedby={undefined}>
            <DialogHeader><DialogTitle>Original record</DialogTitle></DialogHeader>
            <DialogClose asChild><Button>Back to record</Button></DialogClose>
          </DialogContent>
        </Dialog>}
        {mode === "chained" && <Button onClick={() => setStep(2)}>Add medication</Button>}
        <DialogClose asChild><Button variant="outline">Cancel</Button></DialogClose>
      </DialogContent>
    </Dialog>
    <Dialog open={step === 2} onOpenChange={open => setStep(open ? 2 : 0)}>
      <DialogContent aria-describedby={undefined}>
        <DialogHeader><DialogTitle>Add medication</DialogTitle></DialogHeader>
        <label>Medication<input aria-label="Medication" autoFocus /></label>
        <DialogClose asChild><Button variant="outline">Cancel</Button></DialogClose>
      </DialogContent>
    </Dialog>
  </DialogFocusScope>;
}

export const TriggerlessReturn: Story = {
  render: () => <FocusReturnExample mode="triggerless" />,
  play: async ({ canvasElement }) => {
    const launcher = within(canvasElement).getByRole("button", { name: "Open record" });
    await userEvent.click(launcher);
    await expect(within(document.body).getByRole("dialog")).toBeVisible();
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(launcher).toHaveFocus());
  },
};

export const DetachedOpener: Story = {
  render: () => <FocusReturnExample mode="detached" />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: "Open record" }));
    await userEvent.click(within(document.body).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(canvas.getByRole("heading", { name: "Health record" })).toHaveFocus());
  },
};

export const NestedReturn: Story = {
  render: () => <FocusReturnExample mode="nested" />,
  play: async ({ canvasElement }) => {
    const launcher = within(canvasElement).getByRole("button", { name: "Open record" });
    const body = within(document.body);
    await userEvent.click(launcher);
    const childLauncher = body.getByRole("button", { name: "Show original" });
    await userEvent.click(childLauncher);
    await expect(body.getByRole("dialog", { name: "Original record" })).toBeVisible();
    await userEvent.click(body.getByRole("button", { name: "Back to record" }));
    await waitFor(() => expect(childLauncher).toHaveFocus());
    await userEvent.click(body.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(launcher).toHaveFocus());
  },
};

export const ChainedReturn: Story = {
  render: () => <FocusReturnExample mode="chained" />,
  play: async ({ canvasElement }) => {
    const launcher = within(canvasElement).getByRole("button", { name: "Open record" });
    const body = within(document.body);
    await userEvent.click(launcher);
    await userEvent.click(body.getByRole("button", { name: "Add medication" }));
    await waitFor(() => expect(body.getByRole("textbox", { name: "Medication" })).toHaveFocus());
    await expect(launcher).not.toHaveFocus();
    await userEvent.click(body.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(launcher).toHaveFocus());
  },
};
