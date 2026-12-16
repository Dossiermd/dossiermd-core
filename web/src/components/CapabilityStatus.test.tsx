import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import { eeWeb } from "#extension/web";
import { CapabilityStatus } from "@/components/CapabilityStatus";
import type { Capability } from "@/lib/useCapability";

afterEach(cleanup);

// A retired support link points at the contact page only through the extension's slot:
// the core has no /contact route, so it must not render a dead link.
it("offers the contact page for a retired support link only when the edition has one", () => {
  const cap = { status: "retired", purpose: "support" } as unknown as Capability;
  render(<MemoryRouter><CapabilityStatus cap={cap} unavailable={null} /></MemoryRouter>);
  expect(screen.getByText(/Reply from your newest email from us/)).toBeTruthy();
  const contact = screen.queryByRole("link", { name: "contact us again" });
  if (eeWeb.ContactLink) expect(contact?.getAttribute("href")).toBe("/contact");
  else expect(contact).toBeNull();
});
