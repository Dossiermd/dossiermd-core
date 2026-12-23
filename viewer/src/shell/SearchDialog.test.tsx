import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { useRef, useState } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { PageHeader } from "~/components/PageHeader";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { SearchDialog } from "./SearchDialog";
import { ingest } from "~/data/loader";
import { MemberScopeProvider, useMemberScope } from "~/data/scope";
import { FIXTURES, FIXTURE_MANIFEST } from "~/test/fixtures";
import { showMember } from "~/test/render";
import { Medications, Supplements } from "~/sections/Regimen";
import { FlagGate } from "./FlagGate";
import { RevealProvider } from "./reveal";
import { ArchiveRouteFocus } from "./RouteFocus";

function ScopeProbe() {
  const { pathname, search } = useLocation();
  const { memberId, members, setMemberId } = useMemberScope();
  return <><output data-testid="scope">{memberId}</output><output data-testid="route">{pathname + search}</output>
    <button onClick={() => setMemberId(members[0].id)}>Other person</button></>;
}

/** The shell's own wiring: a button opens it, the hotkeys open it, results navigate into main,
 *  and route focus (with main as its region) owns where a navigation's focus lands. */
function Harness({ initialOpen = false }: { initialOpen?: boolean }) {
  const [open, setOpen] = useState(initialOpen);
  const main = useRef<HTMLElement>(null);
  const launcher = useRef<HTMLButtonElement>(null);
  return (
    <MemoryRouter>
      <ArchiveRouteFocus regionRef={main}>
      <RevealProvider><MemberScopeProvider>
      <button ref={launcher} onClick={() => setOpen(true)}>Open search</button>
      <SearchDialog open={open} onOpenChange={setOpen} destinationRef={main} launcherRef={launcher} />
      <ScopeProbe />
      <main ref={main}><Routes>
        <Route path="/" element={<p>overview</p>} />
        <Route path="/history" element={<p>medical history</p>} />
        <Route path="/journal" element={<PageHeader title="Journal" />} />
        <Route path="/medications" element={<FlagGate flag="medications" label="Medications"><Medications /></FlagGate>} />
        <Route path="/supplements" element={<FlagGate flag="supplements" label="Supplements"><Supplements /></FlagGate>} />
      </Routes></main>
      </MemberScopeProvider></RevealProvider>
      </ArchiveRouteFocus>
    </MemoryRouter>
  );
}

/** Radix returns focus one task after the dialog unmounts; let that attempt run. */
const closeFocusSettled = () => act(() => new Promise<void>(resolve => setTimeout(resolve, 0)));

/** Open the dialog the way a reader does: from a focused launcher. */
function openFromLauncher(): HTMLElement {
  const launcher = screen.getByRole("button", { name: "Open search" });
  launcher.focus();
  fireEvent.click(launcher);
  return launcher;
}

beforeEach(() => { resetArchive(); localStorage.clear(); });
afterEach(() => {
  cleanup();
  resetArchive();
  clearUserFormatPreferences();
});

describe("archive search", () => {
  it.each(["medication", "supplement"])("focuses and scrolls to the same %s after switching people and searching again", async (kind) => {
    const target = { ...FIXTURES.supplements[0], id: "repeat-target", member_id: FIXTURES.members[1].id,
      kind, name: "Repeat private item", active: false, exclude_from_processing: true };
    deliverFixtureArchive({}, ["supplements"]);
    ingest(["supplements", 0, { rows: [target] }]);
    showMember(FIXTURES.members[0].id);
    const scrolled: HTMLElement[] = [];
    const originalScroll = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "scrollIntoView");
    Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
      configurable: true, value: function (this: HTMLElement) { scrolled.push(this); },
    });
    try {
      render(<Harness initialOpen />);
      const selectTarget = () => {
        fireEvent.change(screen.getByRole("combobox", { name: "Search this archive" }), { target: { value: target.name } });
        fireEvent.click(screen.getByRole("option"));
      };
      selectTarget();
      const firstCard = document.getElementById(`item-${target.id}`)!;
      await waitFor(() => expect(document.activeElement).toBe(firstCard));
      expect(scrolled).toContain(firstCard);
      fireEvent.click(screen.getByRole("button", { name: "Other person" }));
      expect(document.getElementById(`item-${target.id}`)).toBeNull();
      expect(screen.getByTestId("route").textContent).toBe(`/${kind === "medication" ? "medications" : "supplements"}?item=${target.id}`);
      scrolled.length = 0;
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
      selectTarget();
      const returnedCard = document.getElementById(`item-${target.id}`)!;
      expect(returnedCard).not.toBe(firstCard);
      expect(returnedCard.getAttribute("aria-current")).toBe("true");
      expect(screen.getByTestId("scope").textContent).toBe(target.member_id);
      await waitFor(() => expect(document.activeElement).toBe(returnedCard));
      expect(scrolled).toContain(returnedCard);
    } finally {
      if (originalScroll) Object.defineProperty(HTMLElement.prototype, "scrollIntoView", originalScroll);
      else delete (HTMLElement.prototype as Partial<HTMLElement>).scrollIntoView;
    }
  });
  it.each(["medication", "supplement"])("switches scope and selects exact stopped private %s history, including hidden restore", async (kind) => {
    const flag = kind === "medication" ? "medications" : "supplements";
    const label = kind === "medication" ? "Medication" : "Supplement";
    const context = FIXTURE_MANIFEST.viewer_context!;
    deliverFixtureArchive({ viewer_context: { ...context, hidden_features: [flag] } },
      ["members", "supplements", "supplement_intakes"]);
    ingest(["members", 0, { rows: [
      { ...FIXTURES.members[0], id: "p1", display_name: "Maya", is_self: false },
      { ...FIXTURES.members[1], id: "p2", display_name: "Sam Rivera", is_self: false },
    ] }]);
    ingest(["supplements", 0, { rows: [
      { ...FIXTURES.supplements[0], id: "m1", member_id: "p1", kind, name: "Zinnia private name" },
      { ...FIXTURES.supplements[0], id: "m2", member_id: "p2", kind, name: "Zinnia private name",
        exclude_from_processing: true, active: false },
      { ...FIXTURES.supplements[0], id: "m3", member_id: "p2", kind, name: "Other history" },
    ] }]);
    ingest(["supplement_intakes", 0, { rows: [
      { id: "i2", supplement_id: "m2", member_id: "p2", taken_on: "2026-09-07", taken_at: "2026-09-07T07:00:00Z", source: "manual" },
      { id: "i3", supplement_id: "m3", member_id: "p2", taken_on: "2026-09-06", taken_at: null, source: "manual" },
    ] }]);
    showMember("p1");
    render(<Harness initialOpen />);
    const field = screen.getByRole("combobox", { name: "Search this archive" });
    fireEvent.change(field, { target: { value: "Zinnia private name" } });
    const option = screen.getAllByRole("option").find(row => row.textContent?.includes("Sam Rivera"));
    expect(option?.textContent ?? "").toContain(`${label} · Sam Rivera`);
    fireEvent.click(option!);
    expect(screen.getByTestId("scope").textContent).toBe("p2");
    expect(screen.getByTestId("route").textContent).toBe(`/${flag}?item=m2`);
    const gate = screen.getByRole("heading", { name: `${flag === "medications" ? "Medications" : "Supplements"} was hidden` });
    await closeFocusSettled();
    // The hidden destination's own heading takes the navigation's focus until it is revealed.
    expect(document.activeElement).toBe(gate);
    expect(document.getElementById("item-m2")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show it anyway" }));
    const card = document.getElementById("item-m2")!;
    expect(card.getAttribute("aria-current")).toBe("true");
    await waitFor(() => expect(document.activeElement).toBe(card));
    expect(card.textContent).toContain("Kept private");
    const history = screen.getByTestId("regimen-history-m2");
    expect(history.textContent).toContain("2026");
    expect(history.textContent).not.toContain("Other history");
    fireEvent.click(within(history).getByRole("button", { name: /Inspect/ }));
    const sheet = screen.getByRole("dialog", { name: "Dose history" });
    expect(sheet.textContent).toContain("Sam Rivera");
    expect(sheet.textContent).toContain("Zinnia private name");
    expect(within(sheet).queryByRole("button", { name: /Remove|Log|Skip/ })).toBeNull();
  });
  // Dismissal returns to the launcher; a chosen result is a navigation, so the
  // destination owns focus: the exact item it names, else its route heading.
  it.each(["medication", "supplement"])("keeps an opened %s card focused rather than returning to the launcher", async (kind) => {
    const target = { ...FIXTURES.supplements[0], id: "launched-target", kind, name: "Launched target item" };
    deliverFixtureArchive({}, ["supplements"]);
    ingest(["supplements", 0, { rows: [target] }]);
    render(<Harness />);
    const launcher = openFromLauncher();
    fireEvent.change(screen.getByRole("combobox", { name: "Search this archive" }), { target: { value: target.name } });
    fireEvent.click(screen.getByRole("option"));
    const card = document.getElementById(`item-${target.id}`)!;
    expect(card.getAttribute("aria-current")).toBe("true");
    await closeFocusSettled();
    expect(document.activeElement).toBe(card);
    expect(document.activeElement).not.toBe(launcher);
  });
  it("focuses the destination's route heading after an ordinary result", async () => {
    deliverFixtureArchive();
    render(<Harness />);
    openFromLauncher();
    fireEvent.change(screen.getByRole("combobox", { name: "Search this archive" }), { target: { value: "lakeside loop" } });
    fireEvent.click(within(screen.getByRole("group", { name: "Journal" })).getAllByRole("option")[0]);
    expect(screen.getByTestId("route").textContent).toBe("/journal?date=2026-07-20");
    await closeFocusSettled();
    expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: "Journal" }));
  });
  it("focuses the heading again when a result opens the route already shown", async () => {
    deliverFixtureArchive();
    render(<Harness />);
    for (const visit of [1, 2]) {
      const launcher = openFromLauncher();
      fireEvent.change(screen.getByRole("combobox", { name: "Search this archive" }), { target: { value: "lakeside loop" } });
      fireEvent.click(within(screen.getByRole("group", { name: "Journal" })).getAllByRole("option")[0]);
      expect(screen.getByTestId("route").textContent).toBe("/journal?date=2026-07-20");
      await closeFocusSettled();
      expect(document.activeElement, `visit ${visit}`).toBe(screen.getByRole("heading", { level: 1, name: "Journal" }));
      expect(document.activeElement).not.toBe(launcher);
    }
  });
  it("returns a dismissed search to its launcher", async () => {
    deliverFixtureArchive();
    render(<Harness />);
    const launcher = openFromLauncher();
    fireEvent.keyDown(screen.getByRole("combobox", { name: "Search this archive" }), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    await closeFocusSettled();
    expect(document.activeElement).toBe(launcher);
  });
  it("updates dated result labels in place without resetting the search query", () => {
    deliverFixtureArchive();
    setUserFormatPreferences({ country: "GB", timezone: "UTC" });
    render(<Harness initialOpen />);
    const field = screen.getByRole("combobox", { name: "Search this archive" });
    fireEvent.change(field, { target: { value: "glucose" } });
    expect(screen.getByRole("option").textContent).toContain("20 readings · latest 20/07/2026");
    act(() => setUserFormatPreferences({ country: "US", timezone: "UTC" }));
    expect(field).toHaveProperty("value", "glucose");
    expect(screen.getByRole("option").textContent).toContain("20 readings · latest 07/20/2026");
  });
  it("is a titled dialog with a labelled field", () => {
    deliverFixtureArchive();
    render(<Harness initialOpen />);
    expect(screen.getByRole("dialog", { name: "Search this archive" })).toBeTruthy();
    expect(screen.getByRole("combobox", { name: "Search this archive" })).toBeTruthy();
  });

  it("opens on Ctrl/⌘-K and on /", () => {
    deliverFixtureArchive();
    render(<Harness />);
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    expect(screen.getByRole("dialog")).toBeTruthy();
    cleanup();

    render(<Harness />);
    fireEvent.keyDown(window, { key: "/" });
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("groups matches by kind and opens the one you pick with the keyboard", () => {
    deliverFixtureArchive();
    render(<Harness initialOpen />);
    const field = screen.getByRole("combobox", { name: "Search this archive" });
    fireEvent.change(field, { target: { value: "asthma" } });

    expect(screen.getByRole("group", { name: "Medical history" })).toBeTruthy();
    const options = screen.getAllByRole("option");
    expect(options[0].textContent).toContain("Asthma");
    // The first result is active without pressing anything, so Enter is always meaningful.
    expect(options[0].getAttribute("aria-selected")).toBe("true");
    expect(field.getAttribute("aria-activedescendant")).toBe(options[0].getAttribute("id"));

    fireEvent.keyDown(field, { key: "Enter" });
    expect(screen.getByText("medical history")).toBeTruthy();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("walks the results with the arrow keys", () => {
    deliverFixtureArchive();
    render(<Harness initialOpen />);
    const field = screen.getByRole("combobox", { name: "Search this archive" });
    // A term the fixture family has several of, across kinds.
    fireEvent.change(field, { target: { value: "a" } });
    const options = screen.getAllByRole("option");
    expect(options.length).toBeGreaterThan(1);

    fireEvent.keyDown(field, { key: "ArrowDown" });
    expect(screen.getAllByRole("option")[1].getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(field, { key: "ArrowUp" });
    expect(screen.getAllByRole("option")[0].getAttribute("aria-selected")).toBe("true");
    // Never off the top of the list.
    fireEvent.keyDown(field, { key: "ArrowUp" });
    expect(screen.getAllByRole("option")[0].getAttribute("aria-selected")).toBe("true");
  });

  it("says so when the archive holds nothing matching", () => {
    deliverFixtureArchive();
    render(<Harness initialOpen />);
    fireEvent.change(screen.getByRole("combobox", { name: "Search this archive" }), {
      target: { value: "zzzzz" },
    });
    expect(screen.getByText(/Nothing in this archive matches/)).toBeTruthy();
  });
});
