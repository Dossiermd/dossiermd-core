package com.dossiermd.ui

import android.content.Intent
import android.net.Uri
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalUriHandler
import com.dossiermd.licences.OpenSourceLicencesActivity
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.AccountPolicyOut
import com.dossiermd.data.ApiEnvironment
import com.dossiermd.data.ProfileUpdate
import com.dossiermd.data.Session
import com.dossiermd.data.UnitUpdate
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.ScreenTitleVariant
import com.dossiermd.ui.design.SegmentedControl
import com.dossiermd.ui.theme.ThemeMode

/** The coding systems the backend accepts for a unit, in the web settings page's order
 *  (web/src/pages/SettingsPage.tsx "Medical code preferences"). */
private val TAXONOMY_OPTIONS = listOf(
    "icd10" to "ICD-10",
    "snomed" to "SNOMED CT",
    "loinc" to "LOINC",
    "none" to "Free text only",
)

/** The panel a `settings?panel=<arg>` route argument opens directly, so a "Manage features"
 *  affordance elsewhere in the app lands on the toggles rather than on the Settings root.
 *  Unknown or absent arguments open the root. */
internal fun settingsPanelForArg(arg: String?): String? = settingsSectionForArg(arg)?.id

/** Settings keeps the everyday account controls visible and reveals specialist controls on demand. */
@Composable
fun SettingsScreen(
    vm: MainViewModel,
    session: Session,
    onOpenSecurity: () -> Unit = {},
    onOpenApiKeys: () -> Unit = {},
    onOpenAiAssistants: () -> Unit = {},
    onOpenData: () -> Unit = {},
    onOpenImport: () -> Unit = {},
    onOpenPlanUsage: () -> Unit = {},
    onOpenSupport: (() -> Unit)? = null,
    onOpenUsers: () -> Unit = {},
    onOpenHelp: () -> Unit = {},
    onOpenInbox: (() -> Unit)? = null,
    onReplaySetup: () -> Unit = {},
    /** Opened immediately — see [settingsPanelForArg]. */
    initialPanel: String? = null,
    onNavigate: (String) -> Unit = {},
) {
    val owner = vm.settingsOwnerKey(true)
    val guard = remember(owner) { SettingsDraftGuard() }
    DisposableEffect(guard) {
        vm.settingsDraftGuard = guard
        onDispose { guard.clear(); if (vm.settingsDraftGuard === guard) vm.settingsDraftGuard = null }
    }
    var panel by remember(owner, initialPanel) { mutableStateOf(settingsPanelForArg(initialPanel)) }
    var usageRefresh by remember(owner) { mutableStateOf(0) }
    val planRead = rememberPlanRead(vm.repo, session, usageRefresh)
    val signOutQueue = remember(vm) { runCatching { vm.repo.offlineQueue() }.getOrNull() }
    val queuedOnSignOut = rememberQueuedWriteCount(signOutQueue)
    var confirmSignOut by remember(owner) { mutableStateOf(false) }
    val signOut = { guard.requestLeave {
        if (queuedOnSignOut.needsSignOutConfirm) confirmSignOut = true else vm.logout()
    } }
    if (confirmSignOut) SignOutConfirmDialog(vm, queuedOnSignOut,
        onDismiss = { confirmSignOut = false }, onConfirm = { vm.logout() })
    var policy by remember { mutableStateOf<AccountPolicyOut?>(null) }
    LaunchedEffect(OfflineState.recoveryVersion) {
        boundedRead { vm.repo.accountPolicy() }.onSuccess { policy = it }
    }
    val selected = settingsSectionForArg(panel)
    if (selected == null) {
        val unitName = session.me.units.find { it.id == session.activeFamilyId }?.name ?: "Your unit"
        val host = Uri.parse(ApiEnvironment.baseUrl).host ?: "Connected server"
        ScreenColumn("Settings", intro = "$unitName · $host", titleVariant = ScreenTitleVariant.PROMINENT,
            footer = { TextButton(onClick = signOut, modifier = Modifier.fillMaxWidth()) {
                Text("Sign out", color = MaterialTheme.colorScheme.error)
            } }) {
            if (vm.acceptedLeave == null) LeaveSessionRefreshStatus(vm)
            RecordListBody(listOf(RecordSection("Settings sections", SETTINGS_SECTIONS.map { section ->
                RecordRow(section.label, null, RowTrail.Chevron, onClick = { panel = section.id })
            })))
            LegalLinks(policy)
        }
    } else {
        val back = { guard.requestLeave { panel = null } }
        BackHandler(onBack = back)
        SettingsDetail(vm, session, selected.id, back, guard, planRead, { usageRefresh++ },
            focusEmailIn = initialPanel == "email-in", onNavigate = onNavigate,
            onOpenSecurity = onOpenSecurity, onOpenApiKeys = onOpenApiKeys, onOpenAiAssistants = onOpenAiAssistants, onOpenData = onOpenData,
            onOpenImport = onOpenImport, onOpenPlanUsage = onOpenPlanUsage, onOpenSupport = onOpenSupport,
            onOpenUsers = onOpenUsers, onOpenHelp = onOpenHelp, onOpenInbox = onOpenInbox,
            onReplaySetup = onReplaySetup, onSignOut = signOut)
    }
    SettingsDraftPrompt(guard)
}

/** The end of Settings: this server's own privacy policy and terms. A document the server doesn't
 *  name has no row, and with neither (or a failed read) there is no group.
 *  Twins: web components/AccountAcceptanceFields.tsx `LegalLinks` ↔ iOS Screens/SettingsScreen.swift `LegalLinks`. */
@Composable
private fun LegalLinks(policy: AccountPolicyOut?) {
    val uri = LocalUriHandler.current
    val rows = listOf("Privacy policy" to policy?.privacy_url, "Terms" to policy?.terms_url).mapNotNull { (label, raw) ->
        raw?.let(::safeAuthorizeUrl)?.let { url ->
            // A phone with no browser has nothing to open the page with.
            RecordRow(label, trail = RowTrail.Chevron, onClick = { runCatching { uri.openUri(url) } })
        }
    }
    if (rows.isNotEmpty()) RecordListBody(listOf(RecordSection("Legal", rows)))
}

/** Same real source list on Settings and Import; source permissions remain owned by Health Connect. */
@Composable
private fun SettingsDetail(
    vm: MainViewModel,
    session: Session,
    panel: String,
    onBack: () -> Unit,
    guard: SettingsDraftGuard,
    planRead: PlanRead,
    retryUsage: () -> Unit,
    focusEmailIn: Boolean,
    onNavigate: (String) -> Unit,
    onOpenSecurity: () -> Unit,
    onOpenApiKeys: () -> Unit,
    onOpenAiAssistants: () -> Unit,
    onOpenData: () -> Unit,
    onOpenImport: () -> Unit,
    onOpenPlanUsage: () -> Unit,
    onOpenSupport: (() -> Unit)?,
    onOpenUsers: () -> Unit,
    onOpenHelp: () -> Unit,
    onOpenInbox: (() -> Unit)?,
    onReplaySetup: () -> Unit,
    onSignOut: () -> Unit,
) {
    val repo = vm.repo
    val fid = session.activeFamilyId
    // Unit-level settings (calendar, nutrition units) are family management (server:
    // admin) — shown disabled-with-visible-value for members/viewers, like the web.
    val manageable = canManage(session)
    val usage = planRead.usage
    fun publishConfirmedUsage() {
        val current = (vm.auth as? AuthState.LoggedIn)?.session
        if (current?.me?.id == session.me.id && current.activeFamilyId == fid) {
            current.usage?.let(planRead::publishConfirmedUsage)
        }
    }
    var closeAccountOpen by remember { mutableStateOf(false) }
    var feedbackOpen by remember { mutableStateOf(false) }
    ScreenColumn(SETTINGS_SECTIONS.first { it.id == panel }.label, eyebrow = "Settings", onBack = onBack,
        focusTitle = !(focusEmailIn && panel == "notifications" && canEdit(session))) {
        TextButton(onClick = onBack, modifier = Modifier.semantics { contentDescription = "Back to settings" }) { Text("Back to settings") }
        if (panel == "profile") {
            SettingsProfileForm(vm, session, guard)
            MutedText("You can't change an existing account's storage region in Settings. To use the other region, you need a separate account there and must transfer your records.")
            MutedText("Some optional features may use separately explained services in another region.")
            TextButton(onClick = { guard.requestLeave(onOpenData) }) { Text("Your data and recovery help") }
            TextButton(onClick = { guard.requestLeave(onOpenSecurity) }) { Text("Email and sign-in settings") }
        }
        if (panel == "family") {
            FamilyNameCard(vm, session, guard)
            FamiliesCard(vm) { guard.requestLeave(onOpenData) }
            TextButton(onClick = { guard.requestLeave { onNavigate(Dest.Sharing.route) } }) { Text("Sharing & access") }
            if (!soloUsers(usage?.getOrNull())) TextButton(onClick = { guard.requestLeave(onOpenUsers) }) { Text("People with sign-in access") }
        }
        if (panel == "formats") {
            SectionCard("Units & measurements") {
                SettingsChips(vm, "Measurement units", session.me.unit_system ?: "metric", listOf("metric" to "Metric", "imperial" to "Imperial")) { value ->
                    vm.saveSettingsProfile(ProfileUpdate(unit_system = value), value) { it.unit_system ?: "metric" }
                }
                MutedText("Default units when logging measurements — synced across your devices. You can still choose another unit for any reading.")
                SettingsChips(vm, "Temperature unit", session.me.temperature_unit ?: "c", listOf("c" to "°C", "f" to "°F")) { value ->
                    vm.saveSettingsProfile(ProfileUpdate(temperature_unit = value), value) { it.temperature_unit ?: "c" }
                }
                MutedText("Used for basal body temperature and the default for temperature readings.")
                val fu = usage?.getOrNull()
                if (fu == null) {
                    if (usage == null) CircularProgressIndicator(Modifier.size(20.dp)) else MutedText("Couldn't load units.")
                } else {
                    SettingsChips(vm, "Food & nutrition units", fu.nutrition_units, listOf("metric" to "Metric (g / ml)", "imperial" to "Imperial (oz / fl oz)"), family = true, enabled = manageable) { value ->
                        vm.saveFamilySetting(fid, UnitUpdate(nutrition_units = value), value) { it.nutrition_units }.also { publishConfirmedUsage() }
                    }
                    MutedText("Default for food serving sizes. Calories stay kcal and macros stay grams.")
                }
            }
            SectionCard("Date & time") {
                val zone = rememberSettingsSave(vm, session.me.timezone ?: "") { value ->
                    vm.saveSettingsProfile(ProfileUpdate(timezone = value), value) { it.timezone ?: "" }
                }
                val deviceZone = remember { java.time.ZoneId.systemDefault().id }
                val tzOptions = remember { listOf("" to "Device default ($deviceZone)") + TIMEZONES.map { it to it } }
                SearchablePickerField(label = "Timezone", value = zone.value, options = tzOptions,
                    onPick = zone::select, placeholder = "Search timezones…",
                    supportingText = "Dates & times display in this zone everywhere.")
                SaveReceipt(zone, "Timezone") { it.ifEmpty { "Device default ($deviceZone)" } }
                AccountFormatControls(vm, session.me)
            }
        }

        if (panel == "advanced") {
            SectionCard("Medical code preferences") {
                MutedText("Codes identify conditions and tests consistently. Most people can leave this unchanged.")
                val u = usage?.getOrNull()
                if (usage == null) CircularProgressIndicator(Modifier.size(20.dp))
                else if (u == null) {
                    MutedText("Couldn't load the coding system.")
                    TextButton(onClick = { retryUsage() }) { Text("Retry coding system") }
                } else {
                    SettingsChips(vm, "Medical code preferences", u.preferred_taxonomy, TAXONOMY_OPTIONS, family = true, enabled = manageable && !OfflineState.offline) { value ->
                        vm.saveFamilySetting(fid, UnitUpdate(preferred_taxonomy = value), value) { it.preferred_taxonomy }.also { publishConfirmedUsage() }
                    }
                    MutedText("Applies to new conditions and allergies you pick from the list. Records already saved keep the code they were saved with.")
                }
            }
            TextButton(onClick = onOpenApiKeys) { Text("API keys") }
            // Beside the API keys, like web's AiAssistantsPointerCard; hidden while the operator flag is off.
            if (session.flag("mcp_connector")) SectionCard(AI_ASSISTANTS_TITLE) {
                MutedText(AI_ASSISTANTS_INTRO)
                TextButton(onClick = onOpenAiAssistants) { Text(OPEN_AI_ASSISTANTS) }
            }
        }
        if (panel == "appearance") {
            SectionCard("Appearance") {
                val mode = rememberSettingsSave(vm, vm.themeMode, write = vm::saveTheme)
                SegmentedControl(listOf("LIGHT" to "Light", "DARK" to "Dark", "SYSTEM" to "System"),
                    selected = mode.value.name, onSelect = { mode.select(ThemeMode.valueOf(it)) })
                SaveReceipt(mode, "Mode", device = true) { it.name.lowercase().replaceFirstChar(Char::uppercase) }
                val accent = rememberSettingsSave(vm, vm.accent, write = vm::saveAccent)
                val contrast = rememberSettingsSave(vm, vm.highContrast, write = vm::saveHighContrast)
                MutedText("Accent colour")
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    com.dossiermd.ui.theme.Accent.entries.forEach { a ->
                        FilterChip(
                            selected = accent.value == a,
                            onClick = { accent.select(a) },
                            leadingIcon = {
                                Box(
                                    Modifier.size(16.dp).clip(CircleShape)
                                        .background(com.dossiermd.ui.theme.accentSwatch(a)),
                                )
                            },
                            label = { Text(a.name.lowercase().replaceFirstChar { it.uppercase() }) },
                        )
                    }
                }
                SaveReceipt(accent, "Accent colour", device = true) { it.name.lowercase().replaceFirstChar(Char::uppercase) }
                Spacer(Modifier.height(8.dp))
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text("High contrast", style = MaterialTheme.typography.bodyLarge)
                        MutedText("Stronger text and outlines for low vision or colour-blindness.")
                    }
                    androidx.compose.material3.Switch(
                        checked = contrast.value,
                        onCheckedChange = contrast::select,
                    )
                }
                SaveReceipt(contrast, "High contrast", device = true) { if (it) "On" else "Off" }
            }
            // Menu features — hide optional pages the user doesn't need from their own nav. A synced
            // personal preference (me.hidden_features), composed with operator flags in Session.flag().
        }
        if (panel == "features") {
            SectionCard("Menu features") {
                MutedText(
                    "Hide pages you don't need from your menu. This only tidies your navigation — " +
                        "your data stays, and you can switch anything back on here.",
                )
                val hidden = session.me.hidden_features.toSet()
                HIDEABLE_FEATURE_GROUPS.forEach { group ->
                    // Only offer features the operator hasn't gated off (raw flag map, not composed).
                    val items = HIDEABLE_FEATURES.filter {
                        it.group == group && session.operatorFlag(it.key)
                    }
                    if (items.isNotEmpty()) {
                        MutedText(group)
                        items.forEach { f ->
                            SettingsToggle(vm, f.label, f.key !in hidden, enabled = !OfflineState.offline) { visible ->
                                vm.setFeatureVisibility(f.key, visible)
                            }
                        }
                    }
                }
            }
            if (canEdit(session)) TextButton(onClick = { WelcomeWizard.forceOpen = true; onReplaySetup() }) { Text("Replay setup") }
        }
        if (panel == "notifications") {
            if (canEdit(session)) EmailInSettings(repo, session, onOpenHelp, onOpenInbox = onOpenInbox, focusOnOpen = focusEmailIn)
            TextButton(onClick = { onNavigate(Dest.Reminders.route) }) { Text("Reminders") }
            TextButton(onClick = { onNavigate(Dest.Notifications.route) }) { Text("Notifications") }
            TextButton(onClick = onOpenSecurity) { Text("Notification privacy and app lock") }
            // Calendar — keep the agenda forward-looking by hiding past reminder occurrences.
            SectionCard("Calendar") {
                val u = usage?.getOrNull()
                if (usage == null) CircularProgressIndicator(Modifier.size(20.dp))
                else {
                    SettingsToggle(vm, "Hide past reminders", u?.hide_past_reminders ?: true, family = true, enabled = manageable && u != null && !OfflineState.offline) { value ->
                        vm.saveFamilySetting(fid, UnitUpdate(hide_past_reminders = value), value) { it.hide_past_reminders }.also { publishConfirmedUsage() }
                    }
                    MutedText("Don't show measurement, supplement, or sleep reminders on days that have already passed. Past appointments stay as history.")
                    SettingsToggle(vm, "Weekly caregiver digest", u?.caregiver_digest_enabled ?: false, family = true, enabled = manageable && u != null && !OfflineState.offline) { value ->
                        vm.saveFamilySetting(fid, UnitUpdate(caregiver_digest_enabled = value), value) { it.caregiver_digest_enabled }.also { publishConfirmedUsage() }
                    }
                    MutedText("Email me each Monday if anyone needs a check-in (overdue appointments or missed doses). Counts + a link only — no health details.")
                    SettingsToggle(vm, "Weekly summary email", u?.digest_email_enabled ?: false, family = true, enabled = manageable && u != null && !OfflineState.offline) { value ->
                        vm.saveFamilySetting(fid, UnitUpdate(digest_email_enabled = value), value) { it.digest_email_enabled }.also { publishConfirmedUsage() }
                    }
                    MutedText("A short email each week with what changed in this unit. Counts and a link only — no health details.")
                }
            }
        }
        if (panel == "data") {
            TextButton(onClick = onOpenData) { Text("Download and back up your data") }
            if (canEdit(session)) TextButton(onClick = onOpenImport) { Text("Import data") }
            TextButton(onClick = { onNavigate(Dest.Integrations.route) }) { Text("Integrations and connected services") }
            TextButton(onClick = { onNavigate(Dest.Health.route) }) { Text("Health Connect") }
            HealthConnectSourcesCard(vm)
            SectionCard("Data & background") { DataBackgroundSettings(vm) }

        }
        if (panel == "plan") {
            PlanSummaryCard(usage, onRetry = retryUsage, summary = true, onOpenSupport = onOpenSupport, planRead = planRead)
            TextButton(onClick = onOpenPlanUsage) { Text("Plan & limits") }
            planRead.billing?.takeIf { showsBillingEntryPoints(usage?.getOrNull()) }?.let { BillingGrowthCards(repo, session, fid, it) }
        }
        if (panel == "security") {
            TextButton(onClick = onOpenSecurity) { Text("Open security settings") }
            TextButton(onClick = onOpenSecurity) { Text("Recovery phrase") }
            MutedText("Check your saved phrase on the Security page")
            TextButton(onClick = { onNavigate(Dest.Devices.route) }) { Text("Signed-in devices") }
            TextButton(onClick = { onNavigate(Dest.Audit.route) }) { Text("Activity log") }
            TextButton(onClick = onOpenHelp) { Text("Help & support") }
            val context = LocalContext.current
            TextButton(onClick = { context.startActivity(Intent(context, OpenSourceLicencesActivity::class.java)) }) { Text("Third-party licences") }
            TextButton(onClick = onSignOut) { Text("Sign out") }
            // In-app feedback goes to the operators of a hosted service; without the flag
            // there is nowhere to send it. Twins: web AppShell UserMenu ↔ iOS SettingsScreen.
            if (session.operatorFlag("feedback")) {
                SectionCard("Send feedback") {
                    MutedText("Report a bug, suggest an idea, or tell us what's working — it goes straight to the team.")
                    OutlinedButton(onClick = { feedbackOpen = true }, modifier = Modifier.fillMaxWidth()) {
                        Text("Send feedback…")
                    }
                }
            }

        }
        if (panel == "security") {
            // Danger zone — deactivate the account, deciding what happens to shared data.
            SectionCard("Close account") {
                MutedText(
                    "Close your account. Families only you can sign into will be deleted. Choose what " +
                        "stays in shared families and what happens to copies you've shared with relatives.",
                )
                OutlinedButton(
                    onClick = { closeAccountOpen = true },
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("Close my account…", color = MaterialTheme.colorScheme.error)
                }
            }
        }
    }
    if (closeAccountOpen) {
        androidx.compose.runtime.key(session.me.id, session.activeFamilyId) {
        CloseAccountDialog(
            repo = repo,
            onDismiss = { closeAccountOpen = false },
            onClosed = { vm.logout(message = ErasureCopy.CLOSED) },
            me = session.me,
        )
        }
    }
    if (feedbackOpen) {
        FeedbackDialog(repo = repo, page = "android:settings", onDismiss = { feedbackOpen = false })
    }
}

// Twins: web FormatCard ↔ iOS AccountFormatControls. Same explicit import and receipt copy.
@Composable
internal fun AccountFormatControls(vm: MainViewModel, me: com.dossiermd.data.Me) {
    androidx.compose.runtime.LaunchedEffect(me.id) { vm.loadLegacyFormatPreferences() }
    val country = COUNTRIES.firstOrNull { it.first == me.country }?.second
    val automatic = country?.let { "Automatic (from your country: $it)" } ?: "Automatic (from this device)"
    MutedText("How dates and times appear (charts, timelines). Example: ${fmtDateTime("2026-06-22T08:05:00Z")}")
    val legacy = vm.legacyFormatPreferences
    if (me.date_style == null && me.time_style == null && legacy != null) {
        Text("Use this device's saved date and time format for your account?")
        val preview = resolveFormatContext(accountFormatPreferences(me).copy(date_style = legacy.dateStyle, time_style = legacy.timeStyle), deviceDisplayRuntime())
        MutedText(fmtDateTime("2026-06-22T08:05:00Z", preview))
        TextButton(onClick = { vm.importFormatStyles(false) }) { Text("Use these settings") }
        TextButton(onClick = { vm.importFormatStyles(true) }) { Text("Use Automatic") }
    }
    val date = vm.formatControl("date_style")
    val time = vm.formatControl("time_style")
    val dateOptions = listOf("auto" to automatic, "dmy" to "DD/MM/YYYY", "mdy" to "MM/DD/YYYY", "ymd" to "YYYY-MM-DD", "long" to "D Mon YYYY")
    val timeOptions = listOf("auto" to automatic, "h12" to "12-hour", "h24" to "24-hour")
    MutedText("Date")
    ChipRow(dateOptions, date.value) { vm.updateDateStyle(it) }
    SaveReceipt(date, "Date format") { value -> dateOptions.first { it.first == value }.second }
    MutedText("Time")
    ChipRow(timeOptions, time.value) { vm.updateTimeStyle(it) }
    SaveReceipt(time, "Time format") { value -> timeOptions.first { it.first == value }.second }
    SaveReceipt(vm.formatControl("import"), "Saved device formats") { if (it == "automatic") "Automatic" else "Device formats" }
}

@Composable
private fun SettingsProfileForm(vm: MainViewModel, session: Session, guard: SettingsDraftGuard) {
    var name by remember { mutableStateOf(session.me.display_name) }
    var country by remember { mutableStateOf(session.me.country ?: "") }
    var baseline by remember { mutableStateOf(name to country) }
    var saved by remember { mutableStateOf(false) }
    val write = rememberFormWrite(vm.settingsOwnerKey(), failureMessage = { _, _ -> "Couldn't save. Try again." })
    val dirty = (name to country) != baseline
    val latestDirty by androidx.compose.runtime.rememberUpdatedState(dirty)
    SideEffect { guard.dirty = dirty }
    LaunchedEffect(session.me) {
        if (!write.busy) {
            if (latestDirty) guard.changedElsewhere = true
            else { name = session.me.display_name; country = session.me.country ?: ""; baseline = name to country }
        }
    }
    SectionCard("Profile") {
        MutedText(session.me.email)
        OutlinedTextField(name, { name = it; saved = false }, label = { Text("Display name") }, singleLine = true,
            enabled = !write.busy, modifier = Modifier.fillMaxWidth())
        SearchablePickerField(label = "Country", value = country, options = listOf("" to "— Not set —") + COUNTRIES,
            keywords = COUNTRY_ALIASES, onPick = { country = it; saved = false }, placeholder = "Search countries…", enabled = !write.busy)
        if (dirty) Text("Unsaved changes")
        if (guard.changedElsewhere) Text("Your account changed elsewhere. Review your changes before saving.")
        Button(enabled = dirty && name.trim().length in 1..200 && !write.busy, onClick = {
            val expected = name.trim() to country
            write.run("Couldn't save. Try again.", write = {
                vm.saveSettingsProfile(ProfileUpdate(display_name = expected.first, country = expected.second), expected) {
                    it.display_name to (it.country ?: "")
                }.also { vm.renameSelfAfterProfile(expected.first) }
            }, onSuccess = { name = expected.first; country = expected.second; baseline = expected; guard.clear(); saved = true })
        }) { Text(if (write.busy) "Saving…" else "Save profile") }
        if (saved) Text("Saved", Modifier.semantics { liveRegion = androidx.compose.ui.semantics.LiveRegionMode.Polite })
        write.error?.let { Text("Couldn't save. Try again.") }
    }
}

@Composable
private fun FamilyNameCard(vm: MainViewModel, session: Session, guard: SettingsDraftGuard) {
    val family = session.me.units.find { it.id == session.activeFamilyId }
    var name by remember { mutableStateOf(family?.name ?: "") }
    var baseline by remember { mutableStateOf(name) }
    var saved by remember { mutableStateOf(false) }
    val write = rememberFormWrite(vm.settingsOwnerKey(true), failureMessage = { _, _ -> "Couldn't save. Try again." })
    val dirty = name != baseline
    val latestDirty by androidx.compose.runtime.rememberUpdatedState(dirty)
    SideEffect { guard.dirty = dirty }
    LaunchedEffect(session.me) {
        if (!write.busy) {
            if (latestDirty) guard.changedElsewhere = true
            else { name = family?.name ?: ""; baseline = name }
        }
    }
    SectionCard("Family name") {
        OutlinedTextField(name, { name = it; saved = false }, label = { Text("Family name") }, singleLine = true,
            enabled = canManage(session) && !write.busy, modifier = Modifier.fillMaxWidth())
        if (!canManage(session)) MutedText("Only a family owner or admin can change the family name.")
        if (dirty) Text("Unsaved changes")
        if (guard.changedElsewhere) Text("Your account changed elsewhere. Review your changes before saving.")
        Button(enabled = canManage(session) && dirty && name.trim().length in 1..200 && !write.busy, onClick = {
            val expected = name.trim()
            write.run("Couldn't save. Try again.", write = { vm.saveSettingsFamilyName(session.activeFamilyId, expected) },
                onSuccess = { name = expected; baseline = expected; guard.clear(); saved = true })
        }) { Text(if (write.busy) "Saving…" else "Save family") }
        if (saved) Text("Saved", Modifier.semantics { liveRegion = androidx.compose.ui.semantics.LiveRegionMode.Polite })
        write.error?.let { Text("Couldn't save. Try again.") }
    }
}
