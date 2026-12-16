import type { Meta, StoryObj } from "@storybook/react";
import { useState } from "react";
import { expect, within } from "storybook/test";
import { demoUnit, withApp } from "../../.storybook/withApp";
import { api } from "@/lib/api";
import { emptyRecordFormValue, RECORD_COPY, recordFormValue, type RecordFormValue } from "@/lib/records";
import type { MedicalRecord } from "@/lib/types";
import { RecordForm } from "./RecordForm";

// The ONE record editor's fields: a new record's date starts unknown, a year stays a
// year, and a renamed coded record waits for an explicit coding choice.
const saved: MedicalRecord = {
  id: "rec_story", member_id: "mem_self", record_type: "condition", date_precision: "day",
  occurred_on: "2020-04-03", occurred_year: null, occurred_on_approximate: false, ended_on: null,
  title: "Type 2 diabetes", body: null, exclude_from_processing: false, is_hereditary: false,
  inheritance_pattern: null, code_system: "icd10", code: "E11", code_display: "Type 2 diabetes mellitus", details: null,
};

function Controlled({ initial, existing, busy }: { initial: RecordFormValue; existing?: MedicalRecord; busy?: boolean }) {
  const [value, setValue] = useState(initial);
  return <div className="max-w-md">
    <RecordForm familyId={demoUnit.id} member={{ id: "mem_self" }} value={value} onChange={setValue}
      existing={existing} allowedTypes={["condition", "procedure", "note"]} busy={busy} />
  </div>;
}

// The catalogue is the one call these fields make; each story answers it locally (no network).
const catalogue = (answer: () => Promise<{ concepts: [] }>) => withApp((qc) => {
  qc.setQueryData(["usage", demoUnit.id], { preferred_taxonomy: "icd10", default_private: false });
  (api as { conditionCatalog: unknown }).conditionCatalog = answer;
});
const answers = () => Promise.resolve({ concepts: [] as [] });

const meta = {
  title: "Records/Record form",
  component: Controlled,
  args: { initial: emptyRecordFormValue("condition") },
} satisfies Meta<typeof Controlled>;

export default meta;
type Story = StoryObj<typeof meta>;

/** A new record: the date is unknown until the person says otherwise — never today. */
export const DefaultUnknown: Story = {
  decorators: [catalogue(answers)],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByRole("radio", { name: RECORD_COPY.precisionUnknown }).getAttribute("aria-checked")).toBe("true");
    await expect(canvas.queryByLabelText("Date")).toBeNull();
  },
};

/** A year-only record — never shown or stored as 1 January. */
export const SelectedYear: Story = {
  decorators: [catalogue(answers)],
  args: { initial: { ...emptyRecordFormValue("procedure", "Knee replacement"), precision: "year", occurred_year: "2015", approximate: true } },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByLabelText("Year")).toHaveProperty("value", "2015");
  },
};

/** An invalid year is announced and holds Save. */
export const InvalidYear: Story = {
  decorators: [catalogue(answers)],
  args: { initial: { ...emptyRecordFormValue("note", "Questions"), precision: "year", occurred_year: "0" } },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByRole("alert").textContent).toBe(RECORD_COPY.invalidDate);
  },
};

/** A coded record renamed: Save waits for "Choose a matching code" or "Save as free text". */
export const MissingCodingChoice: Story = {
  decorators: [catalogue(answers)],
  args: { initial: { ...recordFormValue(saved), title: "Diabetes", coding: "choice_required" }, existing: saved },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText(RECORD_COPY.codingChoiceRequired, { selector: "[role=alert]" })).toBeTruthy();
    await expect(canvas.getByRole("button", { name: RECORD_COPY.chooseCode })).toBeTruthy();
  },
};

/** The catalogue could not be read: the typed name and the saved code's fate stay as they were. */
export const CatalogueError: Story = {
  args: { initial: recordFormValue(saved), existing: saved },
  decorators: [catalogue(() => Promise.reject(new Error("offline")))],
  play: async ({ canvasElement }) => {
    await expect(await within(canvasElement).findByText(RECORD_COPY.codingError)).toBeTruthy();
  },
};

/** While a save is on the wire, every field is locked. */
export const Busy: Story = {
  decorators: [catalogue(answers)],
  args: { initial: recordFormValue(saved), existing: saved, busy: true },
  play: async ({ canvasElement }) => {
    await expect(canvasElement.querySelector("fieldset")?.disabled).toBe(true);
  },
};
