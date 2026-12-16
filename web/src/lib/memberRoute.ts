import { useCallback, useEffect } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useActiveMember } from "@/providers/ActiveMemberProvider";

/**
 * Shared person state for every member-scoped page. The active person now comes from the
 * **global** selection (the header switcher, via `ActiveMemberProvider`); a `:memberId` path
 * segment or legacy `?member=<id>` query param still wins when present (so deep links stay
 * shareable) and is adopted back into the global selection on load. `selfId` is the final
 * fallback. `setMember` writes the selection into the URL *and* the global selection.
 *
 * This is the one chokepoint that makes the header switcher drive every page: the page
 * registers its URL navigator so the header can move whichever page is open, and reads the
 * global selection as its default instead of carrying its own picker.
 *
 * Most pages register a `/<base>/:memberId` route and use mode "path". Pages whose path
 * segment is already taken (Documents → `/documents/:documentId`; the measurements table
 * → `/measurements/table`) use mode "query" and keep the member in `?member=`.
 *
 * `allowAll` pages treat `""` as a valid "everyone" selection rather than falling back to the
 * active person (no page opts in today — AllergiesPage deliberately does not, see N10b).
 */
export function useMemberRoute(opts: {
  basePath: string;
  selfId: string;
  mode?: "path" | "query";
  allowAll?: boolean;
}): { activeMember: string; setMember: (id: string) => void } {
  const { basePath, selfId, mode = "path", allowAll = false } = opts;
  const params = useParams();
  const [search, setSearch] = useSearchParams();
  const navigate = useNavigate();
  const { activeMemberId, adoptMember, setPageNavigator } = useActiveMember();

  const fromUrl = (mode === "path" ? params.memberId : undefined) ?? search.get("member") ?? "";
  // URL deep link wins; else the global selection (the header switcher); else self. allowAll
  // pages keep "everyone" as their default rather than scoping to one person.
  const activeMember = fromUrl || (allowAll ? "" : activeMemberId || selfId);

  const setMember = useCallback(
    (id: string) => {
      adoptMember(id);
      if (mode === "query") {
        const next = new URLSearchParams(search);
        if (id) next.set("member", id);
        else next.delete("member");
        setSearch(next, { replace: true });
        return;
      }
      // Path mode: write the member into the path segment, preserving other query params
      // (e.g. `?metric=` on Measurements) but dropping the now-superseded legacy `member`.
      // Selecting "everyone" (id === "") drops back to the bare base path.
      const qs = new URLSearchParams(search);
      qs.delete("member");
      // An item belongs to its original person; a header switch opens the new person's page.
      // Twins: iOS routeReplacingMember / Android SupplementsScreen's preselectItemId scope.
      if (id !== activeMember) qs.delete("item");
      const rest = qs.toString();
      const suffix = rest ? `?${rest}` : "";
      navigate(id ? `${basePath}/${id}${suffix}` : `${basePath}${suffix}`, { replace: true });
    },
    [mode, basePath, search, navigate, setSearch, adoptMember, activeMember],
  );

  // Let the header switcher move *this* page (it calls the registered navigator).
  useEffect(() => {
    setPageNavigator(setMember);
    return () => setPageNavigator(null);
  }, [setMember, setPageNavigator]);

  // Adopt a deep-linked `:memberId` into the global selection so the header reflects it.
  useEffect(() => {
    if (fromUrl && fromUrl !== activeMemberId) adoptMember(fromUrl);
    // Only when the URL's member changes — not on every global-selection change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fromUrl]);

  return { activeMember, setMember };
}
