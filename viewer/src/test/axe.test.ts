import { afterEach, expect, it } from "vitest";
import { expectNoAxeViolations } from "./axe";

afterEach(() => document.body.replaceChildren());

// The harness skips running axe INSIDE frames (a scriptless sandboxed PDF can't host it); the
// frame element itself must still be held to its accessible-name rule from the parent.
it("still requires a sandboxed preview frame to carry a title", async () => {
  const box = document.createElement("div");
  document.body.appendChild(box);
  box.innerHTML = '<iframe sandbox="" src="documents/x/y.pdf"></iframe>';
  await expect(expectNoAxeViolations(box)).rejects.toThrow(/frame-title/);
  box.innerHTML = '<iframe sandbox="" src="documents/x/y.pdf" title="Lipid panel"></iframe>';
  await expectNoAxeViolations(box);
});
