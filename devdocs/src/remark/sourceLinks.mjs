// Rewrites source links written as `gh:<path>[#L<n>[-L<m>]]` into links to the
// repository on GitHub. Pages link to code this way so the repository URL and branch
// live in one place. `scripts/check-links.mjs` checks that every path and line exists.
//
//   [boundary.py](gh:app/security/boundary.py#L40)
//   -> https://github.com/Dossiermd/dossiermd-core/blob/main/app/security/boundary.py#L40
//
// A path that ends in "/" links to the directory view (tree/) instead of a file (blob/).

export const REPO_URL = "https://github.com/Dossiermd/dossiermd-core";
export const BRANCH = "main";

export function sourceUrl(ref) {
  const path = ref.slice("gh:".length);
  const kind = path.split("#")[0].endsWith("/") ? "tree" : "blob";
  return `${REPO_URL}/${kind}/${BRANCH}/${path}`;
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
