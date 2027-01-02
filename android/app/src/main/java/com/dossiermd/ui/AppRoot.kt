package com.dossiermd.ui

import android.app.Application
import android.content.Context
import android.content.ContextWrapper
import android.os.Handler
import android.os.Looper
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.FactCheck
import androidx.compose.material.icons.automirrored.outlined.HelpOutline
import androidx.compose.material.icons.automirrored.outlined.Rule
import androidx.compose.material.icons.outlined.AccountTree
import androidx.compose.material.icons.outlined.Archive
import androidx.compose.material.icons.outlined.Assignment
import androidx.compose.material.icons.outlined.AutoAwesome
import androidx.compose.material.icons.outlined.SmartToy
import androidx.compose.material.icons.outlined.Bedtime
import androidx.compose.material.icons.outlined.Biotech
import androidx.compose.material.icons.outlined.Bolt
import androidx.compose.material.icons.outlined.Book
import androidx.compose.material.icons.outlined.CalendarMonth
import androidx.compose.material.icons.outlined.ChildCare
import androidx.compose.material.icons.outlined.ChildFriendly
import androidx.compose.material.icons.outlined.CloudOff
import androidx.compose.material.icons.outlined.Dashboard
import androidx.compose.material.icons.outlined.Inbox
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material.icons.outlined.DirectionsRun
import androidx.compose.material.icons.outlined.Favorite
import androidx.compose.material.icons.outlined.FavoriteBorder
import androidx.compose.material.icons.outlined.Fingerprint
import androidx.compose.material.icons.outlined.FitnessCenter
import androidx.compose.material.icons.outlined.Flight
import androidx.compose.material.icons.outlined.Forum
import androidx.compose.material.icons.outlined.Group
import androidx.compose.material.icons.outlined.HealthAndSafety
import androidx.compose.material.icons.outlined.History
import androidx.compose.material.icons.outlined.Home
import androidx.compose.material.icons.outlined.Hub
import androidx.compose.material.icons.outlined.Key
import androidx.compose.material.icons.outlined.Lock
import androidx.compose.material.icons.outlined.ManageAccounts
import androidx.compose.material.icons.outlined.MedicalServices
import androidx.compose.material.icons.outlined.Medication
import androidx.compose.material.icons.outlined.MonitorHeart
import androidx.compose.material.icons.outlined.PersonAdd
import androidx.compose.material.icons.outlined.Notifications
import androidx.compose.material.icons.outlined.Restaurant
import androidx.compose.material.icons.outlined.Science
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material.icons.outlined.SelfImprovement
import androidx.compose.material.icons.outlined.Settings
import androidx.compose.material.icons.outlined.Share
import androidx.compose.material.icons.outlined.Shield
import androidx.compose.material.icons.outlined.SportsBasketball
import androidx.compose.material.icons.outlined.Straighten
import androidx.compose.material.icons.outlined.SupportAgent
import androidx.compose.material.icons.outlined.Sync
import androidx.compose.material.icons.outlined.Today
import androidx.compose.material.icons.outlined.TrendingUp
import androidx.compose.material.icons.outlined.Upload
import androidx.compose.material.icons.outlined.Vaccines
import androidx.compose.material.icons.outlined.VerifiedUser
import androidx.compose.material.icons.outlined.VolunteerActivism
import androidx.compose.material.icons.outlined.Warning
import androidx.compose.material.icons.outlined.WaterDrop
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.material.icons.outlined.PhoneAndroid
import androidx.compose.material.icons.outlined.DonutLarge
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.fragment.app.FragmentActivity
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.ProcessLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.withResumed
import androidx.lifecycle.ViewModelProvider.AndroidViewModelFactory.Companion.APPLICATION_KEY
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import androidx.navigation.NavBackStackEntry
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.NavGraphBuilder
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.ProfileUpdate
import com.dossiermd.data.RealtimeClient
import com.dossiermd.data.RecordOut
import com.dossiermd.data.Session
import com.dossiermd.notify.Reminders
import com.dossiermd.ui.design.AddSheet
import com.dossiermd.ui.design.AddTarget
import com.dossiermd.ui.design.AlertDialog
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.DossierShell
import com.dossiermd.ui.design.HubSubTabs
import com.dossiermd.ui.design.SubTab
import com.dossiermd.ui.design.LocalScreenBack
import com.dossiermd.ui.design.LocalScreenBelow
import com.dossiermd.ui.design.LocalScreenTrailing
import com.dossiermd.ui.design.NavDestination
import com.dossiermd.ui.design.PersonMenuAction
import com.dossiermd.ui.design.PersonSwitcherChip
import com.dossiermd.ui.design.SwitchablePerson
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.theme.Space
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.withLock
import java.time.LocalDate

/** Process-level deep-link target set when the user taps a *system* notification
 *  (e.g. "log/<eventId>" for a measurement reminder). MainActivity writes it from
 *  the launch intent; MainShell consumes it to navigate, then clears it. */
object PendingNav {
    var route by mutableStateOf<String?>(null)
}

/** OAuth wearable connect: the code+state the provider handed back to the dossiermd://
 *  custom scheme (set in MainActivity from the deep link), and the pending connect the user
 *  started (which survives the browser round-trip). IntegrationsScreen finishes the exchange. */
object PendingOAuth {
    var code by mutableStateOf<String?>(null)
    var state by mutableStateOf<String?>(null)
    var familyId: String? = null
    var provider: String? = null
    var memberId: String? = null
    internal var owner: IntegrationsUiOwner? = null

    internal fun begin(
        owner: IntegrationsUiOwner,
        familyId: String,
        provider: String,
        memberId: String,
    ) {
        clear()
        this.owner = owner
        this.familyId = familyId
        this.provider = provider
        this.memberId = memberId
    }

    fun deliver(c: String, s: String) {
        if (owner == null || familyId == null || provider == null || memberId == null) {
            clear()
            return
        }
        code = c
        state = s
    }

    fun clearResult() {
        code = null
        state = null
    }

    fun clear() {
        clearResult()
        familyId = null
        provider = null
        memberId = null
        owner = null
    }
}

/** Set by the bottom-bar "＋" quick-add sheet (and the Search palette's create rows) to a key —
 *  "measurement"/"medication"/"dose"/"supplement"/"food"/"workout"/"event"/"document"/"person"/
 *  "sleep", the registry being `ui/QuickAddTargets.kt`. The matching destination screen consumes
 *  it via [ConsumeQuickAdd] once it is shown (RESUMED) to auto-open its add form ("the form comes
 *  up"), then clears it. "dose" is consumed by the regimen screen it lands on, which opens the
 *  tracked-dose sheet ([QuickDoseSheet]) whose "Add a new medication/supplement" links set
 *  "medication"/"supplement" in turn. Every key a target can emit must have a consumer, or the
 *  sheet navigates and nothing opens — `QuickAddTargetRedesignTest` scans for that. */
object PendingAdd {
    var target by mutableStateOf<String?>(null)
}

/** The one globally-selected person — picked in the top bar (see the person switcher in
 *  MainShell) and read by every member-scoped screen instead of a per-screen picker. A nav
 *  arg (`preselectMemberId`) still wins when a screen is deep-linked to a specific person;
 *  otherwise screens fall back to this, then the signed-in user's own person. Mirrors the
 *  web `ActiveMemberProvider`. Session-scoped (reset to self on login). */
object ActivePerson {
    var memberId by mutableStateOf<String?>(null)
    internal var scope by mutableStateOf<PersonSelectionScope?>(null)
        private set

    /** Whom the person chose while the login's own person isn't known ([Session.selfUnknown]).
     *  Someone shared from another family only when the saved copy holds nobody else. */
    internal var standInId by mutableStateOf<String?>(null)

    internal fun standIn(id: String?) {
        standInId = id
        memberId = id
    }

    internal fun bindScope(next: PersonSelectionScope) {
        if (scope != next) standIn(null)
        scope = next
    }

    fun clear() {
        standIn(null)
        scope = null
    }
}

/** Bumped whenever a person is added, edited, or removed so member-derived UI (the top-bar
 *  person switcher, pickers) reloads reactively — the manual `load(...)` helpers key on this.
 *  The web equivalent is React Query invalidation of the ["members"] cache. */
object MembersRefresh {
    var version by mutableStateOf(0)
    fun bump() {
        version++
    }
}

/** Bumped by membership events/resync; only membership UI observes this signal. */
object MembershipsRefresh {
    var version by mutableStateOf(0)
    fun bump() { version++ }
}

// Twin: iOS App/AppSignals.swift. All remote refresh effects; person rosters are local-only.
internal enum class RealtimeEffect {
    NOTIFICATIONS, SUPPLEMENTS, MEMBERSHIPS, SESSION, SUPPORT, DOCUMENTS, INBOX, SHARING,
    EXPORTS, IMPORTS, DEVICES, MEASUREMENTS, RECORD_EXPLANATIONS, HUBS_LAYOUT, HUBS_DATA,
}

/** Active capability lists and incoming history. ↔ iOS AppSignals.swift SharingRefresh. */
object SharingRefresh {
    var version by mutableStateOf(0)
    fun bump() { version++ }
}

internal fun realtimeEffects(resource: String): Set<RealtimeEffect> = buildSet {
    if (resource in setOf("records", "documents", "shares")) add(RealtimeEffect.SHARING)
    if (resource in setOf("record-explanations", "records", "documents", "lab-panels", "supplements")) add(RealtimeEffect.RECORD_EXPLANATIONS)
    // DIY hubs: reload layouts now; coalesce tile data over 2000 ms.
    // Keep the resource's own effect too, including measurements and supplements.
    when (hubRefreshFor(resource)) {
        HubRefreshKind.LAYOUT -> add(RealtimeEffect.HUBS_LAYOUT)
        HubRefreshKind.DATA -> add(RealtimeEffect.HUBS_DATA)
        null -> {}
    }
    when (resource) {
        "notifications" -> add(RealtimeEffect.NOTIFICATIONS)
        "supplements" -> add(RealtimeEffect.SUPPLEMENTS)
        "memberships" -> add(RealtimeEffect.MEMBERSHIPS)
        "profile" -> add(RealtimeEffect.SESSION)
        "support" -> add(RealtimeEffect.SUPPORT)
        "documents" -> add(RealtimeEffect.DOCUMENTS)
        "inbox" -> add(RealtimeEffect.INBOX)
        "exports" -> add(RealtimeEffect.EXPORTS)
        "import-runs" -> add(RealtimeEffect.IMPORTS)
        "devices" -> { add(RealtimeEffect.DEVICES); add(RealtimeEffect.SESSION) }
        "measurements" -> add(RealtimeEffect.MEASUREMENTS)
    }
}

// Twin: iOS App/AppSignals.swift. Apply the mapped effects through injectable signals.
// Profile refreshes the signed-in role and units, timezone and temperature preferences.
internal fun applyRealtimeEffect(
    effect: RealtimeEffect,
    notifications: () -> Unit,
    supplements: () -> Unit,
    memberships: () -> Unit,
    reloadSession: () -> Unit,
    support: () -> Unit,
    documents: () -> Unit,
    inbox: () -> Unit,
    exports: () -> Unit,
    imports: () -> Unit,
    devices: () -> Unit,
    measurements: () -> Unit,
    recordExplanations: () -> Unit,
    sharing: () -> Unit,
    hubs: (HubRefreshKind) -> Unit,
) {
    when (effect) {
        RealtimeEffect.NOTIFICATIONS -> notifications()
        RealtimeEffect.SUPPLEMENTS -> supplements()
        RealtimeEffect.MEMBERSHIPS -> memberships()
        RealtimeEffect.SESSION -> reloadSession()
        RealtimeEffect.SUPPORT -> support()
        RealtimeEffect.DOCUMENTS -> documents()
        RealtimeEffect.INBOX -> inbox()
        RealtimeEffect.EXPORTS -> exports()
        RealtimeEffect.IMPORTS -> imports()
        RealtimeEffect.DEVICES -> devices()
        RealtimeEffect.MEASUREMENTS -> measurements()
        RealtimeEffect.RECORD_EXPLANATIONS -> recordExplanations()
        RealtimeEffect.SHARING -> sharing()
        RealtimeEffect.HUBS_LAYOUT -> hubs(HubRefreshKind.LAYOUT)
        RealtimeEffect.HUBS_DATA -> hubs(HubRefreshKind.DATA)
    }
}

/** The live shell callback set. ↔ iOS App/MainShell.swift applyMainShellRealtimeResource. */
internal fun applyShellRealtimeEffect(
    effect: RealtimeEffect,
    notifications: () -> Unit,
    reloadSession: () -> Unit,
    measurements: () -> Unit,
) = applyRealtimeEffect(
    effect,
    notifications = notifications,
    supplements = SupplementsRefresh::bump,
    memberships = MembershipsRefresh::bump,
    reloadSession = reloadSession,
    support = SupportRefresh::bump,
    documents = DocumentsRefresh::bump,
    inbox = InboxRefresh::bump,
    exports = ExportsRefresh::bump,
    imports = ImportsRefresh::bump,
    devices = DevicesRefresh::bump,
    measurements = { MeasurementsRefresh.bump(); measurements() },
    recordExplanations = RecordExplanationsRefresh::bump,
    sharing = SharingRefresh::bump,
    hubs = HubsRefresh::request,
)

/** Bumped when a supplement/medication (or its reminder) changes elsewhere — e.g. cancelling
 *  or deleting a supplement reminder from the Calendar/Reminders screen — so an already-open
 *  Supplements/Medications stack reloads its reminder + regimen state. Driven by the backend
 *  `supplements` realtime event; the web equivalent is React Query invalidation of
 *  ["supplements"]. */
object SupplementsRefresh {
    var version by mutableStateOf(0)
    fun bump() {
        version++
    }
}

/** Run [onTrigger] once when the quick-add sheet requested this screen's add form. The consumer
 *  reports whether it opened a presentation, declined, or continues to another route. Only the copy
 *  of the screen that is actually shown (RESUMED) takes the request: asking for the screen that
 *  is already on top pushes a second copy, and while that transition runs the outgoing copy is
 *  still composed — it used to take the request, open its form and be disposed, so nothing
 *  opened. Web: `useDoIntent` re-runs on an already-mounted page. */
@Composable
internal fun ConsumeQuickAdd(key: String, onTrigger: (QuickAddResolver) -> Unit) {
    val lifecycle = androidx.lifecycle.compose.LocalLifecycleOwner.current.lifecycle
    val focusHandoff = LocalFocusHandoff.current
    val focusRoute = LocalFocusRoute.current
    val trigger by rememberUpdatedState(onTrigger)
    val resolve: QuickAddResolver = { result ->
        when (result) {
            QuickAddResolution.Opened -> Unit
            QuickAddResolution.Declined -> focusHandoff?.destinationConsumed(focusRoute)
            QuickAddResolution.Inline -> focusHandoff?.destinationInline(focusRoute)
            is QuickAddResolution.ContinuesTo -> focusHandoff?.destinationContinues(
                focusRoute,
                result.path.substringBefore('?'),
            )
        }
    }
    LaunchedEffect(PendingAdd.target) {
        if (PendingAdd.target != key) return@LaunchedEffect
        // Suspends until this entry is resumed; an outgoing entry never is, and is disposed.
        lifecycle.withResumed {
            if (PendingAdd.target == key) {
                PendingAdd.target = null
                // Taken: the shell's resume backstop now waits for this consumer's resolution.
                focusHandoff?.destinationClaimed(focusRoute)
                trigger(resolve)
            }
        }
    }
}

/** Ask once for POST_NOTIFICATIONS on Android 13+ so reminders can be shown. */
@Composable
private fun RequestNotificationPermission(ask: Boolean) {
    if (android.os.Build.VERSION.SDK_INT < android.os.Build.VERSION_CODES.TIRAMISU) return
    val launcher = rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.RequestPermission(),
    ) {}
    // NOT before the medical disclaimer. This used to be the first
    // statement of `MainShell`, and `MainShell` composes BEFORE `DisclaimerGate` — so the system
    // permission dialog landed on top of the disclaimer the user is being asked to read, and two
    // dismissals make the denial permanent. Every reminder, the Health-Connect-access-lost alert
    // and the offline-discard notice then fail closed and silently. Same predicate
    // `OnboardingScreens` already uses, for exactly this reason.
    androidx.compose.runtime.LaunchedEffect(ask) {
        if (ask) launcher.launch(android.Manifest.permission.POST_NOTIFICATIONS)
    }
}

// `flag` (optional) gates this destination on a feature flag managed in the admin
// console; a null flag (or a flag that's absent/on) always shows. Mirrors the web
// nav gating (web/src/components/AppShell.tsx).
internal data class HubChild(
    val route: String,
    val label: String,
    val flag: String,
    val icon: ImageVector,
)

/** The leaf's own hub supplies its one row of sub-views; a person route keeps the same hub. Reproductive
 *  health is dissolved in [trendsDests], so its four children carry none. */
internal fun activeHubChildren(route: String?, flagOn: (String) -> Boolean): List<HubChild> {
    val leaf = route?.substringBefore('?')?.removeSuffix("/{memberId}") ?: return emptyList()
    val parent = trendsDests.firstOrNull { destination -> destination.hub.any { it.route == leaf } }
    return parent?.hub.orEmpty().filter { flagOn(it.flag) }
}

// Presentation policy twins: web/src/lib/nav.ts ↔ iOS App/Navigation.swift.
internal enum class NavPlacement { PRIMARY, UTILITY, PINNED }

internal sealed class Dest(
    val route: String,
    val label: String,
    val icon: ImageVector,
    val flag: String? = null,
    // Hub items render as a SUB-MENU in the drawer: a small caption with the
    // children as their own rows (each its own screen + icon + flag). Visible when
    // ANY child's flag is on. Mirrors web NavItem.hub.
    val hub: List<HubChild> = emptyList(),
    // This screen shows ONE person's data, so the shell puts the person-switcher chip in its
    // header. Trends is person-scoped throughout and needs no flag; this marks the destinations
    // OUTSIDE Trends that are — they used to render whoever [ActivePerson] happened to be, with
    // no way to say so and no way to change it.
    val personScoped: Boolean = false,
    // Hub children inherit placement; route ownership and feature guards still use the full registry.
    val placement: NavPlacement = NavPlacement.PRIMARY,
) {
    fun visible(flagOn: (String) -> Boolean): Boolean =
        if (this == AllEntries) listOf("measurements", "sleep", "supplements", "medications", "journal", "exercise").any(flagOn)
        else if (hub.isNotEmpty()) hub.any { flagOn(it.flag) } else flag == null || flagOn(flag)

    fun ownsRoute(r: String?): Boolean {
        // Navigation reports either a destination template or a concrete path. Person-scoped
        // tracker routes append one member segment, so exact-only matching made a Measurements
        // screen opened from Home highlight Home in the bottom bar on a real device.
        val path = r?.substringBefore('?') ?: return false
        fun owns(base: String): Boolean =
            path == base || path == "$base/{memberId}" ||
                (path.startsWith("$base/") && path.removePrefix("$base/").let { it.isNotBlank() && '/' !in it })
        return if (hub.isNotEmpty()) hub.any { owns(it.route) } else owns(route)
    }

    data object Me : Dest("me", "Me", Icons.Outlined.Favorite)
    data object Home : Dest("home", "Today", Icons.Outlined.Today)
    data object Assistant :
        Dest("assistant", "Assistant", Icons.Outlined.Forum, "assistant")
    data object Search : Dest("search", "Search", Icons.Outlined.Search)
    data object Health : Dest("health", "Health", Icons.Outlined.Favorite, placement = NavPlacement.UTILITY)
    data object People : Dest("people", "People", Icons.Outlined.Group)
    data object Caregiver :
        Dest("caregiver", "Caregiver", Icons.Outlined.VolunteerActivism, "caregiver")
    data object AllEntries : Dest("all-entries", "All entries", Icons.Outlined.History)
    data object Measurements : Dest("measurements", "Measurements", Icons.Outlined.MonitorHeart)
    data object Assessments :
        Dest("assessments", "Assessments", Icons.AutoMirrored.Outlined.FactCheck, "assessments")
    data object Episodes : Dest("episodes", "Episodes", Icons.Outlined.Bolt, "episodes")
    data object MeasurementData :
        Dest("measurement-data", "Measurement data", Icons.Outlined.MonitorHeart, "measurements")
    data object Calendar : Dest("calendar", "Calendar", Icons.Outlined.CalendarMonth)
    data object Reminders : Dest("reminders", "Reminders", Icons.Outlined.Notifications, placement = NavPlacement.UTILITY)
    data object Notifications : Dest("notifications", "Notifications", Icons.Outlined.Notifications, placement = NavPlacement.UTILITY)
    data object Sleep : Dest("sleep", "Sleep", Icons.Outlined.Bedtime, "sleep")
    data object Cycle : Dest("cycle", "Cycle", Icons.Outlined.WaterDrop, "cycle")
    // Own destination on `intimacy_log` alone — Cycle may be off. Twin: web NAV_GROUPS "/intimacy".
    data object Intimacy : Dest("intimacy", "Intimacy", Icons.Outlined.FavoriteBorder, "intimacy_log")
    data object Pregnancy : Dest("pregnancy", "Pregnancy", Icons.Outlined.ChildFriendly, "pregnancy")
    data object Nutrition : Dest("nutrition", "Nutrition", Icons.Outlined.Restaurant, "nutrition")
    data object Exercise :
        Dest("exercise", "Exercise", Icons.Outlined.FitnessCenter, "exercise")
    data object Treatments :
        Dest("treatments", "Treatment cycles", Icons.Outlined.Vaccines, "treatments")
    data object Supplements :
        Dest("supplements", "Supplements", Icons.Outlined.Medication, "supplements")
    data object Medications :
        Dest("medications", "Medications", Icons.Outlined.Medication, "medications")
    data object Inbox : Dest("inbox", "Inbox", Icons.Outlined.Inbox, "email_in")
    data object Documents : Dest("documents", "Documents", Icons.Outlined.Description, "documents")
    data object Labs : Dest("labs", "Lab results", Icons.Outlined.Science, "labs", personScoped = true)
    data object Allergies :
        Dest("allergies", "Allergies", Icons.Outlined.Warning, personScoped = true, placement = NavPlacement.UTILITY)
    data object Immunizations :
        Dest("immunizations", "Immunisations", Icons.Outlined.HealthAndSafety, "immunizations", personScoped = true)
    data object Travel :
        Dest("travel", "Travel health", Icons.Outlined.Flight, "travel", personScoped = true)
    // Nav hubs (presentation only — routes never change; landing pages carry tabs).
    data object MedsHub : Dest(
        "medications", "Regimen", Icons.Outlined.Medication,
        hub = listOf(
            HubChild("medications", "Medications", "medications", Icons.Outlined.Medication),
            HubChild("supplements", "Supplements", "supplements", Icons.Outlined.Medication),
            HubChild("treatments", "Treatment cycles", "treatments", Icons.Outlined.Vaccines),
        ),
    )
    // Cycle first: the README and every reproductive drawing order this hub Cycle · Pregnancy ·
    // Newborn · Growth. It stays a hub here because navGroups is the web twin; the Trends library
    // dissolves it into four rows of its own (ShellTables.kt `trendsDests`).
    data object ReproHub : Dest(
        "growth", "Reproductive health", Icons.Outlined.WaterDrop,
        hub = listOf(
            HubChild("cycle", "Cycle", "cycle", Icons.Outlined.WaterDrop),
            HubChild("pregnancy", "Pregnancy", "pregnancy", Icons.Outlined.ChildFriendly),
            HubChild("newborn", "Newborn", "newborn", Icons.Outlined.ChildCare),
            HubChild("growth", "Growth", "growth", Icons.Outlined.Straighten),
        ),
    )
    data object ExerciseHub : Dest(
        "exercise", "Exercise", Icons.Outlined.FitnessCenter,
        hub = listOf(
            HubChild("exercise", "Overview", "exercise", Icons.Outlined.Dashboard),
            HubChild("exercise/strength", "Strength", "exercise", Icons.Outlined.FitnessCenter),
            HubChild("exercise/cardio", "Cardio", "exercise", Icons.Outlined.DirectionsRun),
            HubChild("exercise/classes", "Classes", "exercise_classes", Icons.Outlined.SelfImprovement),
            HubChild("exercise/sport", "Sport & other", "exercise", Icons.Outlined.SportsBasketball),
        ),
    )
    // Hub: Today (the single-day diary) + Trends (multi-day nutrient/hydration analysis).
    // Both children share the "nutrition" flag — a hub child needs no new flag key.
    data object NutritionHub : Dest(
        "nutrition", "Nutrition", Icons.Outlined.Restaurant,
        hub = listOf(
            HubChild("nutrition", "Today", "nutrition", Icons.Outlined.Restaurant),
            HubChild("nutrition/trends", "Trends", "nutrition", Icons.Outlined.TrendingUp),
        ),
    )
    data object Screening :
        Dest("screening", "Screening", Icons.Outlined.VerifiedUser, "screening", personScoped = true)
    data object CareTeam :
        Dest("careteam", "Care team", Icons.Outlined.MedicalServices, "care_team")
    data object Insurance : Dest("insurance", "Insurance", Icons.Outlined.Shield, "insurance")
    data object DataQuality :
        Dest("dataquality", "Data quality", Icons.AutoMirrored.Outlined.Rule, "data_quality")
    data object YearReview :
        Dest("yearreview", "Year in review", Icons.Outlined.AutoAwesome, "year_review", personScoped = true)
    data object Growth : Dest("growth", "Growth", Icons.Outlined.Straighten, "growth")
    // Not in navGroups (the web twin): Newborn is a ReproHub child on web, a library row on Android.
    data object Newborn : Dest("newborn", "Newborn", Icons.Outlined.ChildCare, "newborn")
    // Not in navGroups: the tree has always been reached from People; More › Household lists it now.
    data object FamilyTree : Dest("family-tree", "Family tree", Icons.Outlined.AccountTree)
    data object Journal : Dest("journal", "Journal", Icons.Outlined.Book, "journal")
    data object MedicalHistory :
        Dest("medical-history", "Medical history", Icons.Outlined.History, personScoped = true)
    // Route-only (like MeasurementData, not in navGroups): one hub, reached from the Hubs list, a
    // person's page or a condition deep link. `hubId` is a UUID or a virtual `r:<record>:<n>` id,
    // URL-encoded by hubRoute(). The list is `hubs`, one hub is `hubs/{hubId}`.
    data object Hub : Dest("hubs/{hubId}", "Hub", Icons.Outlined.Dashboard, "condition_hubs")

    data object Hubs :
        Dest("hubs", "Condition hubs", Icons.Outlined.Hub, "condition_hubs", personScoped = true)
    data object History :
        Dest("history", "Family history", Icons.Outlined.Favorite, "family_history", personScoped = true)
    data object Genetics :
        Dest("genetics", "Genetics", Icons.Outlined.Biotech, "genetics", personScoped = true)
    data object Connections :
        Dest("connections", "Connections", Icons.Outlined.Group, "connections")
    data object Sharing : Dest("sharing", "Sharing & access", Icons.Outlined.Share, placement = NavPlacement.UTILITY)
    data object Integrations :
        Dest("integrations", "Integrations", Icons.Outlined.Sync, personScoped = true, placement = NavPlacement.UTILITY)
    data object Devices : Dest("devices", "Devices", Icons.Outlined.PhoneAndroid, placement = NavPlacement.UTILITY)
    data object ImportData :
        Dest("import-data", "Import data", Icons.Outlined.Upload, personScoped = true, placement = NavPlacement.UTILITY)
    data object DataExport : Dest("your-data", "Your data", Icons.Outlined.Archive)
    data object Reports : Dest("reports", "Reports", Icons.Outlined.Assignment, "reports")
    data object Users : Dest("users", "Users", Icons.Outlined.ManageAccounts, placement = NavPlacement.UTILITY)
    data object PlanLimits : Dest("plan", "Plan & limits", Icons.Outlined.DonutLarge, placement = NavPlacement.UTILITY)
    data object PlanUsage : Dest("plan-usage", "Plan & usage", Icons.Outlined.DonutLarge, placement = NavPlacement.UTILITY)
    data object Settings : Dest("settings", "Settings", Icons.Outlined.Settings, placement = NavPlacement.PINNED)
    // Deliberately NOT in navGroups (like MeasurementData): the public developer API's
    // key viewer is reached only from a subdued card at the bottom of Settings —
    // most users never need it.
    data object ApiKeys : Dest("api-keys", "API keys", Icons.Outlined.Key, placement = NavPlacement.UTILITY)
    // Like ApiKeys, NOT in navGroups: reached from Settings → Advanced only while the operator flag
    // `mcp_connector` is on (gated in appComposable via [routeGateFlag]). TWIN: iOS Dest.AiAssistants.
    data object AiAssistants : Dest("ai-assistants", "AI assistants", Icons.Outlined.SmartToy, placement = NavPlacement.UTILITY)
    data object Security : Dest("security", "Security", Icons.Outlined.Lock, placement = NavPlacement.UTILITY)
    // Like ApiKeys, NOT in navGroups: Today's "Protect your health records" card and Security open it.
    // TWIN: iOS Dest.SignInProtection.
    data object SignInProtection : Dest("sign-in-protection", PROTECT_TITLE, Icons.Outlined.Lock, placement = NavPlacement.UTILITY)
    data object Audit : Dest("audit", "Activity log", Icons.Outlined.History, placement = NavPlacement.UTILITY)
    data object Help : Dest("help", "Help", Icons.AutoMirrored.Outlined.HelpOutline, placement = NavPlacement.PINNED)
    data object Support : Dest("support", "Support", Icons.Outlined.SupportAgent, "support", placement = NavPlacement.UTILITY)
}

// The burger-menu drawer destinations, grouped into a few labelled sections so the
// (now long) list stays scannable. A section whose items are all feature-flagged-off is
// hidden. Kept in lockstep with the web nav groups in components/AppShell.tsx.
internal data class NavGroup(val title: String?, val dests: List<Dest>)

/** Presentation only, composed with the caller's operator/personal flag policy; not authorization.
 *  Twins: web/src/lib/nav.ts ↔ iOS App/Navigation.swift. */
internal fun navItemAvailable(
    dest: Dest,
    flagOn: (String) -> Boolean,
    soloMembers: Boolean,
    soloUsers: Boolean,
): Boolean {
    if (!dest.visible(flagOn)) return false
    if (dest == Dest.Caregiver && soloMembers) return false
    if (dest == Dest.Users && soloUsers) return false
    if (dest == Dest.Connections && soloMembers && soloUsers) return false
    return true
}

/** Keep canonical Dest identity for route ownership; display labels are projected separately. */
internal fun navItemLabel(dest: Dest, flagOn: (String) -> Boolean, soloMembers: Boolean): String {
    if (dest == Dest.People && soloMembers) return "My profile"
    if (dest == Dest.MedsHub) return dest.hub.filter { flagOn(it.flag) }.singleOrNull()?.label ?: dest.label
    return dest.label
}

/** Old names that keep finding a renamed page in Go-to search. Twins: web lib/nav.ts ↔ iOS App/Navigation.swift. */
private val NAV_SEARCH_ALIASES = mapOf("treatments" to "treatments")

internal fun navAliasMatches(route: String, lowerQuery: String): Boolean =
    NAV_SEARCH_ALIASES[route]?.contains(lowerQuery) == true

internal fun primaryNavGroups(
    flagOn: (String) -> Boolean,
    soloMembers: Boolean,
    soloUsers: Boolean,
): List<NavGroup> = navGroups.map { group ->
    group.copy(dests = group.dests.filter {
        it.placement == NavPlacement.PRIMARY && navItemAvailable(it, flagOn, soloMembers, soloUsers)
    }.map { dest ->
        if (dest == Dest.MedsHub) {
            when (dest.hub.filter { flagOn(it.flag) }.singleOrNull()?.route) {
                Dest.Medications.route -> Dest.Medications
                Dest.Supplements.route -> Dest.Supplements
                Dest.Treatments.route -> Dest.Treatments
                else -> dest
            }
        } else dest
    })
}.filter { it.dests.isNotEmpty() }

// Optional, flag-gated features a user may hide from their OWN nav (Settings → Menu features)
// — a personal declutter preference synced via `me.hidden_features` and composed with operator
// flags in Session.flag(). Keys must match the nav `flag` keys; core (unflagged) destinations
// aren't listed. Twin: web `HIDEABLE_FEATURES` in lib/features.ts — keep keys + grouping in sync.
data class HideableFeature(val key: String, val label: String, val group: String)

val HIDEABLE_FEATURES = listOf(
    HideableFeature("assistant", "Assistant", "General"),
    HideableFeature("caregiver", "Caregiver overview", "General"),
    HideableFeature("assessments", "Assessments & surveys", "Track"),
    HideableFeature("episodes", "Episodes", "Track"),
    HideableFeature("sleep", "Sleep", "Track"),
    HideableFeature("nutrition", "Nutrition", "Track"),
    HideableFeature("journal", "Journal", "Track"),
    HideableFeature("medications", "Medications", "Track"),
    HideableFeature("supplements", "Supplements", "Track"),
    HideableFeature("exercise", "Exercise", "Track"),
    HideableFeature("exercise_classes", "Exercise — classes", "Track"),
    HideableFeature("treatments", "Treatment cycles", "Track"),
    HideableFeature("cycle", "Menstrual cycle", "Track"),
    HideableFeature("intimacy_log", "Intimacy quick-log", "Track"),
    HideableFeature("pregnancy", "Pregnancy", "Track"),
    HideableFeature("newborn", "Newborn", "Track"),
    HideableFeature("growth", "Growth", "Track"),
    HideableFeature("condition_hubs", "Condition hubs", "Records"),
    HideableFeature("documents", "Documents", "Records"),
    HideableFeature("email_in", "Inbox", "Records"),
    HideableFeature("labs", "Lab results", "Records"),
    HideableFeature("immunizations", "Immunisations", "Records"),
    HideableFeature("travel", "Travel health", "Records"),
    HideableFeature("screening", "Screening", "Records"),
    HideableFeature("care_team", "Care team", "Records"),
    HideableFeature("insurance", "Insurance", "Records"),
    HideableFeature("family_history", "Family history", "Records"),
    HideableFeature("genetics", "Genetics", "Records"),
    HideableFeature("connections", "Connections", "Sharing"),
    HideableFeature("reports", "Reports", "Data"),
    HideableFeature("year_review", "Year in review", "Data"),
    HideableFeature("data_quality", "Data quality", "Data"),
    // NOTE: "support" is deliberately NOT hideable — hiding it would dead-end the
    // operator-reply notification deep link while replies keep arriving; it's a system
    // surface like Settings/Activity log (the operator flag still applies).
)

val HIDEABLE_FEATURE_GROUPS: List<String> = HIDEABLE_FEATURES.map { it.group }.distinct()

internal val navGroups =
    listOf(
        NavGroup(null, listOf(Dest.Me, Dest.Home, Dest.Assistant, Dest.Search, Dest.People, Dest.Caregiver)),
        NavGroup(
            "Track",
            // The first seven match the supplied Track rail exactly: Measurements, All entries
            // (inserted below), Sleep, Nutrition, Journal, Regimen and Exercise. Less-common
            // trackers remain reachable by continuing the horizontal row.
            listOf(Dest.Measurements, Dest.Sleep, Dest.NutritionHub, Dest.Journal, Dest.MedsHub, Dest.ExerciseHub, Dest.Assessments, Dest.Episodes, Dest.ReproHub, Dest.Intimacy),
        ),
        NavGroup("Records", listOf(Dest.Documents, Dest.Inbox, Dest.Labs, Dest.Allergies, Dest.Immunizations, Dest.Travel, Dest.Screening, Dest.CareTeam, Dest.Insurance, Dest.MedicalHistory, Dest.Hubs, Dest.History, Dest.Genetics)),
        NavGroup("Schedule", listOf(Dest.Calendar, Dest.Reminders, Dest.Notifications)),
        NavGroup("Sharing", listOf(Dest.Connections, Dest.Sharing, Dest.Users)),
        NavGroup("Data", listOf(Dest.Health, Dest.Integrations, Dest.ImportData, Dest.DataExport, Dest.Reports, Dest.YearReview, Dest.DataQuality)),
        NavGroup("System", listOf(Dest.Settings, Dest.PlanUsage, Dest.Security, Dest.Devices, Dest.Audit, Dest.Help, Dest.Support)),
    )

/** More's route. The bar's other routes are `home`, [TRENDS_ROUTE] and [RECORDS_ROUTE] (ShellTables.kt). */
internal const val MORE_ROUTE = "more"

/**
 * Settings, with the optional panel argument.
 *
 * The panels are local state inside [SettingsScreen], so before this there was no way for
 * "Manage features" — drawn on Trends and on every feature-off page — to land anywhere but
 * the Settings root, two taps above the toggles it names. Navigating to the bare route still opens
 * the root; [settingsPanelForArg] resolves the argument.
 */
internal const val SETTINGS_ROUTE = "settings?panel={panel}"

internal fun settingsPanelRoute(panel: String): String = "${Dest.Settings.route}?panel=$panel"

/** Fresh routes with local navigation or vault-backed reads. Mounted online routes are
 * retained independently by [offlineRouteCanRender]. */
internal fun offlineRouteAvailable(route: String): Boolean = route in setOf(
    Dest.Me.route, Dest.Home.route, TRENDS_ROUTE, TRENDS_CATALOG_ROUTE, RECORDS_ROUTE, MORE_ROUTE,
    Dest.Health.route, Dest.People.route, Dest.Search.route,
    Dest.AllEntries.route, Dest.Measurements.route, Dest.MeasurementData.route,
    "measurements/{memberId}?metric={metric}&unit={unit}", "person/{memberId}/timeline",
    READING_ROUTE, "log/{eventId}",
    Dest.Calendar.route, "calendar/{memberId}?event={eventId}", "reminders", "notifications",
    Dest.Sleep.route + "?log={log}", "sleep/{memberId}?log={log}",
    Dest.Nutrition.route, "nutrition/{memberId}",
    Dest.Exercise.route, "exercise/{memberId}", "exercise/strength", "exercise/cardio", "exercise/classes", "exercise/sport",
    Dest.Supplements.route, "supplements/{memberId}?item={item}",
    Dest.Medications.route, "medications/{memberId}?item={item}",
    Dest.Documents.route, "documents/{memberId}", "collection/{collectionId}", "document/{documentId}",
    // One record reads the vaulted records snapshot (its links stay online-only).
    "record/{recordId}",
    Dest.Settings.route, SETTINGS_ROUTE, Dest.Help.route,
    // Block screenshots, biometric/PIN lock + duress PIN and auto-lock live entirely in on-device
    // TokenStore/Keystore and need no network — Security must not blank while offline just because
    // its Password/2FA/Devices/key-check cards do (those cards show their own offline notice).
    Dest.Security.route,
    // Vault-served drill-downs: the person page (roster + records + regimen + readings) and a
    // condition hub (the record's vault copy + pinned metrics + medications + episodes + events).
    "person/{memberId}", "condition/{recordId}?do={do}", Dest.Hubs.route, Dest.Hub.route + "?do={do}",
    // Daily trackers whose lists ride the vault (VaultDatasets JOURNAL_ENTRIES … STAND_TESTS).
    Dest.Journal.route, "journal/{memberId}", Dest.Cycle.route, "cycle/{memberId}", "cycle/{memberId}/intimacy", Dest.Intimacy.route, "intimacy/{memberId}", "newborn",
    Dest.Episodes.route, "episodes/{memberId}", Dest.Pregnancy.route, "pregnancy/{memberId}",
    Dest.Growth.route, "growth/{memberId}",
)


internal data class TabSwitchIntent(
    val sourceEntryId: String,
    val targetTab: String,
) {
    fun matches(initialEntryId: String, targetRoute: String?): Boolean =
        initialEntryId == sourceEntryId && tabOwning(targetRoute) == targetTab
}
internal fun tabSwitchEnterTransition(
    intent: TabSwitchIntent?, initialEntryId: String, targetRoute: String?,
): EnterTransition? = if (intent?.matches(initialEntryId, targetRoute) == true) EnterTransition.None else null

internal fun tabSwitchExitTransition(
    intent: TabSwitchIntent?, initialEntryId: String, targetRoute: String?,
): ExitTransition? = if (intent?.matches(initialEntryId, targetRoute) == true) ExitTransition.None else null

/**
 * Routes whose SCREEN places the person control itself, so the shell stays out of their header.
 *
 * `ScreenHeader` composes the shell's chip BESIDE a screen's own trailing rather than being
 * replaced by it, which is what stopped Measurements, Sleep, Assessments and Growth losing the
 * chip — and which would draw two switchers on the two screens whose option list the shell's
 * roster cannot express: Regimen's scope carries an "Everyone" entry, and Genetics selects the
 * member whose variants it reads. Both use the same [PersonChip] component; only the placement
 * differs, and exactly one renders.
 */
internal fun screenPlacesItsOwnPersonChip(route: String?): Boolean {
    val path = route?.substringBefore('?') ?: return false
    if (path == "hubs/{hubId}") return true
    return listOf(Dest.Medications, Dest.Supplements, Dest.Genetics).any { it.ownsRoute(path) }
}

/**
 * The More rows the supplied design draws, in the order it draws them — a **presentation hint, not a
 * gate**. Documents, Lab results and Family history were three more; they left with the Records group, and
 * the Records tab carries their summaries now.
 *
 * It used to be a whitelist: More rendered only these, and the other twenty-five registered
 * destinations (Users, Reports, Immunisations, Help, Support, Security, Devices, …) had no entry
 * point anywhere in the app once the drawer went. Cross-platform parity outranks the sample
 * content of one frame, so More now renders every [moreGroups] destination that passes its flag.
 * These keep their live summaries ([summaryDestinations]) and sort to the top of their group;
 * everything else follows as a plain row.
 */
internal val morePrimaryDestinations: Set<Dest> = linkedSetOf(
    Dest.Connections, Dest.Sharing,
    Dest.Health, Dest.Integrations,
    Dest.Settings, Dest.Audit, Dest.Notifications,
)

internal fun morePresentation(dest: Dest, liveStatus: String? = null): Pair<String, String> = when (dest) {
    Dest.People -> "People" to (liveStatus ?: "Everyone in your household")
    Dest.Connections -> "Connections" to (liveStatus ?: "Invitations and linked people")
    Dest.Sharing -> "Shared links" to "Links and access you have shared"
    Dest.Health -> "Health Connect" to "Permissions and recent sync"
    Dest.Integrations -> "Integrations" to "Connected apps and devices"
    Dest.Settings -> "Settings" to "Appearance, security and features"
    Dest.Audit -> "Activity log" to "Account and record activity"
    else -> dest.label to liveStatus.orEmpty()
}

internal fun showShellNavigation(route: String?, soloPeople: Boolean): Boolean = when (route?.substringBefore('?')) {
    "person/{memberId}", "history/person/{memberId}" -> soloPeople
    "person/{memberId}/reading", "log/{eventId}", "extract", "extract/{documentId}", "document-share/{documentId}",
    "document/{documentId}", "collection/{collectionId}", "condition/{recordId}", "record/{recordId}",
    "hubs/{hubId}" -> false
    else -> true
}

// "Go to" targets for the Search screen's command-palette section — derived from the nav
// groups (one source of truth, so it can't drift), minus Search itself.
private fun searchJumpTargets(session: Session): List<SearchJumpTarget> =
    (primaryNavGroups(session::flag, soloMembers(session.usage), soloUsers(session.usage)).flatMap { it.dests } +
        listOf(Dest.Settings, Dest.Help))
        .filter { it != Dest.Search }
        .flatMap { d ->
            if (d.hub.isNotEmpty()) {
                d.hub.filter { session.flag(it.flag) }.map { c -> SearchJumpTarget(c.label, c.route, c.icon, c.flag, d.label) }
            } else listOf(SearchJumpTarget(navItemLabel(d, session::flag, soloMembers(session.usage)), d.route, d.icon, d.flag))
        } + SearchJumpTarget("More features", settingsPanelRoute("features"), Icons.Outlined.Settings, null)

// Which flag gates a given app route — derived from the nav groups too, so there is no second
// route -> flag mapping to drift. Used by the help center to hide articles ABOUT features this
// deployment doesn't ship. Hub children carry their own flag.
// Twin: web `FLAG_BY_ROUTE` in pages/HelpCenter.tsx (built from NAV_GROUPS).
internal val flagByRoute: Map<String, String> =
    (navGroups.flatMap { it.dests } + listOf(Dest.MeasurementData, Dest.ApiKeys))
        .flatMap { d ->
            if (d.hub.isNotEmpty()) {
                d.hub.map { c -> c.route to c.flag }
            } else {
                listOfNotNull(d.flag?.let { d.route to it })
            }
        }
        .toMap()

// The drawn name of each route — derived from the nav groups for the same reason [flagByRoute] is,
// so there is no second route -> label map to drift. Hub children carry their own label.
private val labelByRoute: Map<String, String> =
    (navGroups.flatMap { it.dests } + listOf(Dest.MeasurementData, Dest.ApiKeys, Dest.SignInProtection))
        .flatMap { d ->
            if (d.hub.isNotEmpty()) d.hub.map { c -> c.route to c.label } else listOf(d.route to d.label)
        }
        .toMap()

/** The destination's own title, so a state rendered in place of its content (the offline wall)
 *  still reads as that screen. Member drill-downs inherit their owner's label. */
internal fun destinationLabelForRoute(route: String?): String? {
    val path = route?.substringBefore("?") ?: return null
    if (path == Dest.FamilyTree.route) return Dest.FamilyTree.label
    labelByRoute[path]?.let { return it }
    return labelByRoute[path.removeSuffix("/{memberId}")]
}

/** A linked record of ANY type opens its canonical read detail: readable for every
 *  role and without the condition-hub flag. Twin: iOS RouteBuilder `.record(id)`. */
internal fun linkedDocumentRecordRoute(record: RecordOut): String = "record/${record.id}"

/** Resolve the flag for the route template reported by Navigation. Exact hub leaves come from
 * [flagByRoute]; member/document drill-down templates inherit their owning feature. Keeping this
 * pure makes restored-back-stack and stale-deep-link coverage deterministic. */
internal fun featureFlagForRoute(route: String?): String? {
    val path = route?.substringBefore("?") ?: return null
    flagByRoute[path]?.let { return it }
    path.removeSuffix("/{memberId}").takeIf { it != path }
        ?.let { flagByRoute[it] }
        ?.let { return it }
    return when (path) {
        "cycle/{memberId}/intimacy" -> "intimacy_log"
        "condition/{recordId}", "hubs/{hubId}" -> "condition_hubs"
        "extract", "extract/{documentId}" -> "lab_extraction"
        "collection/{collectionId}", "document/{documentId}",
        "document-share/{documentId}" -> "documents"
        "support/{ticketId}" -> "support"
        "inbox/{itemId}" -> "email_in"
        else -> null
    }
}

/** The flag that gates a registered route's content. Unlike [featureFlagForRoute] (which help also
 *  reads) it gates AI assistants, whose help article stays visible with the feature off, like web. */
internal fun routeGateFlag(route: String): String? =
    if (route == Dest.AiAssistants.route) "mcp_connector" else featureFlagForRoute(route)

@Composable
fun AppRoot() {
    // Explicit factory so the AndroidViewModel is constructed with the Application
    // regardless of the host's default factory.
    val vm: MainViewModel = viewModel(
        factory = viewModelFactory {
            initializer { MainViewModel(this[APPLICATION_KEY] as Application) }
        },
    )
    // Auto-lock: re-lock after the idle timeout when the whole app returns to foreground.
    // ProcessLifecycleOwner (not the Activity's lifecycle) so a rotation/config-change
    // doesn't count as "backgrounded".
    val processOwner = ProcessLifecycleOwner.get()
    DisposableEffect(processOwner) {
        val observer = LifecycleEventObserver { _, event ->
            when (event) {
                Lifecycle.Event.ON_STOP -> vm.onAppBackgrounded()
                Lifecycle.Event.ON_START -> {
                    vm.onAppForegrounded()
                    // Also the process-start check: adding the observer replays ON_START.
                    vm.checkClientPolicy()
                }
                else -> {}
            }
        }
        processOwner.lifecycle.addObserver(observer)
        onDispose { processOwner.lifecycle.removeObserver(observer) }
    }
    com.dossiermd.ui.theme.DossierMDTheme(vm.themeMode, vm.accent, vm.highContrast) {
        // A themed surface behind everything so the login / lock / loading screens paint
        // the app's background colour (not the bare window background, which is dark).
        androidx.compose.material3.Surface(
            modifier = androidx.compose.ui.Modifier.fillMaxSize(),
            color = androidx.compose.material3.MaterialTheme.colorScheme.background,
        ) {
            AppRootContent(vm)
        }
    }
}

/** Whether the blocking screen is what the root shows: always while an update is required,
 *  except when the person is viewing the offline copy, and never the sign-in form in its place
 *  (nothing may be sent in that mode, so there is nothing to sign in with). */
internal fun showsUpdateRequired(required: Boolean, viewingOffline: Boolean, signedOut: Boolean): Boolean =
    required && (!viewingOffline || signedOut)

/** Keeps a screen shown outside the shell clear of the status bar, the navigation buttons, a camera
 *  cut-out and the keyboard. Android 15 and later draw the app behind them; the shell's own bars
 *  handle that for signed-in screens. */
@Composable
private fun InsideSystemBars(content: @Composable () -> Unit) {
    Box(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background).safeDrawingPadding()) { content() }
}

/** What the root shows. "Update required" (ADR-0062) replaces EVERYTHING while
 *  [com.dossiermd.data.ClientUpgradeState] is set: the lock screen, sign-in and the shell. The one
 *  way past it is "View offline copy", which shows the normal app (the lock screen first) reading
 *  the offline vault under [UpdateRequiredOfflineBanner]. */
@Composable
internal fun AppRootContent(vm: MainViewModel, foregroundServices: Boolean = true) {
    val upgrade = com.dossiermd.data.ClientUpgradeState
    if (showsUpdateRequired(upgrade.required, upgrade.viewingOffline, signedOut = vm.auth == AuthState.LoggedOut)) {
        InsideSystemBars { UpdateRequiredScreen(check = { vm.repo.checkClientPolicy() }, canViewOffline = { vm.repo.canViewOfflineCopy() }) }
    } else {
        val signedIn = (vm.auth as? AuthState.LoggedIn)?.takeIf { !vm.locked || vm.keepsShellBehindLock }
        // ONE call site, locked or not: the shell must stay the same composition for the person to
        // come back to the screen and the text they left.
        // An opened reset link covers the app, the lock included: it reads nothing kept here.
        val reset = PendingReset.link
        if (signedIn != null) LockableShell(hidden = vm.locked || reset != null) {
            // First-run setup stands in place of the app, so nothing the shell asks can lie over it.
            if (WelcomeWizard.isOpen(signedIn.session.me)) WelcomeSetup(vm, signedIn.session)
            else MainShell(vm, signedIn, foregroundServices)
            // One-time "informational only, not medical advice" gate, over everything
            // until acknowledged (recorded server-side, so it never reappears).
            if (signedIn.session.me.disclaimer_acknowledged_at == null) {
                DisclaimerGate(vm)
            }
        }
        if (reset != null) ResetPasswordScreen(vm, reset, onClose = PendingReset::close)
        else if (vm.locked) InsideSystemBars { LockScreen(vm) }
        else if (signedIn == null && vm.auth == AuthState.LoggedOut) LoginScreen(vm)
        else if (signedIn == null) InsideSystemBars { when (vm.auth) {
            // A cold start that couldn't reach the server AND has no offline snapshot to
            // open instead: say so and offer a retry. Nothing has been signed out.
            AuthState.Loading ->
                vm.restoreError?.let {
                    var confirmSignOut by remember { mutableStateOf(false) }
                    // Read again with each attempt, and when Sign out asks: a sign-in or a retry may
                    // have claimed held entries since.
                    val findQueue = { runCatching { vm.repo.offlineQueue() }.getOrNull() }
                    val queue = remember(vm, it, vm.restoreRetrying, confirmSignOut) { findQueue() }
                    val queued = rememberQueuedWriteCount(queue)
                    if (confirmSignOut) SignOutConfirmDialog(vm, queued, onDismiss = { confirmSignOut = false },
                        keepsEntries = vm.repo.keepsEntriesWhenAbandoned(), onConfirm = { vm.signOutUnreachable() })
                    UnreachableScreen(
                        message = it,
                        onRetry = { vm.retryRestore() },
                        retrying = vm.restoreRetrying,
                        onSignOut = { if (queued.needsSignOutConfirm || queue !== findQueue()) confirmSignOut = true else vm.signOutUnreachable() },
                        onReauthenticate = if (vm.refreshSignInRequired) ({ vm.reauthenticate() }) else null,
                    )
                } ?: SectionLoading()
            else -> Unit
        } }
    }
}

/** The biometric gate shown over everything when [MainViewModel.locked]. Auto-prompts on
 *  appearance and offers a password sign-in fallback (e.g. if biometrics changed). */
@Composable
private fun LockScreen(vm: MainViewModel) {
    // Back leaves the app. The shell below still has its own Back handlers.
    val activity = LocalContext.current.findFragmentActivity()
    BackHandler { activity?.moveTaskToBack(true) }
    // PIN lock (with duress) and biometric lock are mutually exclusive.
    if (vm.pinLockEnabled) PinLockScreen(vm) else BiometricLockScreen(vm)
}

/** Shown when the app can't reach DossierMD on a cold start and has no offline snapshot to open
 *  instead. Retry is the primary action — offline, a signed-out user is stuck — but sign-out has
 *  to stay reachable, or a session pointed at a host that is permanently gone (a staging tester,
 *  an account moved between regions) is a dead end with no route to the environment picker. */
@Composable
internal fun UnreachableScreen(message: String, onRetry: () -> Unit, onSignOut: () -> Unit, onReauthenticate: (() -> Unit)? = null, retrying: Boolean = false) {
    BoxWithConstraints(Modifier.fillMaxSize()) {
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(16.dp, Alignment.CenterVertically),
            modifier = Modifier.fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .heightIn(min = maxHeight)
                .padding(32.dp),
        ) {
            Box(
                modifier = Modifier
                    .size(72.dp)
                    .clip(androidx.compose.foundation.shape.CircleShape)
                    .background(MaterialTheme.colorScheme.secondaryContainer),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    Icons.Outlined.CloudOff,
                    contentDescription = null,
                    modifier = Modifier.size(34.dp),
                    tint = MaterialTheme.colorScheme.primary,
                )
            }
            Text(
                "Can't connect",
                style = MaterialTheme.typography.titleLarge.copy(fontSize = 23.sp, lineHeight = 27.6.sp),
                color = MaterialTheme.colorScheme.onSurface,
                fontWeight = FontWeight.SemiBold,
            )
            Text(
                message,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = androidx.compose.ui.text.style.TextAlign.Center,
            )
            if (onReauthenticate != null) Button(onClick = onReauthenticate) { Text("Sign in again") }
            else Button(onClick = onRetry, enabled = !retrying) { Text(if (retrying) "Retrying…" else "Try again") }
            TextButton(onClick = onSignOut) { Text("Sign out") }
        }
    }
}

/** Walk the ContextWrapper chain to the hosting FragmentActivity (BiometricPrompt needs it).
 *  Shared with the Settings biometric toggle — one helper, not duplicated. */
internal fun Context.findFragmentActivity(): FragmentActivity? {
    var ctx: Context? = this
    while (ctx is ContextWrapper) {
        if (ctx is FragmentActivity) return ctx
        ctx = ctx.baseContext
    }
    return null
}

/** A rejected destination must not restore the saved stack that contained it. */
internal fun redirectDisabledRouteHome(nav: androidx.navigation.NavHostController) {
    nav.clearBackStack(Dest.Home.route)
    nav.navigate(Dest.Home.route) {
        popUpTo(nav.graph.id) { inclusive = false }
        launchSingleTop = true
        restoreState = false
    }
}

private fun returnToDocumentsLibrary(nav: androidx.navigation.NavHostController) {
    if (!nav.popBackStack(Dest.Documents.route, inclusive = false)) {
        nav.navigate(Dest.Documents.route) {
            popUpTo(nav.graph.id) { inclusive = false }
            launchSingleTop = true
            restoreState = false
        }
    }
}

@Composable
internal fun OperatorDisabledRoute(onHome: () -> Unit) {
    LaunchedEffect(Unit) { onHome() }
    // Keep a real, actionable surface while navigation attaches/transitions. Do not advertise
    // the operator-disabled feature or offer the user's hidden-feature restore mutation.
    ScreenColumn("Page unavailable", intro = "Return to Today to continue.") {
        Button(onClick = onHome) { Text("Go to Today") }
    }
}

/** The self-hidden branch of [MainShell.appComposable]: the panel, plus the one write that restores the
 *  page — the SAME PATCH /me the Settings → Menu features toggle uses (ui/Screens.kt). */
@Composable
private fun FeatureOffRoute(
    flag: String,
    vm: MainViewModel,
    session: Session,
    onManageFeatures: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    var saving by remember(flag, session.me.id) { mutableStateOf(false) }
    var error by remember(flag, session.me.id) { mutableStateOf<String?>(null) }
    FeatureOffPage(
        flag = flag,
        saving = saving,
        error = error,
        onRestore = {
            saving = true
            error = null
            scope.launch {
                runCatching {
                    vm.setFeatureVisibility(flag, true)
                }.onSuccess {
                    saving = false
                }.onFailure {
                    saving = false
                    error = "Couldn’t turn ${featureDisplayLabel(flag)} on. Try again."
                }
            }
        },
        onManageFeatures = onManageFeatures,
    )
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun MainShell(
    vm: MainViewModel,
    state: AuthState.LoggedIn,
    foregroundServices: Boolean = true,
    initialDestination: String? = null,
    homeToday: () -> LocalDate = { LocalDate.now(displayZone()) },
    nowMillis: () -> Long = System::currentTimeMillis,
) {
    ProvideFocusHandoff(owner = listOf(vm.repo, state.session.me.id, state.session.activeFamilyId,
        formEpoch(vm.repo))) {
        MainShellContent(vm, state, foregroundServices, initialDestination, homeToday, nowMillis)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun MainShellContent(
    vm: MainViewModel,
    state: AuthState.LoggedIn,
    foregroundServices: Boolean = true,
    initialDestination: String? = null,
    homeToday: () -> LocalDate = { LocalDate.now(displayZone()) },
    nowMillis: () -> Long = System::currentTimeMillis,
) {
    LeaveFamilyResultHost(vm)
    if (foregroundServices) {
        RequestNotificationPermission(ask = state.session.me.disclaimer_acknowledged_at != null && !WelcomeWizard.mayBeDue(state.session))
    }
    // One-time offer to enable biometric unlock after a fresh sign-in.
    if (vm.offerBiometricSetup && !WelcomeWizard.mayBeDue(state.session)) {
        val ctx = LocalContext.current
        val activity = remember(ctx) { ctx.findFragmentActivity() }
        AlertDialog(
            onDismissRequest = { vm.dismissBiometricOffer() },
            confirmButton = {
                TextButton(onClick = {
                    activity?.let { vm.enableBiometric(it) }
                    vm.dismissBiometricOffer()
                }) { Text("Enable") }
            },
            dismissButton = { TextButton(onClick = { vm.dismissBiometricOffer() }) { Text("Not now") } },
            title = { Text("Lock with biometrics?") },
            text = {
                Text(
                    "Protect your health data — unlock DossierMD with your fingerprint or face. " +
                        "Your session is encrypted on this device. You can change this any time in " +
                        "Settings → Security.",
                )
            },
        )
    }
    val nav = rememberNavController()
    val documentsSelectionState = rememberSaveable(state.session.activeFamilyId) {
        mutableStateOf<String?>(null)
    }
    var notifRefresh by remember { mutableStateOf(0) }
    val notifs by load(state.session.activeFamilyId to notifRefresh) {
        vm.repo.api.notifications(state.session.activeFamilyId)
    }
    val notificationSummary = notifs?.fold(
        onSuccess = { notes -> "${notes.count { !it.read }} unread" },
        onFailure = { "Summary unavailable · open details" },
    ) ?: "Loading summary…"
    // Support inbox unread → a drawer badge on Support (twin of the web nav badge). Fetched
    // only when the support feature is on; refreshes live on the SSE "support" event.
    val supportTickets by load(state.session.activeFamilyId to SupportRefresh.version) {
        if (state.session.flag("support")) {
            runCatching { vm.repo.api.supportTickets() }.getOrDefault(emptyList())
        } else {
            emptyList()
        }
    }
    val supportUnread = supportTickets?.getOrNull()?.count { it.unread } ?: 0
    val backStack by nav.currentBackStackEntryAsState()
    val route = backStack?.destination?.route
    val focusHandoff = LocalFocusHandoff.current!!
    // Resolve placeholders so a pending launch belongs only to its requested destination.
    val focusPath = route?.substringBefore('?')?.split('/')?.joinToString("/") { part ->
        if (part.startsWith("{")) backStack?.arguments?.getString(part.trim('{', '}')).orEmpty() else part
    }
    DisposableEffect(focusHandoff, backStack?.id, focusPath) {
        focusHandoff.routeChanged(backStack?.id, focusPath)
        onDispose { }
    }
    var tabSwitchIntent by remember { mutableStateOf<TabSwitchIntent?>(null) }
    LaunchedEffect(backStack?.id, tabSwitchIntent) {
        val intent = tabSwitchIntent
        if (intent != null && backStack?.id != intent.sourceEntryId) {
            // Keep the intent alive through the frame in which NavHost resolves this entry pair,
            // then consume it so the next push inside the selected tab uses normal navigation.
            withFrameNanos { }
            if (tabSwitchIntent == intent) tabSwitchIntent = null
        }
    }
    // Consume a deep-link from a tapped system notification (e.g. "log/<eventId>",
    // "support/<ticketId>", "caregiver"). MainActivity is exported, so this extra is
    // attacker-reachable — validate it against the ONLY routes the app emits and wrap
    // navigation so a bogus value can never crash the app. "support/<id>",
    // the bare "caregiver" (adherence-drop nudge → the caregiver overview) and the bare
    // "security" (new-sign-in alert → the Security screen's devices list) are consciously
    // allowlisted; an unknown id just shows the load-failure state.
    //
    // The bare "journal" / "measurements" / "medications" / "nutrition" are the HOME-SCREEN
    // WIDGET quick-log deep-links (widget/DossierMDWidget.kt `openRoute`): a mood entry and a
    // blood-pressure reading both need a value, so those tiles open the right editor instead of
    // writing a blank one. They are ordinary top-level destinations — landing on one reveals no
    // more than opening the app and tapping the nav item does.
    val covered = LocalAppLocked.current
    androidx.compose.runtime.LaunchedEffect(PendingNav.route, covered) {
        if (covered) return@LaunchedEffect // opens after the unlock
        PendingNav.route?.let { target ->
            pendingNavDestination(target)?.let { safeTarget ->
                val open: () -> Unit = { runCatching { nav.navigate(safeTarget) }; Unit }
                vm.settingsDraftGuard?.requestLeave(open) ?: open()
            }
            PendingNav.route = null
        }
    }
    // Debug source-set registration supplies this allowlist; release receives/consumes nothing.
    LaunchedEffect(DebugRouteEntry.pendingRoute, covered) {
        if (covered) return@LaunchedEffect
        DebugRouteEntry.deliver(nav, ActivePerson.memberId ?: state.session.selfMemberId)
    }
    // A plain scope for the shell's own fire-and-forget writes (a help-article vote, the quick-log
    // usage record). It was the drawer's scope; the drawer is gone and the scope is not about navigation.
    val shellScope = rememberCoroutineScope()
    val quickLogUsageLock = remember { kotlinx.coroutines.sync.Mutex() }

    // Bottom-bar quick-add ("+") sheet. Hidden for read-only viewers (ui/Roles.kt).
    var quickAddOpen by remember { mutableStateOf(false) }
    var intimacyOpen by remember { mutableStateOf(false) }
    var captureMemberId by remember(state.session.activeFamilyId) { mutableStateOf<String?>(null) }
    var voiceOpen by remember { mutableStateOf(false) }
    var voiceAutoStart by remember { mutableStateOf(false) }
    val editable = canEdit(state.session)
    // Nothing can be added to a family whose key this login doesn't hold.
    val canAdd = editable && familyKeyBlock(state.session.activeFamilyId) == null && !nobodyKnown(state.session)
    LaunchedEffect(canAdd) { if (!canAdd) quickAddOpen = false }
    val selfId = state.session.selfMemberId
    // Acceptance belongs to the requesting login, and survives the family-keyed route's adoption.
    var familyErasureRequestId by remember(vm.repo, state.session.me.id) { mutableStateOf<String?>(null) }
    val trendsSnapshot = remember(vm.repo, state.session.me.id, state.session.activeFamilyId, ActivePerson.memberId, displayZone().id) {
        TrendsReadSnapshot()
    }
    // Solo declutter (ui/Capabilities.kt): a 1-seat unit holding just one person has no People
    // list/tree to manage — the People route redirects straight to that person, and More's Household
    // is one "Add a person" row. The bar itself never changes. Twin: web AppShell + PeoplePage.
    val soloPeople = soloMembers(state.session.usage)

    // The roster, for the top-bar person switcher. The globally-selected person
    // ([ActivePerson]) defaults to the signed-in user and resets when the family changes.
    // Retain refreshes within one family only; another family's roster is never a valid scope.
    val shellRoster by androidx.compose.runtime.key(state.session.activeFamilyId) {
        load(MembersRefresh.version) { vm.repo.api.members(state.session.activeFamilyId) }
    }
    // Still loading while nobody is chosen and the login's own person isn't known ([selfPending]).
    val shellMembers = shellRoster.takeUnless { nobodyKnown(state.session) }
    // Read-safe: names for the shell; no list or count is drawn from it.
    val shellMemberList = shellMembers?.getOrNull().orEmpty()
    val targetPerson = quickAddPerson(shellMemberList, ActivePerson.memberId, state.session.defaultPersonId)
    val openQuickAddVoice: ((Boolean) -> Unit)? =
        if (canAdd && !state.session.me.is_demo && state.session.flag("voice") && targetPerson != null) ({ autoStart ->
            if (quickAddOpen) focusHandoff.handoff()
            quickAddOpen = false
            captureMemberId = targetPerson.id
            ActivePerson.memberId = targetPerson.id
            voiceAutoStart = autoStart
            voiceOpen = true
        }) else null
    val shellMemberIds = shellRoster?.getOrNull()?.mapTo(linkedSetOf()) { it.id }
    val routeMemberId = backStack?.arguments?.getString("memberId")
    // Another person: a page opened for one person opens for the new one.
    fun selectPerson(selectedMemberId: String) {
        ActivePerson.memberId = selectedMemberId
        // A link to one item or event of this person stays open.
        if (selectedMemberId == routeMemberId) return
        val replacement = switchedScopedMemberRoute(
            route,
            selectedMemberId,
            mapOf(
                "log" to backStack?.arguments?.getString("log"),
                "metric" to backStack?.arguments?.getString("metric"),
                "take" to backStack?.arguments?.getString("take"),
            ),
        )
        if (replacement != null) {
            val currentDestinationId = backStack?.destination?.id
            nav.navigate(replacement) {
                if (currentDestinationId != null) {
                    popUpTo(currentDestinationId) { inclusive = true }
                }
                launchSingleTop = true
            }
        }
    }
    LaunchedEffect(state.session.me.id, state.session.activeFamilyId, selfId, state.session.selfUnknown, shellMemberIds, route, routeMemberId) {
        if (shellMemberIds != null && ActivePerson.standInId !in shellMemberIds) ActivePerson.standInId = null
        ActivePerson.memberId = resolvedActivePerson(
            routePattern = route,
            routeMemberId = routeMemberId,
            currentMemberId = ActivePerson.memberId,
            selfMemberId = state.session.defaultPersonId,
            validMemberIds = shellMemberIds,
            selectionScope = ActivePerson.scope,
            sessionScope = PersonSelectionScope(state.session.me.id, state.session.activeFamilyId),
            selfUnknown = state.session.selfUnknown,
        )
    }

    // A tab's saved stack belongs to the person it was left on. Every Trends row and Records'
    // Profile row open a member-scoped route, so restoring either tab after the selection moved
    // brought back the previous person's screen — and its route member (above) then switched the
    // whole app back to them. A new selection drops the stacks those two tabs saved, so selecting
    // either opens its root for the person now selected. The tab on screen has no saved stack and
    // is untouched: the chip rewrites its leaf in place. A null selection is "not known yet" (the
    // roster is loading), not a new person. Before the host has a destination nothing can have been
    // saved, and asking it to clear then throws.
    var savedStacksPerson by remember { mutableStateOf(ActivePerson.memberId) }
    LaunchedEffect(ActivePerson.memberId) {
        val selected = ActivePerson.memberId ?: return@LaunchedEffect
        if (selected != savedStacksPerson) {
            savedStacksPerson = selected
            if (nav.currentDestination != null) {
                nav.clearBackStack(TRENDS_ROUTE)
                nav.clearBackStack(RECORDS_ROUTE)
            }
        }
    }

    // Navigate to a top-level destination, preserving the back stack like the drawer does.
    fun goTop(dest: String) {
        vm.settingsDraftGuard?.takeIf { it.dirty }?.let { guard ->
            guard.requestLeave { goTop(dest) }; return
        }
        // Home always means its overview. Other tabs retain their saved detail stack.
        if (dest == Dest.Home.route) nav.clearBackStack(Dest.Home.route)
        nav.navigate(dest) {
            popUpTo(nav.graph.findStartDestination().id) { saveState = true }
            launchSingleTop = true
            restoreState = dest != Dest.Home.route
        }
        // A cross-domain push may have been saved under the previous root. A tab tap must
        // never restore a leaf owned by a different tab; recover at the requested root.
        if (tabDestinations().any { it.route == dest } && tabOwning(nav.currentDestination?.route) != dest) {
            if (!nav.popBackStack(dest, inclusive = false)) {
                nav.clearBackStack(dest)
                nav.navigate(dest) {
                    popUpTo(nav.graph.findStartDestination().id) { saveState = true }
                    launchSingleTop = true
                }
            }
        }
    }

    /** Switch tabs to a destination whose ARGUMENTS carry the intent. Restoring a saved back
     *  stack would bring the PREVIOUS arguments back, so this one deliberately does not. */
    fun goTopWithArgs(dest: String) {
        vm.settingsDraftGuard?.takeIf { it.dirty }?.let { guard ->
            guard.requestLeave { goTopWithArgs(dest) }; return
        }
        nav.navigate(dest) {
            popUpTo(nav.graph.findStartDestination().id) { saveState = true }
            launchSingleTop = true
        }
    }

    // A tapped dose reminder: Today, on its person, opens the sheet that logs it (TodayScreen).
    // Someone who can't log a dose gets the person's page.
    LaunchedEffect(PendingDose.tapped, covered) {
        val memberId = PendingDose.tapped
        if (covered || memberId == null) return@LaunchedEffect
        PendingDose.tapped = null
        if (canEdit(state.session)) {
            val open: () -> Unit = {
                ActivePerson.memberId = memberId
                PendingDose.open = memberId
                goTop(Dest.Home.route)
            }
            vm.settingsDraftGuard?.requestLeave(open) ?: open()
        } else runCatching { nav.navigate("person/$memberId") }
    }

    // A capture belongs to its destination's tab. Save the source tab BEFORE pushing the
    // editor so, for example, Calendar never becomes the leaf of Trends' saved stack.
    fun openCaptureDestination(dest: String, routedQuickAdd: Boolean) {
        vm.settingsDraftGuard?.takeIf { it.dirty }?.let { guard ->
            guard.requestLeave { openCaptureDestination(dest, routedQuickAdd) }; return
        }
        if (routedQuickAdd) focusHandoff.handoff(dest.substringBefore('?')) else focusHandoff.handoff()
        val owner = tabOwning(dest) ?: Dest.Home.route
        if (owner != tabOwning(nav.currentDestination?.route)) goTop(owner)
        nav.navigate(dest)
    }

    // The two actions every person-switcher menu ends with, built ONCE and reused by
    // every chip in this shell — the shell's own (below), Regimen's four routes and Genetics,
    // which place their own chip. One concept, one closure pair, not six copies that can drift.
    val chipManagePeople: () -> Unit = { goTopWithArgs(Dest.People.route) }
    val chipAddPerson: (() -> Unit)? =
        if (editable) ({ PendingAdd.target = "person"; goTopWithArgs(Dest.FamilyTree.route) }) else null
    // The tracked-dose sheet's "Add a new medication/supplement" for the OTHER regimen screen:
    // that person's screen, with its add form requested (consumed once the screen is shown).
    val openRegimenAdd: (String, String) -> Unit = { kind, person ->
        PendingAdd.target = kind
        val section = if (kind == "medication") MemberSection.MEDICATIONS else MemberSection.SUPPLEMENTS
        openCaptureDestination(memberDestinationFor(section, person), routedQuickAdd = true)
    }
    val openRegimenItem: OpenRegimen = { kind, memberId, itemId ->
        regimenSearchRoute(kind, memberId, itemId)?.let { nav.navigate(it) }
    }

    /**
     * The ONE capture path, for the add sheet and Today's quick-log tiles alike: select the person, record the
     * pick so Today can learn the user's usual logs, and open the target with its form armed. Two paths
     * would learn from one surface and not the other, and arm the form differently.
     */
    fun pickCapture(dest: String, key: String, memberId: String?) {
        quickAddOpen = false
        memberId?.let { ActivePerson.memberId = it }
        // A ranking hint, so best-effort: a store that cannot be read or written loses one pick, never
        // the app (an uncaught failure here would crash on a log tap and cancel the shell's scope). The
        // lock makes the read-modify-write one step, so two quick picks cannot overwrite each other.
        shellScope.launch {
            try {
                quickLogUsageLock.withLock {
                    val uid = state.session.me.id
                    val next = recordQuickLogPick(decodeQuickLogUsage(vm.repo.tokens.quickLogUsageRaw(uid)), key, System.currentTimeMillis())
                    vm.repo.tokens.setQuickLogUsageRaw(uid, encodeQuickLogUsage(next))
                }
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
            }
        }
        PendingAdd.target = pendingAddKeyFor(dest, key)
        openCaptureDestination(dest, routedQuickAdd = true)
    }

    /** Register every destination, then gate its content from the route metadata. The NavHost stays
     * attached while an operator-disabled route redirects, so restored back stacks cannot loop. */
    fun NavGraphBuilder.appComposable(
        route: String,
        arguments: List<androidx.navigation.NamedNavArgument> = emptyList(),
        content: @Composable (NavBackStackEntry) -> Unit,
    ) {
        DebugRouteEntry.register(route)
        composable(
            route = route,
            arguments = arguments,
            enterTransition = {
                tabSwitchEnterTransition(tabSwitchIntent, initialState.id, targetState.destination.route)
            },
            exitTransition = {
                tabSwitchExitTransition(tabSwitchIntent, initialState.id, targetState.destination.route)
            },
            popEnterTransition = {
                tabSwitchEnterTransition(tabSwitchIntent, initialState.id, targetState.destination.route)
            },
            popExitTransition = {
                tabSwitchExitTransition(tabSwitchIntent, initialState.id, targetState.destination.route)
            },
        ) { entry ->
        key(state.session.me.id, state.session.activeFamilyId) {
        CompositionLocalProvider(LocalFocusRoute provides entry.id) {
        var openedOnline by rememberSaveable(entry.id) { mutableStateOf(!OfflineState.offline) }
        if (!OfflineState.offline) SideEffect { openedOnline = true }
        // Receiving availability must not block owned Inbox history or revocation.
        val flag = if (route == "inbox" || route == "inbox/{itemId}") null
            else if (route == "extract" || route == "extract/{documentId}") "documents" else routeGateFlag(route)
        val operatorOn = flag == null || state.session.operatorFlag(flag)
        // Every `when` branch below except the last composes no quick-add consumer.
        val gated = (flag != null && state.session.flagResolution != com.dossiermd.data.FlagResolution.RESOLVED) ||
            !operatorOn || (flag != null && flag in state.session.me.hidden_features) ||
            !offlineRouteCanRender(route, OfflineState.offline, openedOnline) ||
            familyKeyGated(route, state.session.activeFamilyId) || selfPending(route, state.session)
        // The routed quick-add backstop: a frame after this destination resumes, a launch that
        // nothing took (a gate below composes no consumer) expires instead of stranding Add.
        LaunchedEffect(entry.id, gated) {
            entry.lifecycle.withResumed { }
            withFrameNanos { }
            focusHandoff.destinationResumed(entry.id, gated, intentWaiting = PendingAdd.target != null)
        }
        when {
            flag != null && state.session.flagResolution != com.dossiermd.data.FlagResolution.RESOLVED ->
                FeatureAvailability(state.session, vm::reloadSession)
            !operatorOn -> OperatorDisabledRoute { redirectDisabledRouteHome(nav) }
            flag != null && flag in state.session.me.hidden_features -> FeatureOffRoute(
                flag = flag,
                vm = vm,
                session = state.session,
                onManageFeatures = { goTopWithArgs(settingsPanelRoute("features")) },
            )
            !offlineRouteCanRender(route, OfflineState.offline, openedOnline) ->
                OfflineReadUnavailableRoute(
                    route = route,
                    onRetry = vm::reloadSession,
                )
            familyKeyGated(route, state.session.activeFamilyId) ->
                FamilyKeyGate(vm.repo, state.session.activeFamilyId) { nav.navigate(Dest.Settings.route) }
            selfPending(route, state.session) -> SelfPendingPage(
                vm.repo,
                state.session.activeFamilyId,
                onChoose = {
                    ActivePerson.standIn(it)
                    // The shell's own read of the people may have failed before the connection did.
                    MembersRefresh.bump()
                    selectPerson(it)
                },
                onRetry = vm::reloadSession,
            )
            else -> Column {
                FeatureAvailabilityNotice(state.session)
                Box(Modifier.weight(1f)) { content(entry) }
            }
        }
        }
        }
        }
    }

    // Live updates over SSE while the app is foregrounded: a `notifications` event
    // pushes immediately (posts the local notification + refreshes the bell) instead
    // of waiting for the WorkManager poll, which stays as the background fallback.
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val realtime = remember { RealtimeClient(vm.repo.api) }
    val mainHandler = remember { Handler(Looper.getMainLooper()) }
    if (foregroundServices) AutoSyncHealthEffect(state.session, vm::autoSyncHealth)
    val liveSession by rememberUpdatedState(state.session)
    if (foregroundServices) DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            when (event) {
                Lifecycle.Event.ON_START -> {
                    // On every foreground: refresh the bell, poll for new system
                    // notifications, and (re)open the live stream.
                    notifRefresh++
                    Reminders.pollNow(context)
                    // Offline vault: replay any queued quick-logs + refresh the snapshot
                    // (both no-op quickly when online/idle),
                    // and re-mint the access token an offline unlock couldn't get.
                    // SESSION_READY: the shell only composes with a session in hand, so any
                    // instance still backing off from a locked/offline attempt is replaced
                    // rather than waited out.
                    com.dossiermd.data.offline.OfflineReplay.schedule(
                        context,
                        com.dossiermd.data.offline.ReplayTrigger.SESSION_READY,
                    )
                    // Opening the app is the strongest signal that the user is about to look at
                    // their data — and the moment they'll next glance at the widget. Freshen the
                    // snapshot and the glanceable surfaces from whatever has landed since the last
                    // background tick. Neither starts while the app knows it is offline.
                    vm.refreshOnForeground(liveSession)
                    vm.refreshAccessIfMissing()
                }
                else -> {}
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }
    // Recovery restarts only the live stream. Snapshot refresh/replay are owned by the
    // guarded recovery job; repeating the entire foreground hook would bypass that guard.
    if (foregroundServices) RecoveryStreamEffect(
        onStart = {
                    Thread {
                        realtime.connect { resource ->
                            mainHandler.post {
                                // A changed schedule moves the dose alarms the poll arms.
                                if (resource == "supplements") Reminders.pollNow(context)
                                realtimeEffects(resource).forEach { effect ->
                                    applyShellRealtimeEffect(
                                        effect,
                                        notifications = { Reminders.pollNow(context); notifRefresh++ },
                                        reloadSession = vm::reloadSession,
                                        // One trailing refresh for a CGM flush.
                                        measurements = { vm.refreshGlanceSurfaces(debounceMs = 60_000L) },
                                    )
                                }
                            }
                        }
                    }.start()
        },
        onStop = realtime::close,
    )

    // The shell: Today · Trends · add · Records · More, or the rail it becomes at 600dp and in phone
    // landscape.
    //
    // There is deliberately no app bar above it. Each screen owns its own header (`ScreenColumn`),
    // which is what lets a header carry the person-switcher chip on a person-scoped screen, a
    // sub-view row on a hub, a Back button inside a tab, or the find actions on Today, without the
    // shell knowing about any of them. The three things the old app bar carried have homes of their
    // own now: notifications is a row under More · Schedule with its unread count on it, voice leads
    // the add sheet and opens listening on hold, and the offline banner must not scroll away.
    val currentTab = tabOwning(route)
    val atTabRoot = isTabRoot(route, currentTab)

    // Switching tabs saves the one you leave and restores the one you enter, so each keeps its own
    // back stack and its own scroll position. The bar is a hard cut with no transition — and that
    // restored position is exactly why: cross-fading to a screen that is already where you left it
    // makes the app feel slower than it is.
    fun goTab(dest: NavDestination) {
        vm.settingsDraftGuard?.takeIf { it.dirty }?.let { guard ->
            guard.requestLeave { goTab(dest) }; return
        }
        if (dest.route == currentTab) {
            // Tapping the tab you are already in returns to its root rather than doing nothing. A
            // screen pushed from another tab (Today opening a tracker) has no root beneath it to pop to.
            if (!atTabRoot && !nav.popBackStack(dest.route, inclusive = false)) goTop(dest.route)
        } else {
            backStack?.let { tabSwitchIntent = TabSwitchIntent(it.id, dest.route) }
            goTop(dest.route)
        }
    }

    DossierShell(
        destinations = tabDestinations(),
        selectedRoute = currentTab,
        // The person page draws the bar only for a one-person unit, where Records opens it as the profile.
        showNavigation = showShellNavigation(route, soloPeople),
        onSelect = { goTab(it) },
        // A read-only viewer gets no add action at all. The slot stays empty rather than the sheet
        // opening and failing on save, and the four tabs keep their positions under the thumb.
        onAdd = if (canAdd) ({ quickAddOpen = true }) else null,
        onAddHold = openQuickAddVoice?.let { open -> { open(true) } },
    ) { padding ->
        Column(Modifier.padding(padding)) {
        // Operational state that used to ride in the app bar, kept above the content because it
        // describes the whole screen: a view-only session, a staging build, and reads being served
        // from the offline vault. None of them scrolls away.
        ShellStatusStrip(editable = editable, env = vm.apiEnv)
        // The banner carries the number of writes waiting to sync; the queue instance is
        // per user + family, so it is re-resolved when either changes, like AllEntries does.
        // Refused rows are counted apart — they never send themselves.
        val offlineQueue = remember(vm.repo, state.session.activeFamilyId, state.session.me.id) { vm.repo.offlineQueue() }
        ShellOfflineBanner(offlineQueue, retrying = vm.recovering, onRetry = vm::reloadSession)
        FamilyKeyBanners(vm.repo, state.session, onSecurity = route == Dest.Security.route) { nav.navigate(Dest.Security.route) }
        val neededEpoch = com.dossiermd.data.VaultUnlockPrompt.needed(state.session.activeFamilyId)
        LaunchedEffect(state.session.me.id, state.session.activeFamilyId, OfflineState.offline, vm.locked, neededEpoch) {
            if (!OfflineState.offline && !vm.locked) checkMissingFamilyKeys(vm.repo, state.session.activeFamilyId)
        }
        val needsKeys = com.dossiermd.data.VaultUnlockPrompt.knows(state.session.activeFamilyId, 1)
        val heldEpoch = com.dossiermd.security.VaultCustody.heldKeyEpoch(state.session.activeFamilyId)
        LaunchedEffect(state.session.selfLocked, state.session.activeFamilyId, needsKeys, heldEpoch, OfflineState.offline, vm.locked) {
            // Read-safe: until a reload answers, the app goes on without knowing the login's own person.
            // Six tries: a refusal the held key can't answer (a wrong device clock) would never end.
            var wait = com.dossiermd.data.offline.OfflinePolicy.RECOVERY_RETRY_INITIAL_MS
            if (state.session.selfLocked && !needsKeys && heldEpoch != null && !OfflineState.offline && !vm.locked) repeat(6) {
                vm.reloadSession()
                kotlinx.coroutines.delay(wait)
                wait = (wait * 2).coerceAtMost(com.dossiermd.data.offline.OfflinePolicy.RECOVERY_RETRY_MAX_MS)
            }
        }
        LaunchedEffect(state.session.me.id, state.session.activeFamilyId) { vm.repo.showPrivateOmitted(state.session) }
        PagePrivateOmittedLine(
            route,
            memberId = if (route == Dest.Me.route) selfId else {
                backStack?.arguments?.getString("memberId") ?: ActivePerson.memberId ?: selfId
            },
            hubId = backStack?.arguments?.getString("hubId"),
        )
        key(offlineQueue) {
            val captures = rememberPendingCaptures(vm.repo, state.session.activeFamilyId, state.session.me.id)
            ParkedCaptureNotice(offlineQueue, captures.writes, state.session.activeFamilyId)
            CaptureFeedback(vm.repo, captures.writes, state.session.activeFamilyId, shellMemberList)
        }
        // The shell fills the header slots a screen should not have to know about: a hub's one row
        // of sub-views, the person-switcher chip and Back. Doing it here, keyed on the route the shell
        // is already tracking, keeps all three out of screen signatures that have no business knowing
        // which tab they are in.
        //
        // The sub-view row is Trends-only and exists only for the three hubs that remain hubs
        // (Regimen, Exercise, Nutrition); a tracker reached from the library has one header row at
        // most. Moving between a hub's children replaces the child rather than stacking
        // it, so Back leaves the hub instead of walking through its views.
        val hubChildren = if (currentTab == TRENDS_ROUTE) activeHubChildren(route) { state.session.flag(it) } else emptyList()
        val selectedLeaf = route.orEmpty().substringBefore('?').removeSuffix("/{memberId}")
        CompositionLocalProvider(
            LocalFeatureAvailabilityRetry provides vm::reloadSession,
            LocalScreenBelow provides if (hubChildren.size < 2) null else ({
                HubSubTabs(
                    tabs = hubChildren.map { SubTab(it.label, it.route) },
                    selected = selectedLeaf,
                    onSelect = { tab ->
                        if (tab.route != selectedLeaf) nav.navigate(tab.route) {
                            popUpTo(route.orEmpty()) { inclusive = true }
                            launchSingleTop = true
                        }
                    },
                )
            }),
            LocalScreenTrailing provides if (!showsShellPersonChip(route, currentTab) || shellMemberList.size < 2) {
                // Today carries the shell's find actions the way Trends carries the person chip:
                // provided once, beside whatever the screen declares itself. People renders the
                // same component from its own header instead — at 840dp its detail pane is a
                // second `ScreenHeader` on the same route, and an ambient action would draw
                // twice, once over the directory and once over the person.
                if (route == Dest.Home.route) {
                    {
                        ShellFindActions(
                            onSearch = { nav.navigate(Dest.Search.route) },
                            onAssistant = if (state.session.flag("assistant")) {
                                { nav.navigate(Dest.Assistant.route) }
                            } else {
                                null
                            },
                        )
                    }
                } else {
                    null
                }
            } else {
                {
                    PersonChip(
                        repo = vm.repo,
                        familyId = state.session.activeFamilyId,
                        members = shellMemberList,
                        selectedId = ActivePerson.memberId,
                        onSelect = ::selectPerson,
                        // People left the bar, so the household's front door rides the switcher.
                        // A viewer can manage nobody into the unit, so gets no add.
                        // Neither is a tab: each opens its own screen fresh, never a stack saved
                        // under it earlier (the tree left on someone's profile, the directory on a
                        // person), which would put the add form or the directory behind that person.
                        actions = shellPersonMenuActions(
                            onManagePeople = chipManagePeople,
                            onAddPerson = chipAddPerson,
                        ),
                    )
                }
            },
            // Any pushed screen, in any tab, has somewhere to go back to; a tab root does not. A screen's own onBack always wins, and a list-detail pane beside its list takes
            // none (ListDetailLayout).
            LocalScreenBack provides if (!atTabRoot && nav.previousBackStackEntry != null) ({
                val leave = { nav.popBackStack(); Unit }
                vm.settingsDraftGuard?.requestLeave(leave) ?: leave()
            }) else null,
        ) {
        NavHost(
            navController = nav,
            // Everyone lands on Today: it opens first-run setup for a brand-new account
            // and it is the tab the bar starts on for everybody else.
            //
            // A returning account used to start on Me instead, and that is what made Me a screen
            // with no way back into it: nothing else navigated to `me`, so the personal briefing
            // was gone for the session the moment any tab was tapped, and until then the bar
            // highlighted a tab that was not showing.
            // Me is indexed under More · System and lights Today while it shows.
            startDestination = initialDestination ?: Dest.Home.route,
            modifier = Modifier.weight(1f),
        ) {
            appComposable(Dest.Search.route) {
                SearchScreen(
                    vm.repo,
                    state.session,
                    // The palette's create rows act on the add sheet's person — the header's active
                    // local person, else self — never always the signed-in user.
                    personId = targetPerson?.id ?: selfId,
                    peopleKnown = shellMemberIds != null,
                    gotoTargets = searchJumpTargets(state.session),
                    onCancel = { if (!nav.popBackStack()) nav.navigate(Dest.Home.route) },
                    onOpenPerson = { nav.navigate("person/$it") },
                    onOpen = { hit ->
                        when (hit.kind) {
                            "supplement" -> searchResultDestination(hit)?.let { goTopWithArgs(it) }
                            "lab_panel" ->
                                if (state.session.flag("labs")) {
                                    nav.navigate(hit.member_id?.let { "labs/$it" } ?: Dest.Labs.route)
                                } else {
                                    hit.member_id?.let { nav.navigate("person/$it") }
                                }
                            "care_provider" ->
                                if (state.session.flag("care_team")) {
                                    nav.navigate(Dest.CareTeam.route)
                                } else {
                                    hit.member_id?.let { nav.navigate("person/$it") }
                                }
                            else -> searchResultDestination(hit)?.let { nav.navigate(it) }
                        }
                    },
                    onJump = { goTop(it) },
                    onQuickAdd = { route, key ->
                        PendingAdd.target = key
                        openCaptureDestination(route, routedQuickAdd = true)
                    },
                )
            }
            appComposable(Dest.Me.route) {
                MeScreen(
                    vm,
                    state.session,
                    today = homeToday(),
                    hour = java.time.Instant.ofEpochMilli(nowMillis()).atZone(displayZone()).hour,
                    onOpenPerson = { nav.navigate("person/$it") },
                    onOpenSleep = { nav.navigate(memberDestinationFor(MemberSection.SLEEP, it)) },
                    onOpenMedications = { nav.navigate(memberDestinationFor(MemberSection.MEDICATIONS, it)) },
                    onOpenSupplements = { nav.navigate(memberDestinationFor(MemberSection.SUPPLEMENTS, it)) },
                    onOpenAllergies = { nav.navigate(memberDestinationFor(MemberSection.ALLERGIES, it)) },
                    onOpenCalendar = { nav.navigate(memberDestinationFor(MemberSection.CALENDAR, it)) },
                    onOpenMeasurements = { nav.navigate("measurements/$it") },
                    onOpenHistory = { nav.navigate(memberDestinationFor(MemberSection.MEDICAL_HISTORY, it)) },
                    onOpenDocuments = { nav.navigate(memberDestinationFor(MemberSection.DOCUMENTS, it)) },
                    onOpenImmunizations = { nav.navigate(memberDestinationFor(MemberSection.IMMUNIZATIONS, it)) },
                    onOpenDashboard = { goTop(Dest.Home.route) },
                    onOpenMemberSection = { memberId, section ->
                        nav.navigate(meMemberSectionRoute(memberId, section))
                    },
                )
            }
            appComposable(Dest.Home.route) {
                TodayScreen(
                    vm, state.session, today = homeToday(),
                    onOpen = { nav.navigate(it) },
                    onQuickLog = { target, memberId -> pickCapture(target.route, target.key, memberId) },
                    onLogReading = { memberId -> nav.navigate("person/$memberId/reading") },
                )
            }
            appComposable(TRENDS_ROUTE) {
                val memberId = ActivePerson.memberId ?: selfId
                TrendsScreen(vm.repo, state.session, memberId, shellMemberList.firstOrNull { it.id == memberId }, soloPeople,
                    homeToday(), nowMillis,
                    onOpen = { nav.navigate(it) }, onOpenCatalog = { nav.navigate(TRENDS_CATALOG_ROUTE) },
                    snapshot = trendsSnapshot,
                    onManageFeatures = { goTopWithArgs(settingsPanelRoute("features")) })
            }
            appComposable(TRENDS_CATALOG_ROUTE) {
                val memberId = ActivePerson.memberId ?: selfId
                TrendsCatalogScreen(vm.repo, state.session, memberId, homeToday(),
                    onOpen = { nav.navigate(it) }, onManageFeatures = { goTopWithArgs(settingsPanelRoute("features")) },
                    member = shellMemberList.firstOrNull { it.id == memberId }, nowMillis = nowMillis)
            }
            appComposable(RECORDS_ROUTE) {
                val memberId = ActivePerson.memberId ?: selfId
                // A Records row stays on Records' stack; the summary strip's Current medicines opens a
                // Trends tracker, so it switches tabs rather than stacking Trends' screen on this one —
                // with ITS person: restoring a stack saved under that route would bring back the person
                // it was left on (Records for A, then B, reopened A's medicines).
                RecordsScreen(vm.repo, state.session, memberId, shellMemberList.firstOrNull { it.id == memberId }, soloPeople,
                    onOpen = { target -> if (tabOwning(target) == RECORDS_ROUTE) nav.navigate(target) else goTopWithArgs(target) })
            }
            appComposable(MORE_ROUTE) {
                // Every registered destination its flag allows, because More is the whole of the
                // app that the four tabs do not carry — a row missing here is a screen with no
                // entry point at all. A group with no enabled children does not render, and System
                // never hides its own switches — a unit that switched something off would otherwise
                // have no way to switch it back on. The rows the design draws
                // (morePrimaryDestinations) sort first inside their group and keep their live
                // summaries; the rest are plain rows.
                val entries = moreGroups.flatMap { group ->
                    group.dests.filter {
                        (it.placement != NavPlacement.UTILITY || it == Dest.Notifications) &&
                            navItemAvailable(it, state.session::flag, soloPeople, soloUsers(state.session.usage))
                    }.sortedBy {
                        if (it.placement == NavPlacement.PINNED) 2 else if (it in morePrimaryDestinations) 0 else 1
                    }
                        .map { destination ->
                            val liveStatus = when {
                                destination == Dest.Notifications -> notificationSummary
                                // The People screen's own header line, from the two reads the
                                // shell already holds; until both have answered the row keeps its static
                                // description rather than starting reads of its own.
                                destination == Dest.People && shellMembers?.isSuccess == true && notifs != null ->
                                    peopleAttentionSummary(shellMemberList.mapTo(linkedSetOf()) { it.id }, notifs)
                                destination == Dest.Support && supportUnread > 0 ->
                                    "$supportUnread awaiting you"
                                else -> null
                            }
                            val (label, summary) = morePresentation(destination, liveStatus)
                            HubEntry(
                                route = destination.route,
                                label = if (destination == Dest.People) navItemLabel(destination, state.session::flag, soloPeople) else label,
                                icon = destination.icon,
                                group = group.title.orEmpty(),
                                status = summary.ifBlank { null },
                                // Unread replies are the one count the index carries as a badge:
                                // the operator is waiting on a reply the user cannot see from here.
                                badge = if (destination == Dest.Support && supportUnread > 0) {
                                    supportUnread.toString()
                                } else null,
                            )
                        }
                }
                MoreScreen(
                    entries = entries + HubEntry(route = settingsPanelRoute("features"), label = "More features",
                        icon = Icons.Outlined.Settings, group = "System"),
                    groupOrder = moreGroups.mapNotNull { it.title },
                    // More indexes one destination another tab owns — Me (Today). Pushing it onto
                    // More's own stack would leave the bar highlighting one tab while the screen sat in
                    // another's saved stack, so returning to More would reopen Me instead of the index.
                    // It switches tabs instead; everything else is pushed onto More as before. Adding a
                    // person opens the tree's add flow, which More owns, so Back returns here.
                    onSelect = { target ->
                        when {
                            target == ADD_PERSON_ACTION -> {
                                PendingAdd.target = "person"
                                nav.navigate(Dest.FamilyTree.route)
                            }
                            tabOwning(target) == MORE_ROUTE -> nav.navigate(target)
                            else -> goTop(target)
                        }
                    },
                    repo = vm.repo,
                    session = state.session,
                )
            }
            appComposable(Dest.Health.route) {
                VitalsScreen(vm, state.session, onOpenReminders = { nav.navigate("reminders") }, onBack = { nav.popBackStack() },
                    onOpenMetric = { metric -> state.session.selfMemberId?.let { nav.navigate(personMetricRoute(it, metric)) } },
                    onOpenSleep = { nav.navigate(Dest.Sleep.route) })
            }
            appComposable(Dest.People.route) {
                // Solo declutter: a 1-seat unit holding just one person has no list/tree to
                // manage — People IS that person's page (Records' profile row is the usual way in; this
                // route still answers search and deep links).
                // Twin: web PeoplePage `Navigate replace`; popUpTo removes this entry so back
                // never bounces through the redirect.
                val soloOnly = if (soloPeople) shellMemberList.singleOrNull() else null
                if (soloOnly != null) {
                    LaunchedEffect(soloOnly.id) {
                        nav.navigate("person/${soloOnly.id}") {
                            popUpTo(Dest.People.route) { inclusive = true }
                        }
                    }
                } else {
                    PeopleScreen(vm, state.session,
                        onOpenPerson = { nav.navigate("person/$it") },
                        onOpenTree = { nav.navigate("family-tree") },
                        onAddPerson = {
                            PendingAdd.target = "person"
                            nav.navigate("family-tree")
                        },
                        onOpenSearch = { nav.navigate(Dest.Search.route) },
                        onOpenCaregiver = { nav.navigate(Dest.Caregiver.route) },
                        detail = { id -> PersonDestination(vm, state.session, id, nav,
                            showHouseholdRail = false,
                            onSpeakEntry = { selected ->
                                ActivePerson.memberId = selected
                                captureMemberId = selected
                                if (!state.session.me.is_demo && state.session.flag("voice")) voiceOpen = true
                            }) },
                    )
                }
            }
            appComposable("family-tree") {
                TreeScreen(vm, state.session, onOpenPerson = { nav.navigate("person/$it") })
            }
            appComposable(Dest.Caregiver.route) {
                CaregiverScreen(
                    vm,
                    state.session,
                    // The tiles name a screen each; they open it for THAT person rather than
                    // leaving the caregiver to find it from the profile.
                    onOpenCalendar = {
                        ActivePerson.memberId = it
                        nav.navigate(memberDestinationFor(MemberSection.CALENDAR, it))
                    },
                    onOpenMedications = if (state.session.flag("medications")) {
                        {
                            ActivePerson.memberId = it
                            nav.navigate(memberDestinationFor(MemberSection.MEDICATIONS, it))
                        }
                    } else {
                        null
                    },
                    onAddPerson = {
                        PendingAdd.target = "person"
                        nav.navigate("family-tree")
                    },
                    onOpenPerson = { nav.navigate("person/$it") },
                )
            }
            appComposable("person/{memberId}/timeline") { entry ->
                PersonTimelineScreen(vm, state.session, entry.arguments?.getString("memberId").orEmpty(),
                    onBack = { nav.popBackStack() }, onNavigate = { nav.navigate(it) })
            }
            appComposable(
                READING_ROUTE,
                arguments = listOf("metric", "mode", "unit").map { name ->
                    navArgument(name) {
                        type = NavType.StringType
                        nullable = true
                        defaultValue = null
                    }
                },
            ) { entry ->
                PersonReadingScreen(
                    vm.repo,
                    state.session,
                    entry.arguments?.getString("memberId").orEmpty(),
                    onDone = { nav.popBackStack() },
                    initialMetric = entry.arguments?.getString("metric") ?: "blood_pressure",
                    // The launching chart's mode and unit. An explicit `unit=` (empty)
                    // means unitless; an absent one keeps the remembered default.
                    initialMode = if (entry.arguments?.getString("mode") == "day") MeasurementEntryMode.DAY else MeasurementEntryMode.SINGLE,
                    initialUnit = entry.arguments?.getString("unit"),
                    onNavigate = { nav.navigate(it) },
                    cachedMembers = shellMemberList,
                    // The only page that logs a reading, so the only place the step can complete.
                    onSaved = {
                        if (state.session.onboarding["measurements"] == null) {
                            vm.markOnboarding("measurements", "done")
                        }
                    },
                )
            }
            appComposable("person/{memberId}") { entry ->
                val personId = entry.arguments?.getString("memberId").orEmpty()
                // Viewing a person IS selecting them — reflect it into the global top-bar
                // switcher so returning to a member-scoped screen shows the same person.
                // TWIN: web PersonPage adoptMember. (Web also re-navigates on header switch;
                // the person screen is a drill-down here, so the switcher isn't shown on it.)
                LaunchedEffect(personId) {
                    if (personId.isNotEmpty()) ActivePerson.memberId = personId
                }
                PersonDestination(vm, state.session, personId, nav, onSpeakEntry = { selected ->
                    ActivePerson.memberId = selected
                                captureMemberId = selected
                    if (!state.session.me.is_demo && state.session.flag("voice")) voiceOpen = true
                })
            }
            appComposable(Dest.Calendar.route) {
                CalendarScreen(
                    vm.repo,
                    state.session,
                    unlocked = !vm.locked,
                    onOpenReminders = { nav.navigate("reminders") },
                    onChanged = { notifRefresh++ },
                )
            }
            appComposable(
                "calendar/{memberId}?event={eventId}",
                arguments = listOf(
                    navArgument("eventId") {
                        type = NavType.StringType
                        nullable = true
                        defaultValue = null
                    },
                ),
            ) { entry ->
                val routeMemberId = entry.arguments?.getString("memberId")
                CalendarScreen(
                    vm.repo,
                    state.session,
                    preselectMemberId = routeMemberId,
                    initialEventId = entry.arguments?.getString("eventId"),
                    onInitialEventResolved = { event ->
                        authoritativeEventDestination(routeMemberId, event)?.let { corrected ->
                            ActivePerson.memberId = event.member_id
                            nav.navigate(corrected) {
                                popUpTo(entry.destination.id) { inclusive = true }
                                launchSingleTop = true
                            }
                        }
                    },
                    unlocked = !vm.locked,
                    onOpenReminders = { nav.navigate("reminders") },
                    onChanged = { notifRefresh++ },
                )
            }
            appComposable("reminders") {
                RemindersScreen(vm.repo, state.session, unlocked = !vm.locked, onChanged = { notifRefresh++ },
                    // A dose row opens the screen for ITS kind, scoped to ITS person — the bare hub
                    // route opened Medications · Everyone even for a supplement.
                    onOpenRegimen = { ActivePerson.memberId = it; nav.navigate("medications/$it") },
                    onOpenSupplements = { ActivePerson.memberId = it; nav.navigate("supplements/$it") },
                    onOpenTreatments = { ActivePerson.memberId = it; nav.navigate(Dest.Treatments.route) })
            }
            appComposable(Dest.Assistant.route) {
                AssistantScreen(
                    vm.repo,
                    state.session,
                    onOpenDocument = { id -> nav.navigate("document/$id") },
                )
            }
            // Deep-linked (member-scoped, pre-filled) assistant — from a person page. Kept as a
            // separate route so the top-level "assistant" nav id stays clean for the bottom bar.
            appComposable(
                "assistant?member={member}&ask={ask}",
                arguments = listOf(
                    navArgument("member") {
                        type = NavType.StringType
                        nullable = true
                        defaultValue = null
                    },
                    navArgument("ask") {
                        type = NavType.StringType
                        nullable = true
                        defaultValue = null
                    },
                ),
            ) { entry ->
                AssistantScreen(
                    vm.repo,
                    state.session,
                    onOpenDocument = { id -> nav.navigate("document/$id") },
                    initialMemberId = entry.arguments?.getString("member"),
                    initialAsk = entry.arguments?.getString("ask"),
                )
            }
            appComposable(Dest.AllEntries.route) {
                AllEntriesScreen(vm, state.session, onNavigate = { nav.navigate(it) })
            }
            // TWIN: iOS App/RouteBuilder.swift measurements consumes metric with or without a member.
            appComposable(
                Dest.Measurements.route + "?metric={metric}",
                arguments = listOf(
                    navArgument("metric") {
                        type = NavType.StringType
                        nullable = true
                        defaultValue = null
                    },
                ),
            ) { entry ->
                MeasurementsScreen(
                    vm,
                    state.session,
                    preselectMetric = entry.arguments?.getString("metric"),
                    currentDay = homeToday(), currentTimeMillis = nowMillis(), readClock = nowMillis,
                    onOpenData = { nav.navigate(Dest.MeasurementData.route) },
                    onOpenDevices = { nav.navigate(Dest.Integrations.route) },
                    onLogReading = { member, metric, unit -> nav.navigate(readingRoute(member, metric, MeasurementEntryMode.SINGLE, unit)) },
                    onEnterSeveral = { member, metric, unit -> nav.navigate(readingRoute(member, metric, MeasurementEntryMode.DAY, unit)) },
                    onNavigate = { nav.navigate(it) },
                )
            }
            appComposable(Dest.MeasurementData.route) {
                MeasurementDataScreen(vm, state.session, onBack = { nav.popBackStack() },
                    onOpenDocument = { nav.navigate("document/$it") })
            }
            appComposable(
                "measurements/{memberId}?metric={metric}&unit={unit}",
                arguments = listOf(
                    navArgument("metric") {
                        type = NavType.StringType
                        nullable = true
                        defaultValue = null
                    },
                    navArgument("unit") {
                        type = NavType.StringType
                        nullable = true
                        defaultValue = null
                    },
                ),
            ) { entry ->
                MeasurementsScreen(
                    vm,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                    preselectMetric = entry.arguments?.getString("metric"),
                    preselectCustomUnit = entry.arguments?.getString("unit"),
                    currentDay = homeToday(), currentTimeMillis = nowMillis(), readClock = nowMillis,
                    onOpenData = { nav.navigate(Dest.MeasurementData.route) },
                    onOpenDevices = { nav.navigate(Dest.Integrations.route) },
                    onLogReading = { member, metric, unit -> nav.navigate(readingRoute(member, metric, MeasurementEntryMode.SINGLE, unit)) },
                    onEnterSeveral = { member, metric, unit -> nav.navigate(readingRoute(member, metric, MeasurementEntryMode.DAY, unit)) },
                    onNavigate = { nav.navigate(it) },
                )
            }
            appComposable(
                Dest.Assessments.route + "?take={take}",
                arguments = listOf(
                    navArgument("take") {
                        type = NavType.StringType
                        nullable = true
                        defaultValue = null
                    },
                ),
            ) { entry ->
                AssessmentsScreen(
                    vm.repo,
                    state.session,
                    initialTakeKey = entry.arguments?.getString("take"),
                    onOpenMeasurements = { mid, metric ->
                        nav.navigate("measurements/$mid?metric=${android.net.Uri.encode(metric)}")
                    },
                )
            }
            appComposable(
                "assessments/{memberId}?take={take}",
                arguments = listOf(
                    navArgument("take") {
                        type = NavType.StringType
                        nullable = true
                        defaultValue = null
                    },
                ),
            ) { entry ->
                AssessmentsScreen(
                    vm.repo,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                    initialTakeKey = entry.arguments?.getString("take"),
                    onOpenMeasurements = { mid, metric ->
                        nav.navigate("measurements/$mid?metric=${android.net.Uri.encode(metric)}")
                    },
                )
            }
            appComposable(Dest.Episodes.route) { EpisodesScreen(vm.repo, state.session) }
            appComposable(Dest.Screening.route) {
                ScreeningScreen(vm.repo, state.session)
            }
            appComposable(
                "condition/{recordId}?do={do}",
                arguments = listOf(
                    navArgument("do") {
                        type = NavType.StringType
                        nullable = true
                        defaultValue = null
                    },
                ),
            ) { entry ->
                // Existing deep links (record rows, check-in reminders) name a condition RECORD; its
                // hub is resolved server-side now. This route only
                // redirects, replacing itself so Back doesn't bounce into it again.
                val checkin = checkinRequested(entry.arguments?.getString("do"))
                ConditionHubRedirect(
                    vm.repo,
                    state.session,
                    recordId = entry.arguments?.getString("recordId").orEmpty(),
                    onResolved = { hubId ->
                        nav.navigate(hubRoute(hubId, checkin)) {
                            popUpTo(entry.destination.id) { inclusive = true }
                        }
                    },
                )
            }
            appComposable(
                Dest.Hub.route + "?do={do}",
                arguments = listOf(
                    navArgument("do") {
                        type = NavType.StringType
                        nullable = true
                        defaultValue = null
                    },
                ),
            ) { entry ->
                HubScreen(
                    vm.repo,
                    state.session,
                    hubId = entry.arguments?.getString("hubId").orEmpty(),
                    openCheckin = checkinRequested(entry.arguments?.getString("do")),
                    // Saving a virtual hub creates its row: swap the route to the new id in place.
                    onHubIdChanged = { id ->
                        nav.navigate(hubRoute(id)) { popUpTo(entry.destination.id) { inclusive = true } }
                    },
                    onBack = { nav.popBackStack() },
                    nav = HubNav(
                        onOpenDocument = { nav.navigate("document/$it") },
                        onOpenMedications = { nav.navigate("medications/$it") },
                        onOpenEpisodes = { nav.navigate("episodes/$it") },
                        onOpenAssessments = { nav.navigate("assessments/$it") },
                        onOpenLabs = { nav.navigate("labs/$it") },
                    ),
                )
            }
            appComposable(Dest.Hubs.route) {
                HubsScreen(
                    vm.repo,
                    state.session,
                    onOpenHub = { nav.navigate(hubRoute(it)) },
                    onMarkOnboarding = { key, value -> vm.markOnboarding(key, value) },
                )
            }
            appComposable("screening/{memberId}") { entry ->
                ScreeningScreen(
                    vm.repo,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                )
            }
            appComposable("episodes/{memberId}") { entry ->
                EpisodesScreen(
                    vm.repo,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                )
            }
            appComposable(
                Dest.Sleep.route + "?log={log}",
                arguments = listOf(navArgument("log") { defaultValue = "false" }),
            ) { entry ->
                SleepScreen(
                    vm.repo,
                    state.session,
                    openLogger = entry.arguments?.getString("log") == "true",
                )
            }
            // Member-preselect variants opened from a person's Sleep/Nutrition section.
            appComposable(
                "sleep/{memberId}?log={log}",
                arguments = listOf(navArgument("log") { defaultValue = "false" }),
            ) { entry ->
                SleepScreen(
                    vm.repo,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                    openLogger = entry.arguments?.getString("log") == "true",
                )
            }
            appComposable(Dest.Cycle.route) {
                CycleScreen(
                    vm,
                    state.session,
                )
            }
            appComposable("cycle/{memberId}") { entry ->
                CycleScreen(
                    vm,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                )
            }
            // The old Cycle-nested route stays registered so a saved link or in-flight return still lands
            // on the same Intimacy list.
            appComposable("cycle/{memberId}/intimacy") { entry ->
                CycleScreen(vm, state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"), intimacyOnly = true)
            }
            appComposable(Dest.Intimacy.route) {
                CycleScreen(vm, state.session, intimacyOnly = true)
            }
            appComposable("intimacy/{memberId}") { entry ->
                CycleScreen(vm, state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"), intimacyOnly = true)
            }
            appComposable(Dest.Pregnancy.route) {
                PregnancyScreen(
                    vm.repo,
                    state.session,
                    onOpenMeasurements = { nav.navigate("measurements/$it") },
                )
            }
            // The newborn card's Sleep tile is a one-tap LOG, like the feeds beside it — it opens
            // the sleep logger for the baby, not the sleep overview (backend newborn KINDS has no
            // sleep, so a sleep row can only be a sleep entry).
            appComposable("newborn") { NewbornScreen(vm.repo, state.session, onOpenSleep = { nav.navigate("sleep/$it?log=true") }) }
            appComposable("pregnancy/{memberId}") { entry ->
                PregnancyScreen(
                    vm.repo,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                    onOpenMeasurements = { nav.navigate("measurements/$it") },
                )
            }
            appComposable(Dest.Labs.route) { LabsScreen(vm.repo, state.session) }
            appComposable("labs/{memberId}") { entry ->
                LabsScreen(
                    vm.repo,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                )
            }
            appComposable(Dest.Immunizations.route) {
                ImmunizationsScreen(vm.repo, state.session,
                    onMarkOnboarding = { vm.markOnboarding(IMMUNIZATIONS_ONBOARDING_KEY, it) })
            }
            appComposable("immunizations/{memberId}") { entry ->
                ImmunizationsScreen(
                    vm.repo,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                    onMarkOnboarding = { vm.markOnboarding(IMMUNIZATIONS_ONBOARDING_KEY, it) },
                )
            }
            appComposable(Dest.Journal.route) { JournalScreen(vm.repo, state.session) }
            appComposable("journal/{memberId}") { entry ->
                JournalScreen(
                    vm.repo,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                )
            }
            appComposable(Dest.Travel.route) {
                TravelScreen(vm.repo, state.session, onOpenRegimen = openRegimenItem)
            }
            appComposable("travel/{memberId}") { entry ->
                TravelScreen(
                    vm.repo,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                    onOpenRegimen = openRegimenItem,
                )
            }
            appComposable(Dest.Growth.route) { GrowthScreen(vm.repo, state.session) }
            appComposable("growth/{memberId}") { entry ->
                GrowthScreen(
                    vm.repo,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                )
            }
            appComposable(Dest.MedicalHistory.route) {
                MedicalHistoryScreen(
                    vm,
                    state.session,
                    onOpenConditionHub = { nav.navigate(hubRoute(it)) },
                    onOpenAllergies = { nav.navigate(memberDestinationFor(MemberSection.ALLERGIES, it)) },
                    onOpenDocument = { nav.navigate("document/$it") },
                    onOpenCollection = { nav.navigate("collection/$it") },
                )
            }
            appComposable("medical-history/{memberId}") { entry ->
                MedicalHistoryScreen(
                    vm,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                    onOpenConditionHub = { nav.navigate(hubRoute(it)) },
                    onOpenAllergies = { nav.navigate(memberDestinationFor(MemberSection.ALLERGIES, it)) },
                    onOpenDocument = { nav.navigate("document/$it") },
                    onOpenCollection = { nav.navigate("collection/$it") },
                )
            }
            appComposable(Dest.Nutrition.route) { NutritionScreen(vm, state.session) }
            // Nutrition nav-hub Trends sub-page. Literal route so it doesn't collide with the
            // nutrition/{memberId} deep-link below (same trick as the exercise hub above).
            appComposable("nutrition/trends") {
                NutritionTrendsScreen(vm, state.session, onLogFood = {
                    PendingAdd.target = "food"
                    openCaptureDestination(Dest.Nutrition.route, routedQuickAdd = true)
                })
            }
            appComposable("nutrition/{memberId}") { entry ->
                NutritionScreen(
                    vm,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                )
            }
            appComposable(Dest.Exercise.route) { ExerciseScreen(vm.repo, state.session, onOpenView = { nav.navigate(if (it == "overview") "exercise" else "exercise/$it") }) }
            // Exercise nav-hub sub-pages (one activity family each). Literal routes so they
            // don't collide with the exercise/{memberId} deep-link.
            appComposable("exercise/strength") { ExerciseScreen(vm.repo, state.session, view = "strength", onOpenView = { nav.navigate(if (it == "overview") "exercise" else "exercise/$it") }) }
            appComposable("exercise/cardio") { ExerciseScreen(vm.repo, state.session, view = "cardio", onOpenView = { nav.navigate(if (it == "overview") "exercise" else "exercise/$it") }) }
            appComposable("exercise/classes") { ExerciseScreen(vm.repo, state.session, view = "classes", onOpenView = { nav.navigate(if (it == "overview") "exercise" else "exercise/$it") }) }
            appComposable("exercise/sport") { ExerciseScreen(vm.repo, state.session, view = "sport", onOpenView = { nav.navigate(if (it == "overview") "exercise" else "exercise/$it") }) }
            appComposable("exercise/{memberId}") { entry ->
                ExerciseScreen(
                    vm.repo,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                    onOpenView = { nav.navigate(if (it == "overview") "exercise" else "exercise/$it") },
                )
            }
            appComposable(Dest.Supplements.route) {
                SupplementsScreen(
                    vm,
                    state.session,
                    onManagePeople = chipManagePeople,
                    onAddPerson = chipAddPerson,
                    onOpenRegimen = openRegimenAdd,
                    onOpenItem = openRegimenItem,
                )
            }
            appComposable("supplements/{memberId}?item={item}", arguments = listOf(
                navArgument("item") { type = NavType.StringType; nullable = true; defaultValue = null },
            )) { entry ->
                SupplementsScreen(
                    vm,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                    preselectItemId = entry.arguments?.getString("item"),
                    onManagePeople = chipManagePeople,
                    onAddPerson = chipAddPerson,
                    onOpenRegimen = openRegimenAdd,
                    onOpenItem = openRegimenItem,
                )
            }
            appComposable(Dest.Medications.route) {
                SupplementsScreen(
                    vm,
                    state.session,
                    kind = "medication",
                    onManagePeople = chipManagePeople,
                    onAddPerson = chipAddPerson,
                    onOpenRegimen = openRegimenAdd,
                    onOpenTreatments = { nav.navigate(Dest.Treatments.route) },
                    onOpenItem = openRegimenItem,
                )
            }
            appComposable("medications/{memberId}?item={item}", arguments = listOf(
                navArgument("item") { type = NavType.StringType; nullable = true; defaultValue = null },
            )) { entry ->
                SupplementsScreen(
                    vm,
                    state.session,
                    kind = "medication",
                    preselectMemberId = entry.arguments?.getString("memberId"),
                    preselectItemId = entry.arguments?.getString("item"),
                    onManagePeople = chipManagePeople,
                    onAddPerson = chipAddPerson,
                    onOpenRegimen = openRegimenAdd,
                    onOpenTreatments = { nav.navigate(Dest.Treatments.route) },
                    onOpenItem = openRegimenItem,
                )
            }
            appComposable(Dest.CareTeam.route) { CareTeamScreen(vm.repo, state.session) }
            appComposable(Dest.Insurance.route) {
                InsuranceScreen(vm.repo, state.session, onOpenDocument = { nav.navigate("document/$it") })
            }
            appComposable(Dest.Genetics.route) {
                GeneticsScreen(
                    vm.repo,
                    state.session,
                    onManagePeople = chipManagePeople,
                    onAddPerson = chipAddPerson,
                )
            }
            appComposable(Dest.Treatments.route) {
                TreatmentScreen(vm.repo, state.session)
            }
            appComposable(Dest.DataQuality.route) {
                DataQualityScreen(
                    vm.repo,
                    state.session,
                    onOpenPerson = { nav.navigate("person/$it") },
                    onOpenDocuments = { goTop(Dest.Documents.route) },
                    onOpenCalendar = { goTop(Dest.Calendar.route) },
                )
            }
            appComposable(Dest.YearReview.route) {
                YearReviewScreen(vm.repo, state.session)
            }
            appComposable(Dest.Integrations.route) { IntegrationsScreen(vm, state.session, onOpenImport = { nav.navigate(Dest.ImportData.route) }, onBack = { nav.popBackStack() }) }
            appComposable(
                Dest.ImportData.route + "?member={member}&metric={metric}",
                arguments = listOf("member", "metric").map { name ->
                    navArgument(name) {
                        type = NavType.StringType
                        nullable = true
                        defaultValue = null
                    }
                },
            ) { entry ->
                ImportDataScreen(vm, state.session,
                    onOpenDocuments = { nav.navigate(Dest.Documents.route) },
                    onOpenIntegrations = { nav.navigate(Dest.Integrations.route) },
                    preselectMemberId = entry.arguments?.getString("member"),
                    preselectMetric = entry.arguments?.getString("metric"))
            }
            appComposable(Dest.DataExport.route) {
                DataExportScreen(
                    vm,
                    state.session,
                    onOpenImport = { nav.navigate(Dest.ImportData.route) },
                    onOpenIntegrations = { nav.navigate(Dest.Integrations.route) },
                    acceptedErasureId = familyErasureRequestId,
                    onErasureAccepted = { familyErasureRequestId = it },
                    onOpenSupport = if (state.session.flag("support")) ({ nav.navigate(Dest.Support.route) }) else null,
                    onFamilyErased = {
                        android.widget.Toast.makeText(
                            context,
                            "Family deleted.",
                            android.widget.Toast.LENGTH_LONG,
                        ).showUnlessLocked()
                        goTop(Dest.Home.route)
                    },
                )
            }
            appComposable(Dest.Reports.route) { ReportsScreen(vm, state.session, onOpenData = { nav.navigate(Dest.DataExport.route) }, onOpenYearReview = { nav.navigate(Dest.YearReview.route) }) }
            appComposable(Dest.Users.route) {
                UsersScreen(
                    vm.repo,
                    state.session,
                    onOpenPerson = { nav.navigate("person/$it") },
                    onOpenHelp = { nav.navigate(Dest.Help.route) },
                    onOpenSecurity = { nav.navigate(Dest.Security.route) },
                    onOpenPlan = { nav.navigate(Dest.PlanLimits.route) },
                )
            }
            appComposable("extract") { ParseDocumentScreen(vm.repo, state.session, onBack = { nav.popBackStack() }) }
            appComposable("extract/{documentId}") { entry ->
                ParseDocumentScreen(vm.repo, state.session,
                    initialDocumentId = entry.arguments?.getString("documentId"),
                    onBack = { nav.popBackStack() })
            }
            appComposable("log/{eventId}") { entry ->
                LogMeasurementScreen(
                    vm.repo,
                    state.session,
                    eventId = entry.arguments?.getString("eventId").orEmpty(),
                    onDone = { nav.popBackStack() },
                )
            }
            appComposable(Dest.Documents.route) {
                DocumentsScreen(
                    vm,
                    state.session,
                    onOpenCollection = { nav.navigate("collection/$it") },
                    onOpenExtract = { nav.navigate("extract") },
                    onOpenDocument = { nav.navigate("document/$it") },
                    onOpenInbox = { nav.navigate(Dest.Inbox.route) },
                    onOpenDocumentReview = { nav.navigate("extract/$it") },
                    onShareDocument = { nav.navigate("document-share/$it") },
                    onOpenLinkedRecord = { nav.navigate(linkedDocumentRecordRoute(it)) },
                    selectionState = documentsSelectionState,
                )
            }
            appComposable("documents/{memberId}") { entry ->
                DocumentsScreen(
                    vm,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                    onOpenCollection = { nav.navigate("collection/$it") },
                    onOpenExtract = { nav.navigate("extract") },
                    onOpenDocument = { nav.navigate("document/$it") },
                    onOpenInbox = { nav.navigate(Dest.Inbox.route) },
                    onOpenDocumentReview = { nav.navigate("extract/$it") },
                    onShareDocument = { nav.navigate("document-share/$it") },
                    onOpenLinkedRecord = { nav.navigate(linkedDocumentRecordRoute(it)) },
                    selectionState = documentsSelectionState,
                )
            }
            appComposable("record/{recordId}") { entry ->
                RecordDetailScreen(
                    vm.repo,
                    state.session,
                    recordId = entry.arguments?.getString("recordId").orEmpty(),
                    onBack = { nav.popBackStack() },
                    onOpenDocument = { nav.navigate("document/$it") },
                    onOpenCollection = { nav.navigate("collection/$it") },
                )
            }
            appComposable("collection/{collectionId}") { entry ->
                val collectionId = entry.arguments?.getString("collectionId").orEmpty()
                DocumentsAuthorizedRoute(
                    repo = vm.repo,
                    session = state.session,
                    ownerKey = "collection:$collectionId",
                    onRetryToLibrary = { returnToDocumentsLibrary(nav) },
                ) { onReadFailure ->
                    CollectionDetailScreen(
                        vm.repo,
                        state.session,
                        collectionId = collectionId,
                        onBack = { nav.popBackStack() },
                        onReadFailure = onReadFailure,
                        onOpenLinkedRecord = { nav.navigate(linkedDocumentRecordRoute(it)) },
                    )
                }
            }
            appComposable("document/{documentId}") { entry ->
                val documentId = entry.arguments?.getString("documentId").orEmpty()
                DocumentsAuthorizedRoute(
                    repo = vm.repo,
                    session = state.session,
                    ownerKey = "document:$documentId",
                    onRetryToLibrary = { returnToDocumentsLibrary(nav) },
                ) { onReadFailure ->
                    DocumentDetailScreen(
                        vm.repo,
                        state.session,
                        documentId = documentId,
                        onBack = { nav.popBackStack() },
                        onOpenReview = { nav.navigate("extract/$it") },
                        onShareDocument = { nav.navigate("document-share/$it") },
                        onOpenLinkedRecord = { nav.navigate(linkedDocumentRecordRoute(it)) },
                        onReadFailure = onReadFailure,
                    )
                }
            }
            appComposable("document-share/{documentId}") { entry ->
                val documentId = entry.arguments?.getString("documentId").orEmpty()
                DocumentsAuthorizedRoute(
                    repo = vm.repo,
                    session = state.session,
                    ownerKey = "document-share:$documentId",
                    onRetryToLibrary = { returnToDocumentsLibrary(nav) },
                ) { onReadFailure ->
                    DocumentShareScreen(
                        vm.repo,
                        state.session,
                        documentId,
                        onBack = { nav.popBackStack() },
                        onReadFailure = onReadFailure,
                    )
                }
            }
            appComposable(Dest.PlanUsage.route) {
                PlanLimitsScreen(vm, state.session, onBack = { nav.popBackStack() }, onOpenUsers = { nav.navigate(Dest.Users.route) }, onOpenSupport = if (state.session.flag("support")) ({ nav.navigate(Dest.Support.route) }) else null)
            }
            appComposable(Dest.PlanLimits.route) {
                PlanLimitsScreen(vm, state.session, onBack = { nav.popBackStack() }, onOpenUsers = { nav.navigate(Dest.Users.route) }, onOpenSupport = if (state.session.flag("support")) ({ nav.navigate(Dest.Support.route) }) else null)
            }
            appComposable("history") { entry ->
                // The subject is the caller's selection at entry (validated by the screen against the
                // roster). It follows the header's chip. A page opened for a relative may select them
                // meanwhile, so coming back selects the subject again. Both only while this page is the
                // settled one: it is also composed while it leaves and during a back swipe.
                val sessionScope = PersonSelectionScope(state.session.me.id, state.session.activeFamilyId)
                var subject: String? by rememberSaveable(entry.id, sessionScope.userId, sessionScope.familyId) {
                    mutableStateOf(ActivePerson.memberId?.takeIf { ActivePerson.scope == sessionScope })
                }
                val rosterIds by rememberUpdatedState(shellMemberIds)
                val selectedOnArrival = remember(entry, sessionScope) { ActivePerson.memberId }
                LaunchedEffect(entry, sessionScope) {
                    entry.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
                        // Someone picked in the chip while the page was still arriving stands. After a restart
                        // nobody was selected yet, so what is there now is only the shell's default.
                        if (selectedOnArrival == null || ActivePerson.memberId == selectedOnArrival) {
                            subject?.takeIf { rosterIds?.contains(it) != false }?.let { ActivePerson.memberId = it }
                        }
                        snapshotFlow { ActivePerson.memberId.takeIf { ActivePerson.scope == sessionScope } }
                            .collect { if (it != null) subject = it }
                    }
                }
                FamilyHistoryScreen(vm.repo, state.session,
                    onOpenTree = { nav.navigate("family-tree") },
                    subjectMemberId = subject,
                    onOpenRelative = { relative, subjectId -> nav.navigate(familyHistoryPersonRoute(relative, subjectId)) })
            }
            // Inspecting a relative from family history: the canonical person screen, with a Back to
            // the subject's history, and NO adoption into the global person selection.
            appComposable(FAMILY_HISTORY_PERSON_ROUTE, arguments = listOf(
                navArgument("subject") { type = NavType.StringType; nullable = true; defaultValue = null },
            )) { entry ->
                val personId = entry.arguments?.getString("memberId").orEmpty()
                val subjectId = entry.arguments?.getString("subject")?.takeIf { it.isNotBlank() }
                PersonDestination(vm, state.session, personId, nav, showHouseholdRail = false, adoptSelection = false,
                    historySubjectId = subjectId ?: state.session.selfMemberId,
                    onSpeakEntry = { selected ->
                        captureMemberId = selected
                        if (!state.session.me.is_demo && state.session.flag("voice")) voiceOpen = true
                    })
            }
            appComposable(Dest.Allergies.route) {
                AllergiesScreen(
                    vm.repo,
                    state.session,
                    onOpenDocument = { nav.navigate("document/$it") },
                    onOpenCollection = { nav.navigate("collection/$it") },
                )
            }
            appComposable("allergies/{memberId}") { entry ->
                AllergiesScreen(
                    vm.repo,
                    state.session,
                    preselectMemberId = entry.arguments?.getString("memberId"),
                    onOpenDocument = { nav.navigate("document/$it") },
                    onOpenCollection = { nav.navigate("collection/$it") },
                )
            }
            appComposable("connections") { ConnectionsScreen(vm.repo, state.session, onBack = { nav.popBackStack() }) }
            appComposable(Dest.Sharing.route) {
                SharingScreen(
                    vm.repo, state.session, onBack = { nav.popBackStack() },
                    onOpenPerson = { nav.navigate("person/$it") },
                    onOpenHelp = { nav.navigate(Dest.Help.route) },
                    onOpenSecurity = { nav.navigate(Dest.Security.route) },
                    vm = vm,
                )
            }
            appComposable("notifications") {
                NotificationsScreen(
                    vm.repo,
                    state.session,
                    onChanged = { notifRefresh++ },
                    onNavigate = { nav.navigate(it) },
                    onOpenDose = { PendingDose.tapped = it },
                    refreshKey = notifRefresh,
                )
            }
            appComposable(
                SETTINGS_ROUTE,
                arguments = listOf(navArgument("panel") { defaultValue = "" }),
            ) { entry ->
                SettingsScreen(
                    vm,
                    state.session,
                    onOpenSecurity = { nav.navigate(Dest.Security.route) },
                    onOpenApiKeys = { nav.navigate(Dest.ApiKeys.route) },
                    onOpenAiAssistants = { nav.navigate(Dest.AiAssistants.route) },
                    onOpenData = { nav.navigate(Dest.DataExport.route) },
                    onOpenImport = { nav.navigate(Dest.ImportData.route) },
                    onOpenPlanUsage = { nav.navigate(Dest.PlanLimits.route) },
                    onOpenSupport = if (state.session.flag("support")) ({ nav.navigate(Dest.Support.route) }) else null,
                    onOpenUsers = { nav.navigate(Dest.Users.route) },
                    onOpenHelp = { nav.navigate(Dest.Help.route) },
                    onOpenInbox = { nav.navigate(Dest.Inbox.route) },
                    initialPanel = entry.arguments?.getString("panel"),
                    onNavigate = { nav.navigate(it) },
                )
            }
            appComposable(Dest.Devices.route) { DevicesScreen(vm, onBack = { nav.popBackStack() }) }
            appComposable(Dest.AiAssistants.route) {
                AiAssistantsScreen(vm.repo, state.session, onBack = { nav.popBackStack() }, onOpenHelp = { nav.navigate(Dest.Help.route) })
            }
            appComposable(Dest.ApiKeys.route) { ApiKeysScreen(vm.repo, state.session, onBack = { nav.popBackStack() }, createWrites = vm.apiKeyCreateWrites(state.session)) }
            appComposable(Dest.Security.route) {
                SecurityScreen(
                    vm,
                    state.session,
                    onOpenData = { nav.navigate(Dest.DataExport.route) },
                    onOpenHelp = { nav.navigate(Dest.Help.route) },
                    onOpenDevices = { nav.navigate(Dest.Devices.route) },
                    onOpenProtection = { nav.navigate(Dest.SignInProtection.route) },
                )
            }
            appComposable(Dest.SignInProtection.route) { SignInProtectionScreen(vm, state.session) }
            appComposable(Dest.Audit.route) { AuditScreen(vm.repo, state.session, onBack = { nav.popBackStack() }) }
            appComposable(Dest.Help.route) {
                com.dossiermd.ui.help.HelpScreen(
                    onNavigate = { dest ->
                        nav.navigate(dest) {
                            popUpTo(nav.graph.findStartDestination().id) { saveState = true }
                            launchSingleTop = true
                            restoreState = true
                        }
                    },
                    onVote = { slug, helpful ->
                        shellScope.launch {
                            runCatching {
                                vm.repo.api.voteHelpArticle(
                                    com.dossiermd.data.HelpVoteCreate(slug, helpful),
                                )
                            }
                        }
                    },
                    // Hide articles ABOUT features this deployment doesn't ship, so help can't
                    // advertise a page whose route bounces the reader home.
                    //
                    // Deliberately the RAW operator flag, not session.flag(): a page the user
                    // decluttered still deserves its article — following the link lands on
                    // FeatureOffPage, which offers to restore it. Only an operator switch means
                    // "not in this build". Twin: web HelpCenter.tsx.
                    isRouteEnabled = { route ->
                        val flag = featureFlagForRoute(route)
                        // Receiving can be off while existing Inbox data and sender revocation remain available.
                        route == Dest.Inbox.route || flag == null || state.session.operatorFlag(flag)
                    },
                    // Votes go to the operators of a hosted service. Twin: web HelpCenter.tsx.
                    showVotes = state.session.operatorFlag("feedback"),
                )
            }
            appComposable(Dest.Support.route) {
                SupportScreen(
                    vm.repo,
                    state.session,
                    onOpenTicket = { nav.navigate("support/$it") },
                )
            }
            appComposable(Dest.Inbox.route) {
                InboxScreen(vm.repo, state.session,
                    onOpenItem = { nav.navigate("inbox/$it") },
                    onOpenHelp = { nav.navigate(Dest.Help.route) })
            }
            appComposable("inbox/{itemId}") { entry ->
                InboxItemScreen(vm.repo, state.session,
                    itemId = entry.arguments?.getString("itemId").orEmpty(),
                    onDone = { nav.popBackStack() })
            }
            appComposable("support/{ticketId}") { entry ->
                SupportTicketScreen(
                    vm.repo,
                    state.session,
                    ticketId = entry.arguments?.getString("ticketId").orEmpty(),
                    onBack = { nav.popBackStack() },
                )
            }
        }
        }
        // Intercept only roots after NavHost: ordinary pushed screens keep their own Back handlers
        // (for example Settings panels), while tab roots follow the shell's Today/exit rule.
    // Back pops the current tab's stack; at a tab root it returns to Today; at Today's root it exits.
    val backActivity = LocalContext.current.findFragmentActivity()
    BackHandler(enabled = route != null && (atTabRoot || nav.previousBackStackEntry == null)) {
        when {
            !atTabRoot -> if (!nav.popBackStack()) goTop(Dest.Home.route)
            currentTab != Dest.Home.route -> goTop(Dest.Home.route)
            else -> backActivity?.finish()
        }
    }

        if (quickAddOpen && canAdd) {
            QuickAddSheet(
                session = state.session,
                onDismiss = { quickAddOpen = false },
                onPick = { dest, key -> pickCapture(dest, key, targetPerson?.id) },
                // The sheet and hold share one gate and target; the sheet opens voice idle.
                onVoice = openQuickAddVoice?.let { open -> { open(false) } },
                // Intimacy is the caller's OWN log, never the sheet's selected person — see
                // ui/QuickAddTargets.kt. It leaves the selection alone for the same reason.
                onIntimacy = if (state.session.flag("intimacy_log") && selfId != null) ({
                    focusHandoff.handoff()
                    quickAddOpen = false
                    intimacyOpen = true
                }) else null,
                memberId = targetPerson?.id,
                forPersonName = targetPerson?.display_name,
                // A roster that has not arrived is not the same as a roster with nobody
                // writable in it: only the first may fall back to the signed-in person.
                rosterResolved = shellMembers != null,
            )
        }
        if (intimacyOpen && selfId != null && editable) {
            IntimacyDialog(
                repo = vm.repo,
                familyId = state.session.activeFamilyId,
                memberId = selfId,
                onDismiss = { intimacyOpen = false },
                memberName = shellMemberList.firstOrNull { it.id == selfId }?.display_name,
                onViewHistory = {
                    intimacyOpen = false
                    // Twins: iOS MainShell.navigate ↔ web SettingsDraftGuard route blocking.
                    openCaptureDestination("intimacy/$selfId", routedQuickAdd = false)
                },
            )
        }
        // The voice presentation lives exactly while voice is open, so its final close returns to
        // the launcher; VoiceAssistant itself stays composed (closed) beside it, keeping a draft.
        if (voiceOpen) FocusPresentation { focusModifier -> Box(focusModifier) }
        run {
            VoiceAssistant(
                open = voiceOpen,
                repo = vm.repo,
                session = state.session,
                initialMemberId = captureMemberId ?: ActivePerson.memberId,
                autoStart = voiceAutoStart,
                onDismiss = { voiceOpen = false; voiceAutoStart = false },
            )
        }
    }
    }
}

/**
 * The person-switcher chip, for a screen header's trailing slot.
 *
 * The app's shipped dropdown, wrapped so a screen can hand it [MemberAvatar] without knowing about
 * the repository. It applies on **every person-scoped screen and nowhere else** — Today, People and
 * More are about the household or the account, so they carry the rail or nothing. It hides itself
 * below two people, which is what makes solo mode a rendering difference rather than a second build.
 *
 * It used to live in the app bar, which is why it was one instance for the whole app; the shell
 * places it for every person-scoped route now ([showsShellPersonChip]), and the two screens that
 * place their own do it with this same component ([screenPlacesItsOwnPersonChip]).
 *
 * [includeEveryone] prepends a household-wide option whose id is the empty string — the regimen
 * screens' scope, which is a person OR everyone. It was a second switcher component of its own
 * (`RegimenScopeChip`) until this absorbed it; one concept, one component.
 */
@Composable
fun PersonChip(
    repo: DossierMDRepository,
    familyId: String,
    members: List<MemberDto>,
    selectedId: String? = ActivePerson.memberId,
    onSelect: (String) -> Unit = { ActivePerson.memberId = it },
    includeEveryone: Boolean = false,
    actions: List<PersonMenuAction> = emptyList(),
) {
    // Counted before "Everyone" joins the list: with one person there is nobody to switch to.
    if (members.size < 2) return
    val people = remember(members, includeEveryone) {
        (if (includeEveryone) listOf(SwitchablePerson("", "Everyone")) else emptyList()) +
            members.map { SwitchablePerson(it.id, it.display_name, it.is_deceased) }
    }
    PersonSwitcherChip(
        people = people,
        selectedId = selectedId,
        onSelect = { onSelect(it.id) },
        avatar = { person, size ->
            val member = members.find { it.id == person.id }
            // "Everyone" is not a member, so it takes the generated circle rather than a photo
            // request for an id no roster holds.
            if (member == null) {
                GeneratedCircle(person.displayName, size)
            } else {
                MemberAvatar(
                    repo,
                    familyId,
                    member.id,
                    member.display_name,
                    member.has_photo,
                    size = size,
                    photoScanStatus = member.photo_scan_status,
                )
            }
        },
        actions = actions,
    )
}

/**
 * The "add" sheet the bar's centre action opens.
 *
 * Seven targets in the drawn order, with the currently selected writable person preselected, and **voice
 * leading them**. Tap opens this sheet; hold opens voice already listening when available.
 * The voice row opens idle capture — which is also where the top bar's old microphone button went.
 *
 * Intimacy is an eighth, appended only when its flag is on. It is not in the drawings because the
 * drawings were made against a unit that had it switched off; dropping it would lose a shipped
 * quick-log.
 */
@Composable
internal fun QuickAddSheet(
    session: Session,
    onDismiss: () -> Unit,
    onPick: (route: String, key: String) -> Unit,
    onVoice: (() -> Unit)?,
    memberId: String?,
    forPersonName: String?,
    onIntimacy: (() -> Unit)? = null,
    /** False while the member roster is still loading — see `quickAddTargets`. */
    rosterResolved: Boolean = true,
) {
    val targets = quickAddTargets(session, memberId, rosterResolved)
        .filter { it.key != "intimacy" || onIntimacy != null }

    AddSheet(
        forPersonName = forPersonName,
        targets = targets,
        onVoice = onVoice,
        onTarget = { target ->
            if (target.key == "intimacy" && onIntimacy != null) {
                onIntimacy()
            } else {
                onPick(target.route, target.key)
            }
        },
        onDismiss = onDismiss,
    )
}

/**
 * The thin strip above the content that carries the shell's operational state.
 *
 * A view-only session and a staging build both change what the screen in front of you means, so
 * they cannot live inside a screen that might scroll them away — and with the app bar gone they
 * have nowhere else. It renders nothing at all when there is nothing to say, which is the normal
 * case, so it costs a signed-in production user no height.
 *
 * The environment badge is independent of [editable]'s early return — a full read/write
 * session on staging (or, in a debug build, any environment) still needs the tell so a tester
 * can't mistake which server they're on; [com.dossiermd.data.environmentBadge] itself renders
 * nothing on an ordinary production build. It's the same [EnvironmentBadge] the login screen
 * shows — one concept, one component.
 */
@Composable
private fun ShellStatusStrip(editable: Boolean, env: com.dossiermd.data.ApiEnv) {
    val badge = com.dossiermd.data.environmentBadge(env)
    if (editable && badge == null) return
    Row(
        Modifier
            .fillMaxWidth()
            .background(MaterialTheme.colorScheme.surface)
            .padding(horizontal = Space.gutter, vertical = 6.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        badge?.let { EnvironmentBadge(it) }
        if (!editable) ViewOnlyBadge()
    }
}

@Composable
private fun PersonDestination(
    vm: MainViewModel, session: Session, personId: String,
    nav: androidx.navigation.NavHostController,
    showHouseholdRail: Boolean = true,
    // False for a relative inspected from family history — viewing is not selecting there.
    adoptSelection: Boolean = true,
    historySubjectId: String? = null,
    onSpeakEntry: (String) -> Unit,
) {
    LaunchedEffect(personId, adoptSelection) { if (adoptSelection && personId.isNotEmpty()) ActivePerson.memberId = personId }
    val historyBackLabel = if (historySubjectId == null) null else {
        val members by load(session.activeFamilyId to MembersRefresh.version) { vm.repo.api.members(session.activeFamilyId) }
        familyHistoryBackLabel(historySubjectId, members?.getOrNull())
    }
    // The labelled "Back to …'s family history" replaces the shell's bare Back on a contextual profile.
    androidx.compose.runtime.CompositionLocalProvider(
        LocalScreenBack provides (if (historyBackLabel != null) null else LocalScreenBack.current),
    ) {
                PersonScreen(
                    vm,
                    session,
                    memberId = personId,
                    showHouseholdRail = showHouseholdRail,
                    contextBackLabel = historyBackLabel,
                    // Switching people on the rail REPLACES this profile rather than stacking a
                    // new one: three taps along the rail used to leave three profiles on the back
                    // stack, so Back walked backwards through the household instead of leaving it.
                    // Same move the header's person chip makes (switchedScopedMemberRoute above).
                    onSelectPerson = { selected ->
                        val currentDestinationId = nav.currentBackStackEntry?.destination?.id
                        nav.navigate("person/$selected") {
                            if (currentDestinationId != null) {
                                popUpTo(currentDestinationId) { inclusive = true }
                            }
                            launchSingleTop = true
                        }
                    },
                    onSpeakEntry = onSpeakEntry,
                    onBack = { nav.popBackStack() },
                    onBackToPeople = {
                        nav.navigate(Dest.People.route) {
                            nav.currentBackStackEntry?.destination?.id?.let { popUpTo(it) { inclusive = true } }
                            launchSingleTop = true
                        }
                    },
                    onOpenCollection = { nav.navigate("collection/$it") },
                    onOpenDocument = { nav.navigate("document/$it") },
                    onOpenConnections = { nav.navigate("connections") },
                    onOpenSleep = { nav.navigate("sleep/$it") },
                    onOpenCycle = { nav.navigate("cycle/$it") },
                    onOpenNutrition = { nav.navigate("nutrition/$it") },
                    onOpenExercise = { nav.navigate("exercise/$it") },
                    onOpenMeasurements = { nav.navigate("measurements/$it") },
                    onOpenMedications = { nav.navigate("medications/$it") },
                    onOpenSupplements = { nav.navigate("supplements/$it") },
                    onOpenGrowth = { nav.navigate("growth/$it") },
                    onOpenMetric = { memberId, metric -> nav.navigate(personMetricRoute(memberId, metric)) },
                    onOpenTimeline = { nav.navigate("person/$it/timeline") },
                    onLogReading = { nav.navigate("person/$it/reading") },
                    onOpenLabs = { nav.navigate("labs/$it") },
                    onOpenHub = { nav.navigate(hubRoute(it)) },
                    onOpenAllergies = { nav.navigate(memberDestinationFor(MemberSection.ALLERGIES, it)) },
                    // The list route is the bare `hubs` and scopes to the header person.
                    onOpenHubs = { id ->
                        ActivePerson.memberId = id
                        nav.navigate(Dest.Hubs.route)
                    },
                    onOpenAssistant = { id ->
                        nav.navigate("assistant?member=$id&ask=${android.net.Uri.encode("Give me a health summary")}")
                    },
                )
    }
}
