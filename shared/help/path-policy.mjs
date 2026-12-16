/** Origin-form target only: preserve raw segments until the single slug decode.
 * Queries never decide existence. Shared by Vite and the help-only Pages adapter. */
export function helpPathDecision(rawTarget, slugs) {
  const queryAt = rawTarget.indexOf("?");
  const path = queryAt < 0 ? rawTarget : rawTarget.slice(0, queryAt);
  const query = queryAt < 0 ? "" : rawTarget.slice(queryAt);
  if (path === "/help/") return { kind: "redirect", location: `/help${query}` };
  if (!path.startsWith("/help/")) return { kind: "pass" };
  const segments = path.slice("/help/".length).split("/");
  const trailing = segments.length === 2 && segments[1] === "";
  if (segments.length !== 1 && !trailing) return { kind: "missing" };
  const rawSlug = segments[0];
  let slug;
  try { slug = decodeURIComponent(rawSlug); }
  catch { return { kind: "missing" }; }
  if (!/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(slug) || !slugs.includes(slug)) return { kind: "missing" };
  if (trailing) {
    return rawSlug === slug
      ? { kind: "redirect", location: `/help/${slug}${query}` }
      : { kind: "missing" };
  }
  return { kind: "pass" };
}
