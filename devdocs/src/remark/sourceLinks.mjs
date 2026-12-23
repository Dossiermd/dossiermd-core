// Rewrites source links written as `gh:<path>[#<definition>]` into links to the
// repository on GitHub. Pages link to code this way so the repository URL and branch
// live in one place. A definition is a name in the file (`open_family_cipher`, or
// `FamilyCipher.encrypt` inside a class, or `_collect:meal-photos/` for the one place in a long
// function that holds that code); its line is looked up at build time, so a page
// never holds a line number. `scripts/check-links.mjs` checks that every one exists.
//
//   [boundary.py](gh:app/security/boundary.py#open_family_cipher)
//   -> https://github.com/Dossiermd/dossiermd-core/blob/main/app/security/boundary.py#L1356
//
// A path that ends in "/" links to the directory view (tree/) instead of a file (blob/).

import { findAnchor } from "../../scripts/source-symbols.mjs";

export const REPO_URL = "https://github.com/Dossiermd/dossiermd-core";
export const BRANCH = "main";

export function sourceUrl(ref) {
  const [path, name] = ref.slice("gh:".length).split("#");
  const kind = path.endsWith("/") ? "tree" : "blob";
  const anchor = name ? `#L${findAnchor(path, name)}` : "";
  return `${REPO_URL}/${kind}/${BRANCH}/${path}${anchor}`;
}

function walk(node) {
  if (node.type === "link" && typeof node.url === "string" && node.url.startsWith("gh:")) {
    node.url = sourceUrl(node.url);
  }
  if (Array.isArray(node.children)) node.children.forEach(walk);
}

export default function sourceLinks() {
  return (tree) => walk(tree);
}
