import { readFileSync, existsSync } from "node:fs";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import postcss from "postcss";
import tailwindcss from "tailwindcss";
import { Button } from "./button";
import { Input, Select } from "./input";
import { Input as SharedInput, Select as SharedSelect } from "@dossiermd/shared/ui/input";
import { Switch } from "./switch";
import { Tabs, TabsList, TabsTrigger } from "./tabs";
import { Segmented } from "./section";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "./dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "./dropdown-menu";
import { CornerstoneViewer } from "../CornerstoneViewer";
import { api } from "@/lib/api";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";

const cssPath = "../shared/src/styles/accessibility.css";
afterEach(() => { cleanup(); vi.restoreAllMocks(); document.documentElement.className = ""; });

async function withStyles(check: (root: postcss.Root) => void) {
  // These are CSS contract tests, not a replacement for the browser hit-rectangle gate.
  const shared = existsSync(cssPath) ? readFileSync(cssPath, "utf8") : "";
  const result = await postcss([tailwindcss({
    content: [{ raw: document.body.innerHTML, extension: "html" }], corePlugins: { preflight: false },
  })]).process(`${shared}\n@tailwind base;\n@tailwind utilities;`, { from: undefined });
  const style = document.createElement("style");
  style.textContent = result.css;
  document.head.append(style);
  try { check(result.root); } finally { style.remove(); }
}

function floor(node: Element, minimum: number) {
  const css = getComputedStyle(node);
  expect(parseFloat(css.minHeight), node.getAttribute("aria-label") ?? node.textContent ?? "target").toBeGreaterThanOrEqual(minimum);
  expect(parseFloat(css.minWidth)).toBeGreaterThanOrEqual(minimum);
}

it.each(["default", "sm", "lg", "icon"] as const)("Button %s keeps 44 px minimums despite compact caller sizes", async size => {
  render(<Button size={size} className="h-6 w-6 p-0">Action</Button>);
  await withStyles(() => floor(screen.getByRole("button"), 44));
});

it("both input kits keep 44 px text/select and date-picker hit regions", async () => {
  render(<><Input aria-label="Text" className="h-6" /><Select aria-label="Select"><option>One</option></Select>
    <Input type="date" aria-label="Date" value="2026-10-16" onChange={() => {}} className="h-6" />
    <SharedInput aria-label="Help search" /><SharedSelect aria-label="Shared select"><option>One</option></SharedSelect></>);
  await withStyles(() => {
    for (const name of ["Text", "Select", "Date", "Help search", "Shared select"]) floor(screen.getByLabelText(name), 44);
    floor(screen.getByLabelText("Date").parentElement!, 44);
  });
});

it("tabs and segmented actions keep 44 px minimums and their list can wrap", async () => {
  render(<><Tabs defaultValue="one"><TabsList aria-label="Views"><TabsTrigger value="one">One</TabsTrigger></TabsList></Tabs>
    <Segmented label="Range" options={[{ value: "day", label: "Day" }]} value="day" onChange={() => {}} size="sm" /></>);
  await withStyles(() => {
    for (const tab of screen.getAllByRole("tab")) floor(tab, 44);
    for (const list of screen.getAllByRole("tablist")) expect(getComputedStyle(list).flexWrap).toBe("wrap");
  });
});

it("menu items retain their minimum with a compact caller", async () => {
  render(<DropdownMenu open><DropdownMenuTrigger>Menu</DropdownMenuTrigger><DropdownMenuContent>
    <DropdownMenuItem className="h-6 p-0">Action</DropdownMenuItem>
  </DropdownMenuContent></DropdownMenu>);
  await withStyles(() => floor(screen.getByRole("menuitem"), 44));
});

it("Close has a 44 px floor and the header reserves at least 48 px", async () => {
  render(<Dialog open><DialogContent aria-describedby={undefined}><DialogHeader data-testid="header"><DialogTitle>Long title</DialogTitle></DialogHeader></DialogContent></Dialog>);
  await withStyles(() => {
    floor(screen.getByRole("button", { name: "Close" }), 44);
    expect(screen.getByTestId("header").className).toContain("pr-[max(3rem,48px)]");
  });
});

it("Cornerstone's long title retains the canonical Close clearance", async () => {
  // Keep the study pending: header layout does not depend on engine/medical bytes.
  vi.spyOn(api, "getCollection").mockImplementation(() => new Promise(() => {}));
  const name = "Example study with a long title that must stay clear of the Close button";
  // The viewer reads its imaging feature gate, so it needs a resolved flag policy.
  render(<QueryClientProvider client={new QueryClient()}><ResolvedFlagFixture familyId="family">
    <CornerstoneViewer familyId="family" collectionId="study" name={name} trigger={<button>Advanced</button>} />
  </ResolvedFlagFixture></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
  const title = await screen.findByRole("heading", { name });
  await withStyles(() => {
    floor(screen.getByRole("button", { name: "Close" }), 44);
    expect(parseFloat(getComputedStyle(title.parentElement!).paddingRight)).toBeGreaterThanOrEqual(48);
  });
});

it("base targets keep a 24 px floor without enlarging inline prose links", async () => {
  render(<><button className="size-3 p-0">Remove</button><input type="checkbox" aria-label="Choice" />
    <a href="#action" data-standalone-target>Standalone</a><p>Read <a href="#help">this explanation</a>.</p></>);
  await withStyles(() => {
    for (const node of [screen.getByRole("button"), screen.getByLabelText("Choice"), screen.getByText("Standalone")]) floor(node, 24);
    expect(getComputedStyle(screen.getByText("this explanation")).minHeight).not.toBe("24px");
  });
});

it.each([false, true])("the document and dark subtrees advertise their selected color scheme (dark=%s)", async dark => {
  document.documentElement.classList.toggle("dark", dark);
  render(<div className="dark" data-testid="dark-surface">Surface</div>);
  await withStyles(() => {
    expect(getComputedStyle(document.documentElement).colorScheme).toBe(dark ? "dark" : "light");
    expect(getComputedStyle(screen.getByTestId("dark-surface")).colorScheme).toBe("dark");
  });
});

it("scrollbars leave native overlay rendering intact without WebKit pseudo-element paint", async () => {
  await withStyles(root => {
    root.walkRules(rule => { expect(rule.selector).not.toContain("::-webkit-scrollbar"); });
  });
});

it.each([
  [".high-contrast", "#000", "#fff"],
  [".high-contrast .light", "#000", "#fff"],
  [".high-contrast.dark", "#fff", "#16120e"],
  [".high-contrast .dark", "#fff", "#16120e"],
  [".dark .high-contrast", "#fff", "#16120e"],
])("compiled scrollbar tokens retain %s", async (selector, thumb, track) => {
  render(<div className="high-contrast dark light dmd-scroll-surface" />);
  await withStyles(root => {
    const tokens: Record<string, string> = {};
    root.walkRules(rule => {
      if (rule.selectors.includes(selector)) rule.walkDecls(decl => { tokens[decl.prop] = decl.value; });
    });
    expect(tokens["--scrollbar-thumb"]).toBe(thumb);
    expect(tokens["--scrollbar-track"]).toBe(track);
  });
});

it.each([
  ["(prefers-contrast: more)", ":not(.high-contrast, .high-contrast *)"],
  ["(forced-colors: active)", "*"],
  ["(forced-colors: active)", ".dmd-scroll-surface"],
])("compiled %s restores system scrollbars for %s", async (media, selector) => {
  render(<div className="high-contrast dmd-scroll-surface" />);
  await withStyles(root => {
    const declarations: Record<string, string> = {};
    root.walkAtRules("media", atRule => {
      if (atRule.params === media) atRule.walkRules(rule => {
        if (rule.selectors.includes(selector)) rule.walkDecls(decl => { declarations[decl.prop] = decl.value; });
      });
    });
    expect(declarations["scrollbar-color"]).toBe("auto");
    expect(declarations["scrollbar-width"]).toBe("auto");
    if (media === "(forced-colors: active)") expect(declarations["forced-color-adjust"]).toBe("auto");
  });
});

it("draws an off switch in the muted text colour, never the hairline", () => {
  // check-contrast.mjs holds --muted-foreground to 4.5:1 on --muted, --card and --background.
  render(<Switch checked={false} aria-label="Remind me" />);
  const track = screen.getByRole("switch", { name: "Remind me" });
  expect(track.className).toContain("data-[state=unchecked]:border-muted-foreground");
  expect(track.className).toContain("data-[state=unchecked]:bg-muted");
  expect(track.firstElementChild?.className).toContain("data-[state=unchecked]:bg-muted-foreground");
});
