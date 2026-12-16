import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { ArchiveBanner } from "./ArchiveBanner";

beforeEach(resetArchive);
afterEach(() => {
  cleanup();
  resetArchive();
});

describe("the archive banner", () => {
  it("says whose copy this is and when it was taken", () => {
    deliverFixtureArchive();
    render(<ArchiveBanner />);
    const strip = screen.getByRole("status");
    expect(strip.textContent).toContain("Read-only copy of Rivera");
    // Rendered through the app's own date formatter, not a raw timestamp.
    expect(strip.textContent).toMatch(/exported \d/);
    expect(strip.textContent).not.toContain("2026-07-21T09:15:00");
  });

  it("explains why everything is showing when nobody signed the export", () => {
    deliverFixtureArchive({ viewer_context: null });
    render(<ArchiveBanner />);
    expect(screen.getByRole("status").textContent).toContain(
      "exported without a signed-in user; all sections shown",
    );
  });

  it("keeps quiet about provenance when the export carries a user", () => {
    deliverFixtureArchive();
    render(<ArchiveBanner />);
    expect(screen.getByRole("status").textContent).not.toContain("without a signed-in user");
  });

  it("renders nothing at all without a boot payload", () => {
    const { container } = render(<ArchiveBanner />);
    expect(container.textContent).toBe("");
  });
});
