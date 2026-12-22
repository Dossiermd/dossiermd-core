import type { Meta, StoryObj } from "@storybook/react";
import { useState } from "react";
import { expect, fn, userEvent, within } from "storybook/test";
import { Button } from "./button";
import { ConfirmDialog } from "./confirm-dialog";

const meta = {
  title: "UI/ConfirmDialog",
  component: ConfirmDialog,
  tags: ["autodocs"],
  args: {
    // open/onOpenChange are required props; each story's render drives them via useState,
    // but CSF wants them on meta to satisfy the types.
    open: false,
    onOpenChange: () => {},
    title: "Mark event as attended?",
    description: "This completes the appointment and rolls the recurring series forward.",
    confirmLabel: "Mark attended",
    cancelLabel: "Cancel",
    onConfirm: fn(),
  },
  // ConfirmDialog is controlled and has no built-in trigger, so every story wraps it in
  // local open state behind a Button — it starts closed; click "Open dialog" to show it.
  render: (args) => {
    const [open, setOpen] = useState(false);
    return (
      <>
        <Button onClick={() => setOpen(true)}>Open dialog</Button>
        <ConfirmDialog
          {...args}
          open={open}
          onOpenChange={setOpen}
          onConfirm={() => {
            args.onConfirm();
            setOpen(false);
          }}
        />
      </>
    );
  },
} satisfies Meta<typeof ConfirmDialog>;

export default meta;
type Story = StoryObj<typeof meta>;

/** The default (non-destructive) confirmation — a styled drop-in for `window.confirm`. */
export const Default: Story = {};

/** Destructive variant: a warning icon and a red confirm button for irreversible actions. */
export const Destructive: Story = {
  args: {
    title: "Delete this person?",
    description: "This permanently removes them and all of their records. This cannot be undone.",
    confirmLabel: "Delete",
    destructive: true,
  },
};

/** In-flight state: the spinner shows and both buttons disable while the action runs.
 * This story starts open so the loading affordance is visible. */
export const Loading: Story = {
  args: { loading: true, confirmLabel: "Deleting…", destructive: true },
  render: (args) => {
    const [open, setOpen] = useState(true);
    return (
      <>
        <Button onClick={() => setOpen(true)}>Open dialog</Button>
        <ConfirmDialog {...args} open={open} onOpenChange={setOpen} />
      </>
    );
  },
};

/** The action failed: the dialog stays open and announces why, ready to try again. */
export const Failed: Story = {
  args: {
    title: "Delete this entry?",
    confirmLabel: "Delete",
    destructive: true,
    error: "Could not delete the entry. Try again.",
  },
  render: (args) => {
    const [open, setOpen] = useState(true);
    return (
      <>
        <Button onClick={() => setOpen(true)}>Open dialog</Button>
        <ConfirmDialog {...args} open={open} onOpenChange={setOpen} />
      </>
    );
  },
  play: async () => {
    const body = within(document.body);
    await expect(await body.findByRole("alert")).toHaveTextContent(/could not delete the entry/i);
    await expect(body.getByRole("button", { name: "Delete" })).toBeEnabled();
  },
};

/** Interaction test: open via the trigger, assert the portaled title is visible, then
 * confirm. The dialog content renders in a portal on document.body — queried there, not
 * in canvasElement. */
export const Confirms: Story = {
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: /open dialog/i }));

    const body = within(document.body);
    await expect(await body.findByText(/mark event as attended/i)).toBeVisible();

    await userEvent.click(body.getByRole("button", { name: /mark attended/i }));
    await expect(args.onConfirm).toHaveBeenCalledTimes(1);
  },
};
