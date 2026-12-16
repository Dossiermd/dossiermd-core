// Reads the architecture decision records for the map on docs/adr/index.md
// (src/components/adrmap/). Everything comes from the record files themselves, so there is no
// second list to keep in step:
//
//   number, slug   the file name (0004-per-family-envelope-encryption.md)
//   title          front matter `title`, without its "ADR-0004: " prefix
//   label          front matter `sidebar_label`, without its "0004: " prefix
//   area           front matter `sidebar_custom_props.area`
//   status, date   the "- **Status:**" and "- **Date:**" lines under the heading
//   supersededBy   the number in a "Superseded by ADR-NNNN" status
//   links          every other record the text links to as /adr/NNNN-…
//
// A link says only that one record refers to another; the map does not guess why.
//
// The plugin writes the list to `@generated/dossiermd-adr-map/default/adr-records.json`, which only
// the map imports, so the data loads with that one page rather than with every page. Docusaurus
// re-reads the records when one changes in `npm run dev`. The plugin is registered in
// docusaurus.config.ts; without it, the build stops at that import.

import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";

const RECORD = /^(\d{4})-[a-z0-9-]+\.md$/;

/** [front matter, the rest of the file]. */
function split(text) {
  const m = text.match(/^---\n([\s\S]*?)\n---\n/);
  return m ? [m[1], text.slice(m[0].length)] : ["", text];
}

function field(yaml, re) {
  const value = yaml.match(re)?.[1]?.trim() ?? "";
  return value.replace(/^"(.*)"$/, "$1").replace(/\\"/g, '"');
}

/** The records in `dir`, in number order. */
export function readAdrRecords(dir) {
  const files = readdirSync(dir).filter((name) => RECORD.test(name)).sort();
  const numbers = new Set(files.map((name) => name.slice(0, 4)));
  return files.map((name) => {
    const number = name.slice(0, 4);
    const text = readFileSync(join(dir, name), "utf8");
    const [yaml, body] = split(text);
    const status = body.match(/^- \*\*Status:\*\*\s*(.+)$/m)?.[1]?.trim() ?? "";
    const links = [...body.matchAll(/\(\/adr\/(\d{4})-[a-z0-9-]+/g)]
      .map((m) => m[1])
      .filter((n, i, all) => n !== number && numbers.has(n) && all.indexOf(n) === i)
      .sort();
    return {
      number,
      slug: name.replace(/\.md$/, ""),
      title: field(yaml, /^title:(.*)$/m).replace(/^ADR-\d{4}:\s*/, ""),
      label: field(yaml, /^sidebar_label:(.*)$/m).replace(/^\d{4}:\s*/, ""),
      area: field(yaml, /^ {2}area:(.*)$/m),
      // Markdown emphasis and link syntax are dropped: "Superseded by [ADR-0060](…)".
      status: status.replace(/\[([^\]]*)\]\([^)]*\)/g, "$1").replace(/[*_]/g, ""),
      supersededBy: status.match(/Superseded by \[?ADR-(\d{4})/i)?.[1] ?? null,
      date: body.match(/^- \*\*Date:\*\*\s*(\S+)/m)?.[1] ?? "",
      links,
    };
  });
}

export default function adrMapPlugin(context) {
  const dir = join(context.siteDir, "docs", "adr");
  return {
    name: "dossiermd-adr-map",
    getPathsToWatch: () => [join(dir, "*.md")],
    loadContent: async () => readAdrRecords(dir),
    contentLoaded: async ({ content, actions }) => {
      await actions.createData("adr-records.json", JSON.stringify(content));
    },
  };
}
