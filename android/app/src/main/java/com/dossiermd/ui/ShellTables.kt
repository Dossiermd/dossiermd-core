package com.dossiermd.ui

import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.FolderShared
import androidx.compose.material.icons.outlined.Group
import androidx.compose.material.icons.outlined.MonitorHeart
import androidx.compose.material.icons.outlined.MoreHoriz
import androidx.compose.material.icons.outlined.PersonAdd
import androidx.compose.material.icons.outlined.Today
import com.dossiermd.ui.design.NavDestination

/**
 * The four-tab shell's tables: Today · Trends · + · Records · More.
 *
 * Everything here is DERIVED from [navGroups], the web `NAV_GROUPS` twin — the tabs are an Android
 * presentation of the same list, so adding a feature is still "add it to navGroups" and the tab follows
 * from the group it joined.
 */
internal const val TRENDS_ROUTE = "trends"
internal const val TRENDS_CATALOG_ROUTE = "trends/catalog"
internal const val RECORDS_ROUTE = "records"

/** The Trends library's section headings, in the order the library draws them. */
internal enum class TrendsGroup(val title: String) {
    PINNED("Pinned"), BODY("Body"), MIND("Mind"), CARE("Care"), LIFE_STAGES("Life stages"), HISTORY("History"),
}

/**
 * Everything the Trends library can open. The web "Track" group, with Reproductive health DISSOLVED into its
 * four children (each is its own library row now, not a hub with pills) and All entries second. Calendar is
 * not a tracker: it lives in More › Schedule.
 */
internal val trendsDests: List<Dest> = navGroups.first { it.title == "Track" }.dests
    .flatMap { if (it == Dest.ReproHub) listOf(Dest.Cycle, Dest.Pregnancy, Dest.Newborn, Dest.Growth) else listOf(it) }
    .let { listOf(it.first(), Dest.AllEntries) + it.drop(1) }

internal val trendsGroupOf: Map<Dest, TrendsGroup> = mapOf(
    Dest.Measurements to TrendsGroup.BODY,
    Dest.Sleep to TrendsGroup.BODY,
    Dest.ExerciseHub to TrendsGroup.BODY,
    Dest.NutritionHub to TrendsGroup.BODY,
    Dest.Growth to TrendsGroup.BODY,
    Dest.Journal to TrendsGroup.MIND,
    Dest.Assessments to TrendsGroup.MIND,
    Dest.Episodes to TrendsGroup.MIND,
    Dest.MedsHub to TrendsGroup.CARE,
    Dest.Cycle to TrendsGroup.LIFE_STAGES,
    Dest.Pregnancy to TrendsGroup.LIFE_STAGES,
    Dest.Newborn to TrendsGroup.LIFE_STAGES,
    Dest.Intimacy to TrendsGroup.LIFE_STAGES,
    Dest.AllEntries to TrendsGroup.HISTORY,
)

/** The selected person's dossier — the web "Records" group, which used to be More's largest group. */
internal val recordsDests: List<Dest> = navGroups.first { it.title == "Records" }.dests

/** How the Records tab groups [recordsDests]. */
internal val recordsGroups: List<NavGroup> = listOf(
    NavGroup("Clinical", listOf(Dest.MedicalHistory, Dest.Hubs, Dest.Allergies, Dest.Immunizations, Dest.Screening)),
    NavGroup("Results & files", listOf(Dest.Labs, Dest.Documents, Dest.Inbox, Dest.Genetics)),
    NavGroup("Family & care", listOf(Dest.History, Dest.CareTeam, Dest.Insurance, Dest.Travel)),
)

/** The two household actions every person menu ends with. A viewer gets no add. */
internal fun shellPersonMenuActions(
    onManagePeople: () -> Unit,
    onAddPerson: (() -> Unit)?,
): List<com.dossiermd.ui.design.PersonMenuAction> = buildList {
    add(com.dossiermd.ui.design.PersonMenuAction("Manage people…", Icons.Outlined.Group, onManagePeople))
    onAddPerson?.let {
        add(com.dossiermd.ui.design.PersonMenuAction("Add a person", Icons.Outlined.PersonAdd, it))
    }
}

/** More, in the order it draws its groups. Household leads: People left the bar. */
internal val moreGroups: List<NavGroup> = listOf(
    NavGroup("Household", listOf(Dest.People, Dest.FamilyTree, Dest.Caregiver)),
    NavGroup("Schedule", navGroups.first { it.title == "Schedule" }.dests),
    NavGroup("Sharing", navGroups.first { it.title == "Sharing" }.dests),
    NavGroup("Data", navGroups.first { it.title == "Data" }.dests),
    NavGroup("System", navGroups.first { it.title == "System" }.dests + Dest.Me + Dest.Assistant + Dest.Search),
)

/** More's solo Household row: an action, not a route, so [tabOwning] never sees it. */
internal const val ADD_PERSON_ACTION = "action:add-person"

/**
 * The four destinations in the bar, in order. The centre add is an action, not one of these.
 *
 * It takes no argument: the bar is identical for every unit, solo or household. A bar that
 * changed with household size moved its tabs under the thumb the day a second person joined.
 */
internal fun tabDestinations(): List<NavDestination> = listOf(
    NavDestination(Dest.Home.route, "Today", Icons.Outlined.Today),
    // Labelled "Track" (2026-10-09): it is where things are LOGGED as much as charted, and the web
    // calls the same group Track. Routes and code names keep "trends".
    NavDestination(TRENDS_ROUTE, "Track", Icons.Outlined.MonitorHeart),
    NavDestination(RECORDS_ROUTE, "Records", Icons.Outlined.FolderShared),
    NavDestination(MORE_ROUTE, "More", Icons.Outlined.MoreHoriz),
)

/** The More destinations that show one person's data — Integrations, Import data and Year in review —
 *  derived from the table rather than listed twice. */
internal val personScopedMoreDests: List<Dest> get() = moreGroups.flatMap { it.dests }.filter { it.personScoped }

/**
 * Which tab a route belongs to, so the bar lights the right tab on a PUSHED screen and back can tell a tab
 * root from a screen inside one. First match wins; non-null for every non-null route.
 *
 * Me is the signed-in person's own view — Today's subject — so it lights Today although More indexes it. A
 * person's reading page is a capture over their trends; their profile and timeline are their dossier.
 */
internal fun tabOwning(route: String?): String? {
    val path = route?.substringBefore('?') ?: return null
    // A relative inspected from a family history stays in the history's own tab.
    if (path.startsWith("history/person/")) return tabOwning(Dest.History.route)
    return when {
        path == Dest.Home.route || path == Dest.Me.route -> Dest.Home.route
        path == TRENDS_ROUTE || path == TRENDS_CATALOG_ROUTE || trendsDests.any { it.ownsRoute(path) } ||
            path == Dest.MeasurementData.route || path.startsWith("log/") ||
            (path.startsWith("person/") && path.substringAfterLast('/').startsWith("reading")) -> TRENDS_ROUTE
        path == RECORDS_ROUTE || recordsDests.any { it.ownsRoute(path) } || path.startsWith("person/") ||
            listOf("condition/", "record/", "collection/", "document/", "document-share/", "extract").any(path::startsWith) -> RECORDS_ROUTE
        path == MORE_ROUTE || path == Dest.PlanLimits.route || moreGroups.any { g -> g.dests.any { it.ownsRoute(path) } } || path == Dest.ApiKeys.route || path == Dest.AiAssistants.route || path == Dest.SignInProtection.route -> MORE_ROUTE
        else -> Dest.Home.route
    }
}

/** Every tab is its own root: no redirect and no special case. */
internal fun tabRootRoute(tab: String?): String? = tab

/** Optional query arguments belong to the destination, not to another level of its back stack. */
internal fun isTabRoot(route: String?, tab: String?): Boolean {
    val path = route?.substringBefore('?') ?: return false
    return tab != null && path == tab
}

/**
 * Whether the SHELL fills this route's trailing slot with the person-switcher chip.
 *
 * One switcher, one component, on every person-scoped screen: the whole of Trends, Records and its
 * person-scoped leaves, and the person-scoped destinations More still holds. All entries is the household's
 * own feed, a person drill-down already names its person, and two screens place the same chip themselves
 * ([screenPlacesItsOwnPersonChip]) — none of those carries the shell's. Never on Today: its rail is the
 * switcher there.
 *
 * The caller still hides the chip below two people: in a one-person unit there is nothing to switch
 * between, and that is the one rule.
 */
internal fun showsShellPersonChip(route: String?, tab: String?): Boolean {
    val path = route?.substringBefore('?') ?: return false
    if (path == Dest.AllEntries.route || path.startsWith("person/") || path.startsWith("log/") ||
        screenPlacesItsOwnPersonChip(path)) return false
    return when (tab) {
        TRENDS_ROUTE -> true
        RECORDS_ROUTE -> path == RECORDS_ROUTE || recordsDests.any { it.personScoped && it.ownsRoute(path) }
        MORE_ROUTE -> personScopedMoreDests.any { it.ownsRoute(path) }
        else -> false
    }
}
