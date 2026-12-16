import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { DataTable, type DataTableColumn } from "./DataTable";

afterEach(cleanup);

interface Row { id: string; rule: string; count: number }
const ROWS: Row[] = [
  { id: "a", rule: "Password spray", count: 12 },
  { id: "b", rule: "Token misuse", count: 3 },
];
const COLUMNS: DataTableColumn<Row>[] = [
  { key: "rule", header: "Rule", render: (r) => r.rule },
  { key: "count", header: "Count", render: (r) => r.count, align: "right" },
];
const props = { rows: ROWS, columns: COLUMNS, rowKey: (r: Row) => r.id, caption: "Open alerts", empty: "No alerts." };

it("renders a caption and column headers", () => {
  render(<DataTable {...props} />);
  const table = screen.getByRole("table", { name: "Open alerts" });
  expect(within(table).getByRole("columnheader", { name: "Rule" })).toHaveAttribute("scope", "col");
  expect(within(table).getByRole("columnheader", { name: "Count" })).toHaveClass("text-right");
  expect(within(table).getByRole("cell", { name: "12" })).toHaveClass("text-right");
  expect(within(table).getByRole("cell", { name: "Token misuse" })).toBeInTheDocument();
});

it("shows the empty message", () => {
  render(<DataTable {...props} rows={[]} />);
  expect(screen.getByRole("table", { name: "Open alerts" })).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "No alerts." })).toHaveAttribute("colspan", "2");
});

// A clickable row is no control to assistive technology, so the first cell
// carries a real button and the row click stays a mouse convenience.
it("an actionable row opens from a real button in its first cell", async () => {
  const onRowClick = vi.fn();
  render(<DataTable {...props} onRowClick={onRowClick} />);
  const row = screen.getByRole("row", { name: /Password spray/ });
  const open = within(row).getByRole("button", { name: "Password spray" });
  expect(within(row).getAllByRole("cell")[0]).toContainElement(open);
  await userEvent.click(open);
  expect(onRowClick).toHaveBeenCalledTimes(1);
  open.focus();
  await userEvent.keyboard("{Enter}");
  expect(onRowClick).toHaveBeenCalledTimes(2);
  await userEvent.keyboard(" ");
  expect(onRowClick).toHaveBeenCalledTimes(3);
  expect(onRowClick).toHaveBeenLastCalledWith(ROWS[0]);
});

it("a click elsewhere on the row still opens it, and the row is no extra tab stop", async () => {
  const onRowClick = vi.fn();
  render(<DataTable {...props} onRowClick={onRowClick} />);
  const row = screen.getByRole("row", { name: /Password spray/ });
  expect(row).not.toHaveAttribute("tabindex");
  await userEvent.click(within(row).getByRole("cell", { name: "12" }));
  expect(onRowClick).toHaveBeenCalledTimes(1);
  expect(onRowClick).toHaveBeenLastCalledWith(ROWS[0]);
});

it("a table without onRowClick has no buttons", () => {
  render(<DataTable {...props} />);
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

it("a control inside a row keeps its own click and keys", async () => {
  const onRowClick = vi.fn();
  const onMute = vi.fn();
  const columns: DataTableColumn<Row>[] = [
    ...COLUMNS,
    { key: "mute", header: "Mute", render: () => <button onClick={onMute}>Mute</button> },
  ];
  render(<DataTable {...props} columns={columns} rows={ROWS.slice(0, 1)} onRowClick={onRowClick} />);
  const button = screen.getByRole("button", { name: "Mute" });
  await userEvent.click(button);
  button.focus();
  await userEvent.keyboard("{Enter}");
  expect(onMute).toHaveBeenCalledTimes(2);
  expect(onRowClick).not.toHaveBeenCalled();
});
