import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { Button } from "./button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "./dropdown-menu";

const meta = {
  title: "UI/DropdownMenu",
  component: DropdownMenu,
  tags: ["autodocs"],
  parameters: { layout: "padded" },
} satisfies Meta<typeof DropdownMenu>;

export default meta;
type Story = StoryObj<typeof meta>;

/** A row's action menu: a labelled section, a few items, and a destructive
 * item split off by a separator. The content renders in a portal on body. */
export const Default: Story = {
  render: () => (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline">Actions</Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent>
        <DropdownMenuLabel>Manage reading</DropdownMenuLabel>
        <DropdownMenuItem>Edit reading</DropdownMenuItem>
        <DropdownMenuItem>Add chart note</DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem className="text-destructive">Delete reading</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  ),
};

/** Interaction test: the menu is closed until the trigger is clicked, then its
 * items appear. Radix mounts the content in a PORTAL on document.body, so the
 * items are queried via within(document.body), not the story canvas. */
export const OpensOnClick: Story = {
  render: () => (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline">Actions</Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent>
        <DropdownMenuLabel>Manage reading</DropdownMenuLabel>
        <DropdownMenuItem>Edit reading</DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem className="text-destructive">Delete reading</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const body = within(document.body);
    await expect(body.queryByRole("menuitem", { name: /edit reading/i })).toBeNull();
    await userEvent.click(canvas.getByRole("button", { name: /actions/i }));
    await expect(await body.findByRole("menuitem", { name: /edit reading/i })).toBeVisible();
  },
};
