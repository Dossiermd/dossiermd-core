import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoFeatureFlags, demoUnit, pageParameters, withApp } from "../../.storybook/withApp";
import { sessionEpoch } from "@/lib/api";
import type { Schemas } from "@/lib/schema";
import { AiAssistantsPage } from "./AiAssistantsPage";

const meta = {
  title: "Pages/AI assistants",
  component: AiAssistantsPage,
  parameters: pageParameters,
} satisfies Meta<typeof AiAssistantsPage>;
export default meta;
type Story = StoryObj<typeof meta>;

const ENDPOINT = "https://health.example.org/api/v1/mcp";
const grants: Schemas["McpGrantOut"][] = [
  {
    id: "grant-claude", family_id: demoUnit.id, family_name: demoUnit.name, name: "Claude (claude.ai)",
    client_name: "Claude", redirect_host: "claude.ai", scope: "write", kind: "oauth",
    created_at: "2026-10-01T09:00:00Z", last_used_at: "2026-10-15T18:30:00Z", expires_at: null,
  },
  {
    id: "grant-old", family_id: demoUnit.id, family_name: demoUnit.name, name: "ChatGPT",
    client_name: "ChatGPT", redirect_host: "chatgpt.com", scope: "read", kind: "oauth",
    created_at: "2026-09-01T09:00:00Z", last_used_at: null, expires_at: null,
  },
  {
    id: "grant-laptop", family_id: demoUnit.id, family_name: demoUnit.name, name: "Claude Code on my laptop",
    client_name: null, redirect_host: null, scope: "read", kind: "connector",
    created_at: "2026-10-10T09:00:00Z", last_used_at: null, expires_at: "2027-01-08T09:00:00Z",
  },
];

function page(overview: Schemas["McpOverviewOut"]) {
  return withApp((qc) => {
    qc.setQueryData(["feature-flags"], { ...demoFeatureFlags, mcp_connector: true, public_api: true });
    qc.setQueryData(["mcp-overview", `${sessionEpoch()}|${demoUnit.id}|${demoUnit.role}|0`], overview);
  });
}

export const Connected: Story = {
  decorators: [page({ endpoint_url: ENDPOINT, grants, available: true })],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText(ENDPOINT)).toBeVisible();
    await expect(canvas.getByText("Data goes to chatgpt.com")).toBeVisible();
    await expect(canvas.getAllByRole("button", { name: /^Disconnect / })).toHaveLength(3);
  },
};

export const NothingConnected: Story = {
  decorators: [page({ endpoint_url: ENDPOINT, grants: [], available: true })],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("No AI assistants are connected.")).toBeVisible();
    await userEvent.click(canvas.getByRole("button", { name: "Create a token" }));
    const dialog = within(await within(document.body).findByRole("dialog"));
    await expect(dialog.getByRole("button", { name: "Create token" })).toBeDisabled();
  },
};

export const Unavailable: Story = {
  decorators: [page({ endpoint_url: ENDPOINT, grants: [], available: false })],
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByText("AI assistants aren't available for any of your families.")).toBeVisible();
  },
};
