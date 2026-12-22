import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { StickySectionNav } from "./StickySectionNav";

const ITEMS = [{ id: "profile", label: "Profile" }, { id: "units", label: "Units" }, { id: "plan", label: "Plan" }];
const LEFT: Record<string, number> = { profile: -150, units: 50, plan: 260 };

describe("StickySectionNav", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); });

  // scrollIntoView also moves the browser's keyboard position, so a highlight that changed while
  // the page scrolled sent the next Tab from the page's content up to the rail.
  it("brings the highlighted chip into view by scrolling only the rail", () => {
    const intoView = vi.spyOn(Element.prototype, "scrollIntoView");
    const scrollBy = vi.spyOn(Element.prototype, "scrollBy");
    // A 300 px rail holding 100 px chips.
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
      const id = this.getAttribute("data-chip-id");
      return id ? new DOMRect(LEFT[id], 0, 100, 20) : new DOMRect(0, 0, 300, 20);
    });
    const nav = (activeId: string) => <StickySectionNav items={ITEMS} activeId={activeId} />;
    const { rerender } = render(nav("units"));
    const rail = screen.getByRole("link", { name: "Units" }).parentElement;
    rerender(nav("plan"));
    expect(scrollBy).toHaveBeenLastCalledWith({ left: 60, behavior: "smooth" });
    rerender(nav("profile"));
    expect(scrollBy).toHaveBeenLastCalledWith({ left: -150, behavior: "smooth" });
    // Already in view: still stops a smooth scroll on its way to an earlier chip.
    rerender(nav("units"));
    expect(scrollBy).toHaveBeenLastCalledWith({ left: 0, behavior: "smooth" });
    expect(scrollBy.mock.contexts.every((el) => el === rail)).toBe(true);
    expect(intoView).not.toHaveBeenCalled();
  });
});
