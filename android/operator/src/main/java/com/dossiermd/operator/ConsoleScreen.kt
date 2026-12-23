package com.dossiermd.operator

import android.content.Intent
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.Menu
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.outlined.AdminPanelSettings
import androidx.compose.material.icons.outlined.Dashboard
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.Email
import androidx.compose.material.icons.outlined.Flag
import androidx.compose.material.icons.outlined.GppMaybe
import androidx.compose.material.icons.outlined.Group
import androidx.compose.material.icons.outlined.History
import androidx.compose.material.icons.outlined.Person
import androidx.compose.material.icons.outlined.Power
import androidx.compose.material.icons.outlined.Speed
import androidx.compose.material.icons.outlined.Storage
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.NavigationDrawerItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.rememberDrawerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.licences.OpenSourceLicencesActivity
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint
import kotlinx.coroutines.launch

private const val HOME = "dashboard"

/** The menu, in the order of the web console's (`CORE_NAV` in admin/src/components/AdminShell.tsx). */
private val PAGES = listOf(
    ConsolePage(HOME, "Dashboard", Icons.Outlined.Dashboard) { Dashboard(it) },
    ConsolePage("security", "Security", Icons.Outlined.GppMaybe, minRole = "admin") { SecurityPage(it) },
    ConsolePage("observability", "Observability", Icons.Outlined.Speed) { ObservabilityPage(it) },
    ConsolePage("email-in", "Email in", Icons.Outlined.Email) { EmailInPage(it) },
    ConsolePage("users", "Patient users", Icons.Outlined.Group) { UsersPage(it) },
    ConsolePage("erasures", "Erasures", Icons.Outlined.Delete, minRole = "admin") { ErasuresPage(it) },
    ConsolePage("flags", "Feature flags", Icons.Outlined.Flag) { FlagsPage(it) },
    ConsolePage("integrations", "Integrations", Icons.Outlined.Power) { IntegrationsPage(it) },
    ConsolePage("audit", "Audit log", Icons.Outlined.History) { AuditPage(it) },
    ConsolePage("data-sources", "Data sources", Icons.Outlined.Storage) { DataSourcesPage(it) },
    ConsolePage("admins", "Admins", Icons.Outlined.AdminPanelSettings, minRole = "super_admin") { OperatorsPage(it) },
    ConsolePage("account", "Your account", Icons.Outlined.Person) { AccountPage(it) },
)

internal fun menu(extension: OperatorExtension) = extension.pages.fold(PAGES) { pages, extra ->
    val at = pages.indexOfFirst { it.route == extra.after } + 1
    require(at > 0) { "No page ${extra.after} for ${extra.page.route} to follow" }
    pages.take(at) + extra.page + pages.drop(at)
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun ConsoleScreen(open: OperatorState.Open, model: OperatorModel, prompt: FingerprintPrompt) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val drawer = rememberDrawerState(DrawerValue.Closed)
    val snackbar = remember { SnackbarHostState() }
    val page = remember(open) {
        PageScope(open.console, open.account, model.stepUp(open, prompt), snackbar, scope, model::lock)
    }
    val extension = LocalExtension.current
    val pages = remember(extension) { menu(extension) }.filter { it.minRole == null || page.atLeast(it.minRole) }
    var route by remember { mutableStateOf(HOME) }
    val current = pages.first { it.route == route }
    var refreshes by remember { mutableIntStateOf(0) }
    var visits by remember { mutableIntStateOf(0) }
    // The menu always opens a page from its start.
    val goTo = { next: String -> route = next; visits++; refreshes++ }
    var unpairing by remember { mutableStateOf(false) }

    BackHandler(enabled = route != HOME) { goTo(HOME) }
    ModalNavigationDrawer(
        drawerState = drawer,
        drawerContent = {
            ModalDrawerSheet {
                Column(Modifier.verticalScroll(rememberScrollState()).padding(12.dp)) {
                    Text(
                        consoleHost(open.console.origin),
                        Modifier.padding(16.dp).semantics { heading() },
                        style = MaterialTheme.typography.titleMedium,
                    )
                    fun leave(then: () -> Unit) {
                        scope.launch { drawer.close() }
                        then()
                    }
                    pages.forEach {
                        NavigationDrawerItem(
                            label = { Text(it.label) },
                            icon = { Icon(it.icon, null) },
                            selected = it.route == route,
                            onClick = { leave { goTo(it.route) } },
                        )
                    }
                    HorizontalDivider(Modifier.padding(vertical = 12.dp))
                    NavigationDrawerItem(
                        label = { Text("Third-party licences") },
                        selected = false,
                        onClick = {
                            leave { context.startActivity(Intent(context, OpenSourceLicencesActivity::class.java)) }
                        },
                    )
                    NavigationDrawerItem(
                        label = { Text("Unpair this phone") },
                        selected = false,
                        onClick = { leave { unpairing = true } },
                    )
                }
            }
        },
    ) {
        Scaffold(
            topBar = {
                TopAppBar(
                    title = { Text(current.label, Modifier.semantics { heading() }) },
                    navigationIcon = {
                        IconButton(onClick = { scope.launch { drawer.open() } }) { Icon(Icons.Filled.Menu, "Menu") }
                    },
                    actions = {
                        IconButton(onClick = { refreshes++ }) { Icon(Icons.Filled.Refresh, "Refresh") }
                        IconButton(onClick = { model.lock() }) { Icon(Icons.Filled.Lock, "Lock now") }
                    },
                )
            },
            snackbarHost = { SnackbarHost(snackbar) },
        ) { inner ->
            CompositionLocalProvider(LocalRefresh provides refreshes) {
                Column(Modifier.padding(inner)) {
                    HealthBanner(rememberLoad { page.api.securityHealth() })
                    key(visits) { current.content(page) }
                }
            }
        }
        // Composed only while the menu is open, so it answers Back before the page behind it.
        if (drawer.isOpen) BackHandler { scope.launch { drawer.close() } }
    }
    StepUpDialog(page.stepUp)
    if (unpairing) UnpairDialog(model) { unpairing = false }
}

/** What is wrong with the instance's security right now; nothing when nothing is. Asked for again at
 *  each page and Refresh. TWIN: admin/src/components/SecopsHealthBanner.tsx. */
@Composable
private fun HealthBanner(health: Load<SecopsHealthOut>) {
    val (lines, urgent) = healthLines(health.data, unreachable = health.error != null)
    if (lines.isEmpty()) return
    Surface(
        Modifier.fillMaxWidth().semantics { liveRegion = LiveRegionMode.Polite },
        color = toneTint(if (urgent) Tone.CLAY else Tone.OCHRE),
        contentColor = MaterialTheme.colorScheme.onSurface,
    ) {
        Column(Modifier.padding(horizontal = 16.dp, vertical = 8.dp)) {
            lines.forEach { Text(it, style = MaterialTheme.typography.bodyMedium) }
        }
    }
}

internal fun healthLines(health: SecopsHealthOut?, unreachable: Boolean): Pair<List<String>, Boolean> {
    if (unreachable) {
        return listOf(
            "Security status unknown. The app can't reach security monitoring, so don't read this as healthy.",
        ) to true
    }
    if (health?.enabled != true) return emptyList<String>() to false
    val open = listOf(health.open_critical to "critical", health.open_high to "high")
        .filter { it.first > 0 }.joinToString(" and ") { (count, severity) -> plural(count, "$severity alert") }
    return listOfNotNull(
        when {
            health.tick_stale && health.tick_at == null -> "Security monitoring has stopped. No tick has run yet."
            health.tick_stale -> "Security monitoring has stopped. Last tick ${stamp(health.tick_at!!)}."
            // A stale tick reads stale on every sensor, so the list would only repeat the line above.
            health.blind_sensors.isNotEmpty() ->
                "Not reporting as live: ${health.blind_sensors.joinToString { SENSOR_NAME.name(it) }}."
            else -> null
        },
        "$open open.".takeIf { open.isNotEmpty() },
    ) to (health.tick_stale || health.open_critical > 0)
}
