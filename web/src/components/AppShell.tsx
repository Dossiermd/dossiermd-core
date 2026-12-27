import { useOutwardRefresh } from "@/lib/useOutwardRefresh";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import {
  Activity,
  BookOpen,
  CalendarDays,
  Check,
  ChevronDown,
  DropletIcon,
  Eye,
  Heart,
  Lock,
  LayoutGrid,
  LogOut,
  Menu,
  MessageSquare,
  Mic,
  Monitor,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Pill,
  Star,
  Plus,
  Settings,
  Sun,
  Syringe,
  Upload,
  X,
} from "lucide-react";
import { useQueries, useQuery } from "@tanstack/react-query";
import { Fragment, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { DisclaimerGate } from "@/components/DisclaimerGate";
import { useSettingsDraftGuard } from "@/components/settings/SettingsDraftGuard";
import { FamilyKeyChangeBanner } from "@/components/FamilyKeyChangeCard";
import { useSignOutConfirm } from "@/components/SignOutConfirm";
import { OfflineBanner } from "@/components/OfflineBanner";
import { WelcomeSetupProvider } from "@/components/WelcomeSetup";
import { ErrorBoundary } from "@/components/ErrorBoundary";
import { GeneratedAvatar } from "@/components/GeneratedAvatar";
import { RouteFocusFallback, RouteFocusProvider, useRouteFocus } from "@/components/RouteFocus";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { focusFirstAvailable } from "@dossiermd/shared/ui/focus";
import { GlobalSearch } from "@/components/GlobalSearch";
import { MemberAvatar } from "@/components/MemberAvatar";
import { NotificationsBell } from "@/components/NotificationsBell";
import { QuickActionsProvider, useQuickActions, type QuickAction } from "@/components/QuickActions";
import { VoiceAssistantDialog } from "@/components/VoiceAssistantDialog";
import { Button } from "@/components/ui/button";
import { LoadError, PageSkeleton } from "@/components/ui/feedback";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { hubPath } from "@/lib/hubEditor";
import { hubKeys } from "@/lib/useHubs";
import { api } from "@/lib/api";
import { inboxAttentionCount, waitingLabel } from "@/lib/inbox";
import { FamilyKeyGate } from "@/components/FamilyKeyGate";
import { useUnitCapabilities } from "@/lib/capabilities";
import { useFeatureFlags } from "@/lib/featureFlags";
import { MENU_GROUPS, navItemRoutes, primaryNavGroups, type NavItem } from "@/lib/nav";
import { getNavCollapsed, setNavCollapsed } from "@/lib/prefs";
import { useUnitRole } from "@/lib/roles";
import { cn, today } from "@/lib/utils";
import { familyHistoryPersonPath, personHistoryContext } from "@/lib/familyHistoryNavigation";
import { useActiveMember } from "@/providers/ActiveMemberProvider";
import { useAuth } from "@/providers/AuthProvider";
import { useTheme, type Theme } from "@/providers/ThemeProvider";
import { useUnit } from "@/providers/UnitProvider";
import { BrandMark } from "@dossiermd/shared/brand/BrandMark";
import { eeWeb } from "#extension/web";

const COLLAPSE_KEY = "mm-nav-collapsed";
const GROUPS_KEY = "mm-nav-open-sections";
const ALL_GROUP_TITLES = MENU_GROUPS.map((g) => g.title).filter((t): t is string => !!t);

function readCollapsed(): boolean {
  try {
    return localStorage.getItem(COLLAPSE_KEY) === "1";
  } catch {
    return false;
  }
}
function readOpenGroups(): Set<string> {
  try {
    const raw = localStorage.getItem(GROUPS_KEY);
    if (raw) return new Set(JSON.parse(raw) as string[]);
  } catch {
    /* ignore */
  }
  return new Set(ALL_GROUP_TITLES); // first run: every group expanded
}

// Badge urgency tone: overdue reminders read as ochre, notifications as clay.
const BADGE_TONE: Record<string, "clay" | "ochre"> = {
  "/reminders": "ochre",
  "/notifications": "clay",
  "/support": "clay",
};

/** A count pill (unread notifications / due reminders / unfiled email) — a dot in the collapsed
 *  rail. The number is visual; screen readers get "{n} waiting" in the expanded row (the
 *  collapsed rail's link carries its own aria-label). */
export function CountBadge({
  n,
  collapsed,
  tone,
}: {
  n: number;
  collapsed: boolean;
  tone: "clay" | "ochre";
}) {
  if (n <= 0) return null;
  const fill = tone === "ochre" ? "bg-ochre" : "bg-clay";
  if (collapsed)
    return <span className={cn("absolute right-1.5 top-1.5 size-2 rounded-full", fill)} aria-hidden />;
  return (
    <span
      className={cn(
        "ml-auto min-w-5 rounded-full px-1.5 text-center text-[11px] font-semibold text-background",
        fill,
      )}
    >
      <span aria-hidden="true">{n > 99 ? "99+" : n}</span>
      <span className="sr-only">{waitingLabel(n)}</span>
    </span>
  );
}

function navigationClick(onNavigate?: () => void) {
  return (event: MouseEvent<HTMLAnchorElement>) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    onNavigate?.();
  };
}

/** Brings the current page's row into view, so a page low in the menu still shows as selected.
 *  A starred hub has two such rows (its shortcut and Condition hubs): the first one wins. */
function KeepInView() {
  const mark = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const row = mark.current?.parentElement;
    if (row?.closest("nav")?.querySelector('[aria-current="page"]') !== row) return;
    // jsdom has no scrollIntoView.
    row?.scrollIntoView?.({ block: "nearest" });
  }, []);
  return <span ref={mark} className="hidden" />;
}

export function NavRow({
  item,
  collapsed,
  count,
  onNavigate,
  child = false,
}: {
  item: NavItem;
  collapsed: boolean;
  count: number;
  onNavigate?: () => void;
  /** A hub's page: no icon of its own, set on the hub's guide line. */
  child?: boolean;
}) {
  const { icon: Icon, label } = item;
  const tone = BADGE_TONE[item.to] ?? "clay";
  const countLabel = item.to === "/inbox" ? waitingLabel(count) : `${count} new`;
  return (
    <NavLink
      data-standalone-target
      to={item.to}
      end={item.end}
      onClick={navigationClick(onNavigate)}
      title={collapsed ? label : undefined}
      aria-label={collapsed ? `${label}${count > 0 ? `, ${countLabel}` : ""}` : undefined}
      className={({ isActive }) =>
        cn(
          // The current page is a raised paper row (a teal wash in dark mode) with teal, bolder
          // text. The other rows stay in ink, with quieter icons.
          "nav-row group/row min-w-[44px] relative flex scroll-my-10 items-center gap-3 rounded-xl text-sm transition-colors",
          collapsed ? "justify-center p-2" : "px-3 py-1.5",
          isActive
            ? "bg-card font-semibold text-primary shadow-card dark:bg-primary/20 dark:shadow-none"
            : cn("font-medium hover:bg-accent/60 hover:text-foreground", child ? "text-muted-foreground" : "text-foreground"),
        )
      }
    >
      {({ isActive }) => (
        <>
          {isActive && <KeepInView />}
          {!child && <Icon className={cn("size-4 shrink-0", !isActive && "text-muted-foreground")} />}
          {!collapsed && <span className="flex-1 truncate">{label}</span>}
          <CountBadge n={count} collapsed={collapsed} tone={tone} />
        </>
      )}
    </NavLink>
  );
}

/** A hub renders as a collapsible sub-menu: a single parent row (icon + label + caret) that
 *  expands to its child pages. It auto-opens when a child route is active, and the parent
 *  tints teal to show which hub you're in even while collapsed. In the icon rail (sidebar
 *  collapsed) there's no room to expand, so the child icons show directly. */
function HubGroup({
  item,
  collapsed,
  counts,
  onNavigate,
}: {
  item: NavItem;
  collapsed: boolean;
  counts: Record<string, number>;
  onNavigate?: () => void;
}) {
  const flag = useFeatureFlags();
  const { pathname } = useLocation();
  const children = (item.hub ?? []).filter((c) => flag(c.flag));
  const childActive = children.some((c) => pathname.startsWith(c.to));
  const [open, setOpen] = useState(childActive);
  // Keep the hub open when navigation lands on a child from elsewhere (search, deep link).
  useEffect(() => {
    if (childActive) setOpen(true);
  }, [childActive]);

  if (collapsed) {
    return (
      <div className="flex flex-col gap-0.5">
        {children.map((c) => (
          <NavRow
            key={c.to}
            item={{ to: c.to, label: c.label, icon: c.icon, flag: c.flag, end: c.end }}
            collapsed
            count={counts[c.to] ?? 0}
            onNavigate={onNavigate}
          />
        ))}
      </div>
    );
  }

  const { icon: Icon, label } = item;
  return (
    <div>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className={cn(
          "nav-row min-w-[44px] flex w-full items-center gap-3 rounded-xl px-3 py-1.5 text-sm font-medium transition-colors",
          childActive
            ? "text-primary"
            : "text-foreground hover:bg-accent/60",
        )}
      >
        <Icon className={cn("size-4 shrink-0", !childActive && "text-muted-foreground")} />
        <span className="flex-1 truncate text-left">{label}</span>
        <ChevronDown className={cn("size-3.5 shrink-0 opacity-60 transition", !open && "-rotate-90")} />
      </button>
      {open && (
        <div role="group" aria-label={label} className="ml-5 mt-0.5 flex flex-col gap-0.5 border-l border-foreground/15 pl-2">
          {children.map((c) => (
            <NavRow
              key={c.to}
              item={{ to: c.to, label: c.label, icon: c.icon, flag: c.flag, end: c.end }}
              collapsed={false}
              count={counts[c.to] ?? 0}
              onNavigate={onNavigate}
              child
            />
          ))}
        </div>
      )}
    </div>
  );
}

function NavItems({
  collapsed,
  openGroups,
  onToggleGroup,
  counts,
  onNavigate,
}: {
  collapsed: boolean;
  openGroups: Set<string>;
  onToggleGroup: (title: string) => void;
  counts: Record<string, number>;
  onNavigate?: () => void;
}) {
  const flag = useFeatureFlags();
  const { pathname } = useLocation();
  // Solo declutter: a 1-person unit gets "My profile" instead of a People list/tree
  // (the /people route itself redirects to the self person page — see PeoplePage).
  const capabilities = useUnitCapabilities();
  return (
    <nav className="flex flex-col gap-0.5" aria-label="Primary">
      {primaryNavGroups(flag, capabilities).map((group, gi) => {
        const items = group.items;
        if (items.length === 0) return null;
        const isActiveGroup = items.some((n) =>
          navItemRoutes(n).some((r) => (r === "/" ? pathname === "/" : pathname.startsWith(r))),
        );
        // The collapsed rail shows every icon; expanded honours each group's open/closed state
        // but always keeps the group containing the current page open.
        const open = collapsed || !group.title || openGroups.has(group.title) || isActiveGroup;
        return (
          <Fragment key={group.title ?? `g${gi}`}>
          <div
            className={cn(
              group.title && !collapsed && "mt-4",
              collapsed && gi > 0 && "mt-1 border-t border-border pt-1",
            )}
          >
            {group.title && !collapsed && (
              <button
                type="button"
                onClick={() => onToggleGroup(group.title!)}
                aria-expanded={open}
                className="nav-heading group/h min-w-[44px] flex w-full items-center justify-between px-3 py-1 text-[10px] font-semibold uppercase tracking-[0.14em] text-muted-foreground transition-colors hover:text-foreground"
              >
                {/* Label flush-left to the icon column; the caret is hidden when expanded
                    (revealed on hover) and shown rotated when collapsed, so it's not a
                    persistent indicator competing with the nav items. */}
                <span>{group.title}</span>
                <ChevronDown
                  className={cn(
                    "size-3 transition",
                    open ? "opacity-0 group-hover/h:opacity-70" : "-rotate-90 opacity-70",
                  )}
                />
              </button>
            )}
            {open && (
              <div className="flex flex-col gap-0.5">
                {items.map((item) =>
                  item.hub ? (
                    // A hub is a collapsible sub-menu — one tidy parent row that expands to its
                    // children (each still its own page). Auto-opens on the child you're on.
                    <HubGroup
                      key={item.label}
                      item={item}
                      collapsed={collapsed}
                      counts={counts}
                      onNavigate={onNavigate}
                    />
                  ) : (
                    <NavRow
                      key={item.to}
                      item={item}
                      collapsed={collapsed}
                      count={counts[item.to] ?? 0}
                      onNavigate={onNavigate}
                    />
                  ),
                )}
              </div>
            )}
          </div>
          {/* Starred condition hubs slot in right under the top block — the quick-access
              spot for "what matters most" (me.favorite_hubs, synced across devices). */}
          {gi === 0 && <FavoriteHubsGroup collapsed={collapsed} onNavigate={onNavigate} />}
          </Fragment>
        );
      })}
    </nav>
  );
}

/** The nav's "Shortcuts" group: one row per starred hub (a hub id, UUID or virtual) or — for a
 *  star saved before hubs — per starred condition record (which redirects to its first hub).
 *  Only renders with stars AND condition_hubs on; stale/foreign ids are dropped silently. */
function FavoriteHubsGroup({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const flag = useFeatureFlags();
  const { user } = useAuth();
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";
  const favs = user?.favorite_hubs ?? [];
  const enabled = !!activeUnit && favs.length > 0 && flag("condition_hubs");
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId],
    queryFn: ({ signal }) => api.listRecords(familyId, undefined, signal),
    enabled,
  });
  const recordIds = new Set((records.data ?? []).map((r) => r.id));
  const hubIds = enabled && records.isSuccess ? favs.filter((id) => !recordIds.has(id)) : [];
  const hubs = useQueries({
    queries: hubIds.map((id) => ({
      queryKey: hubKeys.hub(familyId, id),
      queryFn: () => api.getHub(familyId, id),
      retry: false,
      staleTime: 5 * 60_000,
    })),
  });
  if (!enabled) return null;
  const rows = favs
    .map((id) => {
      const rec = records.data?.find((r) => r.id === id);
      if (rec) return { key: id, to: `/condition/${rec.id}`, label: rec.title };
      const hub = hubs[hubIds.indexOf(id)]?.data;
      return hub ? { key: id, to: hubPath(hub.id), label: hub.title } : null;
    })
    .filter((r): r is { key: string; to: string; label: string } => !!r);
  if (rows.length === 0) return null;
  return (
    <div className={cn(!collapsed && "mt-4", collapsed && "mt-1 border-t border-border pt-1")}>
      {!collapsed && (
        <p className="px-3 py-1 text-[10px] font-semibold uppercase tracking-[0.14em] text-ink-3">Shortcuts</p>
      )}
      <div className="flex flex-col gap-0.5">
        {rows.map((r) => (
          <NavRow key={r.key} item={{ to: r.to, label: r.label, icon: Star }} collapsed={collapsed} count={0} onNavigate={onNavigate} />
        ))}
      </div>
    </div>
  );
}


function Brand({ collapsed = false, onNavigate }: { collapsed?: boolean; onNavigate?: () => void }) {
  return (
    <Link
      data-standalone-target
      to="/"
      onClick={navigationClick(onNavigate)}
      className={cn("flex min-h-[44px] min-w-[44px] items-center gap-2.5", collapsed ? "justify-center" : "px-1")}
      aria-label="DossierMD home"
    >
      <BrandMark boxed size={36} />
      {!collapsed && (
        <span className="text-[17px] font-semibold tracking-tight">
          Dossier<span className="text-primary">MD</span>
        </span>
      )}
    </Link>
  );
}

/** Pinned sidebar footer: labelled Settings, Help and Features shortcuts over the encryption note. */
function NavFooter({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const { pathname, hash } = useLocation();
  const onFeatures = pathname === "/settings" && hash === "#features";
  const items = [
    { to: "/settings", name: "Settings", label: "Settings", icon: Settings, active: pathname.startsWith("/settings") && !onFeatures },
    { to: "/help", name: "Help center", label: "Help", icon: BookOpen, active: pathname.startsWith("/help") },
    { to: "/settings#features", name: "More features", label: "Features", icon: LayoutGrid, active: onFeatures },
  ];
  return (
    <div className="mt-2 border-t border-foreground/10 pt-2">
      <div className={collapsed ? "flex flex-col items-center gap-0.5" : "grid grid-cols-3 gap-1"}>
        {items.map(({ to, name, label, icon: Icon, active }) => (
          <Link
            key={to}
            data-standalone-target
            to={to}
            title={collapsed ? name : undefined}
            aria-label={name}
            aria-current={active ? "page" : undefined}
            onClick={navigationClick(onNavigate)}
            className={cn(
              "nav-tab flex min-h-[44px] min-w-[44px] flex-col items-center justify-center gap-1 rounded-xl text-xs transition-colors",
              !collapsed && "py-1.5",
              active
                ? "bg-card font-semibold text-primary shadow-card dark:bg-primary/20 dark:shadow-none"
                : "font-medium text-muted-foreground hover:bg-accent/60 hover:text-foreground",
            )}
          >
            <Icon className="size-[18px]" />
            {!collapsed && label}
          </Link>
        ))}
      </div>
      <Link
        data-standalone-target
        to="/help/how-encryption-works"
        onClick={navigationClick(onNavigate)}
        title="Encrypted with a key unique to your family. Learn how DossierMD accesses your data."
        aria-label="Encrypted with a key unique to your family. Learn how DossierMD accesses your data."
        className="mt-1 flex min-h-8 items-center justify-center gap-1.5 rounded-xl text-xs font-medium text-primary transition-colors hover:bg-accent/60"
      >
        <Lock className="size-3.5" />
        {!collapsed && "Encrypted"}
      </Link>
    </div>
  );
}

const THEME_OPTIONS: { value: Theme; label: string; icon: typeof Sun }[] = [
  { value: "light", label: "Light", icon: Sun },
  { value: "dark", label: "Dark", icon: Moon },
  { value: "system", label: "System", icon: Monitor },
];

/** The header "quick add" (+) — the design's teal action button. Opens a menu of the most
 *  common create flows; selecting one opens that item's logging dialog **right here** (no
 *  page redirect). A reading or a dose opens on the header's active person; intimacy stays
 *  the caller's own, and a person, document or event isn't one person's. The exception is
 *  "Add a medication", which goes to the active person's Medications page and opens the
 *  page's own add dialog — one add form, not a second copy here. The dialogs themselves live
 *  once in `QuickActionsProvider` and are shared with the ⌘K command palette, so a feature
 *  has exactly one logging modal. */
function QuickAdd() {
  const launcher = useRef<HTMLButtonElement>(null);
  const handingOff = useRef(false);
  const flag = useFeatureFlags();
  const openAction = useQuickActions();
  const { members, activeMemberId } = useActiveMember();
  const active = members.find((m) => m.id === activeMemberId);

  const actions: { key: QuickAction; label: string; icon: typeof Plus; flag?: string }[] = [
    { key: "measurement", label: "Log a reading", icon: Activity },
    { key: "dose", label: "Log a dose", icon: Syringe },
    { key: "sleep", label: "Log sleep", icon: Moon, flag: "sleep" },
    { key: "document", label: "Upload a document", icon: Upload, flag: "documents" },
    { key: "medication", label: "Add a medication", icon: Pill, flag: "medications" },
    { key: "event", label: "New calendar event", icon: CalendarDays },
    { key: "cycle", label: "Log a cycle day", icon: DropletIcon, flag: "cycle" },
    { key: "intimacy", label: "Log intimacy", icon: Heart, flag: "intimacy_log" },
  ];

  return (
    <DropdownMenu onOpenChange={open => { if (open) handingOff.current = false; }}>
      <DropdownMenuTrigger asChild>
        <button
          ref={launcher}
          className="flex size-11 min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-xl bg-primary text-primary-foreground transition-opacity hover:opacity-90"
          aria-label="Quick add"
        >
          <Plus className="size-5" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-56" onCloseAutoFocus={event => { if (handingOff.current) event.preventDefault(); }}>
        <DropdownMenuLabel className="truncate">
          {members.length > 1 && active ? `Quick add · ${active.display_name}` : "Quick add"}
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        {actions
          .filter((a) => !a.flag || flag(a.flag))
          .map((a) => (
            <DropdownMenuItem key={a.key} onSelect={() => { handingOff.current = openAction(a.key, launcher); }}>
              <a.icon /> {a.label}
            </DropdownMenuItem>
          ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** Header person switcher + account menu. The trigger shows the **globally active person**
 *  (picked here, read by every member-scoped page — see `ActiveMemberProvider`); the dropdown
 *  switches person and holds the account actions (the design's single top-right control). */
function UserMenu() {
  const { user, logout } = useAuth();
  const draftGuard = useSettingsDraftGuard();
  const { askSignOut, signOutConfirm } = useSignOutConfirm();
  const { activeUnit } = useUnit();
  const { theme, setTheme } = useTheme();
  const navigate = useNavigate();
  const { members, activeMemberId, selectMember } = useActiveMember();
  const familyId = activeUnit?.id;
  // A relative opened from family history keeps the HISTORY SUBJECT in the header,
  // derived from the route (never written into the global selection); an unresolved context
  // shows neutral chrome rather than a misleading person.
  const location = useLocation();
  const historyContext = personHistoryContext(
    location.pathname,
    new URLSearchParams(location.search),
    members.map((m) => m.id),
  );
  const headerMemberId =
    historyContext.state === "valid" ? historyContext.subjectId
      : historyContext.state === "unresolved" ? ""
        : activeMemberId;
  const choosePerson = (id: string) => {
    selectMember(id);
    // A deliberate choice changes whose history it is; the inspected relative stays open.
    if (historyContext.state === "valid") navigate(familyHistoryPersonPath(historyContext.relativeId, id));
  };
  const [personFilter, setPersonFilter] = useState("");
  const [feedbackOpen, setFeedbackOpen] = useState(false);
  // In-app feedback goes to the operators of a hosted service. Without that flag (a
  // self-hosted core has no such route) the entry point is absent. Twins: Android
  // SettingsScreen, iOS SettingsScreen.
  // The dialog itself is hosted code: absent from a build without an extension whatever the flag says.
  const FeedbackDialog = eeWeb.FeedbackDialog;
  const feedbackOn = useFeatureFlags()("feedback") && FeedbackDialog !== null;
  const showFilter = members.length > 10;

  // Group the roster so a big household is scannable: you + other login members first, then
  // living relatives, then deceased last. Filtered by the type-ahead box when there are many.
  const personGroups = useMemo(() => {
    const q = personFilter.trim().toLowerCase();
    const shown = q ? members.filter((m) => m.display_name.toLowerCase().includes(q)) : members;
    const logins = shown
      .filter((m) => m.user_id && !m.is_deceased)
      .sort((a, b) => (a.user_id === user?.id ? -1 : b.user_id === user?.id ? 1 : 0));
    const living = shown.filter((m) => !m.user_id && !m.is_deceased);
    const deceased = shown.filter((m) => m.is_deceased);
    return [
      { label: "You & logins", items: logins },
      { label: "Relatives", items: living },
      { label: "In memory", items: deceased },
    ].filter((g) => g.items.length > 0);
  }, [members, personFilter, user?.id]);

  if (!user) return null;
  // The active person drives the chrome (avatar + name); falls back to the logged-in user
  // before members load. Avatars use the same generated identity as everywhere else.
  const active = members.find((m) => m.id === headerMemberId);
  const triggerAvatar =
    active && familyId ? (
      <MemberAvatar
        familyId={familyId}
        memberId={active.id}
        name={active.display_name}
        hasPhoto={active.has_photo}
        photoScanStatus={active.photo_scan_status}
        className="size-8 text-xs"
      />
    ) : (
      <GeneratedAvatar name={user.display_name} className="size-8 text-xs" />
    );
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          className={cn(
            "flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center gap-2 rounded-full border border-border bg-card p-1 transition-colors hover:bg-accent sm:pr-2.5",
            members.length > 1 && "pr-2",
          )}
          aria-label="Switch person and account menu"
        >
          {triggerAvatar}
          <span
            className={cn(
              "truncate text-[12.5px] font-semibold",
              members.length > 1 ? "block max-w-[6.5rem] sm:max-w-[10rem]" : "hidden max-w-[10rem] sm:block",
            )}
          >
            {active?.display_name ?? user.display_name}
          </span>
          {active?.is_deceased && (
            <span className="hidden rounded-full bg-muted px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground sm:inline">
              Deceased
            </span>
          )}
          <ChevronDown className="hidden size-4 text-ink-3 sm:block" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="max-h-[78vh] w-64 overflow-y-auto">
        {members.length > 1 && (
          <>
            <DropdownMenuLabel className="pb-0.5 text-[10px] uppercase tracking-[0.12em]">
              Switch person
            </DropdownMenuLabel>
            {showFilter && (
              <div className="px-2 py-1.5">
                <input
                  type="text"
                  value={personFilter}
                  onChange={(e) => setPersonFilter(e.target.value)}
                  // Stop printable keys reaching Radix's item typeahead (so they only edit the box);
                  // arrows/Enter/Escape still bubble for keyboard navigation.
                  onKeyDown={(e) => {
                    if (e.key.length === 1) e.stopPropagation();
                  }}
                  placeholder="Filter people…"
                  aria-label="Filter people"
                  className="w-full rounded-md border border-border bg-background px-2 py-1 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
                />
              </div>
            )}
            {personGroups.length === 0 ? (
              <p className="px-2 py-1.5 text-sm text-muted-foreground">No people match.</p>
            ) : (
              personGroups.map((group) => (
                <div key={group.label}>
                  <DropdownMenuLabel className="pb-0 pt-1.5 text-[9.5px] font-medium uppercase tracking-[0.12em] text-ink-3">
                    {group.label}
                  </DropdownMenuLabel>
                  {group.items.map((m) => (
                    <DropdownMenuItem
                      key={m.id}
                      onSelect={() => choosePerson(m.id)}
                      className={m.id === headerMemberId ? "bg-accent text-accent-foreground" : ""}
                    >
                      {familyId && (
                        <MemberAvatar
                          familyId={familyId}
                          memberId={m.id}
                          name={m.display_name}
                          hasPhoto={m.has_photo}
                          photoScanStatus={m.photo_scan_status}
                          className="size-5 text-[8px]"
                          decorative
                        />
                      )}
                      <span className="min-w-0 flex-1 truncate">{m.display_name}</span>
                      {m.user_id === user.id && (
                        <span className="text-[10px] font-medium text-ink-3">You</span>
                      )}
                      {m.id === headerMemberId && <Check className="size-4 shrink-0" />}
                    </DropdownMenuItem>
                  ))}
                </div>
              ))
            )}
            <DropdownMenuSeparator />
          </>
        )}
        <DropdownMenuLabel>
          <span className="block text-[10px] font-normal uppercase tracking-[0.12em] text-ink-3">
            Signed in as
          </span>
          <span className="block text-sm font-medium text-foreground">{user.display_name}</span>
          {user.email}
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuLabel className="pb-0.5 pt-1.5 text-[10px] uppercase tracking-[0.12em]">
          Appearance
        </DropdownMenuLabel>
        {THEME_OPTIONS.map(({ value, label, icon: Icon }) => (
          <DropdownMenuItem
            key={value}
            onSelect={() => setTheme(value)}
            className={theme === value ? "bg-accent text-accent-foreground" : ""}
          >
            <Icon /> {label}
          </DropdownMenuItem>
        ))}
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => navigate("/settings")}>
          <Settings /> Settings
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => navigate("/security")}>
          <Lock /> Security
        </DropdownMenuItem>
        {feedbackOn && (
          <DropdownMenuItem onSelect={() => setFeedbackOpen(true)}>
            <MessageSquare /> Send feedback
          </DropdownMenuItem>
        )}
        <DropdownMenuItem
          onSelect={() => {
            const leave = () => { logout(); navigate("/login"); };
            askSignOut(() => { if (draftGuard) draftGuard.requestLeave(leave); else leave(); });
          }}
        >
          <LogOut /> Sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
      {signOutConfirm}
      {feedbackOn && FeedbackDialog && <FeedbackDialog open={feedbackOpen} onOpenChange={setFeedbackOpen} />}
    </DropdownMenu>
  );
}

/** The authenticated app chrome (sidebar + header). Normally renders the routed
 *  `<Outlet />`; pass `children` to render arbitrary content inside the same shell —
 *  used by the Help center so logged-in help looks integrated, not like a separate site. */
export function AppShell({ children }: { children?: ReactNode } = {}) {
  const { user } = useAuth();
  const { activeUnit } = useUnit();
  // A referral code kept at sign-up is claimed once signed in (hosted only).
  const ReferralClaim = eeWeb.signupReferral?.Claim ?? null;
  return (
    <RouteFocusProvider key={`${user?.id}:${activeUnit?.id}`}>
      <AppShellContent>{children}</AppShellContent>
      {ReferralClaim && !user?.is_demo && <ReferralClaim />}
    </RouteFocusProvider>
  );
}

function AppShellContent({ children }: { children?: ReactNode }) {
  const [mobileOpen, setMobileOpen] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const desktopNav = useRef<HTMLElement>(null);
  const drawerReturn = useRef<HTMLElement | null>(null);
  const drawerNavigating = useRef(false);
  const releaseDrawer = useRef<((discard?: boolean) => void) | null>(null);
  const { fallbackRef, requestHeadingFocus, deferHeadingFocus } = useRouteFocus();
  const [voiceOpen, setVoiceOpen] = useState(false);
  const [collapsed, setCollapsedState] = useState(readCollapsed);
  const [openGroups, setOpenGroups] = useState<Set<string>>(readOpenGroups);
  const location = useLocation();
  const { pathname } = location;
  const { activeUnit } = useUnit();
  const { canEdit, canManage: canManageUnit } = useUnitRole();
  const { user, logout } = useAuth();
  const flag = useFeatureFlags();
  // The demo session is a viewer with its own banner — the banner supersedes the chip.
  const isDemo = !!user?.is_demo;
  const familyId = activeUnit?.id;
  // ADR-0061: prepare sealed scheduled runs and emergency copies in the background (never in the demo).
  // Only an owner/admin can set a grant's next key epoch; for anyone else that item waits.
  useOutwardRefresh(isDemo ? null : familyId, canManageUnit && user ? { id: user.id, email: user.email } : null);

  const closeDrawerForNavigation = () => {
    drawerNavigating.current = true;
    setMobileOpen(false);
  };
  const previousLocation = useRef(location);
  useEffect(() => {
    if (previousLocation.current !== location && mobileOpen) closeDrawerForNavigation();
    previousLocation.current = location;
  }, [location, mobileOpen]);
  useEffect(() => {
    const desktop = window.matchMedia("(min-width:1024px)");
    // Chrome can blur a sidebar row that just became display:none (focus fixup) BEFORE the media
    // query reports its change, so "the sidebar held focus" is the last focusin, not only
    // activeElement. Twin: viewer/src/shell/Shell.tsx (seen in its file:// suite).
    let sidebarHeldFocus = false;
    // The same fixup in the other direction: the trigger of a closed drawer becomes display:none
    // when the viewport widens, and Chrome may drop its focus before the change is reported.
    let menuHeldFocus = false;
    const trackFocus = (event: FocusEvent) => {
      sidebarHeldFocus = !!desktopNav.current?.contains(event.target as Node | null);
      menuHeldFocus = event.target === menuButton.current;
    };
    document.addEventListener("focusin", trackFocus);
    const changeLayout = () => {
      if (!desktop.matches) {
        const active = document.activeElement;
        if (desktopNav.current?.contains(active) || (sidebarHeldFocus && (active === null || active === document.body))) {
          focusFirstAvailable([menuButton.current, fallbackRef.current]);
        }
        return;
      }
      drawerReturn.current = desktopNav.current?.querySelector<HTMLElement>('[aria-current="page"]') ?? fallbackRef.current;
      // A dismissed drawer has no further close event to move its now-hidden trigger's focus.
      const active = document.activeElement;
      if (active === menuButton.current || (menuHeldFocus && (active === null || active === document.body))) {
        focusFirstAvailable([drawerReturn.current, fallbackRef.current]);
      }
      setMobileOpen(false);
    };
    desktop.addEventListener("change", changeLayout);
    return () => {
      desktop.removeEventListener("change", changeLayout);
      document.removeEventListener("focusin", trackFocus);
    };
  }, [fallbackRef]);
  useEffect(() => () => { releaseDrawer.current?.(); }, []);

  // The pinned header block is taller than 64 px when it wraps (320 px wide, a 24 px root font, the
  // demo or offline banner). Publish its height so `html { scroll-padding-top }` (index.css) keeps a
  // control that was scrolled or focused into view from landing underneath it (WCAG 2.4.11).
  const pinnedHeader = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const block = pinnedHeader.current;
    if (!block) return;
    const root = document.documentElement;
    const publish = () => root.style.setProperty("--pinned-header-height", `${Math.ceil(block.getBoundingClientRect().height)}px`);
    publish();
    if (typeof ResizeObserver === "undefined") return () => root.style.removeProperty("--pinned-header-height");
    const observer = new ResizeObserver(publish);
    observer.observe(block);
    return () => { observer.disconnect(); root.style.removeProperty("--pinned-header-height"); };
  }, []);

  const setCollapsed = (v: boolean) => {
    setCollapsedState(v);
    setNavCollapsed(v); // persists + notifies (so the Settings toggle stays in sync)
  };
  // React to the default being changed from Settings (or another tab).
  useEffect(() => {
    const sync = () => setCollapsedState(getNavCollapsed());
    window.addEventListener("mm-prefs", sync);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener("mm-prefs", sync);
      window.removeEventListener("storage", sync);
    };
  }, []);
  const toggleGroup = (title: string) =>
    setOpenGroups((prev) => {
      const next = new Set(prev);
      if (next.has(title)) next.delete(title);
      else next.add(title);
      try {
        localStorage.setItem(GROUPS_KEY, JSON.stringify([...next]));
      } catch {
        /* ignore */
      }
      return next;
    });

  // At-a-glance badge counts: unread notifications + reminders due/overdue. Shared query keys
  // with the bell + dashboard so they dedupe rather than refetch.
  const notifications = useQuery({
    queryKey: ["notifications", familyId],
    queryFn: () => api.listNotifications(familyId!),
    enabled: !!familyId,
    staleTime: 30_000,
  });
  const events = useQuery({
    queryKey: ["events", familyId, "scheduled"],
    queryFn: () => api.listEvents(familyId!, { status: "scheduled" }),
    enabled: !!familyId,
    staleTime: 60_000,
  });
  // Unread counts of hosted entries (Support), from `#extension/web`; none in a build without an extension.
  const eeCounts = eeWeb.useNavCounts();
  // Inbox (email in) — unfiled forwarded emails. Family-scoped key shared with the Inbox page, so
  // the family `inbox` realtime event refreshes it. Gated like Support (resolved flag) and on
  // write access (viewers get no address) — except the demo visitor, who reads the seeded Inbox.
  const inboxCounts = useFeatureQuery(["email_in"], {
    queryKey: ["inbox", familyId, "counts"],
    queryFn: ({ signal }) => api.inboxCounts(familyId!, signal),
    enabled: !!familyId && (canEdit || isDemo) && flag("email_in"),
    staleTime: 60_000,
  });
  const todayIso = today();
  const counts: Record<string, number> = {
    "/notifications": notifications.data?.filter((n) => !n.read).length ?? 0,
    "/reminders": events.data?.filter((e) => e.scheduled_for <= todayIso).length ?? 0,
    "/inbox": inboxAttentionCount(inboxCounts.data),
    ...eeCounts,
  };

  return (
    <QuickActionsProvider>
    {/* First-run setup is a page of its own, so it wraps the whole shell and stands in for it. Not
        tied to one route: it opens the moment a fresh account accepts the disclaimer, wherever
        they landed, and is not remounted on a navigation. */}
    <WelcomeSetupProvider>
    <div className="min-h-screen bg-background">
      <DisclaimerGate />
      <a href="#main" className="skip-link">
        Skip to content
      </a>

      {/* Desktop sidebar */}
      <aside
        ref={desktopNav}
        className={cn(
          "fixed inset-y-0 left-0 hidden flex-col border-r border-border bg-sidebar py-[18px] transition-[width] lg:flex",
          collapsed ? "w-16 px-2" : "w-64 px-3.5",
        )}
      >
        <div
          className={cn(
            "pb-2",
            collapsed ? "flex flex-col items-center gap-2" : "flex items-center justify-between gap-2 px-1",
          )}
        >
          <Brand collapsed={collapsed} />
          <button
            type="button"
            onClick={() => setCollapsed(!collapsed)}
            title={collapsed ? "Expand menu" : "Collapse menu"}
            aria-label={collapsed ? "Expand menu" : "Collapse menu"}
            className="flex size-11 min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-accent/60 hover:text-foreground"
          >
            {collapsed ? <PanelLeftOpen className="size-[18px]" /> : <PanelLeftClose className="size-[18px]" />}
          </button>
        </div>
        <div
          className="dmd-scroll-surface mt-3 min-h-0 flex-1 overflow-y-auto"
        >
          <NavItems
            collapsed={collapsed}
            openGroups={openGroups}
            onToggleGroup={toggleGroup}
            counts={counts}
          />
        </div>
        <NavFooter collapsed={collapsed} />
      </aside>

      {/* Mobile drawer (always full labels) */}
      <Dialog open={mobileOpen} onOpenChange={setMobileOpen} returnFocusRef={drawerReturn} fallbackFocusRef={fallbackRef}>
          <DialogContent hideClose aria-describedby={undefined}
            className="inset-y-0 left-0 flex h-dvh max-h-dvh w-64 max-w-[calc(100%-2rem)] translate-x-0 translate-y-0 flex-col gap-0 overflow-hidden rounded-none border-r bg-sidebar px-4 py-5 data-[state=open]:animate-none"
            onCloseAutoFocus={event => {
              if (drawerNavigating.current) {
                event.preventDefault();
                requestHeadingFocus();
              }
              releaseDrawer.current?.(!drawerNavigating.current);
              releaseDrawer.current = null;
            }}>
            <DialogTitle className="sr-only">Navigation</DialogTitle>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Brand onNavigate={closeDrawerForNavigation} />
              <Button variant="ghost" size="icon" onClick={() => setMobileOpen(false)} aria-label="Close menu">
                <X />
              </Button>
            </div>
            <div className="dmd-scroll-surface mt-6 min-h-0 flex-1 overflow-y-auto">
              <NavItems
                collapsed={false}
                openGroups={openGroups}
                onToggleGroup={toggleGroup}
                counts={counts}
                onNavigate={closeDrawerForNavigation}
              />
            </div>
            <NavFooter collapsed={false} onNavigate={closeDrawerForNavigation} />
          </DialogContent>
      </Dialog>

      <div className={collapsed ? "lg:pl-16" : "lg:pl-64"}>
        {/* The header (and the banners above it) sticks as one block, so they stack rather
            than overlap — the offline strip rides here with the demo one for that reason. */}
        <div ref={pinnedHeader} className="sticky top-0 z-30">
        <OfflineBanner />
        <FamilyKeyChangeBanner />
        {isDemo && (
          <div
            role="status"
            className="flex flex-wrap items-center justify-center gap-x-3 gap-y-0.5 border-b border-primary/20 bg-primary/10 px-4 py-1.5 text-[12.5px] font-medium backdrop-blur"
          >
            <span>You&rsquo;re exploring a live demo — read only.</span>
            <button
              type="button"
              className="font-semibold text-primary hover:underline"
              onClick={() => {
                // /register is a PublicOnly route (redirects any authenticated session),
                // so drop the demo tokens first and hard-navigate — same as "Exit demo" —
                // which also guarantees a clean query cache for the new account. logout(), not a
                // bare clearTokens(): leaving is not an involuntary "You've been signed out".
                logout();
                window.location.assign("/register");
              }}
            >
              Create your own account
            </button>
            <span aria-hidden className="text-muted-foreground">
              ·
            </span>
            <button
              type="button"
              className="font-semibold text-muted-foreground hover:text-foreground hover:underline"
              onClick={() => {
                // Drop the shared demo tokens and leave via a hard navigation so every
                // provider (auth, unit, query cache) starts clean on the login page (logout(), so
                // it isn't announced as an involuntary sign-out).
                logout();
                window.location.assign("/login");
              }}
            >
              Exit demo
            </button>
          </div>
        )}
        <header className="flex min-h-16 flex-wrap items-center gap-1 border-b border-border bg-background/80 px-3 py-2 backdrop-blur sm:gap-3 sm:px-7">
          <Button
            ref={menuButton}
            variant="ghost"
            size="icon"
            className="shrink-0 lg:hidden"
            onClick={() => {
              drawerNavigating.current = false;
              drawerReturn.current = menuButton.current;
              releaseDrawer.current?.();
              releaseDrawer.current = deferHeadingFocus();
              setMobileOpen(true);
            }}
            aria-label="Open menu"
          >
            <Menu />
          </Button>
          <div className="min-w-0 sm:flex-1">
            <GlobalSearch />
          </div>
          <div className="flex min-w-0 flex-1 flex-wrap items-center justify-end gap-1 sm:flex-initial sm:gap-2.5">
            {/* Read-only viewers get a status chip instead of the create button (the
                demo banner already says read-only, so no chip for a demo session). */}
            {!canEdit && !isDemo && (
              <span
                aria-label="You have view-only access to this family"
                title="You have view-only access to this family"
                className="inline-flex items-center gap-1.5 rounded-full bg-muted px-2.5 py-1 text-[11px] font-semibold text-muted-foreground"
              >
                <Eye className="size-3.5" aria-hidden />
                View only
              </span>
            )}
            {/* Voice quick-entry — a header assist action like search (not a nav page). Shown
                only when the operator flag is on; for the read-only demo it's visible but
                disabled (server denies demo writes), mirroring how write affordances handle demo. */}
            {flag("voice") && canEdit && (
              <button
                type="button"
                onClick={() => setVoiceOpen(true)}
                aria-label="Voice quick-entry"
                title="Voice quick-entry"
                className="flex size-11 min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-xl border border-border bg-card text-foreground transition-colors hover:bg-accent"
              >
                <Mic className="size-5" />
              </button>
            )}
            {flag("voice") && isDemo && (
              <button
                type="button"
                disabled
                aria-label="Voice quick-entry — disabled in the read-only demo"
                title="Voice logging is disabled in the read-only demo"
                className="flex size-11 min-h-[44px] min-w-[44px] shrink-0 cursor-not-allowed items-center justify-center rounded-xl border border-border bg-card text-muted-foreground opacity-50"
              >
                <Mic className="size-5" />
              </button>
            )}
            <NotificationsBell />
            {canEdit && <QuickAdd />}
            <UserMenu />
          </div>
        </header>
        </div>
        {/* Mounted once (controlled) so there's a single voice surface app-wide. */}
        <VoiceAssistantDialog open={voiceOpen} onOpenChange={setVoiceOpen} />

        <main id="main" className="mx-auto max-w-7xl px-4 py-8 sm:px-7">
          <RouteFocusFallback />
          {inboxCounts.isError && !inboxCounts.data && (canEdit || isDemo) && flag("email_in") && (
            <LoadError
              variant="inline"
              title="Couldn't load your Inbox."
              onRetry={() => void inboxCounts.refetch()}
              retrying={inboxCounts.isFetching}
              className="mb-4"
            />
          )}
          {/* Keyed by route so navigating away clears a crashed page. */}
          <ErrorBoundary key={pathname}>
            <FamilyKeyGate familyId={familyId}><Suspense fallback={<PageSkeleton />}>{children ?? <Outlet />}</Suspense></FamilyKeyGate>
          </ErrorBoundary>
        </main>
      </div>
    </div>
    </WelcomeSetupProvider>
    </QuickActionsProvider>
  );
}
