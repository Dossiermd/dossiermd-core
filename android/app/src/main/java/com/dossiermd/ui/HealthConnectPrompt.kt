package com.dossiermd.ui

import android.content.Intent
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Favorite
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.health.connect.client.PermissionController
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import com.dossiermd.data.Session
import com.dossiermd.health.HealthConnectAccess
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.launch

/** Byte-identical with web `ONBOARDING_KEYS`: "skipped" once a person says "Not now". */
const val HEALTH_PROMPT_ONBOARDING_KEY = "health_prompt"
const val HEALTH_PROMPT_TITLE = "Bring in your health data"
const val HEALTH_PROMPT_BODY = "Fill your record with the steps, sleep, heart rate and weight your phone and watch already keep, " +
    "up to a year back. You choose what to share through Health Connect."
internal const val HEALTH_CONNECT_NOTHING_SHARED =
    "Nothing is shared with DossierMD yet. Open Health Connect, choose DossierMD under App permissions, and allow what you want to bring in."

/** Whether this person can sync this phone into their own record and has not turned the prompt down. */
internal fun wantsHealthPrompt(session: Session): Boolean =
    !session.me.is_demo && canEdit(session) && session.selfMemberId != null &&
        session.flag("integration_health_connect") && session.onboarding[HEALTH_PROMPT_ONBOARDING_KEY] == null

/**
 * Asks for Health Connect access, then syncs what was allowed. The one way in, for Today's prompt and for the
 * Health Connect and Samsung Health cards. [onAnswer] says whether anything is shared.
 */
@Composable
internal fun rememberHealthConnectStart(
    vm: MainViewModel,
    session: Session,
    opener: ExternalActivityAction,
    owner: IntegrationsUiOwner? = null,
    onAuthorizationError: (Throwable) -> Unit = {},
    onAnswer: (shared: Boolean) -> Unit = {},
): HealthConnectStart {
    var nothingShared by rememberSaveable { mutableStateOf(false) }
    val launcher = rememberLauncherForActivityResult(PermissionController.createRequestPermissionResultContract(), afterUnlock { granted ->
        vm.syncHealthIfShared(session, owner, onAuthorizationError, granted) { nothingShared = !it; onAnswer(it) }
    })
    // Allowed in Health Connect itself after a first "no": the person asked for this sync, so it does not wait for
    // the automatic one, which the background settings can turn off.
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) {
        if (nothingShared) vm.syncHealthIfShared(session, owner, onAuthorizationError, emptySet()) {
            if (it) { nothingShared = false; onAnswer(true) }
        }
    }
    // The access check takes a moment. A screen left meanwhile has no launcher, and using it then ends the app.
    // This scope ends with the screen.
    val scope = rememberCoroutineScope()
    val ask: () -> Unit = {
        scope.launch {
            HiddenShell.awaitShown()
            opener.launch { launcher.launch(vm.repo.health.permissions) }
        }
    }
    return HealthConnectStart(nothingShared, ask) {
        vm.startSync(session, owner, onAuthorizationError) {
            ask()
        }
    }
}

/** [start] asks, if something is not allowed yet, and syncs. [ask] always asks. [nothingShared] is true after an answer that allowed no reading, until one is allowed. */
internal class HealthConnectStart(val nothingShared: Boolean, val ask: () -> Unit, val start: () -> Unit)

/** Opens the store page of Health Connect, which phones before Android 14 install as an app. */
internal fun healthConnectStoreIntent() =
    Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=com.google.android.apps.healthdata"))

/**
 * Today's invitation to connect Health Connect, until this phone shares something or the person says "Not now".
 * It then stays to say what the first sync brought in, or why it failed. [offline] hides only the invitation.
 */
@Composable
internal fun HealthConnectPrompt(
    vm: MainViewModel,
    session: Session,
    offline: Boolean,
    accessReader: suspend () -> HealthConnectAccess,
    onOpenDetails: () -> Unit,
) {
    key(session.me.id, session.activeFamilyId, session.selfMemberId) { HealthConnectPromptContent(vm, session, offline, accessReader, onOpenDetails) }
}

@Composable
private fun HealthConnectPromptContent(
    vm: MainViewModel,
    session: Session,
    offline: Boolean,
    accessReader: suspend () -> HealthConnectAccess,
    onOpenDetails: () -> Unit,
) {
    // Null until Health Connect has answered: then whether anything was shared.
    var answer by rememberSaveable { mutableStateOf<Boolean?>(null) }
    // Best-effort like every onboarding mark: "Not now" holds on screen even if the save failed.
    var closed by rememberSaveable { mutableStateOf(false) }
    if (closed || (answer == null && !wantsHealthPrompt(session))) return

    val context = LocalContext.current
    val opener = remember { ExternalActivityAction("Health Connect") }
    val connect = rememberHealthConnectStart(vm, session, opener) { answer = it }
    var refresh by remember { mutableStateOf(0) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { refresh++ }
    val access = load(listOf(refresh, vm.syncing)) { accessReader() }.value?.getOrNull()
    val sharing = access?.types.orEmpty().any { it.second }
    val connected = answer == true
    // A phone that cannot run Health Connect, one that is connected already, and one not checked yet show nothing.
    if (answer == null && (offline || access == null || sharing || !(access.available || access.needsUpdate))) return

    val notNow = { closed = true; vm.markOnboarding(HEALTH_PROMPT_ONBOARDING_KEY, "skipped") }
    HealthPromptCard(
        title = if (connected && !vm.syncing) "Health Connect is connected" else HEALTH_PROMPT_TITLE,
        text = when {
            connected && vm.syncing -> "Bringing in your readings. The first time can take a few minutes. You can keep using the app."
            connected -> vm.syncMessage ?: "New readings come in on their own."
            answer == false -> HEALTH_CONNECT_NOTHING_SHARED
            else -> HEALTH_PROMPT_BODY
        },
        busy = connected && vm.syncing,
        error = opener.error,
    ) {
        when {
            connected -> {
                Button(onClick = onOpenDetails) { Text("See details") }
                TextButton(onClick = { closed = true }) { Text("Done") }
            }
            answer == false -> {
                Button(onClick = { opener.launch { context.startActivity(Intent(vm.repo.health.settingsAction)) } }) { Text("Open Health Connect") }
                TextButton(onClick = notNow) { Text("Not now") }
            }
            else -> {
                if (access?.available == true) Button(onClick = connect.start, enabled = !vm.syncing) { Text("Set up Health Connect") }
                else Button(onClick = { opener.launch { context.startActivity(healthConnectStoreIntent()) } }) { Text("Get Health Connect") }
                TextButton(onClick = notNow) { Text("Not now") }
            }
        }
    }
}

@Composable
private fun HealthPromptCard(title: String, text: String, busy: Boolean, error: String?, actions: @Composable () -> Unit) {
    Box(Modifier.testTag("health-prompt")) {
        SectionCard(tone = Tone.TEAL) {
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Icon(Icons.Outlined.Favorite, contentDescription = null, Modifier.size(24.dp), tint = MaterialTheme.colorScheme.primary)
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(title, Modifier.semantics { heading() }, style = MaterialTheme.typography.titleMedium)
                    Text(text, Modifier.semantics { liveRegion = LiveRegionMode.Polite }, style = MaterialTheme.typography.bodyMedium)
                }
            }
            WriteError(error)
            if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
            else FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) { actions() }
        }
    }
}
