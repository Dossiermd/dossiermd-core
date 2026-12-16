import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { formatDateTime, titleCase } from "@/lib/utils";
import type { AuditEntry } from "@/lib/types";
import { AuditEventRow } from "./AuditEventRow";
import { AuditLogList } from "./AuditLogList";

afterEach(cleanup);

/**
 * A `report_view` reason is one unbroken token
 * (`[profile,records,…,triggers]`), so the Activity log measured 892 px wide at a 390 px
 * viewport. The reason line must be allowed to break anywhere. jsdom has no layout, so this pins
 * the class contract; the real acceptance is a browser check at 320/390 px.
 */
const REASON = "[profile,records,labs,medications,immunizations,measurements,documents,triggers]";

const entry = {
  id: "audit-1",
  action: "report_view",
  reason: REASON,
  actor_type: "user",
  actor_label: "Alex",
  created_at: "2026-09-01T10:00:00Z",
} as AuditEntry;

function reasonParagraph() {
  return screen.getByText(REASON, { exact: false }).closest("p")!;
}

describe("audit reasons wrap on narrow screens", () => {
  it("AuditLogList lets the reason line break anywhere", () => {
    render(<AuditLogList entries={[entry]} />);
    expect(reasonParagraph().classList.contains("[overflow-wrap:anywhere]")).toBe(true);
  });

  it("AuditEventRow (Dashboard timeline) lets the reason line break anywhere", () => {
    render(<AuditEventRow entry={entry} tone="teal" humanize />);
    expect(reasonParagraph().classList.contains("[overflow-wrap:anywhere]")).toBe(true);
  });

  it("AuditEventRow (icon list) lets the reason line break anywhere", () => {
    render(<AuditEventRow entry={entry} />);
    expect(reasonParagraph().classList.contains("[overflow-wrap:anywhere]")).toBe(true);
  });
});

it.each(["Action recorded.", "Legacy audit detail removed.", "2 key unwraps"])(
  "renders the server reason unchanged on every activity row: %s",
  (reason) => {
    const safeEntry = { ...entry, action: "record_update", reason, resource: null };
    for (const [surface, action] of [
      [<AuditLogList entries={[safeEntry]} />, titleCase(safeEntry.action)],
      [<AuditEventRow entry={safeEntry} />, titleCase(safeEntry.action)],
      [<AuditEventRow entry={safeEntry} tone="teal" humanize />, "Updated a record"],
    ] as const) {
      const view = render(surface);
      expect(screen.getByText(reason, { exact: false })).toBeTruthy();
      expect(screen.getByText("Alex", { exact: false })).toBeTruthy();
      expect(screen.getByText(action, { exact: false })).toBeTruthy();
      expect(screen.getByText(formatDateTime(entry.created_at), { exact: false })).toBeTruthy();
      view.unmount();
    }
  },
);
