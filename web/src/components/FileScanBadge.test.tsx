import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { FileScanBadge } from "./FileScanBadge";
import { SCAN_BLOCKED_HINT, SCAN_PENDING_HINT } from "@/lib/fileScan";

describe("FileScanBadge", () => {
  it("says Checking file… with the pending hint, announced politely", () => {
    const { container } = render(<FileScanBadge status="pending" />);
    expect(screen.getByText("Checking file…")).toBeTruthy();
    expect(container.textContent).toContain(SCAN_PENDING_HINT);
    expect(container.querySelector("[aria-live='polite']")).not.toBeNull();
  });

  it("says Removed with the blocked hint", () => {
    const { container } = render(<FileScanBadge status="blocked" />);
    expect(screen.getByText("Removed")).toBeTruthy();
    expect(container.textContent).toContain(SCAN_BLOCKED_HINT);
  });

  it.each(["clean", "not_scanned", null, undefined])("renders nothing for %s", (s) => {
    const { container } = render(<FileScanBadge status={s} />);
    expect(container.firstChild).toBeNull();
  });
});

describe("FileScanBadge missing original", () => {
  it("says the original was not included, never 'Removed' or 'Checking'", () => {
    for (const status of ["blocked", "pending"]) {
      const { container, unmount } = render(<FileScanBadge status={status} fileAvailable={false} />);
      expect(container.textContent).toContain("Original not included");
      expect(container.textContent).toContain("Original file was not included in the archive.");
      expect(container.textContent).not.toContain("Removed");
      expect(container.querySelector("[aria-live]")).toBeNull();
      unmount();
    }
  });
});
