import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, fn, userEvent, within } from "storybook/test";
import { demoMe, demoUnit, withApp, pageParameters } from "../../.storybook/withApp";
import type { UnitUsage } from "@/lib/types";
import { ThemeProvider } from "@/providers/ThemeProvider";
import { api } from "@/lib/api";
import { SettingsPage } from "./SettingsPage";
import { SettingsDraftGuard } from "@/components/settings/SettingsDraftGuard";

// The AppearanceCard calls useTheme(), so the page needs a real ThemeProvider ancestor —
// withApp only supplies the Auth/Unit/router/query context. ThemeProvider reads
// window.matchMedia on mount to resolve the system theme; the portable-stories jsdom
// harness doesn't implement it, so stub a no-op match (no-op in Storybook/browsers where
// matchMedia already exists). All of the page's queries are read with ?. guards, so no
// seed is needed — the cards render their loading/default state.
if (typeof window !== "undefined" && !window.matchMedia) {
  window.matchMedia = ((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  })) as typeof window.matchMedia;
}

const withTheme: Decorator = (Story) => (
  <ThemeProvider>
    <Story />
  </ThemeProvider>
);

// withApp lives on each STORY (not the meta) so a story can seed the query cache with its own
// decorator — story + meta decorators compose, and two withApp wrappers would
// nest one MemoryRouter inside another, which react-router forbids.
const meta = {
  title: "Pages/Settings",
  component: SettingsPage,
  render: () => <SettingsDraftGuard><SettingsPage /></SettingsDraftGuard>,
  parameters: pageParameters,
  decorators: [withTheme],
} satisfies Meta<typeof SettingsPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = { decorators: [withApp(undefined, {dataRouter: true, route: "/settings#profile"})] };

// Safe multi-step interaction: type into the Profile card's "Display name" text field and assert
// the value updated. Editing the field only mutates local state — nothing submits (the "Save
// profile" button is never clicked), so the dead-api harness is never touched.
export const Interactive: Story = {
  decorators: [withApp(undefined, {dataRouter: true, route: "/settings#profile"})],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const name = await canvas.findByLabelText(/display name/i);
    await userEvent.clear(name);
    await userEvent.type(name, "Jane Doe");
    await expect(name).toHaveValue("Jane Doe");
  },
};

// A unit's usage with billing on.
const billedUsage: UnitUsage = {
  billing_enabled: true,
  plan_summary: {mode: "billing", display_name: "Free plan", included_features: [], excluded_features: [], upgrade_available: true, manage_available: false},
  plan: "free",
  plan_status: "none",
  trial_ends_at: null,
  current_period_end: null,
  cancel_at_period_end: false,
  members_used: 3,
  member_seats: 5,
  users_used: 1,
  user_seats: 2,
  storage_used_bytes: 200_000_000,
  storage_quota_bytes: 1_073_741_824, upload_limits: { file_bytes: 26214400, total_bytes: 104857600, files: 200 },
  preferred_taxonomy: "icd10",
  nutrition_units: "metric",
  default_private: false,
  hide_past_reminders: true,
  caregiver_digest_enabled: false,
  digest_email_enabled: false,
  archive_import_enabled: false,
};
// Data-router stories exercise the same blocker as the application. No story-mode branch.
export const MobileSectionIndex: Story = {
  decorators: [withApp(undefined, {dataRouter: true, route: "/settings"})],
  globals: {viewport: {value: "mobile1", isRotated: false}},
  play: async ({canvasElement}) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("navigation", {name: "Settings sections"})).toBeVisible();
  },
};
export const FeaturesSection: Story = {
  decorators: [withApp(undefined, {dataRouter: true, route: "/settings#features"})],
  play: async ({canvasElement}) => {
    await expect(await within(canvasElement).findByRole("heading", {name: "Choose features", level: 2})).toHaveFocus();
  },
};
export const UnsavedProfile: Story = {
  decorators: [withApp(undefined, {dataRouter: true, route: "/settings#profile"})],
  play: async ({canvasElement}) => {
    const canvas = within(canvasElement);
    await userEvent.type(await canvas.findByLabelText("Display name"), " draft");
    await expect(canvas.getByText("Unsaved changes")).toBeVisible();
    await expect(canvas.getByRole("button", {name: "Save profile"})).toBeEnabled();
  },
};
export const SaveFailed: Story = {
  decorators: [withApp(undefined, {dataRouter: true, route: "/settings#profile"})],
  play: async ({canvasElement}) => {
    const original = api.updateProfile;
    const patch = fn<typeof api.updateProfile>().mockRejectedValue(new Error("Offline"));
    api.updateProfile = patch;
    try {
      const canvas = within(canvasElement);
      await userEvent.type(await canvas.findByLabelText("Display name"), " draft");
      await userEvent.click(canvas.getByRole("button", {name: "Save profile"}));
      await expect(await canvas.findByText("Couldn't save. Try again.")).toBeVisible();
      await expect(canvas.getByRole("button", {name: "Save profile"})).toBeEnabled();
      await expect(patch).toHaveBeenCalledWith({display_name: "Jane Doe draft", country: "US"});
    } finally { api.updateProfile = original; }
  },
};
export const SavedFormats: Story = {
  decorators: [withApp(undefined, {dataRouter: true, route: "/settings#formats"})],
  play: async ({canvasElement}) => {
    const original = api.updateProfile;
    api.updateProfile = fn<typeof api.updateProfile>().mockImplementation(async patch => ({...demoMe, date_style: patch.date_style}));
    try {
      const canvas = within(canvasElement);
      await userEvent.selectOptions(await canvas.findByRole("combobox", {name: "Date format"}), "dmy");
      await expect(await canvas.findByText("Saved")).toBeVisible();
    } finally { api.updateProfile = original; }
  },
};
export const SoloFamilyAccess: Story = {
  decorators: [withApp(qc => qc.setQueryData(["usage", demoUnit.id], {...billedUsage,
    members_used: 1, member_seats: 1, users_used: 1, user_seats: 1}), {dataRouter: true, route: "/settings#family"})],
  play: async ({canvasElement}) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("heading", {name: "Family & access", level: 2})).toHaveFocus();
    await expect(canvas.queryByRole("link", {name: "People with sign-in access"})).toBeNull();
  },
};
export const Advanced: Story = {
  decorators: [withApp(qc => qc.setQueryData(["usage", demoUnit.id], billedUsage), {dataRouter: true, route: "/settings#advanced"})],
  play: async ({canvasElement}) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("heading", {name: "Advanced", level: 2})).toHaveFocus();
    await expect(canvas.getByText("Codes identify conditions and tests consistently. Most people can leave this unchanged.")).toBeVisible();
  },
};
