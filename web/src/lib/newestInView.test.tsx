import { render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useNewestInView } from "./newestInView";

function Strip({ range }: { range: string }) {
  return <div data-testid="strip" ref={useNewestInView<HTMLDivElement>(range)} />;
}
afterEach(() => vi.restoreAllMocks());

// A long window opened on its oldest day, which looked like nothing had been logged.
it("opens at the newest end, stays where it is scrolled, and returns there for a new range", () => {
  vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockReturnValue(900);
  const view = render(<Strip range="90d" />);
  const strip = view.getByTestId("strip");
  expect(strip.scrollLeft).toBe(900);
  strip.scrollLeft = 100;
  view.rerender(<Strip range="90d" />);
  expect(strip.scrollLeft).toBe(100);
  view.rerender(<Strip range="1y" />);
  expect(strip.scrollLeft).toBe(900);
});
