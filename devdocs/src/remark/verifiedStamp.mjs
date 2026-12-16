// Renders a page's `verified` front matter as one line under its title:
//
//   verified: "2026-11-20"
//
//   -> Checked against the code on 20 November 2026.
//
// The stamp records that someone re-read every claim on the page against the code on that
// day (STYLE.md says who may set it). A malformed stamp stops the build;
// `scripts/check-verified.mjs` checks the date and reports code the page links to that has
// changed since.

const DATE = /^\d{4}-\d{2}-\d{2}$/;
const MONTHS = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
];

/** Returns `{date, label}` from a page's front matter, `null` if it has no stamp. Throws on a malformed one. */
export function readStamp(frontMatter, where) {
  const stamp = frontMatter?.verified;
  if (stamp === undefined) return null;
  // YAML reads an unquoted date as a Date at midnight UTC.
  const date = stamp instanceof Date ? stamp.toISOString().slice(0, 10) : stamp;
  if (typeof date !== "string" || !DATE.test(date)) {
    throw new Error(`${where}: "verified" must be a date, "YYYY-MM-DD"`);
  }
  const [y, m, d] = date.split("-").map(Number);
  const parsed = new Date(Date.UTC(y, m - 1, d));
  if (parsed.getUTCFullYear() !== y || parsed.getUTCMonth() !== m - 1 || parsed.getUTCDate() !== d) {
    throw new Error(`${where}: "verified" ${date} is not a calendar date`);
  }
  return { date, label: `${d} ${MONTHS[m - 1]} ${y}` };
}

export default function verifiedStamp() {
  return (tree, file) => {
    const stamp = readStamp(file.data?.frontMatter, file.path ?? "a page");
    if (!stamp) return;
    const line = {
      type: "paragraph",
      data: { hProperties: { className: ["verified-stamp"] } },
      children: [{ type: "text", value: `Checked against the code on ${stamp.label}.` }],
    };
    // Docusaurus wraps the page's own h1 in a <header> node (its contentTitle plugin runs
    // before ours). Without an h1 the theme draws the title above the content, so the
    // line goes first, after any MDX imports.
    const header = tree.children.findIndex(
      (node) => node.type === "mdxJsxFlowElement" && node.name === "header",
    );
    let at = header + 1;
    if (header === -1) {
      at = 0;
      while (tree.children[at]?.type === "mdxjsEsm") at += 1;
    }
    tree.children.splice(at, 0, line);
  };
}
