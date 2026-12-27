import { act, cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { DocumentPreview } from "~/components/DocumentPreview";
import { ingest } from "~/data/loader";
import { Report } from "~/sections/Report";
import { SearchDialog } from "~/shell/SearchDialog";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import { FIXTURES } from "~/test/fixtures";
import { renderSection } from "~/test/render";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
  deliverFixtureArchive();
});

afterEach(() => {
  cleanup();
  resetArchive();
});

describe("Track 4: Offline viewer UX and accessibility polish", () => {
  it("gives Build report and Print / Save PDF 44px touch targets and exposes status/alert live regions", () => {
    resetArchive();
    ingest(["boot", 0, fixtureBoot()]);
    for (const [key, rows] of Object.entries(FIXTURES)) {
      if (key !== "records" && rows.length) ingest([key, 0, { rows }]);
    }

    renderSection(<Report />, { route: "/report" });
    const buildBtn = screen.getByRole("button", { name: "Build report" });
    expect(buildBtn.className).toContain("min-h-[44px]");

    fireEvent.click(buildBtn);

    const printBtn = screen.getByRole("button", { name: "Print / Save PDF" });
    expect(printBtn.className).toContain("min-h-[44px]");

    const loadingStatus = screen.getByText("Assembling the report…").closest('[role="status"]');
    expect(loadingStatus).toBeTruthy();

    act(() => {
      document.head.querySelector("script[src$='records-000.js']")!.dispatchEvent(new Event("error"));
    });

    const alert = screen.getByRole("alert");
    expect(alert.textContent).toMatch(/couldn.t be\s+read \(records\)/);
  });

  it("frames legacy servable DocumentPreview fallbacks cleanly instead of bare unstyled paragraphs", () => {
    const legacyDoc = {
      ...FIXTURES.documents[0],
      id: "not-a-uuid",
      file_path: "documents/maya/legacy.pdf",
      scan_status: "clean" as const,
    };
    renderSection(<DocumentPreview doc={legacyDoc} />, { route: "/documents" });
    const guidance = screen.getByText("Import this archive and export it again to create safe file links.");
    expect(guidance.className).toContain("text-muted-foreground");
    expect(guidance.parentElement?.className).toContain("border-dashed");
  });

  it("exposes a visible focus-within ring on the SearchDialog input wrapper", () => {
    renderSection(<SearchDialog open onOpenChange={() => {}} />, { route: "/" });
    const input = screen.getByRole("combobox", { name: "Search this archive" });
    expect(input.parentElement?.className).toContain("focus-within:ring-2");
  });
});
