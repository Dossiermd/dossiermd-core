// The sidebar is generated from the folders under docs/ (sidebars.ts). The generated folder
// ./docs/reference/api/ would show up as a flat, alphabetical "api" list, so this replaces that
// entry with the sidebar the OpenAPI plugin writes next to the pages (grouped by tag, with
// method badges), and places it after the CLI reference.
import { existsSync } from "node:fs";
import { join } from "node:path";
import type { PluginOptions } from "@docusaurus/plugin-content-docs";

type Sidebar = Awaited<ReturnType<PluginOptions["sidebarItemsGenerator"]>>;
type Item = Sidebar[number];
type Category = Extract<Item, { type: "category" }>;

const API_DIR = "reference/api/";
const API_SIDEBAR = join(__dirname, "..", "..", "docs", "reference", "api", "sidebar.ts");

const isCategory = (item: Item): item is Category => item.type === "category";

const isApiFolder = (item: Item) =>
  isCategory(item) &&
  item.items.some((child) => child.type === "doc" && child.id.startsWith(API_DIR));

export async function apiSidebarItems(items: Sidebar): Promise<Sidebar> {
  const reference = items.filter(isCategory).find((item) => item.items.some(isApiFolder));
  if (!reference) return items;
  if (!existsSync(API_SIDEBAR)) {
    throw new Error("./docs/reference/api/sidebar.ts is missing. Run `npm run gen:api`.");
  }
  // The generated file's default export is the item list itself: the API's info page,
  // then one category per tag.
  const [info, ...groups] = (await import(API_SIDEBAR)).default as [{ id: string }, ...Item[]];
  const api: Category = {
    type: "category",
    label: "HTTP API",
    link: { type: "doc", id: info.id },
    collapsible: true,
    collapsed: true,
    items: groups,
  };
  const rest = reference.items.filter((item) => !isApiFolder(item));
  const after = rest.findIndex((item) => item.type === "doc" && item.id === "reference/cli");
  rest.splice(after + 1, 0, api);
  reference.items = rest;
  return items;
}
