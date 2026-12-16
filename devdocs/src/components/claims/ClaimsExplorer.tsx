import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import clsx from "clsx";
import useIsBrowser from "@docusaurus/useIsBrowser";
import { useLocation } from "@docusaurus/router";
import { parseClaims, type Claim, type ClaimStatus } from "./parseClaims";
import styles from "./ClaimsExplorer.module.css";

type StatusFilter = "all" | ClaimStatus;
interface Filters {
  query: string;
  status: StatusFilter;
  area: string;
}

const NO_FILTERS: Filters = { query: "", status: "all", area: "all" };

const STATUS_LABEL: Record<ClaimStatus, string> = {
  pinned: "Pinned by a test",
  unpinned: "Not yet pinned",
};

function matches(claim: Claim, f: Filters, skip?: keyof Filters): boolean {
  if (skip !== "area" && f.area !== "all" && claim.areaId !== f.area) return false;
  if (skip !== "status" && f.status !== "all" && claim.status !== f.status) return false;
  if (skip !== "query") {
    for (const token of f.query.toLowerCase().split(/\s+/)) {
      if (token && !claim.haystack.includes(token)) return false;
    }
  }
  return true;
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** Runs as a layout effect in the browser, where it is safe; a no-op during SSR. */
const useBrowserLayoutEffect = typeof window === "undefined" ? useEffect : useLayoutEffect;

function StatusBadge({ status }: { status: ClaimStatus }) {
  return (
    <span className={clsx(styles.badge, styles[`badge_${status}`])}>
      <svg className={styles.badgeIcon} viewBox="0 0 16 16" aria-hidden="true" focusable="false">
        {status === "pinned" ? (
          <>
            <circle cx="8" cy="8" r="7" fill="currentColor" />
            <path d="M4.8 8.3l2.1 2.1 4.3-4.6" fill="none" stroke="var(--claims-badge-ink)" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
          </>
        ) : (
          <>
            <circle cx="8" cy="8" r="6.2" fill="none" stroke="currentColor" strokeWidth="1.6" strokeDasharray="2.6 2.2" />
            <path d="M5.4 8h5.2" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
          </>
        )}
      </svg>
      {STATUS_LABEL[status]}
    </span>
  );
}

/**
 * The security claims index as a filterable explorer. It wraps the page's own Markdown: one
 * level-two heading and one table per area. Without JavaScript, and in the search index and
 * llms.txt, the page is those tables. In the browser it adds a summary, a search box, status
 * and area filters, a status badge and a permalink on each claim.
 */
export default function ClaimsExplorer({ children }: { children: ReactNode }) {
  const areas = useMemo(() => parseClaims(children), [children]);
  const claims = useMemo(() => areas.flatMap((a) => a.claims), [areas]);
  const enhanced = useIsBrowser();
  const { hash } = useLocation();
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [target, setTarget] = useState<string | null>(null);
  const pendingScroll = useRef<string | null>(null);
  const searchId = useId();

  const filtered = filters.query.trim() !== "" || filters.status !== "all" || filters.area !== "all";
  const shown = (c: Claim) => !enhanced || matches(c, filters);
  const shownCount = claims.filter(shown).length;
  const unpinned = claims.filter((c) => c.status === "unpinned");
  const pinnedCount = claims.length - unpinned.length;
  const statusCount = (s: StatusFilter) =>
    claims.filter((c) => matches(c, filters, "status") && (s === "all" || c.status === s)).length;
  const areaCount = (id: string) =>
    claims.filter((c) => matches(c, filters, "area") && (id === "all" || c.areaId === id)).length;
  const update = (patch: Partial<Filters>) => setFilters((f) => ({ ...f, ...patch }));

  // A link to one claim (#claim-…) highlights it, and clears any filter that hides it. It runs
  // when the hash changes, not on every re-render of the page content.
  const claimsRef = useRef(claims);
  claimsRef.current = claims;
  useEffect(() => {
    if (!enhanced) return;
    const id = decodeURIComponent(hash.replace(/^#/, ""));
    const claim = claimsRef.current.find((c) => c.id === id);
    setTarget(claim ? id : null);
    if (!claim) return;
    setFilters((f) => (matches(claim, f) ? f : NO_FILTERS));
    pendingScroll.current = id;
  }, [enhanced, hash]);

  // After the render that shows the target row: bring it into view and give it focus, so a
  // keyboard or screen-reader user lands on the claim the link named.
  useBrowserLayoutEffect(() => {
    const id = pendingScroll.current;
    const row = id ? document.getElementById(id) : null;
    if (!row || row.hidden) return;
    pendingScroll.current = null;
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    row.scrollIntoView({ block: "start", behavior: reduce ? "auto" : "smooth" });
    row.focus({ preventScroll: true });
  });

  return (
    <div className={clsx(styles.explorer, enhanced && styles.enhanced)}>
      {enhanced && (
        <div className={styles.panel}>
          <div className={styles.summary}>
            <p className={styles.stat}>
              <span className={styles.statNumber}>{claims.length}</span>
              <span className={styles.statLabel}>claims, in {plural(areas.length, "area")}</span>
            </p>
            <p className={clsx(styles.stat, styles.stat_pinned)}>
              <span className={styles.statNumber}>{pinnedCount}</span>
              <span className={styles.statLabel}>pinned by a named test</span>
            </p>
            <div className={clsx(styles.stat, styles.stat_unpinned)}>
              <p className={styles.statText}>
                <span className={styles.statNumber}>{unpinned.length}</span>
                <span className={styles.statLabel}>not yet pinned: no test found, so they rest on the code and on review</span>
              </p>
              {unpinned.length > 0 && (
                <button
                  type="button"
                  className={styles.statAction}
                  aria-pressed={filters.status === "unpinned" && filters.area === "all" && !filters.query}
                  onClick={() => setFilters({ ...NO_FILTERS, status: "unpinned" })}
                >
                  Show only these
                </button>
              )}
            </div>
            <div className={styles.meter} aria-hidden="true">
              <span className={styles.meterPinned} style={{ flexGrow: pinnedCount }} />
              <span className={styles.meterUnpinned} style={{ flexGrow: unpinned.length }} />
            </div>
          </div>

          <div className={styles.controls}>
            <div className={styles.search}>
              <label htmlFor={searchId} className={styles.controlLabel}>
                Search claims
              </label>
              <div className={styles.searchBox}>
                <svg className={styles.searchIcon} viewBox="0 0 16 16" aria-hidden="true" focusable="false">
                  <circle cx="7" cy="7" r="4.75" fill="none" stroke="currentColor" strokeWidth="1.5" />
                  <path d="M10.5 10.5l3 3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                </svg>
                <input
                  id={searchId}
                  type="search"
                  className={styles.searchInput}
                  placeholder="Claim, file or test name"
                  autoComplete="off"
                  spellCheck={false}
                  value={filters.query}
                  onChange={(e) => update({ query: e.target.value })}
                />
              </div>
            </div>

            <div className={styles.group} role="group" aria-labelledby={`${searchId}-status`}>
              <span id={`${searchId}-status`} className={styles.controlLabel}>
                Status
              </span>
              <div className={styles.segmented}>
                {(["all", "pinned", "unpinned"] as const).map((s) => (
                  <button
                    key={s}
                    type="button"
                    className={styles.segment}
                    aria-pressed={filters.status === s}
                    onClick={() => update({ status: s })}
                  >
                    {s === "all" ? "All" : s === "pinned" ? "Pinned" : "Not yet pinned"}
                    <span className={styles.count}>{statusCount(s)}</span>
                  </button>
                ))}
              </div>
            </div>

            <div className={clsx(styles.group, styles.areas)} role="group" aria-labelledby={`${searchId}-area`}>
              <span id={`${searchId}-area`} className={styles.controlLabel}>
                Area
              </span>
              <div className={styles.chips}>
                {[{ id: "all", title: "All areas" }, ...areas].map((a) => {
                  const n = areaCount(a.id);
                  return (
                    <button
                      key={a.id}
                      type="button"
                      className={clsx(styles.chip, n === 0 && styles.chipEmpty)}
                      aria-pressed={filters.area === a.id}
                      onClick={() => update({ area: a.id })}
                    >
                      {a.title}
                      <span className={styles.count}>{n}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          </div>

          <div className={styles.result}>
            <p className={styles.resultText} role="status">
              {filtered
                  ? `Showing ${shownCount} of ${plural(claims.length, "claim")}.`
                  : `Showing all ${plural(claims.length, "claim")}.`}
            </p>
            {filtered && (
              <button type="button" className={styles.clear} onClick={() => setFilters(NO_FILTERS)}>
                Clear filters
              </button>
            )}
          </div>
        </div>
      )}

      {areas.map((area) => {
        const visible = area.claims.filter(shown);
        const open = area.claims.filter((c) => c.status === "unpinned").length;
        return (
          <section key={area.id} className={styles.area} hidden={visible.length === 0}>
            {area.heading}
            {enhanced && (
              <p className={styles.areaMeta}>
                {visible.length < area.claims.length
                  ? `${visible.length} of ${plural(area.claims.length, "claim")} shown`
                  : plural(area.claims.length, "claim")}
                {" · "}
                {open === 0 ? "all pinned by a test" : `${open} not yet pinned`}
              </p>
            )}
            {area.extra}
            <div className={styles.tableWrap}>
              <table className={styles.table} aria-labelledby={area.id} role="table">
                <thead role="rowgroup">
                  <tr role="row">
                    {area.columns.map((col) => (
                      <th key={col} role="columnheader" scope="col">
                        {col}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody role="rowgroup">
                  {area.claims.map((claim) => (
                    <tr
                      key={claim.id}
                      id={claim.id}
                      role="row"
                      tabIndex={-1}
                      hidden={!shown(claim)}
                      className={clsx(
                        styles.row,
                        claim.status === "unpinned" && styles.row_unpinned,
                        target === claim.id && styles.row_target,
                      )}
                    >
                      {claim.cells.map((cell, i) => (
                        <td key={i} role="cell" data-label={area.columns[i]}>
                          {i === 0 ? (
                            <>
                              <span id={`${claim.id}-text`} className={styles.claimText}>
                                {cell}
                              </span>
                              {enhanced && (
                                <span className={styles.meta}>
                                  <StatusBadge status={claim.status} />
                                  <a
                                    className={styles.permalink}
                                    href={`#${claim.id}`}
                                    aria-label="Link to this claim"
                                    aria-describedby={`${claim.id}-text`}
                                  >
                                    <svg viewBox="0 0 16 16" aria-hidden="true" focusable="false">
                                      <path
                                        d="M6.8 9.2a2.6 2.6 0 0 0 3.7 0l2.2-2.2a2.6 2.6 0 0 0-3.7-3.7l-.9.9M9.2 6.8a2.6 2.6 0 0 0-3.7 0L3.3 9a2.6 2.6 0 0 0 3.7 3.7l.9-.9"
                                        fill="none"
                                        stroke="currentColor"
                                        strokeWidth="1.5"
                                        strokeLinecap="round"
                                      />
                                    </svg>
                                    Link
                                  </a>
                                </span>
                              )}
                            </>
                          ) : (
                            <span className={styles.value}>{cell}</span>
                          )}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        );
      })}

      {enhanced && shownCount === 0 && (
        <div className={styles.empty}>
          <p>No claim matches these filters.</p>
          <button type="button" className={styles.clear} onClick={() => setFilters(NO_FILTERS)}>
            Clear filters
          </button>
        </div>
      )}
    </div>
  );
}
