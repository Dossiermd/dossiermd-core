import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { type ReactNode } from "react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { demoMe, demoMembers, demoUnit, demoSupplements, demoFeatureFlags } from "../../.storybook/withApp";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { AppShell } from "./AppShell";
import { PageHeader } from "./PageHeader";
import { SupplementsPage } from "@/pages/SupplementsPage";
import { CyclePage } from "@/pages/CyclePage";
import { HelpCenter } from "@/pages/HelpCenter";
import { TodayDoses } from "./home/TodayDoses";
import { Dialog, DialogContent, DialogTitle, DialogTrigger } from "./ui/dialog";
import postcss from "postcss";
import tailwindcss from "tailwindcss";

const state = vi.hoisted(() => ({ members: vi.fn(), cycle: vi.fn(), catalog: vi.fn(), create: vi.fn(), supplement: vi.fn(), dose: vi.fn(), regimens: vi.fn(), selectMember: vi.fn(), setPageNavigator: vi.fn(), epoch: 1 }));
vi.mock("@/lib/api", async original => ({
  ...await original<typeof import("@/lib/api")>(),
  sessionEpoch: () => state.epoch,
  api: new Proxy({}, { get: (_target, key) => {
    if (key === "createMeasurement") return state.create;
    if (key === "addSupplement") return state.supplement;
    if (key === "logSupplement") return state.dose;
    if (key === "listSupplements") return state.regimens;
    if (key === "listMembers") return state.members;
    if (key === "listCycle") return state.cycle;
    if (key === "createCustomSupplement") return state.catalog;
    if (key === "unitUsage") return async () => ({ member_limit: 10, user_limit: 10 });
    if (key === "inboxCounts") return async () => ({ ready: 0, held: 0, failed: 0 });
    if (key === "featureFlags") return async () => demoFeatureFlags;
    return async () => [];
  } }),
}));
vi.mock("@/providers/ThemeProvider", () => ({ useTheme: () => ({ theme: "light", setTheme: vi.fn() }) }));
vi.mock("@/providers/ActiveMemberProvider", () => ({
  useActiveMember: () => ({ members: demoMembers, activeMemberId: "mem_self", selectMember: state.selectMember, setPageNavigator: state.setPageNavigator }),
}));
vi.mock("@/components/DisclaimerGate", () => ({ DisclaimerGate: () => null }));
vi.mock("@/components/OfflineBanner", () => ({ OfflineBanner: () => null }));
vi.mock("@/components/GettingStartedWizard", () => ({ OnboardingProvider: ({ children }: { children: ReactNode }) => children }));
vi.mock("@/components/NotificationsBell", () => ({ NotificationsBell: () => null }));
vi.mock("@/components/VoiceAssistantDialog", () => ({ VoiceAssistantDialog: () => null }));
// A stand-in registry, so this reads the same in both editions.
vi.mock("#extension/web", async () => {
  const { eeWeb } = await import("@/ee-stub/index");
  return { eeWeb: { ...eeWeb, FeedbackDialog: () => null } };
});
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

function setup(initial = "/") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  qc.setQueryData(["feature-flags", demoMe.id, state.epoch, demoUnit.id], demoFeatureFlags);
  return render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={[initial]}>
    <AuthContext.Provider value={{ user: demoMe, logout: vi.fn() } as never}>
      <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: vi.fn() }}>
        <FeatureFlagProvider>
        {["/help", "/help/welcome", "/help/missing-article"].map(path => <Link key={path} to={path}>{path}</Link>)}
        <Routes><Route element={<AppShell />}>
          <Route path="/" element={<><PageHeader title="Home" /><Link to="/people">Other route</Link>
            <Link to="/medications/mem_self?do=add-supplement">Deep add</Link>
          </>} />
          <Route path="/people" element={<><PageHeader title="People" /><Dialog>
            <DialogTrigger>Ordinary editor</DialogTrigger>
            <DialogContent><DialogTitle>Ordinary editor</DialogTitle></DialogContent>
          </Dialog></>} />
          <Route path="/cycle/:memberId" element={<><CyclePage /><Link to="?filter=recent">Cycle filter</Link><Dialog>
            <DialogTrigger>Auxiliary editor</DialogTrigger>
            <DialogContent><DialogTitle>Auxiliary editor</DialogTitle></DialogContent>
          </Dialog></>} />
          <Route path="/medications/:memberId" element={<SupplementsPage kind="medication" />} />
          <Route path="/supplements/:memberId" element={<SupplementsPage />} />
          <Route path="/home-doses" element={<><PageHeader title="Home" /><TodayDoses
            familyId={demoUnit.id} member={demoMembers[0]} members={demoMembers}
            items={[demoSupplements[0]]} canEdit failed={false} onRetry={() => {}}
          /></>} />
        </Route>
          <Route path="/help" element={<HelpCenter />} />
          <Route path="/help/:slug" element={<HelpCenter />} />
        </Routes>
        </FeatureFlagProvider>
      </UnitContext.Provider>
    </AuthContext.Provider>
  </MemoryRouter></QueryClientProvider>);
}
const user = () => userEvent.setup();
const frames = async () => {
  for (let i = 0; i < 4; i++) await act(async () => { await new Promise(requestAnimationFrame); });
};
async function launch(source: "Quick add" | "Search or jump to" | "Control+k", action: string) {
  const u = user();
  const launcher = screen.getByRole("button", { name: source === "Control+k" ? "Search or jump to" : source });
  if (source === "Control+k") await u.keyboard("{Control>}k{/Control}");
  else await u.click(launcher);
  await u.click(await screen.findByRole(source === "Quick add" ? "menuitem" : "button", { name: action }));
  return launcher;
}

beforeEach(() => {
  localStorage.clear(); state.epoch = 1;
  state.members.mockReset().mockResolvedValue(demoMembers);
  state.cycle.mockReset().mockResolvedValue([]);
  state.catalog.mockReset().mockResolvedValue({ id: "catalog" });
  state.create.mockReset().mockResolvedValue({ id: "reading" });
  state.supplement.mockReset().mockResolvedValue({ id: "supplement" });
  state.dose.mockReset().mockResolvedValue({ id: "dose" });
  state.regimens.mockReset().mockResolvedValue([]);
});

it.each(["/help", "/help/welcome", "/help/missing-article"])("signed-in %s registers its only h1", async path => {
  setup(path === "/help" ? "/help/welcome" : "/help");
  await user().click(screen.getByRole("link", { name: path }));
  // The articles load when the help center is first opened.
  await waitFor(() => {
    const headings = screen.getAllByRole("heading", { level: 1 });
    expect(headings).toHaveLength(1);
    expect(headings[0].textContent).not.toBe("Health record");
    expect(document.activeElement).toBe(headings[0]);
  }, { timeout: 5000 });
});

it("the compact Search target declares a 44 px floor and cannot flex-shrink", async () => {
  setup();
  const search = screen.getByRole("button", { name: "Search or jump to" });
  const css = await postcss([tailwindcss({ content: [{ raw: search.outerHTML, extension: "html" }], corePlugins: { preflight: false } })])
    .process("@tailwind utilities;", { from: undefined });
  const stylesheet = document.createElement("style"); stylesheet.textContent = css.css;
  document.head.append(stylesheet);
  try {
    const style = getComputedStyle(search);
    expect(Number.parseFloat(style.minWidth)).toBeGreaterThanOrEqual(44);
    expect(Number.parseFloat(style.minHeight)).toBeGreaterThanOrEqual(44);
    expect(style.flexShrink).toBe("0");
  } finally { stylesheet.remove(); }
});

for (const source of ["Quick add", "Search or jump to", "Control+k"] as const) {
  for (const close of ["Escape", "Close", "Cancel", "Save"] as const) {
    it(`${source} reading ${close} returns to the persistent launcher once`, async () => {
      setup();
      const launcher = await launch(source, "Log a reading");
      const dialog = await screen.findByRole("dialog", { name: "Record a measurement" });
      const returned = vi.fn(); launcher.addEventListener("focus", returned);
      await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
      if (close === "Save") fireEvent.change(within(dialog).getByLabelText("Value"), { target: { value: "83.2" } });
      if (close === "Escape") await user().keyboard("{Escape}");
      else await user().click(within(dialog).getByRole("button", { name: close }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      await waitFor(() => expect(document.activeElement).toBe(launcher));
      expect(returned).toHaveBeenCalledTimes(1);
      expect(state.create).toHaveBeenCalledTimes(close === "Save" ? 1 : 0);
    });
  }
}

it("keeps an unresolved measurement and its focus through Cancel / Keep editing, then restores on Leave", async () => {
  state.create.mockRejectedValueOnce(new Error("lost response"));
  setup(); const launcher = await launch("Quick add", "Log a reading");
  const dialog = await screen.findByRole("dialog", { name: "Record a measurement" });
  fireEvent.change(within(dialog).getByLabelText("Value"), { target: { value: "83.2" } });
  await user().click(within(dialog).getByRole("button", { name: "Save" }));
  await within(dialog).findByRole("button", { name: "Retry" });
  const returned = vi.fn(); launcher.addEventListener("focus", returned);
  await user().click(within(dialog).getByRole("button", { name: "Cancel" }));
  await user().click(await screen.findByRole("button", { name: "Keep editing" }));
  await waitFor(() => expect(document.activeElement).toBe(within(dialog).getByRole("button", { name: "Cancel" })));
  expect(within(dialog).getByLabelText("Value")).toHaveProperty("value", "83.2");
  expect(returned).not.toHaveBeenCalled(); expect(state.create).toHaveBeenCalledTimes(1);
  await user().click(within(dialog).getByRole("button", { name: "Cancel" }));
  await user().click(await screen.findByRole("button", { name: "Leave form" }));
  await waitFor(() => expect(document.activeElement).toBe(launcher));
  expect(returned).toHaveBeenCalledTimes(1); expect(state.create).toHaveBeenCalledTimes(1);
});

it("keeps an unresolved dose and its focus through Close / Keep editing, then restores on Leave", async () => {
  state.regimens.mockResolvedValue([demoSupplements[0]]);
  state.dose.mockRejectedValueOnce(new Error("lost response"));
  setup(); const launcher = await launch("Quick add", "Log a dose");
  const dialog = await screen.findByRole("dialog", { name: "Log a dose" });
  await user().click((await within(dialog).findAllByRole("radio"))[0]);
  await user().click(within(dialog).getByRole("button", { name: "Log dose" }));
  await within(dialog).findByRole("button", { name: "Retry" });
  const returned = vi.fn(); launcher.addEventListener("focus", returned);
  const close = within(dialog).getByRole("button", { name: "Close" });
  await user().click(close);
  await user().click(await screen.findByRole("button", { name: "Keep editing" }));
  await waitFor(() => expect(document.activeElement).toBe(close));
  expect(returned).not.toHaveBeenCalled();
  await user().click(close);
  await user().click(await screen.findByRole("button", { name: "Leave form" }));
  await waitFor(() => expect(document.activeElement).toBe(launcher));
  expect(returned).toHaveBeenCalledTimes(1); expect(state.dose).toHaveBeenCalledTimes(1);
});

it("keeps an unresolved medication opened from Log a dose, then restores the launcher on Leave", async () => {
  state.supplement.mockRejectedValueOnce(new Error("lost response"));
  setup(); const launcher = await launch("Quick add", "Log a dose");
  const dose = await screen.findByRole("dialog", { name: "Log a dose" });
  await user().click(await within(dose).findByRole("button", { name: "Add a new medication" }));
  const editor = await screen.findByRole("dialog", { name: "Add medication" });
  await user().click(within(editor).getByRole("tab", { name: "Custom" }));
  await user().type(within(editor).getByLabelText("Name"), "Example");
  await user().click(within(editor).getByRole("checkbox", { name: "Dose not known" }));
  await user().click(within(editor).getByRole("button", { name: "Add medication" }));
  await within(editor).findByRole("button", { name: "Retry" });
  const returned = vi.fn(); launcher.addEventListener("focus", returned);
  await user().keyboard("{Escape}");
  await user().click(await screen.findByRole("button", { name: "Keep editing" }));
  await waitFor(() => expect(editor.contains(document.activeElement)).toBe(true));
  expect(within(editor).getByLabelText("Name")).toHaveProperty("value", "Example");
  expect(returned).not.toHaveBeenCalled();
  await user().keyboard("{Escape}");
  await user().click(await screen.findByRole("button", { name: "Leave form" }));
  await waitFor(() => expect(document.activeElement).toBe(launcher));
  expect(returned).toHaveBeenCalledTimes(1); expect(state.supplement).toHaveBeenCalledTimes(1);
});

for (const source of ["Quick add", "Search or jump to"] as const) {
  for (const kind of ["medication", "supplement"] as const) {
    it(`${source} dose → ${kind} keeps focus in the chain and returns only on final Escape`, async () => {
      setup(); const launcher = await launch(source, "Log a dose");
      const dose = await screen.findByRole("dialog", { name: "Log a dose" });
      const returned = vi.fn(); launcher.addEventListener("focus", returned);
      await user().click(await within(dose).findByRole("button", { name: `Add a new ${kind}` }));
      const editor = await screen.findByRole("dialog", { name: `Add ${kind}` });
      await waitFor(() => expect(editor.contains(document.activeElement)).toBe(true));
      expect(returned).not.toHaveBeenCalled();
      await user().keyboard("{Escape}");
      await waitFor(() => expect(document.activeElement).toBe(launcher));
      expect(returned).toHaveBeenCalledTimes(1);
      expect(state.supplement).not.toHaveBeenCalled(); expect(state.dose).not.toHaveBeenCalled();
      // A subsequent ordinary dialog must not inherit the retired quick-add/search launcher.
      const ordinary = screen.getByRole("button", { name: `Add ${kind}` });
      await user().click(ordinary); await user().keyboard("{Escape}");
      await waitFor(() => expect(document.activeElement).toBe(ordinary));
      expect(returned).toHaveBeenCalledTimes(1);
    });
  }
}

it("palette navigation focuses the destination heading after teardown", async () => {
  setup();
  await launch("Search or jump to", "People");
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "People" })));
});

it("a removed quick-add launcher falls back to the route heading", async () => {
  setup(); const launcher = await launch("Quick add", "Log a reading");
  launcher.remove();
  await user().keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Home" })));
});

it.each(["removed", "hidden"] as const)("a %s launcher in a routed dose chain falls back to the destination h1", async missing => {
  setup(); const launcher = await launch("Quick add", "Log a dose");
  const dose = await screen.findByRole("dialog", { name: "Log a dose" });
  const focusEvents: string[] = [];
  const track = (event: FocusEvent) => { if ((event.target as HTMLElement).tagName === "H1") focusEvents.push((event.target as HTMLElement).textContent ?? ""); };
  document.addEventListener("focusin", track);
  await user().click(await within(dose).findByRole("button", { name: "Add a new medication" }));
  const editor = await screen.findByRole("dialog", { name: "Add medication" });
  await waitFor(() => expect(editor.contains(document.activeElement)).toBe(true));
  expect(focusEvents).toEqual([]);
  const parent = launcher.parentElement!;
  if (missing === "removed") launcher.remove(); else launcher.hidden = true;
  await user().keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Medications" })));
  expect(focusEvents).toEqual(["Medications"]);
  document.removeEventListener("focusin", track);
  launcher.hidden = false; if (missing === "removed") parent.append(launcher);
});

it.each(["Quick add", "Search or jump to"] as const)("ordinary %s dismissal still restores its own trigger", async source => {
  setup(); const launcher = screen.getByRole("button", { name: source });
  await user().click(launcher); await user().keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement).toBe(launcher));
  expect(state.create).not.toHaveBeenCalled();
});

it("a direct medication route action restores Quick add after final Close", async () => {
  setup(); const launcher = await launch("Quick add", "Add a medication");
  const editor = await screen.findByRole("dialog", { name: "Add medication" });
  await user().click(within(editor).getByRole("button", { name: "Close" }));
  await waitFor(() => expect(document.activeElement).toBe(launcher));
});

it.each(["failed", "pending"] as const)("a cycle launch with a %s read focuses Cycle and releases later navigation", async read => {
  if (read === "failed") state.cycle.mockRejectedValue(new Error("cycle read unavailable"));
  else state.cycle.mockImplementation(() => new Promise(() => {}));
  setup();
  await launch("Quick add", "Log a cycle day");
  await screen.findByRole("heading", { name: "Cycle", level: 1 });
  if (read === "failed") await screen.findByText("Couldn't load your cycle");
  expect(screen.queryByRole("dialog")).toBeNull();
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Cycle", level: 1 })));
  await user().click(screen.getByRole("link", { name: "Home" }));
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Home", level: 1 })));
  await user().click(screen.getByRole("link", { name: "Other route" }));
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "People", level: 1 })));
  // Cancellation also retires the launch ref, so an unrelated dialog keeps its own trigger.
  const ordinary = screen.getByRole("button", { name: "Ordinary editor" });
  await user().click(ordinary);
  await screen.findByRole("dialog", { name: "Ordinary editor" });
  await user().keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement).toBe(ordinary));
  expect(state.create).not.toHaveBeenCalled(); expect(state.supplement).not.toHaveBeenCalled();
  expect(state.dose).not.toHaveBeenCalled();
});

it("Quick add retains the launcher while a delayed Cycle editor loads", async () => {
  let resolve!: (value: []) => void;
  state.cycle.mockImplementation(() => new Promise<[]>(done => { resolve = done; }));
  setup();
  const launcher = await launch("Quick add", "Log a cycle day");
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Cycle", level: 1 })));
  await act(async () => resolve([]));
  const editor = await screen.findByRole("dialog", { name: /^Log / });
  await waitFor(() => expect(editor.contains(document.activeElement)).toBe(true));
  await user().keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement).toBe(launcher));
  expect(state.create).not.toHaveBeenCalled(); expect(state.dose).not.toHaveBeenCalled();
});

it.each(["failed", "pending"] as const)("a same-path Cycle launch with a %s read focuses the visible h1", async read => {
  if (read === "failed") state.cycle.mockRejectedValue(new Error("cycle read unavailable"));
  else state.cycle.mockImplementation(() => new Promise(() => {}));
  setup("/cycle/mem_self");
  await launch("Quick add", "Log a cycle day");
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Cycle", level: 1 })));
  expect(screen.queryByRole("dialog")).toBeNull();
});

it.each(["Search or jump to", "Auxiliary editor"])("%s cannot inherit or retire a delayed Cycle launch", async name => {
  let resolve!: (value: []) => void;
  state.cycle.mockImplementation(() => new Promise<[]>(done => { resolve = done; }));
  setup();
  const launcher = await launch("Quick add", "Log a cycle day");
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Cycle", level: 1 })));
  const ordinary = screen.getByRole("button", { name });
  await user().click(ordinary);
  await screen.findByRole("dialog", { name });
  await user().keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement).toBe(ordinary));
  await act(async () => resolve([]));
  const editor = await screen.findByRole("dialog", { name: /^Log / });
  await waitFor(() => expect(editor.contains(document.activeElement)).toBe(true));
  await user().keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement).toBe(launcher));
});

it.each(["failed", "pending"] as const)("a released Cycle launch with a %s read does not refocus the heading for later query changes", async read => {
  if (read === "failed") state.cycle.mockRejectedValue(new Error("cycle read unavailable"));
  else state.cycle.mockImplementation(() => new Promise(() => {}));
  setup();
  await launch("Quick add", "Log a cycle day");
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Cycle", level: 1 })));
  const filter = screen.getByRole("link", { name: "Cycle filter" });
  await user().click(filter);
  await frames();
  expect(document.activeElement).toBe(filter);
});

it("an ordinary deep-link editor consumes route focus before a later palette dismissal", async () => {
  setup();
  await user().click(screen.getByRole("link", { name: "Deep add" }));
  await screen.findByRole("dialog", { name: "Add medication" });
  await frames();
  await user().keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: "Add medication" })));
  const launcher = screen.getByRole("button", { name: "Search or jump to" });
  await user().click(launcher);
  await screen.findByRole("dialog", { name: "Search or jump to" });
  await user().keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  await frames();
  expect(document.activeElement).toBe(launcher);
});

it.each(["medication", "supplement"] as const)("Home's dose → %s owns the handoff after its launcher unmounts", async kind => {
  setup("/home-doses");
  const launcher = screen.getByRole("button", { name: "Log a dose" });
  await user().click(launcher);
  const dose = await screen.findByRole("dialog", { name: "Log a dose" });
  await user().click(await within(dose).findByRole("button", { name: `Add a new ${kind}` }));
  const editor = await screen.findByRole("dialog", { name: `Add ${kind}` });
  await waitFor(() => expect(editor.contains(document.activeElement)).toBe(true));
  expect(launcher.isConnected).toBe(false);
  await user().keyboard("{Escape}");
  const heading = screen.getByRole("heading", { name: kind === "medication" ? "Medications" : "Supplements", level: 1 });
  await waitFor(() => expect(document.activeElement).toBe(heading));
  const ordinary = screen.getByRole("button", { name: `Add ${kind}` });
  await user().click(ordinary); await user().keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement).toBe(ordinary));
  expect(state.dose).not.toHaveBeenCalled(); expect(state.supplement).not.toHaveBeenCalled();
});

for (const source of ["Quick add", "Search or jump to"] as const) {
  for (const kind of ["medication", "supplement"] as const) {
    it(`${source} dose → ${kind} returns once after exactly one canonical create`, async () => {
      setup(); const launcher = await launch(source, "Log a dose");
      const returned = vi.fn(); launcher.addEventListener("focus", returned);
      const dose = await screen.findByRole("dialog", { name: "Log a dose" });
      await user().click(await within(dose).findByRole("button", { name: `Add a new ${kind}` }));
      const editor = await screen.findByRole("dialog", { name: `Add ${kind}` });
      expect(returned).not.toHaveBeenCalled();
      await user().click(within(editor).getByRole("tab", { name: "Custom" }));
      fireEvent.change(within(editor).getByLabelText("Name", { exact: true }), { target: { value: `Fictional ${kind}` } });
      fireEvent.click(within(editor).getByRole("checkbox", { name: "Dose not known" }));
      await user().click(within(editor).getByRole("button", { name: `Add ${kind}` }));
      await waitFor(() => expect(document.activeElement).toBe(launcher));
      expect(returned).toHaveBeenCalledTimes(1);
      expect(state.supplement).toHaveBeenCalledTimes(1);
      expect(state.catalog).not.toHaveBeenCalled(); expect(state.dose).not.toHaveBeenCalled();
    });
  }
  for (const unavailable of ["empty", "failed"] as const) {
    for (const action of source === "Quick add" ? ["Log a reading", "Log a dose", "Log sleep", "Log intimacy"] : ["Log a reading", "Log a dose"]) {
      it(`${source} ${action} with ${unavailable} members restores focus and releases route ownership`, async () => {
        if (unavailable === "empty") state.members.mockResolvedValue([]);
        else state.members.mockRejectedValue(new Error("member read unavailable"));
        setup(); const launcher = await launch(source, action);
        await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
        await waitFor(() => expect(document.activeElement).toBe(launcher));
        await user().click(screen.getByRole("link", { name: "Other route" }));
        await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "People" })));
        expect(state.create).not.toHaveBeenCalled(); expect(state.supplement).not.toHaveBeenCalled();
        expect(state.dose).not.toHaveBeenCalled(); expect(state.catalog).not.toHaveBeenCalled();
      });
    }
  }
}
