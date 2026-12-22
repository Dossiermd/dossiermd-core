import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRef, useEffect, useRef, useState } from "react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { PageHeader } from "./PageHeader";
import { ErrorBoundary } from "./ErrorBoundary";
import { RouteFocusScope } from "@/test/RouteFocusScope";
import { RouteFocusFallback, RouteFocusProvider, useRouteFocus, useRouteHeading } from "./RouteFocus";

function Harness() {
  const navigate = useNavigate();
  const [ready, setReady] = useState(false);
  const [revision, setRevision] = useState(0);
  const { requestHeadingFocus, deferHeadingFocus } = useRouteFocus();
  const release = useRef<((discard?: boolean) => void) | null>(null);
  return <>
    <button onClick={() => navigate("/next")}>Next</button>
    <button onClick={() => navigate("/delayed")}>Delayed</button>
    <button onClick={() => navigate("/empty")}>Empty</button>
    <button onClick={() => navigate("?filter=recent")}>Filter</button>
    <button onClick={() => navigate(-1)}>Back</button>
    <button onClick={requestHeadingFocus}>Focus destination</button>
    <button onClick={() => { release.current = deferHeadingFocus(); navigate("/next"); }}>Open routed editor</button>
    <button onClick={() => release.current?.()}>Release navigation</button>
    <button onClick={() => release.current?.(true)}>Final editor close</button>
    <button onClick={() => setReady(true)}>Resolve heading</button>
    <button onClick={() => setRevision(v => v + 1)}>Background refresh</button>
    <input aria-label="Draft" />
    <output>{revision}</output>
    <RouteFocusFallback />
    <Routes>
      <Route path="/" element={<PageHeader title="Home" />} />
      <Route path="/next" element={<PageHeader title="Next page" />} />
      <Route path="/delayed" element={ready ? <PageHeader title="Loaded page" /> : <p>Loading</p>} />
      <Route path="/empty" element={<p>No page heading</p>} />
    </Routes>
  </>;
}
function setup() {
  return render(<MemoryRouter><RouteFocusProvider><Harness /></RouteFocusProvider></MemoryRouter>);
}

describe("route focus", () => {
  // Twin: Android FocusHandoffComposeTest.routeHeadingAcceptsReturnButIsSkippedInBothTabDirections.
  it("accepts programmatic heading focus while skipping it in both Tab directions", async () => {
    render(<MemoryRouter><RouteFocusProvider>
      <button>Before</button><PageHeader title="Current route" /><button>After</button>
    </RouteFocusProvider></MemoryRouter>);
    const before = screen.getByRole("button", { name: "Before" });
    const after = screen.getByRole("button", { name: "After" });
    const heading = screen.getByRole("heading", { name: "Current route" });
    const user = userEvent.setup();
    for (let attempt = 0; attempt < 2; attempt++) {
      before.focus();
      await user.tab();
      expect(document.activeElement).toBe(after);
      await user.tab({ shift: true });
      expect(document.activeElement).toBe(before);
      heading.focus();
      expect(document.activeElement).toBe(heading);
      expect(heading.tabIndex).toBe(-1);
    }
  });
  it("registers the real error boundary heading without a second h1", async () => {
    function CrashedPage(): never { throw new Error("fictional render failure"); }
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      render(<MemoryRouter><RouteFocusScope><ErrorBoundary><CrashedPage /></ErrorBoundary></RouteFocusScope></MemoryRouter>);
      const heading = screen.getByRole("heading", { name: "Something went wrong on this page", level: 1 });
      expect(screen.getAllByRole("heading", { level: 1 })).toEqual([heading]);
      fireEvent.click(screen.getByRole("button", { name: "Focus page heading" }));
      await waitFor(() => expect(document.activeElement).toBe(heading));
    } finally { error.mockRestore(); }
  });
  it("focuses the registered real heading once on pathname navigation and Back", async () => {
    setup();
    expect(document.activeElement).not.toBe(screen.getByRole("heading", { name: "Home" }));
    fireEvent.click(screen.getByText("Next"));
    const heading = screen.getByRole("heading", { name: "Next page" });
    const focused = vi.fn(); heading.addEventListener("focus", focused);
    await waitFor(() => expect(document.activeElement).toBe(heading));
    expect(focused).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("heading", { name: "Health record" })).toBeNull();
    fireEvent.click(screen.getByText("Back"));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Home" })));
  });

  it("reveals the destination heading without smooth scrolling after navigation", async () => {
    setup();
    fireEvent.click(screen.getByText("Next"));
    const heading = screen.getByRole("heading", { name: "Next page" });
    const scroll = vi.spyOn(heading, "scrollIntoView");
    await waitFor(() => expect(document.activeElement).toBe(heading));
    expect(scroll).toHaveBeenCalledExactlyOnceWith({ block: "nearest", behavior: "instant" });
  });

  it("uses the shell fallback without a heading and follows delayed registration", async () => {
    setup();
    fireEvent.click(screen.getByText("Empty"));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Health record" })));
    fireEvent.click(screen.getByText("Delayed"));
    fireEvent.click(screen.getByText("Resolve heading"));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Loaded page" })));
    expect(screen.queryByRole("heading", { name: "Health record" })).toBeNull();
  });

  // A dialog opened while the page was still loading returns focus to the fallback as it closes.
  // The real heading then replaces the fallback, and focus fell to <body>.
  it("follows a delayed heading after a dialog returned focus to the fallback", async () => {
    let focus!: ReturnType<typeof useRouteFocus>;
    function Probe() {
      focus = useRouteFocus();
      const [ready, setReady] = useState(false);
      return <><button onClick={() => setReady(true)}>Load</button><input aria-label="Draft" /><RouteFocusFallback />
        {ready && <PageHeader title="Loaded page" />}</>;
    }
    const closeDialogThenLoad = async (target: () => HTMLElement) => {
      const view = render(<MemoryRouter><RouteFocusProvider><Probe /></RouteFocusProvider></MemoryRouter>);
      const release = focus.deferHeadingFocus();
      act(() => { target().focus(); release(true); focus.discardHeadingFocus(); });
      await act(async () => { await new Promise(requestAnimationFrame); });
      fireEvent.click(screen.getByText("Load"));
      await act(async () => { await new Promise(requestAnimationFrame); });
      await act(async () => { await new Promise(requestAnimationFrame); });
      return view;
    };
    const first = await closeDialogThenLoad(() => screen.getByRole("heading", { name: "Health record" }));
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Loaded page" }));
    first.unmount();
    await closeDialogThenLoad(() => screen.getByRole("textbox"));
    expect(document.activeElement).toBe(screen.getByRole("textbox"));
  });

  it("leaves a focused draft alone on query-only navigation and background updates", async () => {
    setup();
    const draft = screen.getByRole("textbox"); draft.focus();
    fireEvent.click(screen.getByText("Filter"));
    fireEvent.click(screen.getByText("Background refresh"));
    await act(async () => { await new Promise(requestAnimationFrame); });
    expect(document.activeElement).toBe(draft);
  });

  it("defers navigation until a palette releases focus and consumes a routed editor's final return", async () => {
    setup();
    const draft = screen.getByRole("textbox"); draft.focus();
    fireEvent.click(screen.getByText("Open routed editor"));
    await act(async () => { await new Promise(requestAnimationFrame); });
    expect(document.activeElement).toBe(draft);
    fireEvent.click(screen.getByText("Release navigation"));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Next page" })));
    draft.focus();
    fireEvent.click(screen.getByText("Open routed editor"));
    fireEvent.click(screen.getByText("Focus destination"));
    fireEvent.click(screen.getByText("Final editor close"));
    await act(async () => { await new Promise(requestAnimationFrame); });
    expect(document.activeElement).toBe(draft);
  });

  it("old heading cleanup cannot erase a replacement registered before it", async () => {
    let oldRef!: ReturnType<typeof useRouteHeading>;
    let newRef!: ReturnType<typeof useRouteHeading>;
    let request!: () => void;
    function Registrations() {
      oldRef = useRouteHeading(); newRef = useRouteHeading();
      request = useRouteFocus().requestHeadingFocus;
      return <><h1 tabIndex={-1}>Old</h1><h1 tabIndex={-1}>Replacement</h1></>;
    }
    render(<MemoryRouter><RouteFocusProvider><Registrations /></RouteFocusProvider></MemoryRouter>);
    const oldHeading = screen.getByText<HTMLHeadingElement>("Old"); const replacement = screen.getByText<HTMLHeadingElement>("Replacement");
    act(() => { oldRef(oldHeading); newRef(replacement); oldRef(null); request(); });
    await waitFor(() => expect(document.activeElement).toBe(replacement));
  });

  // One fallback component for both shells: web's default label, the viewer's "Archive".
  it.each([[undefined, "Health record"], ["Archive", "Archive"]] as const)("the shell fallback reads %s → %s", (label, name) => {
    render(<MemoryRouter><RouteFocusProvider><RouteFocusFallback {...(label ? { label } : {})} /></RouteFocusProvider></MemoryRouter>);
    const heading = screen.getByRole("heading", { level: 1, name });
    expect(heading.getAttribute("tabindex")).toBe("-1");
  });

  // The offline viewer passes its main landmark (viewer/src/shell/RouteFocus.tsx): a target the
  // destination focused itself since the transition (an exact archive card) wins. Web passes
  // no region, so its heading still takes the navigation.
  it.each([["with", true], ["without", false]] as const)("%s a destination region, decides who owns a self-focused target", async (_, withRegion) => {
    function Exact() {
      const card = useRef<HTMLButtonElement>(null);
      useEffect(() => { card.current?.focus(); }, []);
      return <><PageHeader title="Exact page" /><button ref={card}>Exact card</button></>;
    }
    function Page({ region }: { region: React.RefObject<HTMLElement | null> }) {
      const navigate = useNavigate();
      return <><button onClick={() => navigate("/exact")}>Go</button>
        <main ref={region}><Routes>
          <Route path="/" element={<PageHeader title="Start" />} />
          <Route path="/exact" element={<Exact />} />
        </Routes></main></>;
    }
    const region = createRef<HTMLElement>();
    render(<MemoryRouter><RouteFocusProvider regionRef={withRegion ? region : undefined}><Page region={region} /></RouteFocusProvider></MemoryRouter>);
    fireEvent.click(screen.getByText("Go"));
    const card = screen.getByRole("button", { name: "Exact card" });
    expect(document.activeElement).toBe(card);
    await act(async () => { await new Promise(requestAnimationFrame); });
    await act(async () => { await new Promise(requestAnimationFrame); });
    expect(document.activeElement).toBe(withRegion ? card : screen.getByRole("heading", { name: "Exact page" }));
  });

  // Help renders its own AppShell, so navigating there replaces the shell and its provider. The
  // new provider sees no pathname change, and focus (in the removed DOM) fell to <body>.
  it("focuses the heading when a route replaces the whole shell", async () => {
    const shell = (title: string) => <RouteFocusProvider key={title}><PageHeader title={title} /></RouteFocusProvider>;
    function Go() { const navigate = useNavigate(); return <button onClick={() => navigate("/help")}>Help</button>; }
    render(<MemoryRouter><Go /><Routes>
      <Route path="/" element={shell("Home")} />
      <Route path="/help" element={shell("Help center")} />
    </Routes></MemoryRouter>);
    await userEvent.click(screen.getByRole("button", { name: "Help" }));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Help center" })));
  });

  // A routed editor that opens and closes inside one frame has already released its hold, so only
  // this stops the queued heading focus from taking back the launcher the dialog just restored.
  it("drops a queued heading focus once a dialog has restored its launcher", async () => {
    let focus!: ReturnType<typeof useRouteFocus>;
    function Probe() { focus = useRouteFocus(); return <><button>Launcher</button><PageHeader title="Destination" /></>; }
    render(<MemoryRouter><RouteFocusProvider><Probe /></RouteFocusProvider></MemoryRouter>);
    const launcher = screen.getByRole("button", { name: "Launcher" });
    act(() => { focus.requestHeadingFocus(); focus.discardHeadingFocus(); launcher.focus(); });
    await act(async () => { await new Promise(requestAnimationFrame); });
    await act(async () => { await new Promise(requestAnimationFrame); });
    expect(document.activeElement).toBe(launcher);
  });

  it("leaves focus alone when a shell is replaced at the same pathname", async () => {
    function Swap() {
      const [key, setKey] = useState(0);
      return <><button onClick={() => setKey(k => k + 1)}>Swap</button>
        <RouteFocusProvider key={key}><PageHeader title="Home" /></RouteFocusProvider></>;
    }
    render(<MemoryRouter><Swap /></MemoryRouter>);
    const swap = screen.getByRole("button", { name: "Swap" });
    swap.focus();
    fireEvent.click(swap);
    await act(async () => { await new Promise(requestAnimationFrame); });
    await act(async () => { await new Promise(requestAnimationFrame); });
    expect(document.activeElement).toBe(swap);
  });
});
