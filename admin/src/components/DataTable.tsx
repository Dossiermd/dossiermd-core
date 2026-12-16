import type { MouseEvent, ReactNode } from "react";
import { cx } from "@/components/ui";

export interface DataTableColumn<T> {
  key: string;
  header: string;
  render: (row: T) => ReactNode;
  align?: "left" | "right";
}

export interface DataTableProps<T> {
  rows: T[];
  columns: DataTableColumn<T>[];
  rowKey: (row: T) => string;
  caption: string;
  empty: string;
  onRowClick?: (row: T) => void;
}

const isControl = (target: EventTarget) =>
  target instanceof Element && target.closest("a, button, input, select, textarea") !== null;

export function DataTable<T>({ rows, columns, rowKey, caption, empty, onRowClick }: DataTableProps<T>) {
  // The first cell's button is the row's control for the keyboard and assistive technology; a click
  // anywhere else on the row is a mouse convenience.
  const rowProps = (row: T) =>
    onRowClick && {
      onClick: (event: MouseEvent) => {
        if (!isControl(event.target)) onRowClick(row);
      },
    };
  const cell = (row: T, column: DataTableColumn<T>, index: number) =>
    onRowClick && index === 0 ? (
      <button
        type="button"
        className="text-left hover:underline"
        onClick={() => onRowClick(row)}
      >
        {column.render(row)}
      </button>
    ) : (
      column.render(row)
    );
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead className="border-b border-border text-left text-xs text-muted-foreground">
          <tr>
            {columns.map((c) => (
              <th key={c.key} scope="col" className={cx("py-1.5 pr-3 font-medium last:pr-0", c.align === "right" && "text-right")}>
                {c.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr
              key={rowKey(row)}
              className={cx("border-b border-border last:border-0", onRowClick && "cursor-pointer hover:bg-muted")}
              {...rowProps(row)}
            >
              {columns.map((c, index) => (
                <td key={c.key} className={cx("py-1.5 pr-3 last:pr-0", c.align === "right" && "text-right")}>
                  {cell(row, c, index)}
                </td>
              ))}
            </tr>
          ))}
          {rows.length === 0 && (
            <tr>
              <td colSpan={columns.length} className="py-3 text-center text-muted-foreground">
                {empty}
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
