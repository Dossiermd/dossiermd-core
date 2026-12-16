// The ADR log is one folder of numbered records. In the sidebar they are grouped by area,
// named in each record's front matter (`sidebar_custom_props.area`), and stay in number
// order inside a group. Numbers, files and URLs do not change with the grouping: a record
// can move to another area by editing one line. docs/adr/index.md lists the same groups
// (scripts/check-adr-index.mjs keeps the two in step).
import type { PluginOptions } from "@docusaurus/plugin-content-docs";

type Generator = PluginOptions["sidebarItemsGenerator"];
type Sidebar = Awaited<ReturnType<Generator>>;
type Item = Sidebar[number];
type Category = Extract<Item, { type: "category" }>;
type Docs = Parameters<Generator>[0]["docs"];

export const ADR_AREAS = [
  "Platform and architecture",
  "Encryption and privacy",
  "Accounts and access",
  "Health data",
  "Backup, export and erasure",
  "Operations and hardening",
] as const;

const isRecord = (item: Item) => item.type === "doc" && /^adr\/\d{4}-/.test(item.id);

function findAdrFolder(items: Sidebar): Category | undefined {
  for (const item of items) {
    if (item.type !== "category") continue;
    if (item.items.some(isRecord)) return item;
    const nested = findAdrFolder(item.items);
    if (nested) return nested;
  }
  return undefined;
}

export function adrSidebarItems(items: Sidebar, docs: Docs): Sidebar {
  const folder = findAdrFolder(items);
  if (!folder) return items;
  const areaOf = new Map(
    docs.map((doc) => [doc.id, (doc.frontMatter.sidebar_custom_props as { area?: string })?.area]),
  );
  const groups = new Map<string, Item[]>(ADR_AREAS.map((area) => [area, []]));
  for (const item of folder.items.filter(isRecord)) {
    const id = (item as { id: string }).id;
    const area = areaOf.get(id);
    const group = area === undefined ? undefined : groups.get(area);
    if (!group) {
      throw new Error(
        `${id} needs sidebar_custom_props.area set to one of: ${ADR_AREAS.join(", ")}.`,
      );
    }
    group.push(item);
  }
  folder.items = [
    ...folder.items.filter((item) => !isRecord(item)),
    ...ADR_AREAS.map(
      (area): Category => ({
        type: "category",
        label: area,
        collapsible: true,
        collapsed: true,
        items: groups.get(area) ?? [],
      }),
    ),
  ];
  return items;
}
