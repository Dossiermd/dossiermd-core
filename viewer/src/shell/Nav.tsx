import { hubPath } from "@/lib/hubEditor";
import { FileText } from "lucide-react";
/**
 * The archive's sidebar — the app's nav, minus what isn't here.
 *
 * It is built from web's own `NAV_GROUPS` (imported, not copied, so the two can't drift)
 * and then filtered twice:
 *
 *   1. **Does this build have the page?** An item renders only if `SECTIONS` registers a
 *      section for its route. A nav item with no section yet simply doesn't appear —
 *      better an honest short menu than a row that leads to "not found".
 *   2. **Could the exporting user see it?** `composeFlags` replays the export-time toggle
 *      snapshot, so the offline copy looks like the app they used. The nav footer says how
 *      many sections that hides and offers to show them — hiding must never mean
 *      unreachable in the copy of record.
 *
 * Hubs keep their collapsible sub-menus, a group with nothing visible renders nothing, and
 * Settings/Help (web's pinned footer routes) are dropped: neither exists offline.
 */
import { FOOTER_ROUTES, NAV_GROUPS, navItemVisible, type NavItem } from "@/lib/nav";
import { soloMembers } from "@/lib/solo";
import { cn } from "@/lib/utils";
import { Badge } from "@dossiermd/shared/ui/badge";
import { ChevronDown, Star } from "lucide-react";
import { Fragment, useEffect, useState } from "react";
import { NavLink, useLocation } from "react-router-dom";
import { useBoot, useDataset, useViewerContext } from "~/data/hooks";
import { SECTIONS, sectionForRoute, type SectionDef } from "~/registry";
import { composeFlags, flagKeys } from "./flags";
import { useReveal } from "./reveal";

interface Row {
  to: string;
  label: string;
  icon: NavItem["icon"];
  end?: boolean;
  /** Hidden by the export-time snapshot, and only showing because reveal is on. */
  hidden: boolean;
}

type Entry =
  | { kind: "row"; key: string; row: Row }
  | { kind: "hub"; key: string; label: string; icon: NavItem["icon"]; rows: Row[] };

interface Group {
  title: string | null;
  entries: Entry[];
}

/**
 * Turn the app's nav into this build's nav.
 *
 * Pure and exported so the shape is unit-testable without a router: given the sections a
 * build registers and a composed flag function, exactly which rows appear?
 */
export function buildNavGroups(options: {
  sections: SectionDef[];
  flag: (key: string) => boolean;
  hiddenKeys: string[];
  /** Solo declutter: a one-person unit sees "My profile" instead of a People list. */
  soloProfileRoute?: string | null;
}): { groups: Group[]; hiddenCount: number } {
  const { sections, flag, hiddenKeys, soloProfileRoute } = options;
  // A row points at the SECTION's own address, not at the app's. The two are usually the
  // same, but `navRoute` exists precisely for the cases where they aren't (the report lives
  // at `/report` and fulfils the app's `/reports`) — linking to the app's route there would
  // land the reader on "nothing at this address".
  const registered = (route: string) => sectionForRoute(route, sections);
  const isHidden = (key?: string) => !!key && hiddenKeys.includes(key);
  let hiddenCount = 0;

  const groups = NAV_GROUPS.map((group) => {
    const entries: Entry[] = [];
    for (const item of group.items) {
      if (FOOTER_ROUTES.includes(item.to)) continue;

      if (item.hub) {
        const children = item.hub
          .map((child) => ({ child, section: registered(child.to) }))
          .filter((pair): pair is { child: typeof pair.child; section: SectionDef } => !!pair.section);
        for (const { child } of children) if (isHidden(child.flag)) hiddenCount += 1;
        const rows = children
          .filter(({ child }) => flag(child.flag))
          .map(({ child, section }) => ({
            to: section.path,
            label: child.label,
            icon: child.icon,
            end: child.end,
            hidden: isHidden(child.flag),
          }));
        if (rows.length > 0) {
          entries.push({ kind: "hub", key: item.label, label: item.label, icon: item.icon, rows });
        }
        continue;
      }

      const section = registered(item.to);
      if (!section) continue;
      if (isHidden(item.flag)) hiddenCount += 1;
      if (!navItemVisible(item, flag)) continue;
      const solo = item.to === "/people" && soloProfileRoute ? soloProfileRoute : null;
      entries.push({
        kind: "row",
        key: item.to,
        row: {
          to: solo ?? section.path,
          label: solo ? "My profile" : item.label,
          icon: item.icon,
          end: solo ? undefined : item.end,
          hidden: isHidden(item.flag),
        },
      });
    }
    return { title: group.title, entries };
  }).filter((group) => group.entries.length > 0);

  return { groups, hiddenCount };
}

function NavRow({ row, onNavigate }: { row: Row; onNavigate?: () => void }) {
  const { icon: Icon, label } = row;
  return (
    <NavLink
      to={row.to}
      end={row.end}
      onClick={onNavigate}
      // `nav-row` lets web's high-contrast selected-row rules apply; 44 px matches web's rows.
      className={({ isActive }) =>
        cn(
          "nav-row relative flex min-h-[44px] items-center gap-3 rounded-xl px-3 py-2 text-sm font-medium transition-colors",
          isActive
            ? "bg-primary/10 text-primary dark:bg-primary/20"
            : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
        )
      }
    >
      <Icon className="size-4 shrink-0" aria-hidden />
      <span className="flex-1 truncate">{label}</span>
      {row.hidden && (
        <Badge variant="outline" className="shrink-0 px-1.5 py-0 text-[10px] text-ink-3">
          hidden
        </Badge>
      )}
    </NavLink>
  );
}

/** A hub is one parent row that expands to its child pages, auto-opening on the child
 *  you're already looking at (a deep link or a search result lands you inside one). */
function HubEntry({
  entry,
  onNavigate,
}: {
  entry: Extract<Entry, { kind: "hub" }>;
  onNavigate?: () => void;
}) {
  const { pathname } = useLocation();
  const childActive = entry.rows.some((row) => pathname.startsWith(row.to));
  const [open, setOpen] = useState(childActive);
  useEffect(() => {
    if (childActive) setOpen(true);
  }, [childActive]);

  const Icon = entry.icon;
  return (
    <div>
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        className={cn(
          "nav-row flex min-h-[44px] w-full items-center gap-3 rounded-xl px-3 py-2 text-sm font-medium transition-colors",
          childActive
            ? "text-primary"
            : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
        )}
      >
        <Icon className="size-4 shrink-0" aria-hidden />
        <span className="flex-1 truncate text-left">{entry.label}</span>
        <ChevronDown
          className={cn("size-3.5 shrink-0 opacity-60 transition", !open && "-rotate-90")}
          aria-hidden
        />
      </button>
      {open && (
        <div className="ml-3 mt-1 flex flex-col gap-1">
          {entry.rows.map((row) => (
            <NavRow key={row.to} row={row} onNavigate={onNavigate} />
          ))}
        </div>
      )}
    </div>
  );
}

/** Web's "Shortcuts" group: the condition hubs this person starred. The archive carries
 *  both the stars and the titles; hub ids and legacy record ids route to the same hub. A star
 *  absent from the archive was already
 *  dropped by the exporter — so whatever is here is openable. */
function ShortcutsGroup({
  flag,
  onNavigate,
}: {
  flag: (key: string) => boolean;
  onNavigate?: () => void;
}) {
  const boot = useBoot();
  const ctx = useViewerContext();
  const titles = boot?.favorite_hub_titles ?? {};
  const starred = (ctx?.favorite_hubs ?? []).filter((id) => titles[id]);
  if (!flag("condition_hubs") || starred.length === 0) return null;
  return (
    <div className="mt-3">
      <p className="px-3 py-1 text-[10px] font-semibold uppercase tracking-[0.14em] text-ink-3">
        Shortcuts
      </p>
      <div className="flex flex-col gap-1">
        {starred.map((id) => (
          <NavRow
            key={id}
            row={{ to: hubPath(id), label: titles[id], icon: Star, hidden: false }}
            onNavigate={onNavigate}
          />
        ))}
      </div>
    </div>
  );
}

export function Nav({
  sections = SECTIONS,
  onNavigate,
}: {
  sections?: SectionDef[];
  onNavigate?: () => void;
}) {
  const ctx = useViewerContext();
  const { reveal, setReveal } = useReveal();
  // The key universe follows the sections THIS nav was given, not the module-level registry:
  // a test (or a future partial build) that passes its own sections must count its own keys.
  const { flag, hiddenKeys } = composeFlags(ctx, reveal, flagKeys(sections));
  // Solo declutter mirrors web: one seat, one person → People management is a dead end, so
  // the row becomes "My profile" and points straight at that person.
  const { rows: members } = useDataset("members");
  const selfId = members.find((m) => m.is_self)?.id ?? members[0]?.id;
  const soloProfileRoute =
    soloMembers(ctx?.usage) && selfId && sectionForRoute("/person/:id", sections)
      ? `/person/${selfId}`
      : null;
  const { groups, hiddenCount } = buildNavGroups({
    sections,
    flag,
    hiddenKeys,
    soloProfileRoute,
  });

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <nav className="dmd-scroll-surface flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto" aria-label="Primary">
        {sections.some(s => s.id === "record_explanations") && <NavRow row={{ to: "/record-explanations", label: "Saved explanations", icon: FileText, hidden: false }} onNavigate={onNavigate} />}
        {groups.map((group, index) => (
          <Fragment key={group.title ?? `group-${index}`}>
            <div className={cn(group.title && "mt-3")}>
              {group.title && (
                <p className="px-3 py-1 text-[10px] font-semibold uppercase tracking-[0.14em] text-ink-3">
                  {group.title}
                </p>
              )}
              <div className="flex flex-col gap-1">
                {group.entries.map((entry) =>
                  entry.kind === "hub" ? (
                    <HubEntry key={entry.key} entry={entry} onNavigate={onNavigate} />
                  ) : (
                    <NavRow key={entry.key} row={entry.row} onNavigate={onNavigate} />
                  ),
                )}
              </div>
            </div>
            {index === 0 && <ShortcutsGroup flag={flag} onNavigate={onNavigate} />}
          </Fragment>
        ))}
      </nav>
      {(hiddenCount > 0 || reveal) && (
        <div className="mt-2 border-t border-border pt-2">
          <button
            type="button"
            onClick={() => setReveal(!reveal)}
            aria-pressed={reveal}
            className="min-h-[44px] w-full rounded-lg px-3 py-1.5 text-left text-[11px] font-medium text-muted-foreground transition-colors hover:bg-accent/60 hover:text-foreground"
          >
            {reveal
              ? "Hide again"
              : `${hiddenCount} section${hiddenCount === 1 ? "" : "s"} hidden — show`}
          </button>
        </div>
      )}
    </div>
  );
}
