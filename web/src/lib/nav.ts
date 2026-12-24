import {
  Activity,
  AlarmClock,
  Archive,
  Baby,
  Bell,
  BookOpen,
  Bot,
  CalendarDays,
  ClipboardList,
  Cross,
  DatabaseZap,
  Dna,
  DropletIcon,
  Dumbbell,
  FileText,
  FlaskConical,
  Heart,
  HeartHandshake,
  HeartPulse,
  History,
  House,
  Inbox,
  LayoutDashboard,
  LifeBuoy,
  Milk,
  Moon,
  Network,
  NotebookPen,
  Pill,
  Plane,
  Plug,
  Printer,
  Ruler,
  ScrollText,
  Settings,
  Share2,
  ShieldCheck,
  Sparkles,
  Stethoscope,
  Syringe,
  Tablets,
  TrendingUp,
  TriangleAlert,
  Upload,
  UserCog,
  Users,
  UtensilsCrossed,
  Wallet,
  Zap,
} from "lucide-react";

// Grouped navigation — a few labelled sections keep the (now long) list scannable
// instead of one flat run. `flag` (optional) gates an item on a feature flag (admin
// console); a section whose items are all flagged-off is hidden. Kept in lockstep with
// Android ui/AppRoot.kt ↔ iOS App/Navigation.swift.
export type NavPlacement = "primary" | "utility" | "pinned";
export type NavContext = { soloMembers: boolean; soloUsers: boolean };

export interface NavItem {
  to: string;
  label: string;
  icon: typeof HeartPulse;
  /** Required in the canonical registry; synthetic render rows inherit their parent's placement. */
  placement?: NavPlacement;
  flag?: string;
  /** Hub items render as a COLLAPSIBLE sub-menu: one parent row that expands to its child
   *  pages (each its own page + icon + flag), auto-opening on the active child. Visible when
   *  ANY child's flag is on. Mutually exclusive with `flag`. See `HubGroup`. `end` marks a
   *  child whose route is a PREFIX of its siblings' (e.g. an Overview at the hub root), so its
   *  active-highlight is exact-match only. */
  hub?: { to: string; label: string; flag: string; icon: typeof HeartPulse; end?: boolean }[];
  end?: boolean;
}

/** The one nav visibility rule (single flag, or any enabled hub child) — shared with
 *  the command palette so the two never disagree. */
export function navItemVisible(item: NavItem, flag: (key: string) => boolean): boolean {
  if (item.hub) return item.hub.some((c) => flag(c.flag));
  return !item.flag || flag(item.flag);
}

/** Routes this item claims (a hub owns all child routes) — drives group auto-open. */
export function navItemRoutes(item: NavItem): string[] {
  return item.hub ? item.hub.map((c) => c.to) : [item.to];
}

/** Old names that keep finding a renamed page in Go-to search. Twins: Android ui/AppRoot.kt ↔
 *  iOS App/Navigation.swift. */
const NAV_SEARCH_ALIASES: Record<string, string> = { "/treatments": "treatments" };

export function navAliasMatches(route: string, lowerQuery: string): boolean {
  return NAV_SEARCH_ALIASES[route]?.includes(lowerQuery) ?? false;
}

/** Presentation capabilities compose with the caller's operator/personal flag policy.
 *  Utilities stay available through their contextual entry points; this is not authorization.
 *  Twins: Android ui/AppRoot.kt ↔ iOS App/Navigation.swift. */
export function navItemAvailable(item: NavItem, flag: (key: string) => boolean, context: NavContext): boolean {
  if (!navItemVisible(item, flag)) return false;
  if (item.to === "/caregiver" && context.soloMembers) return false;
  if (item.to === "/users" && context.soloUsers) return false;
  if (item.to === "/connections" && context.soloMembers && context.soloUsers) return false;
  return true;
}

/** A display projection only; canonical routes, flags and hub children remain untouched. */
export function primaryNavGroups(
  flag: (key: string) => boolean,
  context: NavContext,
): { title: string | null; items: NavItem[] }[] {
  return MENU_GROUPS.map((group) => ({
    ...group,
    items: group.items
      .filter((item) => item.placement === "primary" && navItemAvailable(item, flag, context))
      .map((item): NavItem => {
        const hub = item.hub?.filter((child) => flag(child.flag));
        if (item.to === "/medications" && hub?.length === 1) {
          return { ...hub[0], placement: item.placement };
        }
        return {
          ...item,
          label: item.to === "/people" && context.soloMembers ? "My profile" : item.label,
          ...(hub ? { hub } : {}),
        };
      }),
  })).filter((group) => group.items.length > 0);
}

export const NAV_GROUPS: { title: string | null; items: (NavItem & { placement: NavPlacement })[] }[] = [
  {
    title: null,
    items: [
      { to: "/", placement: "primary", label: "Home", icon: House, end: true },
      { to: "/assistant", placement: "primary", label: "Assistant", icon: Bot, flag: "assistant" },
      { to: "/people", placement: "primary", label: "People", icon: Users },
      { to: "/caregiver", placement: "primary", label: "Caregiver", icon: HeartHandshake, flag: "caregiver" },
    ],
  },
  {
    title: "Track",
    items: [
      { to: "/measurements", placement: "primary", label: "Measurements", icon: Activity },
      { to: "/sleep", placement: "primary", label: "Sleep", icon: Moon, flag: "sleep" },
      // Hub: Today (the single-day diary) + Trends (multi-day analysis). Both children
      // share the `nutrition` flag — a hub child needs no new flag key, and
      // navItemRoutes/features_na only ever look at top-level flags.
      {
        to: "/nutrition",
        placement: "primary",
        label: "Nutrition",
        icon: UtensilsCrossed,
        hub: [
          { to: "/nutrition", label: "Today", flag: "nutrition", icon: UtensilsCrossed, end: true },
          { to: "/nutrition/trends", label: "Trends", flag: "nutrition", icon: TrendingUp },
        ],
      },
      { to: "/journal", placement: "primary", label: "Journal", icon: NotebookPen, flag: "journal" },
      // Hub: one nav door for everything someone is on. Medications and Supplements are
      // the one Supplement.kind subsystem; Treatment cycles is its own TreatmentCycle model,
      // grouped here for the patient only. Each child keeps its own page, route and flag.
      {
        to: "/medications",
        placement: "primary",
        label: "Regimen",
        icon: Pill,
        hub: [
          { to: "/medications", label: "Medications", flag: "medications", icon: Tablets },
          { to: "/supplements", label: "Supplements", flag: "supplements", icon: Pill },
          { to: "/treatments", label: "Treatment cycles", flag: "treatments", icon: Cross },
        ],
      },
      // Hub: one door for workout tracking, split into per-type sub-pages (Overview + the
      // four activity families). Overview sits at the hub root (`end` = exact-match highlight).
      {
        to: "/exercise",
        placement: "primary",
        label: "Exercise",
        icon: Dumbbell,
        hub: [
          { to: "/exercise", label: "Overview", flag: "exercise", icon: LayoutDashboard, end: true },
          { to: "/exercise/strength", label: "Strength", flag: "exercise", icon: Dumbbell },
          { to: "/exercise/cardio", label: "Cardio", flag: "exercise", icon: Activity },
          { to: "/exercise/classes", label: "Classes", flag: "exercise_classes", icon: Users },
          { to: "/exercise/sport", label: "Sport & other", flag: "exercise", icon: Zap },
        ],
      },
      { to: "/assessments", placement: "primary", label: "Assessments", icon: ClipboardList, flag: "assessments" },
      { to: "/episodes", placement: "primary", label: "Episodes", icon: Zap, flag: "episodes" },
      { to: "/cycle", placement: "primary", label: "Cycle", icon: DropletIcon, flag: "cycle" },
      // Hub: expecting a baby, then having one. Named for what's inside it — Growth is a
      // CHILD's height/weight percentiles, which read as a category error under the old
      // "Reproductive health" label, while the cycle (genuinely reproductive) sat outside it.
      {
        to: "/growth",
        placement: "primary",
        label: "Pregnancy & baby",
        icon: Baby,
        hub: [
          { to: "/growth", label: "Growth", flag: "growth", icon: Ruler },
          { to: "/pregnancy", label: "Pregnancy", flag: "pregnancy", icon: Baby },
          { to: "/newborn", label: "Newborn", flag: "newborn", icon: Milk },
        ],
      },
      // Own page, gated by `intimacy_log` alone: nobody has to enable Cycle to reach it. Last in
      // Track on every client (Android/iOS keep Cycle inside the Pregnancy & baby hub).
      { to: "/intimacy", placement: "primary", label: "Intimacy", icon: Heart, flag: "intimacy_log" },
    ],
  },
  {
    title: "Records",
    items: [
      { to: "/history", placement: "primary", label: "Medical history", icon: History },
      { to: "/hubs", placement: "primary", label: "Condition hubs", icon: HeartPulse, flag: "condition_hubs" },
      { to: "/documents", placement: "primary", label: "Documents", icon: FileText, flag: "documents" },
      { to: "/inbox", placement: "primary", label: "Inbox", icon: Inbox, flag: "email_in" },
      { to: "/labs", placement: "primary", label: "Lab results", icon: FlaskConical, flag: "labs" },
      { to: "/immunizations", placement: "primary", label: "Immunisations", icon: Syringe, flag: "immunizations" },
      { to: "/travel", placement: "primary", label: "Travel health", icon: Plane, flag: "travel" },
      { to: "/screening", placement: "primary", label: "Screening", icon: ShieldCheck, flag: "screening" },
      { to: "/care-team", placement: "primary", label: "Care team", icon: Stethoscope, flag: "care_team" },
      { to: "/insurance", placement: "primary", label: "Insurance", icon: Wallet, flag: "insurance" },
      { to: "/allergies", placement: "utility", label: "Allergies", icon: TriangleAlert },
      { to: "/family-history", placement: "primary", label: "Family history", icon: Heart, flag: "family_history" },
      { to: "/genetics", placement: "primary", label: "Genetics", icon: Dna, flag: "genetics" },
    ],
  },
  {
    title: "Schedule",
    items: [
      { to: "/calendar", placement: "primary", label: "Calendar", icon: CalendarDays },
      { to: "/reminders", placement: "utility", label: "Reminders", icon: AlarmClock },
      { to: "/notifications", placement: "utility", label: "Notifications", icon: Bell },
    ],
  },
  {
    title: "Sharing",
    items: [
      { to: "/connections", placement: "primary", label: "Connections", icon: Network, flag: "connections" },
      { to: "/sharing", placement: "utility", label: "Sharing & access", icon: Share2 },
      { to: "/users", placement: "utility", label: "Users", icon: UserCog },
    ],
  },
  {
    title: "Data",
    items: [
      { to: "/reports", placement: "primary", label: "Reports", icon: Printer, flag: "reports" },
      { to: "/integrations", placement: "utility", label: "Integrations", icon: Plug },
      { to: "/import-data", placement: "utility", label: "Import data", icon: Upload },
      { to: "/your-data", placement: "primary", label: "Your data", icon: Archive },
      { to: "/year-review", placement: "primary", label: "Year in review", icon: Sparkles, flag: "year_review" },
      { to: "/data-quality", placement: "primary", label: "Data quality", icon: DatabaseZap, flag: "data_quality" },
    ],
  },
  {
    title: "System",
    items: [
      { to: "/settings", placement: "pinned", label: "Settings", icon: Settings },
      { to: "/audit", placement: "utility", label: "Activity log", icon: ScrollText },
      { to: "/help", placement: "pinned", label: "Help center", icon: BookOpen },
      { to: "/support", placement: "utility", label: "Support", icon: LifeBuoy, flag: "support" },
    ],
  },
];

/** The side menu's sections. Calendar and Inbox join the everyday pages at the top, and Sharing and
 *  Data are one section, so no heading stands over a single row. */
export const MENU_GROUPS: typeof NAV_GROUPS = (() => {
  const items = (title: string | null) => NAV_GROUPS.find((group) => group.title === title)!.items;
  const inbox = items("Records").filter((item) => item.to === "/inbox");
  return [
    { title: null, items: [...items(null), ...items("Schedule"), ...inbox] },
    { title: "Track", items: items("Track") },
    { title: "Records", items: items("Records").filter((item) => item.to !== "/inbox") },
    { title: "Sharing and data", items: [...items("Sharing"), ...items("Data")] },
  ];
})();

// Settings + Help are pinned in the sidebar footer (the universal "utility" slot), so they're
// always reachable without scrolling. They stay in NAV_GROUPS (the web↔Android twin) but are
// filtered out of the scrolling list on web.
export const FOOTER_ROUTES = ["/settings", "/help"];
