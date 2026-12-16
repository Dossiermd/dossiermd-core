import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Recap, RECAP_EMPTY } from "./Recap";

afterEach(cleanup);

describe("Recap", () => {
  it("says so in one sentence when nothing was saved", () => {
    render(
      <MemoryRouter>
        <Recap items={[]} onOpen={() => {}} />
      </MemoryRouter>,
    );
    expect(RECAP_EMPTY).toBe("Nothing was saved this time. You can add anything later from the menu.");
    expect(screen.getByText(RECAP_EMPTY)).toBeTruthy();
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("lists saved items by group, each with an Open link", () => {
    const onOpen = vi.fn();
    render(
      <MemoryRouter>
        <Recap
          onOpen={onOpen}
          items={[
            { kind: "document", id: "d1", label: "Sleep test", href: "/documents/d1" },
            { kind: "person", id: "m1", label: "Jamie", href: "/people/m1" },
          ]}
        />
      </MemoryRouter>,
    );
    const people = within(screen.getByRole("region", { name: "People" }));
    const open = people.getByRole("link", { name: "Open Jamie" });
    expect(open.getAttribute("href")).toBe("/people/m1");
    expect(
      within(screen.getByRole("region", { name: "Documents" }))
        .getByRole("link", { name: "Open Sleep test" })
        .getAttribute("href"),
    ).toBe("/documents/d1");
    fireEvent.click(open);
    expect(onOpen).toHaveBeenCalledTimes(1);
  });
});
