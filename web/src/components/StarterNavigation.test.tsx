import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { demoMe } from "../../.storybook/withApp";
import { fixture, renderNavigationFixture } from "@/test/settingsHarness";
import userEvent from "@testing-library/user-event";
import { eeWeb } from "#extension/web";

// Contact support is the hosted extension's slot (eeWeb.SupportLink): a build without it has no
// support page to reach, so that journey runs only where the slot exists.
const webLeaves = fixture.leaves.filter(row => row.web !== null && (row.id !== "support" || eeWeb.SupportLink !== null));

beforeEach(() => { vi.useFakeTimers({toFake: ["Date"]}); vi.setSystemTime(new Date("2026-10-19T12:00:00Z")); });
afterEach(() => { vi.useRealTimers(); });

describe("real shell utility navigation", () => {
  it.each(webLeaves)("everyPrePackageFeatureIsReachable: $id", async row => {
    const h = await renderNavigationFixture({hidden: []}, "family");
    await h.followJourney(row.web_steps!);
    // A page's code loads on first visit, and some pages then name the person in the address.
    await waitFor(() => expect(h.location()).toBe(row.web_destination ?? row.web), { timeout: 5000 });
    expect(h.selectedPerson()).toBe("mem_self");
    expect(h.profilePatch).not.toHaveBeenCalled();
    expect(screen.queryByText("Unexpected Application Error!")).toBeNull();
    expect(screen.queryByRole("heading", {name: "Something went wrong on this page"})).toBeNull();
  });

  it.skipIf(eeWeb.SupportLink !== null)("a build without the support slot offers no Contact support link", async () => {
    const h = await renderNavigationFixture({hidden: []}, "family");
    await h.followJourney(["Help center"]);
    expect(h.location()).toBe("/help");
    expect(screen.queryByRole("link", {name: "Contact support"})).toBeNull();
    expect(screen.queryByRole("button", {name: "Contact support"})).toBeNull();
  });

  it("showsTheIntimacyMenuRowOnlyWhileIntimacyLogIsOn", async () => {
  await renderNavigationFixture({hidden: ["intimacy_log"]}, "family");
  expect(screen.queryByRole("link", {name: "Intimacy"})).toBeNull();
  cleanup();
  await renderNavigationFixture({hidden: []}, "family");
  expect(screen.getByRole("link", {name: "Intimacy"})).toBeTruthy();
});

it("personallyHiddenRouteKeepsRecoveryPanel", async () => {
    const h = await renderNavigationFixture({hidden: fixture.existing_hidden}, "family", {path: "/journal"});
    expect(await screen.findByText("Journal is switched off")).toBeTruthy();
    await h.click("Manage features");
    expect(h.location()).toBe("/settings#features");
    expect(h.profilePatch).not.toHaveBeenCalled();
  });

  it("supports the future starter list without initializing it", async () => {
    const hidden = fixture.hideable_keys.filter(key => !["documents", "medications"].includes(key));
    const h = await renderNavigationFixture({hidden}, "solo");
    expect(h.primaryMenuLabels()).toEqual([
      "Home", "My profile", "Calendar", "Measurements", "Medications", "Medical history", "Documents",
      "Your data", "Settings", "Help center", "More features",
    ]);
    await h.followJourney(["More features"]);
    expect(h.location()).toBe("/settings#features");
    expect(screen.getByRole("heading", {name: "Choose features", level: 2})).toBeTruthy();
    expect(h.profilePatch).not.toHaveBeenCalled();
    expect(h.confirmedHidden).toEqual(hidden);
  });

  it.each(["solo", "family", "loading", "people-downgrade", "logins-downgrade"])("shellMountAndSectionNavigationNeverPatchHiddenList: %s", async usage => {
    const h = await renderNavigationFixture({hidden: fixture.existing_hidden}, usage);
    for (const section of fixture.sections) await h.followJourney([`section:${section.label}`]);
    expect(h.confirmedHidden).toEqual(fixture.existing_hidden);
    expect(h.profilePatch).not.toHaveBeenCalled();
    const primary = within(screen.getByRole("navigation", {name: "Primary"}));
    expect(primary.queryByRole("link", {name: "Connections"}) !== null).toBe(usage !== "solo");
  });

  it("searchUsesTheSamePrimaryProjection", async () => {
    const hidden = fixture.hideable_keys.filter(key => !["documents", "medications"].includes(key));
    await renderNavigationFixture({hidden}, "solo");
    fireEvent.click(screen.getByRole("button", {name: "Search or jump to"}));
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.queryByRole("button", {name: /^Allergies$/})).toBeNull();
    expect(dialog.getByRole("button", {name: /^My profile$/})).toBeTruthy();
    fireEvent.click(dialog.getByRole("button", {name: /^More features$/}));
    await waitFor(() => expect(document.getElementById("features-heading") === document.activeElement).toBe(true));
  });
});


it.each(["solo", "family", "loading", "people-downgrade", "logins-downgrade"])("moreFeaturesAndSettingsShareOneChooser: %s", async usage => {
  const h = await renderNavigationFixture({hidden: ["journal", "future_key"]}, usage);
  await h.followJourney(["More features"]);
  const toggle = screen.getByRole("switch", {name: "Show Journal in the menu"});
  await act(async () => { fireEvent.click(toggle); });
  await waitFor(() => expect(h.confirmedHidden).toEqual(["future_key"]));
  expect(h.profilePatch.mock.calls.map(call => call[0])).toEqual([{hidden_features: ["future_key"]}]);
  await h.followJourney(["nav:Journal"]);
  expect(h.location()).toBe("/journal");
  expect(screen.getByRole("heading", {name: "Journal", level: 1})).toBeTruthy();
  await h.followJourney(["Settings", "section:Choose features"]);
  expect(screen.getByRole("switch", {name: "Show Journal in the menu"}).getAttribute("aria-checked")).toBe("true");
  expect(h.selectedPerson()).toBe("mem_self");
});

it.each(["solo", "family", "loading", "people-downgrade", "logins-downgrade"])("soloAndDowngradeKeepAccessReview: %s", async usage => {
  const h = await renderNavigationFixture({hidden: ["connections"]}, usage, {replies: {featureFlags: {connections: false, support: true}}});
  await h.followJourney(["section:Family & access", "family:Sharing & access"]);
  expect(h.location()).toBe("/sharing");
  expect(screen.getByRole("heading", {name: "Sharing & access", level: 1})).toBeTruthy();
  expect(h.profilePatch).not.toHaveBeenCalled();
});

it("viewerCanChooseMenuButCannotWriteHealthOrManageFamily", async () => {
  const h = await renderNavigationFixture({hidden: ["journal", "future_key"], profile: {
    units: demoMe.units.map(unit => ({...unit, role: "viewer"})),
  }}, "family");
  await h.followJourney(["More features"]);
  await act(async () => { fireEvent.click(screen.getByRole("switch", {name: "Show Journal in the menu"})); });
  await waitFor(() => expect(h.confirmedHidden).toEqual(["future_key"]));
  await h.followJourney(["nav:Medical history", "page:Manage allergies"]);
  expect(h.location()).toBe("/allergies?member=mem_self");
  expect(screen.queryByRole("button", {name: /Add allergy/})).toBeNull();
  await h.followJourney(["Settings", "section:Family & access"]);
  expect((screen.getByRole("button", {name: "Save family"}) as HTMLButtonElement).disabled).toBe(true);
  expect(h.calls.filter(call => /^(create|delete|updateUnit|revoke)/.test(call.name))).toEqual([]);
});

it("operatorOffCannotBeReenabled", async () => {
  const h = await renderNavigationFixture({hidden: ["journal", "future_key"]}, "family", {replies: {featureFlags: {journal: false, support: false}}});
  await h.followJourney(["More features"]);
  expect(screen.queryByRole("switch", {name: "Show Journal in the menu"})).toBeNull();
  await h.followJourney(["Help center"]);
  expect(within(screen.getByRole("main")).queryByRole("link", {name: "Contact support"})).toBeNull();
  expect(h.profilePatch).not.toHaveBeenCalled();
});

it("legacyEmailHelpLinkOpensTheExistingCardWithoutWriting", async () => {
  const h = await renderNavigationFixture({hidden: []}, "family");
  await h.followJourney(["Help center"]);
  // Help articles are ordinary links, including the legacy email-in fragment.
  fireEvent.change(screen.getByRole("searchbox", {name: "Search help articles"}), {target: {value: "Forward emails"}});
  await act(async () => { fireEvent.click(screen.getByRole("link", {name: /^Forward emails into DossierMD/})); });
  await h.click("Settings → Email in");
  expect(h.location()).toBe("/settings#email-in");
  await waitFor(() => expect(document.activeElement?.id).toBe("email-in"));
  // The route's heading focus runs a frame after navigation; it must not take focus off the card.
  await act(async () => { for (let i = 0; i < 3; i++) await new Promise(resolve => requestAnimationFrame(resolve)); });
  expect(document.activeElement?.id).toBe("email-in");
  expect(screen.getByRole("checkbox", {name: /I agree to this US processing/})).toBeTruthy();
  expect((screen.getByRole("button", {name: "Agree and turn on Email-in"}) as HTMLButtonElement).disabled).toBe(true);
  expect(h.profilePatch).not.toHaveBeenCalled();
});

it("favouriteHubsAndDeepLinksSurvive", async () => {
  const hub = {id: "hub-fixture", member_id: "mem_self", record_id: null, is_virtual: false,
    customized: true, hidden: false, title: "Fictional care hub", tile_count: 0, position: 0,
    version: 1, template_key: null, template_restorable: false,
    default_window: {preset: "90d", start: null, end: null}, tiles: []};
  const h = await renderNavigationFixture({hidden: [], profile: {favorite_hubs: [hub.id]}}, "family", {
    replies: {getHub: hub, listMemberHubs: [hub], listHubSeries: [], getHubData: {window: {start: "2026-07-21T00:00:00Z", end: "2026-10-19T12:00:00Z", preset: "90d"}, tz: "Europe/London", generated_at: "2026-10-19T12:00:00Z", tiles: []}},
  });
  await screen.findByRole("link", {name: hub.title});
  await h.followJourney([`nav:${hub.title}`]);
  expect(h.location()).toBe("/hubs/hub-fixture");
  expect(await screen.findByRole("heading", {name: hub.title, level: 1})).toBeTruthy();
  // Direct links remain separate from the visible-journey assertion above.
  await h.navigate("/allergies?member=mem_self");
  expect(await screen.findByRole("heading", {name: "Allergies & intolerances", level: 1})).toBeTruthy();
  expect(h.selectedPerson()).toBe("mem_self");
  expect(h.profilePatch).not.toHaveBeenCalled();
});

it("mobileMoreFeaturesClosesTheDrawerAndFocusesTheChooser", async () => {
  const h = await renderNavigationFixture({hidden: fixture.existing_hidden}, "solo", {width: 390});
  fireEvent.click(screen.getByRole("button", {name: "Open menu"}));
  // The mobile drawer is a titled dialog (not an <aside>).
  const drawer = within(screen.getByRole("dialog", {name: "Navigation"}));
  await act(async () => { fireEvent.click(drawer.getByRole("link", {name: "More features"})); });
  expect(screen.queryByRole("button", {name: "Close menu"})).toBeNull();
  await waitFor(() => expect(document.activeElement?.id).toBe("features-heading"));
  expect(h.location()).toBe("/settings#features");
  expect(h.profilePatch).not.toHaveBeenCalled();
});

it("intimacyHasItsOwnMenuRowAndHistoryPageWithCycleOff", async () => {
  const h = await renderNavigationFixture({hidden: ["cycle"]}, "family");
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", {name: "Quick add"}));
  await user.click(await screen.findByRole("menuitem", {name: "Log intimacy"}));
  await user.click(await screen.findByRole("button", {name: "View intimacy history"}));
  expect(await screen.findByRole("heading", {level: 1, name: "Intimacy"})).toBeTruthy();
  expect(h.location()).toBe("/intimacy/mem_self");
  expect(h.selectedPerson()).toBe("mem_self");
  expect(h.primaryMenuLabels()).toContain("Intimacy");
  expect(h.primaryMenuLabels()).not.toContain("Cycle");
  expect(h.profilePatch).not.toHaveBeenCalled();
  expect(h.calls.some(call => call.name === "logIntimacy")).toBe(false);
});
