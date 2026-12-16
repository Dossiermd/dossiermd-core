/**
 * Where focus goes in the real shell: the persistent launchers, the drawer,
 * route headings and the declared fallbacks — the same contract as web's shell, over the
 * fixture archive. jsdom proves the order of focus targets; real geometry, scrollbars and the
 * `file://` origin are proved by `e2e/viewer.spec.ts`.
 */
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { viewerRoutes } from "~/App";
import { MemberScopeProvider } from "~/data/scope";
import type { SectionDef } from "~/registry";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { FIXTURES } from "~/test/fixtures";
import { RevealProvider } from "./reveal";
import { UnitSystemProvider } from "./units";

function renderShell(entry = "/", sections?: SectionDef[]) {
  const router = createMemoryRouter(viewerRoutes(sections), { initialEntries: [entry] });
  render(
    <UnitSystemProvider value="metric">
      <RevealProvider>
        <MemberScopeProvider>
          <RouterProvider router={router} />
        </MemberScopeProvider>
      </RevealProvider>
    </UnitSystemProvider>,
  );
  return router;
}

/** Radix returns focus one task after the dialog unmounts; route focus waits one frame more. */
const settle = () =>
  act(() => new Promise<void>((resolve) => setTimeout(() => requestAnimationFrame(() => resolve()), 0)));

const overviewHeading = () => screen.getByRole("heading", { level: 1, name: "Rivera" });
const searchButton = () => screen.getByRole("button", { name: "Search this archive" });

beforeEach(() => { resetArchive(); localStorage.clear(); deliverFixtureArchive(); });
afterEach(() => { cleanup(); resetArchive(); vi.unstubAllGlobals(); });

describe("archive search focus", () => {
  it.each([
    ["Ctrl/⌘-K", () => fireEvent.keyDown(window, { key: "k", ctrlKey: true })],
    ["/", () => fireEvent.keyDown(window, { key: "/" })],
  ])("a %s-opened search returns its dismissal to the persistent Search button", async (_, open) => {
    renderShell();
    // Opened from the keyboard with focus somewhere unrelated: the opener is not the launcher.
    expect(document.activeElement).toBe(document.body);
    open();
    const field = await screen.findByRole("combobox", { name: "Search this archive" });
    fireEvent.keyDown(field, { key: "Escape" });
    await settle();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(searchButton());
  });

  it.each([
    ["hidden", (node: HTMLElement) => { node.hidden = true; }],
    ["detached", (node: HTMLElement) => { node.remove(); }],
  ])("a %s launcher falls back to the Overview heading once, never the body", async (_, lose) => {
    renderShell();
    const launcher = searchButton();
    // Before opening: the modal hides the page from the accessibility tree.
    const heading = overviewHeading();
    launcher.focus();
    fireEvent.click(launcher);
    const field = await screen.findByRole("combobox", { name: "Search this archive" });
    const focusEvents = vi.fn();
    heading.addEventListener("focus", focusEvents);
    lose(launcher);
    fireEvent.keyDown(field, { key: "Escape" });
    await settle();
    expect(document.activeElement).toBe(heading);
    expect(document.activeElement).not.toBe(document.body);
    expect(focusEvents).toHaveBeenCalledTimes(1);
  });
});

describe("route focus in the shell", () => {
  it("a navigation focuses the destination heading, and Back the Overview's", async () => {
    const router = renderShell();
    expect(document.activeElement).not.toBe(overviewHeading()); // nothing is stolen at boot
    const nav = screen.getAllByRole("navigation", { name: "Primary" })[0];
    fireEvent.click(within(nav).getByRole("link", { name: "Journal" }));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: "Journal" })));
    await act(() => router.navigate(-1));
    await waitFor(() => expect(document.activeElement).toBe(overviewHeading()));
    // The page wears its own heading, so the shell's fallback is not rendered beside it.
    expect(screen.queryByRole("heading", { name: "Archive" })).toBeNull();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("a route with no heading of its own is declared by the shell's Archive fallback", async () => {
    const sections: SectionDef[] = [
      { id: "plain", path: "/", label: "Plain", datasets: [], element: () => <a href="#/bare">Bare page</a> },
      { id: "bare", path: "/bare", label: "Bare", datasets: [], element: () => <p>No heading here</p> },
    ];
    const router = renderShell("/", sections);
    const fallback = screen.getByRole("heading", { level: 1, name: "Archive" });
    await act(() => router.navigate("/bare"));
    await waitFor(() => expect(document.activeElement).toBe(fallback));
  });

  it("an exact card the destination focuses itself keeps focus over the heading", async () => {
    const explanation = FIXTURES.record_explanations[0];
    const source = explanation.result.sources.find((s) => s.source.kind === "record")!;
    renderShell(`/record-explanations?id=${explanation.id}`);
    fireEvent.click(screen.getByRole("link", { name: `Open archived original: ${source.title}` }));
    const card = await waitFor(() => {
      const node = document.getElementById(`record-${source.source.id}`);
      expect(node).toBe(document.activeElement);
      return node!;
    });
    await settle();
    await settle();
    expect(document.activeElement).toBe(card);
  });
});

describe("the navigation drawer", () => {
  it("is a titled dialog: Escape returns to Open menu, a link focuses the destination heading", async () => {
    renderShell();
    const menu = screen.getByRole("button", { name: "Open menu" });
    menu.focus();
    fireEvent.click(menu);
    const drawer = await screen.findByRole("dialog", { name: "Navigation" });
    expect(within(drawer).getByRole("navigation", { name: "Primary" })).toBeTruthy();
    expect(within(drawer).getByRole("button", { name: "Close menu" })).toBeTruthy();
    fireEvent.keyDown(drawer, { key: "Escape" });
    await settle();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(menu);

    fireEvent.click(menu);
    const again = await screen.findByRole("dialog", { name: "Navigation" });
    fireEvent.click(within(again).getByRole("link", { name: "Journal" }));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: "Journal" })));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  // A drawer link to the page already showing changes no route, so it is a plain dismissal.
  it.each([
    ["the brand link on the overview", "/", (drawer: HTMLElement) => within(drawer).getByRole("link", { name: "Rivera archive home" })],
    ["the current page's row", "/journal", (drawer: HTMLElement) => within(drawer).getByRole("link", { name: "Journal" })],
  ])("%s returns focus to Open menu, not the page heading", async (_, entry, pick) => {
    renderShell(entry);
    const menu = screen.getByRole("button", { name: "Open menu" });
    menu.focus();
    fireEvent.click(menu);
    const drawer = await screen.findByRole("dialog", { name: "Navigation" });
    fireEvent.click(pick(drawer));
    await settle();
    await settle();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(menu);
  });

  it("crossing to the sidebar breakpoint closes the drawer onto the active sidebar row", async () => {
    let desktop = false;
    const listeners = new Set<() => void>();
    vi.stubGlobal("matchMedia", (query: string) => ({
      get matches() { return query === "(min-width:768px)" ? desktop : false; },
      media: query,
      addEventListener: (_: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
    }));
    renderShell("/journal");
    fireEvent.click(screen.getByRole("button", { name: "Open menu" }));
    await screen.findByRole("dialog", { name: "Navigation" });
    act(() => { desktop = true; listeners.forEach((listener) => listener()); });
    await settle();
    expect(screen.queryByRole("dialog")).toBeNull();
    const active = document.activeElement as HTMLElement;
    expect(active.getAttribute("aria-current")).toBe("page");
    expect(active.textContent).toContain("Journal");
    expect(active.closest("aside")).not.toBeNull();
  });

  // The other direction of the same fixup: a closed drawer's Open menu becomes display:none and
  // Chrome may drop its focus before the media query reports the change; the crossing must still
  // land on the active sidebar row, never the body (flaky in web's e2e drawer test).
  it("crossing to the sidebar breakpoint with Open menu already blurred lands on the active sidebar row", async () => {
    let desktop = false;
    const listeners = new Set<() => void>();
    vi.stubGlobal("matchMedia", (query: string) => ({
      get matches() { return query === "(min-width:768px)" ? desktop : false; },
      media: query,
      addEventListener: (_: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
    }));
    renderShell("/journal");
    const menu = screen.getByRole("button", { name: "Open menu" });
    menu.focus();
    fireEvent.click(menu);
    const drawer = await screen.findByRole("dialog", { name: "Navigation" });
    fireEvent.keyDown(drawer, { key: "Escape" });
    await settle();
    expect(document.activeElement).toBe(menu);
    menu.blur(); // the browser's focus fixup, ahead of the media query event
    expect(document.activeElement).toBe(document.body);
    act(() => { desktop = true; listeners.forEach((listener) => listener()); });
    const active = document.activeElement as HTMLElement;
    expect(active.getAttribute("aria-current")).toBe("page");
    expect(active.closest("aside")).not.toBeNull();
  });

  // Chrome may blur a row that became display:none before the media query reports the change
  // (seen in the file:// suite); the crossing must still land on Open menu, never the body.
  it("crossing back below the breakpoint moves focus from the hidden sidebar to Open menu", async () => {
    let desktop = true;
    const listeners = new Set<() => void>();
    vi.stubGlobal("matchMedia", (query: string) => ({
      get matches() { return query === "(min-width:768px)" ? desktop : false; },
      media: query,
      addEventListener: (_: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
    }));
    renderShell("/journal");
    const row = document.querySelector<HTMLElement>('aside a[aria-current="page"]')!;
    for (const blurredFirst of [false, true]) {
      row.focus();
      expect(document.activeElement).toBe(row);
      if (blurredFirst) row.blur(); // the browser's focus fixup
      act(() => { desktop = false; listeners.forEach((listener) => listener()); });
      expect(document.activeElement).toBe(screen.getByRole("button", { name: "Open menu" }));
      act(() => { desktop = true; listeners.forEach((listener) => listener()); });
    }
  });
});
