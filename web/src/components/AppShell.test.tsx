import { FeatureFlagProvider } from "@/lib/featureFlags";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { PageHeader } from "./PageHeader";
import { NAV_GROUPS } from "@/lib/nav";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { NetworkError } from "@/lib/api";
import * as familyKeyChange from "@/lib/familyKeyChange";
import { notePendingFamilyKeys } from "@/lib/vaultCustody";
import { AppShell, CountBadge, NavRow } from "./AppShell";
import { accents, paintedContrast, tokens } from "@/test/themeContrast";

afterEach(cleanup);

describe("CountBadge (a text alternative in both states)", () => {
  it("expanded: a visible number, hidden from screen readers, plus '{n} waiting'", () => {
    render(<CountBadge n={3} collapsed={false} tone="clay" />);
    const sr = screen.getByText("3 waiting");
    expect(sr.className).toContain("sr-only");
    expect(screen.getByText("3").getAttribute("aria-hidden")).toBe("true");
  });

  it("caps the visible number at 99+ but reads the true count", () => {
    render(<CountBadge n={120} collapsed={false} tone="clay" />);
    expect(screen.getByText("99+")).toBeTruthy();
    expect(screen.getByText("120 waiting")).toBeTruthy();
  });

  it("renders nothing at zero", () => {
    const { container } = render(<CountBadge n={0} collapsed={false} tone="clay" />);
    expect(container.textContent).toBe("");
  });
});

describe("Inbox navigation", () => {
  it("collapsed: the link reads the true waiting count", () => {
    const item = NAV_GROUPS.flatMap((g) => g.items).find((i) => i.to === "/inbox")!;
    render(
      <MemoryRouter>
        <NavRow item={item} count={120} collapsed={true} />
      </MemoryRouter>,
    );
    expect(screen.getByRole("link", { name: "Inbox, 120 waiting" }).getAttribute("href")).toBe("/inbox");
    expect(screen.queryByText("99+")).toBeNull();
  });

  it("keeps the normal selected styling and exposes the row to the high-contrast override", () => {
    const item = NAV_GROUPS.flatMap((g) => g.items).find((i) => i.to === "/inbox")!;
    render(
      <MemoryRouter initialEntries={["/inbox"]}>
        <NavRow item={item} count={0} collapsed={false} />
      </MemoryRouter>,
    );
    const link = screen.getByRole("link", { name: "Inbox" });
    expect(link.getAttribute("aria-current")).toBe("page");
    expect(link.classList.contains("nav-row")).toBe(true);
    expect(link.classList.contains("bg-card")).toBe(true);
    expect(link.classList.contains("text-primary")).toBe(true);
    expect(link.classList.contains("dark:bg-primary/20")).toBe(true);
  });
});

const api = vi.hoisted(() => ({
  inboxCounts: vi.fn(),
  featureFlags: vi.fn(),
  listNotifications: vi.fn(),
  listEvents: vi.fn(),
  listSupportTickets: vi.fn(),
  unitUsage: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...await original<typeof import("@/lib/api")>(),
  api,
}));
vi.mock("@/providers/ThemeProvider", () => ({ useTheme: () => ({ theme: "light", setTheme: vi.fn() }) }));
vi.mock("@/providers/ActiveMemberProvider", () => ({
  useActiveMember: () => ({ members: demoMembers, activeMemberId: "mem_self", selectMember: vi.fn() }),
}));
vi.mock("@/components/DisclaimerGate", () => ({ DisclaimerGate: () => null }));
vi.mock("@/components/OfflineBanner", () => ({ OfflineBanner: () => null }));
vi.mock("@/components/WelcomeSetup", () => ({
  WelcomeSetupProvider: ({ children }: { children: ReactNode }) => children,
}));
const quickLoading = vi.hoisted(() => ({ now: false }));
vi.mock("@/components/QuickActions", async (original) => ({
  ...await original<typeof import("@/components/QuickActions")>(),
  QuickActionsProvider: ({ children }: { children: ReactNode }) => children,
  useQuickActions: () => vi.fn(),
  useQuickActionLoading: () => (action: string) => quickLoading.now && action !== "event",
}));
vi.mock("@/components/GlobalSearch", () => ({ GlobalSearch: () => null }));
vi.mock("@/components/NotificationsBell", () => ({ NotificationsBell: () => null }));
vi.mock("@/components/VoiceAssistantDialog", () => ({ VoiceAssistantDialog: () => null }));
// A stand-in registry, so this reads the same in both editions.
vi.mock("#extension/web", async () => {
  const { eeWeb } = await import("@/ee-stub/index");
  return { eeWeb: { ...eeWeb, FeedbackDialog: () => null } };
});

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
  localStorage.clear();
  api.featureFlags.mockResolvedValue({ email_in: true, exercise: true, support: false });
  api.listNotifications.mockResolvedValue([]);
  api.listEvents.mockResolvedValue([]);
  api.unitUsage.mockResolvedValue({});
  api.inboxCounts.mockResolvedValue({ ready: 2, held: 1, failed: 1, processing: 5 });
});

function TestPage() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  return <><PageHeader title={pathname} /><p>synthetic page</p><button onClick={() => navigate(-1)}>Back</button></>;
}

function renderShell(role = demoUnit.role, path: string | string[] = "/", logout = vi.fn()) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={Array.isArray(path) ? path : [path]}>
        <AuthContext.Provider value={{ user: demoMe, logout } as never}>
          <UnitContext.Provider
            value={{ units: [demoUnit], activeUnit: { ...demoUnit, role }, setActiveUnitId: vi.fn() }}
          ><FeatureFlagProvider>
            <AppShell><TestPage /></AppShell>
          </FeatureFlagProvider></UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

it("Quick add shows what needs a person as not ready while the people load", async () => {
  quickLoading.now = true;
  try {
    renderShell();
    await userEvent.setup().click(await screen.findByRole("button", { name: "Quick add" }));
    expect((await screen.findByRole("menuitem", { name: "Log a dose" })).getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByRole("menuitem", { name: "New calendar event" }).getAttribute("aria-disabled")).toBeNull();
    expect(screen.getByText("Loading people…")).toBeTruthy();
  } finally { quickLoading.now = false; }
});

it("offers no adding for a family whose key isn't here", async () => {
  api.featureFlags.mockResolvedValue({ voice: true });
  renderShell();
  expect(await screen.findByRole("button", { name: "Voice quick-entry" })).toBeTruthy();
  try {
    act(() => notePendingFamilyKeys({ pending_family_keys: [{ family_id: demoUnit.id, key_epoch: 1, code: "awaiting_family_key" }] }));
    expect(screen.queryByRole("button", { name: "Quick add" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Voice quick-entry" })).toBeNull();
  } finally { act(() => notePendingFamilyKeys({ pending_family_keys: [] })); }
  expect(screen.getByRole("button", { name: "Quick add" })).toBeTruthy();
});

describe("mobile navigation handoff", () => {
  let desktop: boolean;
  let changed: Set<() => void>;
  beforeEach(() => {
    desktop = false;
    changed = new Set();
    vi.spyOn(window, "matchMedia").mockImplementation(query => {
      const media = Object.assign(new EventTarget(), {
        media: query, matches: false, onchange: null, addListener: vi.fn(), removeListener: vi.fn(),
      }) as MediaQueryList;
      Object.defineProperty(media, "matches", { get: () => query === "(min-width:1024px)" && desktop });
      changed.add(() => media.dispatchEvent(new Event("change")));
      return media;
    });
  });
  afterEach(() => vi.restoreAllMocks());

  async function openDrawer() {
    const trigger = screen.getByRole("button", { name: "Open menu" });
    trigger.focus();
    fireEvent.click(trigger);
    return { trigger, dialog: await screen.findByRole("dialog", { name: "Navigation" }) };
  }

  it.each(["Escape", "Close menu"])("%s closes the modal drawer and returns to Open menu", async close => {
    renderShell();
    const { trigger, dialog } = await openDrawer();
    expect(screen.getAllByRole("navigation", { name: "Primary" })).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Quick add" })).toBeNull();
    if (close === "Escape") fireEvent.keyDown(dialog, { key: "Escape" });
    else fireEvent.click(within(dialog).getByRole("button", { name: close }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(trigger));
  });

  it("traps keyboard navigation inside the drawer", async () => {
    renderShell();
    const { dialog } = await openDrawer();
    const user = userEvent.setup();
    const last = within(dialog).getByRole("link", { name: /^Encrypted with/ });
    last.focus();
    await user.tab();
    expect(dialog.contains(document.activeElement)).toBe(true);
    await user.tab({ shift: true });
    expect(document.activeElement).toBe(last);
  });

  it("clicking the backdrop closes the drawer and returns focus once to Open menu", async () => {
    renderShell();
    const { trigger, dialog } = await openDrawer();
    const focus = vi.spyOn(trigger, "focus");
    const backdrop = dialog.previousElementSibling!;
    expect(backdrop.getAttribute("data-state")).toBe("open");
    await userEvent.setup().click(backdrop);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(trigger));
    expect(focus).toHaveBeenCalledTimes(1);
  });

  it.each([
    { name: "Ctrl", init: { ctrlKey: true } },
    { name: "Cmd", init: { metaKey: true } },
    { name: "Shift", init: { shiftKey: true } },
    { name: "Alt", init: { altKey: true } },
    { name: "middle", init: { button: 1 } },
  ])("$name-click keeps every drawer link open without moving focus to the page", async ({ init }) => {
    renderShell(demoUnit.role, "/inbox");
    const { dialog } = await openDrawer();
    const heading = screen.getByRole("heading", { level: 1, hidden: true });
    const focus = vi.spyOn(heading, "focus");
    // Suppress jsdom's unsupported new-tab navigation AFTER the link's own handler.
    dialog.addEventListener("click", event => event.preventDefault());
    for (const name of ["Home", "DossierMD home", "Settings", "Help center", "More features", /^Encrypted with/]) {
      const link = within(dialog).getByRole("link", { name });
      link.focus();
      fireEvent.click(link, init);
      if (init.button === 1) fireEvent(link, new MouseEvent("auxclick", { bubbles: true, button: 1 }));
      await act(async () => { await new Promise(resolve => setTimeout(resolve, 30)); });
      expect(screen.getByRole("dialog", { name: "Navigation" })).toBe(dialog);
      expect(document.activeElement).toBe(link);
      expect(heading.textContent).toBe("/inbox");
      expect(focus).not.toHaveBeenCalled();
    }
  });

  it.each(["Settings", "Help center", "More features"])("footer %s closes and focuses the destination heading", async name => {
    renderShell();
    const { dialog } = await openDrawer();
    fireEvent.click(within(dialog).getByRole("link", { name }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1 })));
  });

  it("desktop resize closes the drawer, focuses the selected desktop link and leaves mobile closed", async () => {
    renderShell(demoUnit.role, "/inbox");
    await screen.findByRole("link", { name: /Inbox.*4 waiting/ });
    const { trigger } = await openDrawer();
    trigger.hidden = true; // jsdom has no responsive layout; model the breakpoint.
    const sidebar = document.querySelector("aside")!;
    sidebar.style.display = "flex";
    act(() => { desktop = true; changed.forEach(listener => listener()); });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(document.activeElement?.getAttribute("aria-current")).toBe("page"));
    expect(document.activeElement?.closest("aside")).toBeTruthy();
    trigger.hidden = false;
    sidebar.style.display = "none";
    act(() => { desktop = false; changed.forEach(listener => listener()); });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });

  // Chrome may blur the hidden row (focus fixup) before the media query reports the change;
  // the crossing must still land on Open menu. Twin: viewer src/shell/focus.test.tsx.
  it("a sidebar row the browser already blurred still hands focus to Open menu below the breakpoint", async () => {
    desktop = true;
    renderShell(demoUnit.role, "/inbox");
    const row = await screen.findByRole("link", { name: /Inbox.*4 waiting/ });
    const trigger = screen.getByRole("button", { name: "Open menu" });
    row.focus();
    expect(row.closest("aside")).toBeTruthy();
    row.blur();
    expect(document.activeElement).toBe(document.body);
    act(() => { desktop = false; changed.forEach(listener => listener()); });
    expect(document.activeElement).toBe(trigger);
  });

  // The other direction of the same Chrome focus fixup: the closed drawer's trigger becomes
  // display:none, the browser drops its focus BEFORE the media query reports the change, and the
  // handler then sees <body>. Seen as a flaky e2e failure (accessibility-appearance, drawer test).
  it("an Open menu the browser already blurred still hands focus to the desktop row above the breakpoint", async () => {
    renderShell(demoUnit.role, "/inbox");
    await screen.findByRole("link", { name: /Inbox.*4 waiting/ });
    const { trigger, dialog } = await openDrawer();
    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(document.activeElement).toBe(trigger));
    trigger.blur(); // Chrome's focus fixup, ahead of the media query event.
    trigger.hidden = true; // Model responsive display; jsdom has no layout.
    expect(document.activeElement).toBe(document.body);
    const sidebar = document.querySelector("aside")!;
    sidebar.style.display = "flex";
    act(() => { desktop = true; changed.forEach(listener => listener()); });
    expect(document.activeElement).toBe(within(sidebar).getByRole("link", { name: /Inbox.*4 waiting/ }));
  });

  it.each(["/inbox", "/settings", "/unlisted"])("closed drawer resize moves hidden menu focus to a visible destination on %s", async path => {
    renderShell(demoUnit.role, path);
    await screen.findByRole("link", { name: /Inbox.*4 waiting/ });
    const { trigger, dialog } = await openDrawer();
    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(document.activeElement).toBe(trigger));
    expect(screen.queryByRole("dialog")).toBeNull();

    trigger.hidden = true; // Model responsive display; jsdom has no layout.
    const sidebar = document.querySelector("aside")!;
    sidebar.style.display = "flex";
    act(() => { desktop = true; changed.forEach(listener => listener()); });
    const destination = path === "/unlisted"
      ? screen.getByRole("heading", { level: 1 })
      : within(sidebar).getByRole("link", { name: path === "/inbox" ? /Inbox.*4 waiting/ : "Settings" });
    expect(document.activeElement).toBe(destination);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("closed drawer resize preserves focus already outside the disappearing trigger", async () => {
    renderShell();
    const { trigger, dialog } = await openDrawer();
    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(document.activeElement).toBe(trigger));
    const back = screen.getByRole("button", { name: "Back" });
    back.focus();
    trigger.hidden = true;
    act(() => { desktop = true; changed.forEach(listener => listener()); });
    expect(document.activeElement).toBe(back);
  });

  it.each(["#features", "?tab=features"])("Back from /settings%s closes the drawer and focuses the destination", async suffix => {
    renderShell(demoUnit.role, ["/settings", `/settings${suffix}`]);
    const { dialog } = await openDrawer();
    // Drive history like browser Back, independently of the modal's focus trap.
    fireEvent.click(screen.getByRole("button", { name: "Back", hidden: true }));
    await waitFor(() => expect(dialog.isConnected).toBe(false));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1 })));
  });
});

it("NavLink selects descendants, clears inactive links and follows Back without marking hub toggles current", async () => {
  renderShell(demoUnit.role, "/exercise/strength/detail");
  const strength = await screen.findByRole("link", { name: "Strength" });
  expect(strength.getAttribute("aria-current")).toBe("page");
  const hub = screen.getByRole("button", { name: "Exercise" });
  expect(hub.getAttribute("aria-expanded")).toBe("true");
  expect(hub.hasAttribute("aria-current")).toBe(false);
  const home = screen.getByRole("link", { name: "Home" });
  expect(home.hasAttribute("aria-current")).toBe(false);
  fireEvent.click(home);
  expect(home.getAttribute("aria-current")).toBe("page");
  expect(strength.hasAttribute("aria-current")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Back" }));
  expect(strength.getAttribute("aria-current")).toBe("page");
});

it("scrolls the menu to the current page, a sub-page that opens its hub included", async () => {
  const scrolled: (string | null)[] = [];
  const original = Element.prototype.scrollIntoView;
  // Route focus scrolls the page heading too, a frame later: only the menu counts here.
  Element.prototype.scrollIntoView = function (this: Element) { if (this.closest("nav")) scrolled.push(this.textContent); };
  try {
    renderShell(demoUnit.role, "/your-data");
    expect(scrolled).toEqual(["Your data"]);
    cleanup();
    renderShell(demoUnit.role, "/exercise/strength");
    await screen.findByRole("link", { name: "Strength" });
    expect(scrolled).toEqual(["Your data", "Strength"]);
  } finally {
    Element.prototype.scrollIntoView = original;
  }
});

it("scrolls only the first of two current rows, so a shortcut just clicked stays put", () => {
  const scrolled: (string | null)[] = [];
  const original = Element.prototype.scrollIntoView;
  Element.prototype.scrollIntoView = function (this: Element) { scrolled.push(this.textContent); };
  try {
    const hubs = NAV_GROUPS.flatMap((g) => g.items).find((i) => i.to === "/hubs")!;
    render(
      <MemoryRouter initialEntries={["/hubs/h1"]}>
        <nav>
          <NavRow item={{ ...hubs, to: "/hubs/h1", label: "Migraine" }} count={0} collapsed={false} />
          <NavRow item={hubs} count={0} collapsed={false} />
        </nav>
      </MemoryRouter>,
    );
    expect(scrolled).toEqual(["Migraine"]);
  } finally {
    Element.prototype.scrollIntoView = original;
  }
});

it("opens Sharing and data for someone whose saved sections predate it", () => {
  localStorage.setItem("mm-nav-open-groups", JSON.stringify(["Track", "Sharing", "Data"]));
  renderShell();
  expect(screen.getByRole("button", { name: "Sharing and data" }).getAttribute("aria-expanded")).toBe("true");
});

it.each([
  ["/settings", "Settings"], ["/settings#features", "More features"], ["/help", "Help center"],
])("footer marks only the current page at %s", (path, current) => {
  renderShell(demoUnit.role, path);
  const names = ["Settings", "More features", "Help center"];
  expect(names.filter(name => screen.getByRole("link", { name }).getAttribute("aria-current") === "page")).toEqual([current]);
});

describe("encryption badge", () => {
  it.each([false, true])("explains service access when collapsed=%s", (collapsed) => {
    localStorage.setItem("mm-nav-collapsed", collapsed ? "1" : "0");
    renderShell();
    const explanation = "Encrypted with a key unique to your family. Learn how DossierMD accesses your data.";
    const badge = screen.getByRole("link", { name: explanation });
    expect(badge.getAttribute("title")).toBe(explanation);
    expect(badge.getAttribute("href")).toBe("/help/how-encryption-works");
    expect(badge.textContent).toBe(collapsed ? "" : "Encrypted");
  });
});

describe("Inbox badge reads", () => {
  it("exposes an active hub heading to the same high-contrast text override", async () => {
    renderShell(demoUnit.role, "/exercise/strength");
    const heading = await screen.findByRole("button", { name: "Exercise" });
    expect(heading.classList.contains("nav-row")).toBe(true);
    expect(heading.classList.contains("text-primary")).toBe(true);
    expect(screen.getByRole("link", { name: "Strength" }).getAttribute("aria-current")).toBe("page");
  });

  it("counts ready, held and failed, and excludes processing", async () => {
    renderShell();
    expect(await screen.findByRole("link", { name: /Inbox.*4 waiting/ }, { timeout: 5000 })).toBeTruthy();
    expect(api.inboxCounts).toHaveBeenCalledWith("fam_demo", expect.any(AbortSignal));
  });

  it("keeps a failed counts read visible and retryable", async () => {
    api.inboxCounts.mockRejectedValueOnce(new NetworkError()).mockResolvedValueOnce({
      ready: 1, held: 0, failed: 0, processing: 0,
    });
    renderShell();
    expect(await screen.findByText("Couldn't load your Inbox.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("link", { name: /Inbox.*1 waiting/ }, { timeout: 5000 })).toBeTruthy();
  });

  it("never requests counts while email in is off", async () => {
    api.featureFlags.mockResolvedValue({ email_in: false, support: false });
    renderShell();
    await screen.findByText("synthetic page");
    await waitFor(() => expect(api.featureFlags).toHaveBeenCalled());
    expect(api.inboxCounts).not.toHaveBeenCalled();
    expect(screen.queryByRole("link", { name: /^Inbox/ })).toBeNull();
  });

  // In-app feedback goes to the operators of a hosted service: a self-hosted core sends no
  // `feedback` flag, and the menu then has no entry for it.
  it.each([[true, 1], [false, 0], [undefined, 0]])("offers Send feedback only with the feedback flag (%s)", async (feedback, count) => {
    api.featureFlags.mockResolvedValue({ support: false, ...(feedback === undefined ? {} : { feedback }) });
    renderShell();
    await screen.findByText("synthetic page");
    await waitFor(() => expect(api.featureFlags).toHaveBeenCalled());
    await userEvent.click(screen.getAllByRole("button", { name: "Switch person and account menu" })[0]);
    expect(await screen.findByRole("menuitem", { name: /Sign out/ })).toBeTruthy();
    await waitFor(() => expect(screen.queryAllByRole("menuitem", { name: /Send feedback/ })).toHaveLength(count));
  });

  it("asks before a sign-out deletes a new recovery phrase nobody has saved", async () => {
    const pending = vi.spyOn(familyKeyChange, "pendingKeyChange")
      .mockReturnValue({ familyId: demoUnit.id, attemptId: "a", recoveryPhrase: "alpha bravo", done: false });
    const logout = vi.fn();
    renderShell(undefined, "/", logout);
    const signOut = async () => {
      await userEvent.click(screen.getAllByRole("button", { name: "Switch person and account menu" })[0]);
      await userEvent.click(await screen.findByRole("menuitem", { name: /Sign out/ }));
    };
    await signOut();
    let dialog = await screen.findByRole("dialog", { name: "Sign out?" });
    expect(within(dialog).getByText(familyKeyChange.KEY_CHANGE_COPY.sign_out)).toBeTruthy();
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(logout).not.toHaveBeenCalled();
    await signOut();
    dialog = await screen.findByRole("dialog", { name: "Sign out?" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Sign out" }));
    expect(logout).toHaveBeenCalledOnce();
    pending.mockReturnValue(null);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await signOut();
    expect(logout).toHaveBeenCalledTimes(2);
    pending.mockRestore();
  });

  it("never requests counts for a viewer", async () => {
    renderShell("viewer");
    await screen.findByRole("link", { name: "Inbox" });
    expect(api.inboxCounts).not.toHaveBeenCalled();
  });
});

describe("Brand", () => {
  it("expanded: the boxed D beside the wordmark, hidden so the name is read once", async () => {
    renderShell();
    const home = await screen.findByRole("link", { name: "DossierMD home" });
    expect(home.querySelector('svg[aria-hidden="true"][width="36"][viewBox="0 0 100 100"]')).not.toBeNull();
    expect(home.textContent).toBe("DossierMD");
  });

  it("collapsed: the same boxed D alone, and the link keeps its name", async () => {
    localStorage.setItem("mm-nav-collapsed", "1");
    renderShell();
    const home = await screen.findByRole("link", { name: "DossierMD home" });
    expect(home.querySelector('svg[aria-hidden="true"][width="36"][viewBox="0 0 100 100"]')).not.toBeNull();
    expect(home.textContent).toBe("");
  });
});

describe("high-contrast shell colour pairs", () => {
  afterEach(() => {
    document.documentElement.className = "";
    document.documentElement.removeAttribute("data-accent");
  });

  for (const dark of [false, true]) {
    it.each(accents)(`keeps the actual ${dark ? "dark" : "light"} nav, footer, brand and quick-add readable for %s`, async (accent) => {
      const theme = tokens(dark, true, accent);
      renderShell(demoUnit.role, "/exercise/strength");
      const hub = await screen.findByRole("button", { name: "Exercise" });
      const selected = screen.getByRole("link", { name: "Strength" });
      const footer = screen.getByRole("link", { name: "Encrypted with a key unique to your family. Learn how DossierMD accesses your data." });
      const home = screen.getByRole("link", { name: "DossierMD home" });
      const quickAdd = screen.getByRole("button", { name: "Quick add" });
      for (const element of [hub, selected, footer, home.firstElementChild!, home.lastElementChild!.lastElementChild!, quickAdd]) {
        expect(paintedContrast(element, theme), element.textContent || element.getAttribute("aria-label") || undefined)
          .toBeGreaterThanOrEqual(4.5);
      }
      await screen.findByRole("link", { name: /Inbox.*4 waiting/ }, { timeout: 5000 });
    });
  }
});
