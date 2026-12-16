import type { Meta, StoryObj } from "@storybook/react";
import { Table, TBody, TD, TH, THead, TR } from "./table";

const meta = {
  title: "UI/Table",
  component: Table,
  tags: ["autodocs"],
  parameters: { layout: "padded" },
} satisfies Meta<typeof Table>;

export default meta;
type Story = StoryObj<typeof meta>;

type Analyte = {
  name: string;
  value: string;
  unit: string;
  flag: "normal" | "high" | "low";
};

const results: Analyte[] = [
  { name: "Haemoglobin", value: "14.2", unit: "g/dL", flag: "normal" },
  { name: "Fasting glucose", value: "6.8", unit: "mmol/L", flag: "high" },
  { name: "LDL cholesterol", value: "4.1", unit: "mmol/L", flag: "high" },
  { name: "Vitamin D", value: "18", unit: "ng/mL", flag: "low" },
  { name: "TSH", value: "2.1", unit: "mIU/L", flag: "normal" },
];

/** A lipid/blood panel rendered with the canonical table primitives: a `THead` band of
 * `TH` headers over zebra-striped `TBody` rows, with numeric columns right-aligned. */
export const LabPanel: Story = {
  render: () => (
    <Table>
      <THead>
        <TR>
          <TH>Analyte</TH>
          <TH align="right">Value</TH>
          <TH>Unit</TH>
          <TH>Flag</TH>
        </TR>
      </THead>
      <TBody>
        {results.map((r) => (
          <TR key={r.name}>
            <TD>{r.name}</TD>
            <TD align="right">{r.value}</TD>
            <TD>{r.unit}</TD>
            <TD>{r.flag}</TD>
          </TR>
        ))}
      </TBody>
    </Table>
  ),
};

/** The minimal shape — two columns, a couple of rows — showing the header band and the
 * hover/zebra body styling without extra data. */
export const Compact: Story = {
  render: () => (
    <Table>
      <THead>
        <TR>
          <TH>Metric</TH>
          <TH align="right">Latest</TH>
        </TR>
      </THead>
      <TBody>
        <TR>
          <TD>Weight</TD>
          <TD align="right">72.4 kg</TD>
        </TR>
        <TR>
          <TD>Blood pressure</TD>
          <TD align="right">118 / 76</TD>
        </TR>
      </TBody>
    </Table>
  ),
};
