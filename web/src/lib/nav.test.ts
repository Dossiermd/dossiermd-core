import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { HIDEABLE_FEATURES } from "./features";
import { operatorFlagValue } from "./featureFlags";
import {
  FOOTER_ROUTES, NAV_GROUPS, navAliasMatches, navItemAvailable, navItemRoutes, navItemVisible, primaryNavGroups,
  type NavContext, type NavPlacement,
} from "./nav";
import { soloMembers, soloUsers, type UnitUsage } from "./solo";

const fixture = JSON.parse(readFileSync(resolve(
  dirname(fileURLToPath(import.meta.url)), "../../../tests/fixtures/settings_navigation_v1.json",
), "utf8")) as {
  leaves: {
    id: string; web: string | null; android: string | null; ios: string | null;
    placement: NavPlacement; registry: string[]; journey: string; reason?: string;
  }[];
  hideable_keys: string[];
  existing_hidden: string[];
  starter_simulation_visible_optional: string[];
  usage_cases: (UnitUsage & NavContext & { id: string })[];
};
const allOn = () => true;
const contextFor = (usage?: UnitUsage): NavContext => ({
  soloMembers: soloMembers(usage), soloUsers: soloUsers(usage),
});
const items = NAV_GROUPS.flatMap((g) => g.items);
const item = (route: string) => items.find((i) => i.to === route)!;
const projected = (flag: (key: string) => boolean = allOn, context = contextFor()) =>
  primaryNavGroups(flag, context).flatMap((g) => g.items);

// Twins: Android ShellNavigationTest.kt / TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
describe("Settings navigation policy", () => {
  it("allCurrentRegistryLeavesHaveAnEntryPoint", () => {
    const expected = fixture.leaves.filter((leaf) => leaf.registry.includes("web"));
    expect(expected.map((leaf) => leaf.web).sort()).toEqual(
      [...new Set(items.flatMap(navItemRoutes))].sort(),
    );
    expect(new Set(expected.map((leaf) => leaf.web)).size).toBe(expected.length);
    for (const leaf of fixture.leaves) {
      expect(leaf.journey.length, leaf.id).toBeGreaterThan(0);
      if ([leaf.web, leaf.android, leaf.ios].includes(null)) {
        expect(leaf.reason, leaf.id).toBeTruthy();
      }
    }
    expect(fixture.leaves.find((leaf) => leaf.id === "intimacy_log")?.registry).toEqual(["web", "android", "ios"]);
  });

  it("hideableKeysAreUnchangedAcrossClients", () => {
    expect(HIDEABLE_FEATURES.map((f) => f.key).sort()).toEqual([...fixture.hideable_keys].sort());
    expect(new Set(HIDEABLE_FEATURES.map((f) => f.key)).size).toBe(fixture.hideable_keys.length);
  });

  it("classifies every leaf without removing utilities or pinned routes from the registry", () => {
    for (const leaf of fixture.leaves.filter((l) => l.registry.includes("web"))) {
      const parent = items.find((i) => navItemRoutes(i).includes(leaf.web!))!;
      expect(parent.placement, leaf.web!).toBe(leaf.placement);
      expect(navItemVisible(parent, allOn)).toBe(true);
    }
    expect(items.filter((i) => i.placement === "pinned").map((i) => i.to)).toEqual(FOOTER_ROUTES);
    expect(projected().every((i) => i.placement === "primary")).toBe(true);
    expect(primaryNavGroups(allOn, contextFor()).some((g) => g.title === "System")).toBe(false);
    expect(primaryNavGroups(allOn, contextFor()).every((g) => g.items.length > 0)).toBe(true);
  });

  it("lists Intimacy under Track on intimacy_log alone, whatever Cycle is doing", () => {
    const track = NAV_GROUPS.find((g) => g.title === "Track")!;
    expect(track.items.map((i) => i.to)).toContain("/intimacy");
    expect(item("/intimacy").flag).toBe("intimacy_log");
    const only = (on: string) => (key: string) => key === on;
    expect(navItemVisible(item("/intimacy"), only("intimacy_log"))).toBe(true);
    expect(navItemVisible(item("/intimacy"), only("cycle"))).toBe(false);
    expect(navItemVisible(item("/cycle"), only("intimacy_log"))).toBe(false);
    expect(projected(only("intimacy_log")).map((i) => i.label)).toContain("Intimacy");
    expect(projected(only("cycle")).map((i) => i.label)).not.toContain("Intimacy");
  });

  it("loadingUsageHidesNothing", () => {
    expect(contextFor()).toEqual({ soloMembers: false, soloUsers: false });
    expect(items.every((i) => navItemAvailable(i, allOn, contextFor()))).toBe(true);
    expect(projected().find((i) => i.to === "/people")?.label).toBe("People");
  });

  it.each(fixture.usage_cases)("downgradeKeepsExistingManagement: $id", (usage) => {
    const context = contextFor(usage);
    expect(context).toEqual({ soloMembers: usage.soloMembers, soloUsers: usage.soloUsers });
    expect(navItemAvailable(item("/caregiver"), allOn, context)).toBe(!usage.soloMembers);
    expect(navItemAvailable(item("/users"), allOn, context)).toBe(!usage.soloUsers);
    expect(navItemAvailable(item("/connections"), allOn, context)).toBe(
      !(usage.soloMembers && usage.soloUsers),
    );
    expect(navItemAvailable(item("/sharing"), allOn, context)).toBe(true);
    expect(projected(allOn, context).find((i) => i.to === "/people")?.label).toBe(
      usage.soloMembers ? "My profile" : "People",
    );
  });

  it("operatorOffWinsOverPersonallyVisible", () => {
    const flag = (key: string) => operatorFlagValue(
      { medications: false, supplements: false, connections: false, support: false }, key,
    );
    for (const route of ["/medications", "/connections", "/support"]) {
      expect(navItemAvailable(item(route), flag, contextFor())).toBe(false);
    }
    expect(projected(flag).map((i) => i.to)).not.toContain("/medications");
  });

  it("singleEnabledRegimenChildHasItsOwnLabel", () => {
    for (const [enabled, label] of [
      ["medications", "Medications"], ["supplements", "Supplements"], ["treatments", "Treatment cycles"],
    ]) {
      const regimen = projected((key) => key === enabled).find((i) => i.to === `/${enabled}`);
      expect(regimen?.label).toBe(label);
      expect(regimen?.hub).toBeUndefined();
    }
    expect(projected().find((i) => i.to === "/medications")?.label).toBe("Regimen");
    expect(projected(() => false).some((i) => i.to === "/medications")).toBe(false);
  });

  it("keeps Treatment cycles a Regimen child, with one nav entry and its own flag", () => {
    expect(item("/medications").hub?.map((child) => child.to)).toEqual([
      "/medications", "/supplements", "/treatments",
    ]);
    expect(items.some((i) => i.to === "/treatments")).toBe(false);
    expect(item("/medications").hub?.find((child) => child.to === "/treatments")?.flag).toBe("treatments");
  });

  it("still finds Treatment cycles by its old name in Go-to search", () => {
    expect(navAliasMatches("/treatments", "treatments")).toBe(true);
    expect(navAliasMatches("/medications", "treatments")).toBe(false);
  });

  it("offers only the enabled Regimen children when the hub's own route is off", () => {
    const flag = (key: string) => key === "supplements" || key === "treatments";
    const regimen = projected(flag).find((i) => i.label === "Regimen");
    expect(regimen?.hub?.map((child) => child.to)).toEqual(["/supplements", "/treatments"]);
  });

  it("preserves enabled hub children and their own flag gates", () => {
    const exercise = projected((key) => key === "exercise_classes").find(
      (i) => i.to === "/exercise",
    );
    expect(exercise?.hub?.map((child) => child.to)).toEqual(["/exercise/classes"]);
    expect(item("/exercise").hub).toHaveLength(5);
  });

  it("draws every primary page once in the side menu, with no heading over a single page", () => {
    const menu = primaryNavGroups(allOn, contextFor());
    expect(menu.map((g) => g.title)).toEqual([null, "Track", "Records", "Sharing and data"]);
    expect(menu.flatMap((g) => g.items.map((i) => i.to)).sort()).toEqual(
      items.filter((i) => i.placement === "primary").map((i) => i.to).sort(),
    );
    expect(menu.every((g) => g.items.length > 1)).toBe(true);
    expect(menu[0].items.map((i) => i.to)).toContain("/inbox");
  });

  it("projects the starter simulation without defaults, writes or registry mutation", () => {
    const hidden = Object.freeze(fixture.hideable_keys.filter(
      (key) => !fixture.starter_simulation_visible_optional.includes(key),
    ));
    const before = JSON.stringify(NAV_GROUPS);
    const result = projected((key) => !hidden.includes(key), { soloMembers: true, soloUsers: true });
    expect(result.map((i) => i.label)).toEqual([
      "Home", "My profile", "Calendar", "Measurements", "Medications", "Medical history", "Documents",
      "Your data",
    ]);
    expect(JSON.stringify(NAV_GROUPS)).toBe(before);
    expect(item("/people").label).toBe("People");
    expect(item("/medications").hub).toHaveLength(3);
  });

  it("preserves existing hidden preferences including unknown future keys", () => {
    const hidden = Object.freeze([...fixture.existing_hidden]);
    const flag = (key: string) => !hidden.includes(key);
    const before = JSON.stringify(NAV_GROUPS);
    const result = projected(flag, { soloMembers: true, soloUsers: true }).flatMap(navItemRoutes);
    for (const route of ["/cycle", "/journal", "/caregiver", "/connections", "/users", "/audit"]) {
      expect(result).not.toContain(route);
    }
    expect(result).toContain("/measurements");
    expect(result).toContain("/documents");
    expect(hidden).toEqual(fixture.existing_hidden);
    expect(JSON.stringify(NAV_GROUPS)).toBe(before);
  });
});
