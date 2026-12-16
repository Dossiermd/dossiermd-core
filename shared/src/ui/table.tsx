import {
  forwardRef,
  type HTMLAttributes,
  type TdHTMLAttributes,
  type ThHTMLAttributes,
} from "react";
import { cn } from "../lib/cn";

/**
 * The canonical data-table primitive — one styling standard for every tabular surface
 * (measurements, labs, reports, …). A bordered `bg-card` surface lifts the table off the
 * page; the header is a distinct `bg-muted` band; body rows alternate their shading and highlight on
 * hover. Use these instead of hand-rolling `<table>`/`<tr>` classes so tables stay
 * consistent and legible app-wide (mirrors the Android table composable).
 *
 * Usage:
 *   <Table>
 *     <THead><TR><TH>Date</TH><TH align="right">Value</TH></TR></THead>
 *     <TBody>{rows.map(r => <TR key={r.id}><TD>…</TD><TD align="right">…</TD></TR>)}</TBody>
 *   </Table>
 */
export const Table = forwardRef<
  HTMLTableElement,
  HTMLAttributes<HTMLTableElement> & { containerClassName?: string }
>(({ className, containerClassName, ...props }, ref) => (
  <div
    className={cn(
      "overflow-x-auto rounded-lg border bg-card shadow-sm",
      containerClassName,
    )}
  >
    <table ref={ref} className={cn("w-full text-sm", className)} {...props} />
  </div>
));
Table.displayName = "Table";

export function THead({
  className,
  sticky,
  ...props
}: HTMLAttributes<HTMLTableSectionElement> & { sticky?: boolean }) {
  return (
    <thead
      className={cn(
        "border-b bg-muted text-left text-xs text-muted-foreground",
        sticky && "sticky top-0 z-10",
        className,
      )}
      {...props}
    />
  );
}

export function TBody({ className, ...props }: HTMLAttributes<HTMLTableSectionElement>) {
  return <tbody className={cn("divide-y divide-border", className)} {...props} />;
}

/** A body row alternates its shading and highlights on hover; a header row (inside THead) keeps the
 *  header band. Pass `onClick` to make a row interactive. */
export const TR = forwardRef<HTMLTableRowElement, HTMLAttributes<HTMLTableRowElement>>(
  ({ className, onClick, ...props }, ref) => (
    <tr
      ref={ref}
      onClick={onClick}
      className={cn(
        "even:bg-muted/40 hover:bg-accent",
        onClick && "cursor-pointer",
        className,
      )}
      {...props}
    />
  ),
);
TR.displayName = "TR";

type CellProps = {
  align?: "left" | "right" | "center";
};

export function TH({
  className,
  align = "left",
  ...props
}: ThHTMLAttributes<HTMLTableCellElement> & CellProps) {
  return (
    <th
      className={cn(
        "px-3 py-2 font-medium",
        align === "right" && "text-right",
        align === "center" && "text-center",
        className,
      )}
      {...props}
    />
  );
}

export function TD({
  className,
  align = "left",
  ...props
}: TdHTMLAttributes<HTMLTableCellElement> & CellProps) {
  return (
    <td
      className={cn(
        "px-3 py-2",
        align === "right" && "text-right",
        align === "center" && "text-center",
        className,
      )}
      {...props}
    />
  );
}
