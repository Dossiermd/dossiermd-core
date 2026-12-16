import { render, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { AttachedFileLink } from "./AttachedFileLink";

// The ONE "Attached file" link. The Insurance page's claim and expense rows and the offline
// viewer's Insurance section both render this component (the viewer imports it by source).

function renderLink(className?: string) {
  const { container } = render(
    <MemoryRouter>
      <AttachedFileLink documentId="doc-1" className={className} />
    </MemoryRouter>,
  );
  return within(container).getByRole("link", { name: "Open attached file" });
}

describe("AttachedFileLink", () => {
  it("opens the file's document page, with the visible words in its name", () => {
    const link = renderLink();
    expect(link.textContent?.trim()).toBe("Attached file");
    expect(link.getAttribute("href")).toBe("/documents/doc-1");
    // The paperclip is decoration; the name is the aria-label alone.
    expect(link.querySelector("svg")?.getAttribute("aria-hidden")).toBe("true");
  });

  it("sits inline by default, as one more item of a row's metadata line", () => {
    expect(renderLink().classList.contains("inline-flex")).toBe(true);
  });

  it("takes a caller's placement in place of its inline display", () => {
    // The viewer puts it on its own line in a table cell. Its `flex` must REPLACE `inline-flex`:
    // with both on one element, `inline-flex` wins by stylesheet order.
    const link = renderLink("mt-0.5 flex w-fit text-xs");
    expect([...link.classList]).toEqual(
      expect.arrayContaining(["mt-0.5", "flex", "w-fit", "text-xs", "text-primary"]),
    );
    expect(link.classList.contains("inline-flex")).toBe(false);
  });
});
