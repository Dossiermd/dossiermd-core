import { act, cleanup, render } from "@testing-library/react";
import { createElement, StrictMode } from "react";
import { MemoryRouter, useLocation, useNavigate, type NavigateFunction } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDoIntent } from "./intent";

const role = vi.hoisted(() => ({ canEdit: true }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: role.canEdit }) }));

// The page under test: consumes `?do=add-supplement` and exposes the router so a test can
// navigate the ALREADY-MOUNTED page, the way quick add does when the page is already open.
let navigate: NavigateFunction;
let location = "";
function Page({ handler }: { handler: () => void }) {
  useDoIntent("add-supplement", handler);
  navigate = useNavigate();
  const loc = useLocation();
  location = `${loc.pathname}${loc.search}`;
  return null;
}

// StrictMode on purpose: its double effect run must still open the dialog only once.
function mount(handler: () => void, entry = "/supplements/m1") {
  render(
    createElement(
      StrictMode,
      null,
      createElement(MemoryRouter, { initialEntries: [entry] }, createElement(Page, { handler })),
    ),
  );
}

afterEach(() => {
  cleanup();
  role.canEdit = true;
});

describe("useDoIntent", () => {
  it("runs the handler once on a page opened with the intent, and clears it", () => {
    const handler = vi.fn();
    mount(handler, "/supplements/m1?do=add-supplement");
    expect(handler).toHaveBeenCalledTimes(1);
    expect(location).toBe("/supplements/m1");
  });

  it("runs when the intent arrives on an already-mounted page, once per appearance", () => {
    const handler = vi.fn();
    mount(handler);
    expect(handler).not.toHaveBeenCalled();

    act(() => navigate("?do=add-supplement"));
    expect(handler).toHaveBeenCalledTimes(1);
    expect(location).toBe("/supplements/m1");

    // Quick add pointing at the same page a second time opens it again.
    act(() => navigate("?do=add-supplement"));
    expect(handler).toHaveBeenCalledTimes(2);
    expect(location).toBe("/supplements/m1");
  });

  it("never runs for a read-only viewer, but still clears the intent", () => {
    role.canEdit = false;
    const handler = vi.fn();
    mount(handler);
    act(() => navigate("?do=add-supplement"));
    expect(handler).not.toHaveBeenCalled();
    expect(location).toBe("/supplements/m1");
  });

  it("leaves another page's intent alone", () => {
    const handler = vi.fn();
    mount(handler, "/supplements/m1?do=add-person");
    expect(handler).not.toHaveBeenCalled();
    expect(location).toBe("/supplements/m1?do=add-person");
  });
});
