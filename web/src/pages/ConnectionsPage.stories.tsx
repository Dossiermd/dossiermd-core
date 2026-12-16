import type { Meta, StoryObj } from "@storybook/react";
import { useEffect } from "react";
import type { Decorator } from "@storybook/react";
import { UnitContext, useUnit } from "@/providers/UnitProvider";
import { api } from "@/lib/api";
import { expect, fn, userEvent, within } from "storybook/test";
import { demoMembers, withApp, pageParameters } from "../../.storybook/withApp";
import { ConnectionsPage } from "./ConnectionsPage";

// Seed every read the page makes: the harness has no network, and a failed read now renders a
// "Couldn't load…" state rather than an empty one ("No connections yet" over a read that never
// answered hid the emergency-access panels) — so Default is the genuine empty state (no
// connections, no emergency requests to decline — the break-glass card self-hides because a
// successful read found nothing — not linked to another family).
const meta = {
  title: "Pages/Connections",
  component: ConnectionsPage,
  parameters: pageParameters,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["connection-code", "fam_demo"], { exists: false });
      qc.setQueryData(["connections", "fam_demo"], []);
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["break-glass-requests", "fam_demo"], []);
      qc.setQueryData(["connected-tree", "fam_demo"], { units: [], nodes: [], edges: [] });
    }),
  ],
} satisfies Meta<typeof ConnectionsPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("No connections yet")).toBeVisible();
  },
};

// Explicit issue response: no QR or raw authority exists on page load.
const withIssuedCode: Decorator = (Story) => {
  useEffect(() => {
    const previous = api.createConnectionCode;
    api.createConnectionCode = fn<typeof api.createConnectionCode>().mockResolvedValue({
      code: "DC1-0123-4567-89AB-CDEF-GHJK", expires_at: "2099-11-17T12:00:00Z",
    });
    return () => { api.createConnectionCode = previous; };
  }, []);
  return <Story />;
};
export const Interactive: Story = {
  decorators: [withIssuedCode],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: "Create code" }));
    await expect(await canvas.findByText("DC1-0123-4567-89AB-CDEF-GHJK")).toBeVisible();
    const toggle = canvas.getByRole("button", { name: /show qr to scan/i });
    await userEvent.click(toggle);
    const hide = await canvas.findByRole("button", { name: /hide qr/i });
    expect(hide).toHaveAttribute("aria-expanded", "true");
    await userEvent.click(hide);
    expect(canvas.getByRole("button", { name: /show qr to scan/i })).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(canvas.getByRole("button", { name: "Replace code" }));
    const dialog = within(document.body).getByRole("dialog", { name: "Replace code" });
    await expect(within(dialog).getByText(/stops the earlier code working immediately/)).toBeVisible();
    await userEvent.click(within(dialog).getByRole("button", { name: "Replace code" }));
    await expect(canvas.getByText("DC1-0123-4567-89AB-CDEF-GHJK")).toBeVisible();
  },
};
const withReadOnly: Decorator = (Story) => {
  const value = useUnit();
  return <UnitContext.Provider value={{ ...value, activeUnit: value.activeUnit ? { ...value.activeUnit, role: "viewer" } : null }}><Story /></UnitContext.Provider>;
};
export const ReadOnly: Story = {
  decorators: [withReadOnly],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.queryByText("Your connection code")).toBeNull();
    await expect(canvas.queryByRole("button", { name: "Create code" })).toBeNull();
  },
};
