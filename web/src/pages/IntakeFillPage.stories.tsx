import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { pageParameters, withApp } from "../../.storybook/withApp";
import type { Schemas } from "@/lib/schema";
import { IntakeFillPage } from "./IntakeFillPage";

// A compact but representative catalog (one of each group kind) — the wizard renders
// generically from it, so a small catalog fully exercises fields / conditions / list / review.
const catalog: Schemas["IntakeCatalogOut"] = {
  version: 1,
  groups: [
    {
      key: "demographics",
      label: "About you",
      description: "Basic details.",
      kind: "fields",
      questions: [
        {
          id: "sex",
          group: "demographics",
          kind: "choice",
          label: "Sex at birth",
          optional: true,
          options: [
            { value: "female", label: "Female" },
            { value: "male", label: "Male" },
          ],
        },
        { id: "birth_date", group: "demographics", kind: "date", label: "Date of birth", optional: true },
      ],
    },
    {
      key: "conditions",
      label: "Health conditions",
      description: "Tick anything that applies.",
      kind: "conditions",
      by_system: [
        {
          key: "cardiovascular",
          label: "Heart & circulation",
          items: [{ label: "Essential hypertension", icd10: "I10", snomed: "" }],
        },
      ],
    },
    {
      key: "medications",
      label: "Current medications",
      description: "Medicines you take.",
      kind: "list",
      entry_fields: [
        { id: "name", group: "medications", kind: "text", label: "Medication name", optional: false },
        { id: "dose", group: "medications", kind: "number", label: "Dose", optional: true },
      ],
    },
    {
      key: "lifestyle",
      label: "Lifestyle",
      description: "A few habits.",
      kind: "fields",
      questions: [
        {
          id: "smoking",
          group: "lifestyle",
          kind: "choice",
          label: "Smoking",
          optional: true,
          options: [
            { value: "never", label: "Never" },
            { value: "current", label: "Current" },
          ],
        },
      ],
    },
  ],
};

const metaOut = (requires_password: boolean): Schemas["IntakeShareMeta"] => ({
  family_name: "Doe family",
  person_name: "Robin",
  requires_password,
  expires_at: "2026-12-31T00:00:00Z",
});

// IntakeFillPage is the PUBLIC, no-auth `/intake#token=…` filler. It probes
// metadata and catalog with opaque per-mount scope IDs. Prefix defaults seed those queries
// without putting the token or password into a cache key. user is null (no auth).
// withApp captures the `#token=` link and lands on /intake with a ready handle.
const meta = {
  title: "Pages/IntakeFill",
  component: IntakeFillPage,
  parameters: pageParameters,
} satisfies Meta<typeof IntakeFillPage>;

export default meta;
type Story = StoryObj<typeof meta>;

// Password-required: seed meta with requires_password so the page renders the gate (loading
// the catalog would otherwise fire on mount). Type into the field; never submit (dead api).
export const PasswordGate: Story = {
  decorators: [
    withApp((qc) => qc.setQueryDefaults(["intake-share-meta"], { initialData: metaOut(true) }), {
      user: null,
      route: "/intake#token=tok_1",
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const field = await canvas.findByLabelText(/form password/i);
    await userEvent.type(field, "hunter2");
    await expect(field).toHaveValue("hunter2");
  },
};

// No password: seed meta + the catalog so the wizard renders. Walk forward through every
// section to the review summary (exercises the fields / conditions / list step renderers +
// navigation), stopping before Submit (which would hit the dead api).
export const Loaded: Story = {
  decorators: [
    withApp(
      (qc) => {
        qc.setQueryDefaults(["intake-share-meta"], { initialData: metaOut(false) });
        qc.setQueryDefaults(["intake-share-form"], { initialData: catalog });
      },
      { user: null, route: "/intake#token=tok_1" },
    ),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText("About you")).toBeVisible();
    for (let i = 0; i < 8; i++) {
      const btn = canvas.queryByRole("button", { name: /^(next|review)$/i });
      if (!btn) break;
      await userEvent.click(btn);
    }
    await expect(await canvas.findByText(/review & submit/i)).toBeVisible();
  },
};
