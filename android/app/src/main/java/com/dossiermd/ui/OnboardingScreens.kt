package com.dossiermd.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material.icons.outlined.FavoriteBorder
import androidx.compose.material.icons.outlined.Group
import androidx.compose.material.icons.outlined.MonitorHeart
import androidx.compose.material.icons.outlined.Straighten
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.Me
import com.dossiermd.data.MemberDto
import com.dossiermd.data.ProfileUpdate
import com.dossiermd.data.Session
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.CardShape
import com.google.gson.JsonObject
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody

// TWIN: web components/WelcomeSetup.tsx ↔ iOS Screens/Onboarding.swift — the pages, their copy and what each saves.

/** Whether the first-run setup covers the app. It belongs to one account, so it never carries over to the next. */
object WelcomeWizard {
    private var openFor by mutableStateOf<String?>(null)
    /** The account whose data showed that it was set up before setup recorded it. */
    private var inUse by mutableStateOf<String?>(null)

    fun open(me: Me) { openFor = me.id }
    fun close() { openFor = null }
    fun isOpen(me: Me): Boolean = openFor == me.id
    fun markInUse(me: Me) { inUse = me.id }

    /** Setup may still open by itself. The units are the first thing it saves, so an account that has them had it. */
    fun mayBeDue(session: Session): Boolean =
        canEdit(session) && session.onboarding["welcome"] == null && session.me.unit_system == null && inUse != session.me.id
}

/**
 * Opens [WelcomeSetup] by itself, once, for an account that is new: no measurement units, never set up, and
 * nothing in it. A null list is a read that has not answered from the server, which is a wait and never "none".
 * TWIN: web `WelcomeSetupProvider` ↔ iOS `opensWelcomeSetup`.
 */
@Composable
internal fun OpenWelcomeSetupWhenNew(session: Session, answers: List<List<Any>?>, members: List<MemberDto>?, holdsPrivate: Boolean = false) {
    val me = session.me
    if (me.disclaimer_acknowledged_at == null || !WelcomeWizard.mayBeDue(session)) return
    if (members == null || answers.any { it == null }) return
    val inUse = holdsPrivate || members.size > 1 || answers.any { !it.isNullOrEmpty() }
    LaunchedEffect(me.id, inUse) { if (inUse) WelcomeWizard.markInUse(me) else WelcomeWizard.open(me) }
}

/** First-run setup: three questions on the sign-in cover, in place of the app. Only the units are required. */
@Composable
internal fun WelcomeSetup(vm: MainViewModel, session: Session) {
    // Saved answers are restored by their place on the screen, so the account is part of that place.
    key(session.me.id) { SetupPages(vm, session) }
}

@Composable
private fun SetupPages(vm: MainViewModel, session: Session) {
    val me = session.me
    var page by rememberSaveable { mutableStateOf(0) }
    val members by load(session.activeFamilyId to MembersRefresh.version) { vm.repo.api.members(session.activeFamilyId) }
    val self = members?.getOrNull()?.firstOrNull { it.is_self }
    val back: (() -> Unit)? = when {
        page > 0 -> ({ page-- })
        // Setup opened again from Settings can be left; the first time the units are needed.
        me.unit_system != null -> WelcomeWizard::close
        else -> null
    }
    val leave = leaveApp()
    BackHandler { if (back != null) back() else leave() }
    SignInCover {
        key(page) {
            when (page) {
                0 -> UnitsPage(vm, me, back) { page = 1 }
                1 -> AboutYouPage(vm, session, self, back) { page = 2 }
                else -> GoalsPage(vm, session, back)
            }
        }
    }
}

/** One page: how far along, a title, a line of explanation, the answers, and its button at the bottom. */
@Composable
private fun SetupPage(
    step: Int,
    title: String,
    intro: String,
    onBack: (() -> Unit)?,
    error: String?,
    actions: @Composable ColumnScope.() -> Unit,
    content: @Composable ColumnScope.() -> Unit,
) {
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.TopCenter) {
        Column(Modifier.widthIn(max = 560.dp).fillMaxSize().padding(horizontal = 24.dp)) {
            Row(Modifier.fillMaxWidth().heightIn(min = 56.dp), verticalAlignment = Alignment.CenterVertically) {
                if (onBack != null) {
                    IconButton(onClick = onBack, modifier = Modifier.offset(x = (-12).dp)) {
                        Icon(Icons.AutoMirrored.Outlined.ArrowBack, contentDescription = "Back")
                    }
                }
                Row(
                    Modifier.weight(1f).semantics(mergeDescendants = true) { contentDescription = "Step $step of 3" },
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    repeat(3) {
                        Box(Modifier.weight(1f).height(4.dp).clip(CircleShape)
                            .background(if (it < step) Cover.mint else MaterialTheme.colorScheme.outline))
                    }
                }
            }
            Column(
                Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState()).padding(vertical = 16.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Text(title, Modifier.semantics { heading() }, style = MaterialTheme.typography.headlineMedium)
                AuthNote(intro, Modifier.padding(bottom = 8.dp))
                content()
            }
            Column(Modifier.fillMaxWidth().padding(bottom = 12.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                error?.let {
                    Text(it, Modifier.fillMaxWidth().padding(bottom = 8.dp).semantics { liveRegion = LiveRegionMode.Polite },
                        color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodyMedium)
                }
                actions()
            }
        }
    }
}

/** An answer drawn as a card. [modifier] makes it a radio button or a checkbox. */
@Composable
private fun AnswerCard(icon: ImageVector, title: String, note: String, on: Boolean, modifier: Modifier) {
    val scheme = MaterialTheme.colorScheme
    Surface(
        shape = CardShape,
        color = if (on) Cover.mint.copy(alpha = 0.14f) else scheme.surface.copy(alpha = 0.5f),
        contentColor = scheme.onSurface,
        border = BorderStroke(if (on) 2.dp else 1.dp, if (on) Cover.mint else scheme.outline),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(
            modifier.fillMaxWidth().padding(16.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            Icon(icon, contentDescription = null)
            Column(Modifier.weight(1f)) {
                Text(title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                Text(note, style = MaterialTheme.typography.bodySmall, color = scheme.onSurfaceVariant)
            }
            Surface(
                shape = CircleShape,
                color = if (on) Cover.mint else androidx.compose.ui.graphics.Color.Transparent,
                contentColor = Cover.ink,
                border = if (on) null else BorderStroke(1.5.dp, scheme.outline),
                modifier = Modifier.size(24.dp),
            ) { if (on) Icon(Icons.Filled.Check, contentDescription = null, modifier = Modifier.padding(4.dp)) }
        }
    }
}

@Composable
private fun UnitsPage(vm: MainViewModel, me: Me, onBack: (() -> Unit)?, onSaved: () -> Unit) {
    val scope = rememberCoroutineScope()
    var picked by rememberSaveable { mutableStateOf(me.unit_system.orEmpty()) }
    var saving by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    val name = me.display_name.substringBefore(' ')
    SetupPage(
        1, if (name.isBlank()) "Welcome" else "Welcome, $name", "Which units do you use? You can change this later.", onBack, error,
        actions = {
            AuthButton(if (saving) "Saving…" else "Continue", enabled = picked.isNotEmpty() && !saving) {
                saving = true; error = null
                scope.launch {
                    val patch = ProfileUpdate(
                        unit_system = picked,
                        // The same units again leave a temperature unit chosen in Settings alone.
                        temperature_unit = if (picked == me.unit_system) null else if (picked == "imperial") "f" else "c",
                        // From here on Today offers the first steps, also to someone who leaves setup now.
                        onboarding = mapOf(FIRST_STEPS_KEY to "done"),
                    )
                    if (saved { vm.saveSettingsProfile(patch, picked) { it.unit_system.orEmpty() } }) onSaved()
                    else error = "Couldn't save your units. Try again."
                    saving = false
                }
            }
            if (onBack == null) SetupSignOut(vm)
        },
    ) {
        Column(Modifier.selectableGroup(), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            for ((id, title, note) in listOf(Triple("metric", "Metric", "kg, cm, °C"), Triple("imperial", "Imperial", "lb, in, °F"))) {
                AnswerCard(Icons.Outlined.Straighten, title, note, picked == id,
                    Modifier.selectable(picked == id, enabled = !saving, role = Role.RadioButton) { picked = id; error = null })
            }
        }
    }
}

/** Until the units are saved the app cannot open, so the page offers the account's way out. */
@Composable
private fun SetupSignOut(vm: MainViewModel) {
    val queue = remember(vm) { runCatching { vm.repo.offlineQueue() }.getOrNull() }
    val queued = rememberQueuedWriteCount(queue)
    var confirm by remember { mutableStateOf(false) }
    if (confirm) SignOutConfirmDialog(vm, queued, onDismiss = { confirm = false }, onConfirm = { vm.logout() })
    TextButton(onClick = { if (queued.needsSignOutConfirm) confirm = true else vm.logout() }) { Text("Sign out") }
}

/** Blank is fine; otherwise a whole year from 120 years ago (the server's limit for a living person) to
 *  [thisYear]. Twins: web lib/lifeDates.ts `birthYearProblem`, iOS Screens/Onboarding.swift. */
internal fun birthYearOk(text: String, thisYear: Int): Boolean = text.isBlank() || text.toIntOrNull() in thisYear - 120..thisYear

@Composable
private fun AboutYouPage(vm: MainViewModel, session: Session, self: MemberDto?, onBack: (() -> Unit)?, onDone: () -> Unit) {
    val scope = rememberCoroutineScope()
    // Null until typed or picked: what is on record shows until then.
    var typedYear by rememberSaveable { mutableStateOf<String?>(null) }
    var pickedSex by rememberSaveable { mutableStateOf<String?>(null) }
    var saving by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    val year = typedYear ?: self?.birth_year?.toString().orEmpty()
    val sex = pickedSex ?: self?.sex.orEmpty()
    val yearOk = birthYearOk(year, todayDate().year)
    SetupPage(
        2, "About you", "Normal ranges and reminders depend on your age and sex.", onBack, error,
        actions = {
            AuthButton(if (saving) "Saving…" else "Continue", enabled = self != null && yearOk && !saving) {
                val member = self ?: return@AuthButton
                val changed = year != member.birth_year?.toString().orEmpty() || sex != member.sex.orEmpty()
                if (!changed) { onDone(); return@AuthButton }
                saving = true; error = null
                scope.launch {
                    // A cleared year is sent as null: left out, the server would keep the old one.
                    val body = JsonObject().apply { addProperty("birth_year", year.toIntOrNull()); addProperty("sex", sex.ifBlank { null }) }
                        .toString().toRequestBody("application/json; charset=utf-8".toMediaType())
                    if (saved { vm.repo.api.updateMemberProfile(session.activeFamilyId, member.id, body) }) { MembersRefresh.bump(); onDone() }
                    else error = "Couldn't save. Try again, or skip this for now."
                    saving = false
                }
            }
            TextButton(onClick = onDone, enabled = !saving) { Text("Skip") }
        },
    ) {
        // A full date of birth on record already says the year.
        if (self?.birth_date == null) DossierTextField(
            year, "Birth year", { typed -> typedYear = typed.filter(Char::isDigit).take(4); error = null },
            enabled = !saving, isError = year.length == 4 && !yearOk, keyboardType = KeyboardType.Number,
        )
        Text("Sex", style = MaterialTheme.typography.labelMedium)
        ChipRow(listOf("female" to "Female", "male" to "Male", "intersex" to "Intersex", "unknown" to "Unknown"), sex, enabled = !saving) {
            pickedSex = it; error = null
        }
    }
}

private val GOAL_ICONS = mapOf(
    "condition" to Icons.Outlined.FavoriteBorder,
    "family" to Icons.Outlined.Group,
    "documents" to Icons.Outlined.Description,
    "everyday" to Icons.Outlined.MonitorHeart,
)

@Composable
private fun GoalsPage(vm: MainViewModel, session: Session, onBack: (() -> Unit)?) {
    val scope = rememberCoroutineScope()
    val offered = availableGoals(soloMembers(session.usage))
    var picked by rememberSaveable { mutableStateOf(normalizeGoals(session.me.goals.orEmpty())) }
    var saving by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    SetupPage(
        3, "What brings you here?", "Pick any that fit, or none.", onBack, error,
        actions = {
            AuthButton(if (saving) "Saving…" else "Open DossierMD", enabled = !saving) {
                saving = true; error = null
                scope.launch {
                    val patch = ProfileUpdate(goals = picked, onboarding = mapOf("welcome" to "done"))
                    if (saved { vm.saveSettingsProfile(patch, picked) { normalizeGoals(it.goals.orEmpty()) } }) WelcomeWizard.close()
                    else error = "Couldn't save your choices."
                    saving = false
                }
            }
            if (error != null) TextButton(onClick = WelcomeWizard::close) { Text("Open without saving") }
        },
    ) {
        offered.forEach { id ->
            val copy = GOAL_COPY.getValue(id)
            val on = id in picked
            AnswerCard(GOAL_ICONS.getValue(id), copy.title, copy.blurb, on,
                Modifier.toggleable(on, enabled = !saving, role = Role.Checkbox) { now ->
                    picked = GOAL_IDS.filter { if (it == id) now else it in picked }
                    error = null
                })
        }
    }
}

/** Whether [write] went through. Leaving the page stops it, which is not a failure to report. */
private suspend fun saved(write: suspend () -> Unit): Boolean = try {
    write()
    true
} catch (timeout: kotlinx.coroutines.TimeoutCancellationException) {
    false
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (_: Exception) {
    false
}
