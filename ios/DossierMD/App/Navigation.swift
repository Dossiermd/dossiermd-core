import SwiftUI

// Port of the navigation registry in android ui/AppRoot.kt. Routes stay STRINGS
// verbatim ("person/<id>", "measurements/<id>?metric=…") so the deep-link
// allowlist, search jump targets, and quick-add targets match Android 1:1.
// Icons map Material symbols → SF Symbols.

/// A hub child renders as a sub-row in the menu: its own screen + icon + flag.
struct HubChild: Hashable {
    let route: String
    let label: String
    let flag: String
    let icon: String
}

// Presentation policy twins: web/src/lib/nav.ts ↔ Android ui/AppRoot.kt.
enum NavPlacement: String { case primary, utility, pinned }

/// One drawer/sidebar destination. `flag` (optional) gates it on an operator
/// feature flag; a hub renders as a collapsible sub-menu (visible when ANY
/// child's flag is on). Mirrors web NavItem / Android `Dest`.
struct Dest: Hashable, Identifiable {
    let route: String
    let label: String
    let icon: String
    var flag: String? = nil
    var hub: [HubChild] = []
    // Hub children inherit placement; route ownership and feature guards use the full registry.
    var placement: NavPlacement = .primary

    var id: String { route + label }

    func visible(_ flagOn: (String) -> Bool) -> Bool {
        if !hub.isEmpty { return hub.contains { flagOn($0.flag) } }
        return flag == nil || flagOn(flag!)
    }

    func ownsRoute(_ r: String?) -> Bool {
        let owner = navigationOwnerRoute(r)
        if !hub.isEmpty { return hub.contains { $0.route == owner } }
        return owner == route
    }

    static let Me = Dest(route: "me", label: "Me", icon: "heart")
    static let Home = Dest(route: "home", label: "Dashboard", icon: "square.grid.2x2")
    static let Assistant = Dest(route: "assistant", label: "Assistant", icon: "bubble.left.and.bubble.right", flag: "assistant")
    static let Search = Dest(route: "search", label: "Search", icon: "magnifyingglass")
    static let Health = Dest(route: "health", label: "Health", icon: "heart", placement: .utility)
    static let People = Dest(route: "people", label: "People", icon: "person.2")
    static let Caregiver = Dest(route: "caregiver", label: "Caregiver", icon: "hands.and.sparkles", flag: "caregiver")
    static let Measurements = Dest(route: "measurements", label: "Measurements", icon: "waveform.path.ecg")
    static let Assessments = Dest(route: "assessments", label: "Assessments", icon: "checklist", flag: "assessments")
    static let Episodes = Dest(route: "episodes", label: "Episodes", icon: "bolt", flag: "episodes")
    static let MeasurementData = Dest(route: "measurement-data", label: "Measurement data", icon: "waveform.path.ecg", flag: "measurements")
    static let Calendar = Dest(route: "calendar", label: "Calendar", icon: "calendar")
    static let Reminders = Dest(route: "reminders", label: "Reminders", icon: "bell", placement: .utility)
    static let Notifications = Dest(route: "notifications", label: "Notifications", icon: "bell", placement: .utility)
    static let Sleep = Dest(route: "sleep", label: "Sleep", icon: "moon.zzz", flag: "sleep")
    static let Cycle = Dest(route: "cycle", label: "Cycle", icon: "drop", flag: "cycle")
    // Own destination on `intimacy_log` alone — Cycle may be off. Twin: web NAV_GROUPS "/intimacy".
    static let Intimacy = Dest(route: "intimacy", label: "Intimacy", icon: "heart.circle", flag: "intimacy_log")
    static let Pregnancy = Dest(route: "pregnancy", label: "Pregnancy", icon: "figure.child", flag: "pregnancy")
    static let Nutrition = Dest(route: "nutrition", label: "Nutrition", icon: "fork.knife", flag: "nutrition")
    static let Exercise = Dest(route: "exercise", label: "Exercise", icon: "dumbbell", flag: "exercise")
    static let Treatments = Dest(route: "treatments", label: "Treatment cycles", icon: "cross.vial", flag: "treatments")
    static let Supplements = Dest(route: "supplements", label: "Supplements", icon: "pills", flag: "supplements")
    static let Medications = Dest(route: "medications", label: "Medications", icon: "pills", flag: "medications")
    static let Documents = Dest(route: "documents", label: "Documents", icon: "doc.text", flag: "documents")
    static let Inbox = Dest(route: "inbox", label: "Inbox", icon: "tray", flag: "email_in")
    static let Labs = Dest(route: "labs", label: "Lab results", icon: "testtube.2", flag: "labs")
    static let Allergies = Dest(route: "allergies", label: "Allergies", icon: "exclamationmark.triangle", placement: .utility)
    static let Immunizations = Dest(route: "immunizations", label: "Immunisations", icon: "syringe", flag: "immunizations")
    static let Travel = Dest(route: "travel", label: "Travel health", icon: "airplane", flag: "travel")

    // Nav hubs (presentation only — routes never change; landing pages carry tabs).
    static let MedsHub = Dest(
        route: "medications", label: "Regimen", icon: "pills",
        hub: [
            HubChild(route: "medications", label: "Medications", flag: "medications", icon: "pills"),
            HubChild(route: "supplements", label: "Supplements", flag: "supplements", icon: "pills"),
            HubChild(route: "treatments", label: "Treatment cycles", flag: "treatments", icon: "cross.vial"),
        ]
    )
    static let ReproHub = Dest(
        route: "growth", label: "Reproductive health", icon: "drop",
        hub: [
            HubChild(route: "growth", label: "Growth", flag: "growth", icon: "ruler"),
            HubChild(route: "pregnancy", label: "Pregnancy", flag: "pregnancy", icon: "figure.child"),
            HubChild(route: "newborn", label: "Newborn", flag: "newborn", icon: "figure.and.child.holdinghands"),
        ]
    )
    static let ExerciseHub = Dest(
        route: "exercise", label: "Exercise", icon: "dumbbell",
        hub: [
            HubChild(route: "exercise", label: "Overview", flag: "exercise", icon: "square.grid.2x2"),
            HubChild(route: "exercise/strength", label: "Strength", flag: "exercise", icon: "dumbbell"),
            HubChild(route: "exercise/cardio", label: "Cardio", flag: "exercise", icon: "figure.run"),
            HubChild(route: "exercise/classes", label: "Classes", flag: "exercise_classes", icon: "figure.mind.and.body"),
            HubChild(route: "exercise/sport", label: "Sport & other", flag: "exercise", icon: "basketball"),
        ]
    )

    // Today (the single-day diary) + Trends (multi-day nutrient and water analysis).
    static let NutritionHub = Dest(
        route: "nutrition", label: "Nutrition", icon: "fork.knife",
        hub: [
            HubChild(route: "nutrition", label: "Today", flag: "nutrition", icon: "fork.knife"),
            HubChild(route: "nutrition/trends", label: "Trends", flag: "nutrition", icon: "chart.bar"),
        ]
    )

    static let Screening = Dest(route: "screening", label: "Screening", icon: "checkmark.shield", flag: "screening")
    static let CareTeam = Dest(route: "careteam", label: "Care team", icon: "stethoscope", flag: "care_team")
    static let Insurance = Dest(route: "insurance", label: "Insurance", icon: "shield", flag: "insurance")
    static let DataQuality = Dest(route: "dataquality", label: "Data quality", icon: "externaldrive", flag: "data_quality")
    static let YearReview = Dest(route: "yearreview", label: "Year in review", icon: "sparkles", flag: "year_review")
    static let Growth = Dest(route: "growth", label: "Growth", icon: "ruler", flag: "growth")
    static let Journal = Dest(route: "journal", label: "Journal", icon: "book", flag: "journal")
    static let MedicalHistory = Dest(route: "medical-history", label: "Medical history", icon: "clock.arrow.circlepath")
    static let Hubs = Dest(route: "hubs", label: "Condition hubs", icon: "waveform.path.ecg", flag: "condition_hubs")
    static let History = Dest(route: "history", label: "Family history", icon: "heart", flag: "family_history")
    static let Genetics = Dest(route: "genetics", label: "Genetics", icon: "atom", flag: "genetics")
    static let Connections = Dest(route: "connections", label: "Connections", icon: "person.2", flag: "connections")
    static let Sharing = Dest(route: "sharing", label: "Sharing & access", icon: "square.and.arrow.up", placement: .utility)
    static let Integrations = Dest(route: "integrations", label: "Integrations", icon: "arrow.triangle.2.circlepath", placement: .utility)
    static let ImportData = Dest(route: "import-data", label: "Import data", icon: "square.and.arrow.down", placement: .utility)
    static let DataExport = Dest(route: "your-data", label: "Your data", icon: "archivebox")
    static let Reports = Dest(route: "reports", label: "Reports", icon: "doc.on.clipboard", flag: "reports")
    static let Users = Dest(route: "users", label: "Users", icon: "person.badge.key", placement: .utility)
    static let Settings = Dest(route: "settings", label: "Settings", icon: "gearshape", placement: .pinned)
    static let PlanLimits = Dest(route: "plan", label: "Plan & limits", icon: "chart.pie", placement: .utility)
    static let Security = Dest(route: "security", label: "Security", icon: "lock", placement: .utility)
    // NOT in navGroups: reached from Security and from Today's "Protect your health records" card.
    static let SignInProtection = Dest(route: "sign-in-protection", label: PROTECT_TITLE, icon: "lock", placement: .utility)
    // Deliberately NOT in navGroups: the API-keys viewer is reached only from a subdued
    // pointer at the bottom of Settings (most people never need it).
    static let ApiKeys = Dest(route: "api-keys", label: "API keys", icon: "key", placement: .utility)
    // Like ApiKeys, NOT in navGroups: reached from Settings → Advanced only while the operator flag
    // `mcp_connector` is on (`routeGateFlag` gates the page). TWIN: Android Dest.AiAssistants.
    static let AiAssistants = Dest(route: "ai-assistants", label: "AI assistants", icon: "cpu", placement: .utility)
    static let Audit = Dest(route: "audit", label: "Activity log", icon: "clock.arrow.circlepath", placement: .utility)
    static let Help = Dest(route: "help", label: "Help", icon: "questionmark.circle", placement: .pinned)
    static let Support = Dest(route: "support", label: "Support", icon: "person.wave.2", flag: "support", placement: .utility)
}

private let MEMBER_PATH_ROUTE_BASES: Set<String> = [
    "person", "measurements", "assessments", "episodes", "screening", "sleep", "cycle",
    "pregnancy", "labs", "immunizations", "journal", "travel", "growth", "medical-history", "intimacy",
    "nutrition", "exercise", "supplements", "medications", "allergies",
]

private let MEMBER_QUERY_ROUTE_BASES: Set<String> = ["calendar", "documents"]
/// A family history names its subject the same way; a relative opened from it is not one.
private func carriesMemberQuery(_ base: String, _ args: [String]) -> Bool {
    MEMBER_QUERY_ROUTE_BASES.contains(base) || (base == Dest.History.route && args.isEmpty)
}
/// The nav-hub pages whose first path segment names the page, not a person.
private let HUB_SUBROUTES: [String: Set<String>] = [
    "exercise": ["strength", "cardio", "classes", "sport"],
    "nutrition": ["trends"],
]
private func isHubSubroute(_ base: String, _ first: String) -> Bool { HUB_SUBROUTES[base]?.contains(first) == true }

/// The explicit member carried by a scoped route. Path-scoped screens use their first segment;
/// Calendar/Documents use `?member=` because their path segment has another meaning.
func explicitMemberId(in route: String) -> String? {
    let parsed = parseRoute(route)
    if carriesMemberQuery(parsed.base, parsed.args) {
        return parsed.query["member"].flatMap { $0.isEmpty ? nil : $0 }
    }
    guard MEMBER_PATH_ROUTE_BASES.contains(parsed.base),
          let first = parsed.args.first,
          !isHubSubroute(parsed.base, first)
    else { return nil }
    return first.isEmpty ? nil : first
}

/// Adopt a route member into global state only after the loaded family roster validates it.
func validatedMemberId(from route: String, memberIds: [String]) -> String? {
    guard let memberId = explicitMemberId(in: route), memberIds.contains(memberId) else { return nil }
    return memberId
}

/// Rewrite the member component of a scoped screen while preserving its action/query intent.
/// Returns nil for screens that are not driven by the global person switcher.
func routeReplacingMember(_ route: String, with memberId: String) -> String? {
    let parts = route.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false)
    let parsed = parseRoute(route)
    guard !memberId.isEmpty else { return nil }
    if explicitMemberId(in: route) == memberId { return route }

    if carriesMemberQuery(parsed.base, parsed.args) {
        // An exact event belongs to its original member. A deliberate global-person change
        // leaves that event behind and opens the newly selected person's calendar instead.
        let path = parsed.base == "calendar" && !parsed.args.isEmpty
            ? parsed.base
            : String(parts[0])
        var pairs = parts.count > 1
            ? parts[1].split(separator: "&").map(String.init).filter { !$0.hasPrefix("member=") }
            : []
        pairs.insert("member=\(memberId)", at: 0)
        return "\(path)?\(pairs.joined(separator: "&"))"
    }

    guard MEMBER_PATH_ROUTE_BASES.contains(parsed.base),
          !(parsed.args.first.map { isHubSubroute(parsed.base, $0) } ?? false)
    else { return nil }
    // Twins: web memberRoute / Android SupplementsScreen. An exact item stays with its person.
    let pairs = parts.count > 1 ? parts[1].split(separator: "&").map(String.init).filter {
        !(["medications", "supplements"].contains(parsed.base) && $0.hasPrefix("item="))
    } : []
    let suffix = pairs.isEmpty ? "" : "?\(pairs.joined(separator: "&"))"
    let subpage = parsed.base == "cycle" && parsed.args.dropFirst().first == "intimacy" ? "/intimacy" : ""
    return "\(parsed.base)/\(memberId)\(subpage)\(suffix)"
}

/// Normalize a concrete route to the destination id used by the sidebar/menu/bottom bar.
func navigationOwnerRoute(_ route: String?) -> String? {
    guard let route else { return nil }
    let parsed = parseRoute(route)
    if let first = parsed.args.first, isHubSubroute(parsed.base, first) {
        return "\(parsed.base)/\(first)"
    }
    return parsed.base
}

/// The minimum hit frame for a standalone native control, both dimensions (native
/// uses 48 dp/44 pt). Twin: Android `Space.hitTarget` (48 dp).
let ACCESSIBLE_TARGET_PT: CGFloat = 44

/// The compact bottom bar's destinations. The centre Add is an action, never a selectable item.
enum BottomBarItem: String, CaseIterable {
    case home, family, schedule, me
}

/// The ONE bottom-bar item a route selects (nil: none of them). Nested routes reflect the item that
/// owns them — a calendar event is Schedule, any person page is Me — through the same
/// `navigationOwnerRoute` the sidebar uses. Twin: Android `tabOwning` (Today/Track/Records/More,
/// a different registry; selection semantics only).
func bottomBarSelection(_ route: String?) -> BottomBarItem? {
    let owner = navigationOwnerRoute(route)
    if owner == Dest.Me.route { return .home }
    if owner == Dest.People.route { return .family }
    if Dest.Calendar.ownsRoute(route) { return .schedule }
    if owner == "person" { return .me }
    return nil
}

/// Boolean compatibility wrapper; OS consumers must navigate the canonical destination.
func isAllowedPendingRoute(_ route: String) -> Bool { pendingNavDestination(route) != nil }

/// Grouped menu sections (a section whose items are all flagged off is hidden).
/// Kept in lockstep with web NAV_GROUPS (components/AppShell.tsx) and Android navGroups.
struct NavGroup {
    let title: String?
    var dests: [Dest]
}

/// Presentation only, composed with the caller's operator/personal flag policy; not authorization.
/// Twins: web/src/lib/nav.ts ↔ Android ui/AppRoot.kt.
func navItemAvailable(_ dest: Dest, _ flagOn: (String) -> Bool, _ soloMembers: Bool, _ soloUsers: Bool) -> Bool {
    if !dest.visible(flagOn) { return false }
    if dest == .Caregiver && soloMembers { return false }
    if dest == .Users && soloUsers { return false }
    if dest == .Connections && soloMembers && soloUsers { return false }
    return true
}

/// Keep canonical Dest identity for route ownership; display labels are projected separately.
func navItemLabel(_ dest: Dest, _ flagOn: (String) -> Bool, _ soloMembers: Bool) -> String {
    if dest == .People && soloMembers { return "My profile" }
    if dest == .MedsHub {
        let children = dest.hub.filter { flagOn($0.flag) }
        if children.count == 1 { return children[0].label }
    }
    return dest.label
}

/// Old names that keep finding a renamed page in Go-to search. Twins: web lib/nav.ts ↔ Android ui/AppRoot.kt.
private let NAV_SEARCH_ALIASES = ["treatments": "treatments"]

func navAliasMatches(_ route: String, _ lowerQuery: String) -> Bool {
    NAV_SEARCH_ALIASES[route]?.contains(lowerQuery) == true
}

func primaryNavGroups(_ flagOn: (String) -> Bool, _ soloMembers: Bool, _ soloUsers: Bool) -> [NavGroup] {
    navGroups.map { group in
        NavGroup(title: group.title, dests: group.dests.filter {
            $0.placement == .primary && navItemAvailable($0, flagOn, soloMembers, soloUsers)
        }.map { dest in
            if dest == .MedsHub {
                let children = dest.hub.filter { flagOn($0.flag) }
                if children.count == 1 {
                    if children[0].route == Dest.Medications.route { return .Medications }
                    if children[0].route == Dest.Supplements.route { return .Supplements }
                    if children[0].route == Dest.Treatments.route { return .Treatments }
                }
            }
            return dest
        })
    }.filter { !$0.dests.isEmpty }
}

let navGroups: [NavGroup] = [
    NavGroup(title: nil, dests: [.Me, .Home, .Assistant, .Search, .People, .Caregiver]),
    NavGroup(
        title: "Track",
        dests: [.Measurements, .Assessments, .Episodes, .Sleep, .NutritionHub, .Journal, .MedsHub, .ExerciseHub, .Cycle, .ReproHub, .Intimacy]
    ),
    NavGroup(title: "Records", dests: [.Documents, .Inbox, .Labs, .Allergies, .Immunizations, .Travel, .Screening, .CareTeam, .Insurance, .MedicalHistory, .Hubs, .History, .Genetics]),
    NavGroup(title: "Schedule", dests: [.Calendar, .Reminders, .Notifications]),
    NavGroup(title: "Sharing", dests: [.Connections, .Sharing, .Users]),
    NavGroup(title: "Data", dests: [.Health, .Integrations, .ImportData, .DataExport, .Reports, .YearReview, .DataQuality]),
    NavGroup(title: "System", dests: [.Settings, .Security, .Audit, .Help, .Support]),
]

/// Optional, flag-gated features a user may hide from their OWN nav (Settings → Menu
/// features) — synced via `me.hidden_features`, composed with operator flags in
/// Session.flag(). Twin: web HIDEABLE_FEATURES (lib/features.ts) + Android AppRoot.kt —
/// keys must stay identical across all three.
struct HideableFeature {
    let key: String
    let label: String
    let group: String
}

let HIDEABLE_FEATURES: [HideableFeature] = [
    HideableFeature(key: "assistant", label: "Assistant", group: "General"),
    HideableFeature(key: "caregiver", label: "Caregiver overview", group: "General"),
    HideableFeature(key: "assessments", label: "Assessments & surveys", group: "Track"),
    HideableFeature(key: "episodes", label: "Episodes", group: "Track"),
    HideableFeature(key: "sleep", label: "Sleep", group: "Track"),
    HideableFeature(key: "nutrition", label: "Nutrition", group: "Track"),
    HideableFeature(key: "journal", label: "Journal", group: "Track"),
    HideableFeature(key: "medications", label: "Medications", group: "Track"),
    HideableFeature(key: "supplements", label: "Supplements", group: "Track"),
    HideableFeature(key: "exercise", label: "Exercise", group: "Track"),
    HideableFeature(key: "exercise_classes", label: "Exercise — classes", group: "Track"),
    HideableFeature(key: "treatments", label: "Treatment cycles", group: "Track"),
    HideableFeature(key: "cycle", label: "Menstrual cycle", group: "Track"),
    HideableFeature(key: "intimacy_log", label: "Intimacy quick-log", group: "Track"),
    HideableFeature(key: "pregnancy", label: "Pregnancy", group: "Track"),
    HideableFeature(key: "newborn", label: "Newborn", group: "Track"),
    HideableFeature(key: "growth", label: "Growth", group: "Track"),
    HideableFeature(key: "condition_hubs", label: "Condition hubs", group: "Records"),
    HideableFeature(key: "documents", label: "Documents", group: "Records"),
    HideableFeature(key: "email_in", label: "Inbox", group: "Records"),
    HideableFeature(key: "labs", label: "Lab results", group: "Records"),
    HideableFeature(key: "immunizations", label: "Immunisations", group: "Records"),
    HideableFeature(key: "travel", label: "Travel health", group: "Records"),
    HideableFeature(key: "screening", label: "Screening", group: "Records"),
    HideableFeature(key: "care_team", label: "Care team", group: "Records"),
    HideableFeature(key: "insurance", label: "Insurance", group: "Records"),
    HideableFeature(key: "family_history", label: "Family history", group: "Records"),
    HideableFeature(key: "genetics", label: "Genetics", group: "Records"),
    HideableFeature(key: "connections", label: "Connections", group: "Sharing"),
    HideableFeature(key: "reports", label: "Reports", group: "Data"),
    HideableFeature(key: "year_review", label: "Year in review", group: "Data"),
    HideableFeature(key: "data_quality", label: "Data quality", group: "Data"),
    // NOTE: "support" is deliberately NOT hideable — hiding it would dead-end the
    // operator-reply notification deep link while replies keep arriving; it's a system
    // surface like Settings/Activity log (the operator flag still applies).
]

let HIDEABLE_FEATURE_GROUPS: [String] = {
    var seen = Set<String>()
    return HIDEABLE_FEATURES.compactMap { seen.insert($0.group).inserted ? $0.group : nil }
}()

/// Which flag gates a given app route — derived from the nav groups too, so there is no second
/// route -> flag mapping to drift. Used by the help center to hide articles ABOUT features this
/// deployment doesn't ship. Hub children carry their own flag.
/// Twin: web `FLAG_BY_ROUTE` in pages/HelpCenter.tsx (built from NAV_GROUPS), Android
/// `flagByRoute` in ui/AppRoot.kt.
let flagByRoute: [String: String] = {
    var map: [String: String] = [:]
    for d in navGroups.flatMap(\.dests) {
        if !d.hub.isEmpty {
            for c in d.hub { map[c.route] = c.flag }
        } else if let flag = d.flag {
            map[d.route] = flag
        }
    }
    return map
}()

/// The flag that gates a route's page: the one place a route becomes a flag, applied once around the
/// whole route switch (App/RouteBuilder.swift). Exact routes and hub children come from
/// ``flagByRoute``; member and drill-down forms inherit their owning feature.
/// TWIN: Android ui/AppRoot.kt `routeGateFlag`/`featureFlagForRoute` plus the guard's own exceptions
/// in `appComposable`. One difference: here a relative's page opened from a family history
/// (`history/person/<id>`) closes with `family_history`; Android and web leave that page open.
func routeGateFlag(_ route: String) -> String? {
    let (base, args, _) = parseRoute(route)
    switch base {
    // Receiving can be off while existing Inbox data and sender revocation remain available.
    case "inbox": return nil
    // Reviewing a document does not depend on `lab_extraction`, which gates only the extraction
    // requests inside the page. Android's guard answers `documents` here too.
    case "extract", "collection", "document": return "documents"
    case "condition": return "condition_hubs"
    case "measurement-data": return Dest.MeasurementData.flag
    // Not in flagByRoute, which help also reads: its article stays visible with the feature off.
    case "ai-assistants": return "mcp_connector"
    case "cycle" where args.dropFirst().first == "intimacy": return "intimacy_log"
    default: return args.first.flatMap { flagByRoute["\(base)/\($0)"] } ?? flagByRoute[base]
    }
}

/// A "Go to" target for the Search screen's command-palette section — derived from
/// the nav groups (one source of truth, so it can't drift), minus Search itself.
struct SearchJumpTarget: Hashable {
    let label: String
    let route: String
    let icon: String
    let flag: String?
    /// The hub a child belongs to, so "nutrition" finds "Today" and "Trends" and a row says whose
    /// page it is. Nil for a page of its own. Twins: web GlobalSearch.tsx, Android `parentLabel`.
    var parentLabel: String? = nil
}

func searchJumpTargets(_ session: Session) -> [SearchJumpTarget] {
    (primaryNavGroups(session.flag, soloMembers(session.usage), soloUsers(session.usage)).flatMap(\.dests) + [.Settings, .Help])
        .filter { $0 != Dest.Search }
        .flatMap { d -> [SearchJumpTarget] in
            if !d.hub.isEmpty {
                // One findable target per hub CHILD, each gated on its own flag.
                return d.hub.filter { session.flag($0.flag) }.map { SearchJumpTarget(label: $0.label, route: $0.route, icon: $0.icon, flag: $0.flag, parentLabel: d.label) }
            }
            return [SearchJumpTarget(label: navItemLabel(d, session.flag, soloMembers(session.usage)), route: d.route, icon: d.icon, flag: d.flag)]
        } + [SearchJumpTarget(label: "More features", route: "settings?panel=features", icon: "slider.horizontal.3", flag: nil)]
}
