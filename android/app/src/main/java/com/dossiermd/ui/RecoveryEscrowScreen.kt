package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.ApiEnv
import com.dossiermd.security.RecoveryCheck
import com.dossiermd.security.RecoveryDeviceKeyException
import com.dossiermd.security.RecoveryEscrowDevice
import com.dossiermd.security.RecoveryNotWaitingException
import com.dossiermd.security.RecoveryRequest
import com.dossiermd.security.RecoveryStartUnconfirmed
import com.dossiermd.security.RecoveryStorageUnavailable
import com.dossiermd.security.ResetBundleMismatchException
import com.dossiermd.security.VaultCustody
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.WriteError
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/*
 * The 72-hour recovery screens (rules and copy: `ui/RecoveryEscrow.kt`; the device record:
 * `security/RecoveryEscrowDevice.kt`).
 * TWIN: web `pages/RecoveryEscrowPage.tsx` + `components/RecoveryWaitingNotice.tsx` + the
 * `recovery.start` block of `components/OpaqueResetFlow.tsx` ↔ iOS `Screens/RecoveryEscrowScreen.swift`.
 * Test tags match the web test ids: `recovery.start`, `recovery.none`, `recovery.waiting`,
 * `recovery.ready`, `recovery.closed`, `recovery.signin`.
 *
 * Android has no in-app password reset (a reset link opens on the web), so the start section
 * takes the opened link pasted here; it is offered by the server's `recovery_escrow_enabled`
 * alone, because the per-family answer only comes with a reset ceremony (tracked as an issue).
 */

/** How often the waiting screen re-reads the clock (the label counts minutes at its finest). */
private const val RECOVERY_TICK_MS = 30_000L

/** The web's "I don't have my recovery phrase" toggle and its explanation (web `OpaqueResetFlow.tsx`). */
internal const val RESET_NO_PHRASE_TITLE = "I don't have my recovery phrase"
internal const val RESET_NO_PHRASE_BODY =
    "Without the phrase, the only way back into records that nobody else can open is the 72-hour recovery. Nothing has been changed: your current password and your records are as they were."
internal const val RESET_NEW_LINK = "Request a new reset link"
internal const val RECOVERY_RESET_LINK_LABEL = "Reset link from the email"
internal const val RECOVERY_RESET_LINK_INVALID = "Paste the whole reset link from the email."
internal const val RECOVERY_PASSWORD_NOT_SENT = "Your new password is used on this device only. It is not sent to us."
internal const val RECOVERY_DONE_TITLE = "Password changed"
internal const val RECOVERY_DONE_BODY = "Your password has been changed. Sign in with your new password."
/** Web `passwordResetError(err, true)`: the finish's answer was lost. */
internal const val RECOVERY_OUTCOME_UNKNOWN =
    "We couldn't confirm the change. Try signing in with your new password. If that doesn't work, try recovering again."
internal const val RECOVERY_NO_ANSWER = "DossierMD didn't answer. Nothing was changed. Try again."

/** The reset token in a pasted reset link: the fragment's `token=` (a mailed capability link),
 *  else the query's `token=` (the older link form), else a bare token. Null when nothing fits. */
internal fun resetTokenFromLink(text: String): String? {
    val raw = text.trim()
    if (raw.isEmpty() || raw.any { it.isWhitespace() }) return null
    fun param(part: String?): String? = part?.split('&')?.firstNotNullOfOrNull { pair ->
        if (pair.startsWith("token=")) runCatching { java.net.URLDecoder.decode(pair.removePrefix("token=").replace("+", "%2B"), "UTF-8") }.getOrNull() else null
    }
    val token = if (raw.contains("://")) {
        val uri = runCatching { java.net.URI(raw) }.getOrNull() ?: return null
        param(uri.rawFragment) ?: param(uri.rawQuery)
    } else if (raw.any { it == '/' || it == '#' || it == '?' || it == '&' || it == '=' }) {
        null
    } else raw
    return token?.takeIf { it.isNotEmpty() && it.none { c -> c.isWhitespace() || c.isISOControl() } }
}

/** The web help article for the recovery, on the selected environment's own origin. */
internal fun recoveryHelpUrl(env: ApiEnv): String {
    val base = java.net.URI(env.baseUrl)
    require(base.scheme == "https" || (com.dossiermd.BuildConfig.DEBUG && base.scheme == "http"))
    return java.net.URI(base.scheme, null, base.host, base.port, "/help/recovery-and-access", null, null).toASCIIString()
}

/** The words for a failed recovery call: the refusal table first, then this device's own
 *  refusals, then DossierMD's own message, else [fallback]. Never a transport's wording. */
internal fun recoveryEscrowErrorMessage(error: Throwable, fallback: String): String {
    com.dossiermd.security.recoveryEscrowRefusalOf(error)?.let { return it.first.message }
    return when (error) {
        // The released key failed the family's check: no phrase was typed, so not the phrase's copy.
        is ResetBundleMismatchException -> RecoveryEscrowCopy.error_key_mismatch
        is RecoveryStorageUnavailable, is RecoveryDeviceKeyException, is RecoveryNotWaitingException,
        is RecoveryStartUnconfirmed, is VaultCustody.ServerKeyPinMismatchException,
        is VaultCustody.ServerKeyUnverifiedException -> error.message ?: fallback
        is retrofit2.HttpException -> authDetail(error) ?: fallback
        else -> fallback
    }
}

private fun RecoveryRequest.releaseLabel(): String = fmtDateTime(java.time.Instant.ofEpochSecond(releaseAt).toString())

/** "A 72-hour recovery is waiting on this device." and the way back to it, on the sign-in screen.
 *  Shows only while this device holds a request. */
@Composable
internal fun RecoveryWaitingNotice(device: RecoveryEscrowDevice, revision: Int, onContinue: () -> Unit) {
    val waiting = remember(device, revision) { device.load() != null }
    if (!waiting) return
    Column(
        Modifier.fillMaxWidth().testTag("recovery.signin"),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Text(
            RecoveryEscrowCopy.signin_waiting,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        TextButton(onClick = onContinue) { Text(RecoveryEscrowCopy.signin_continue) }
    }
}

/**
 * Start a 72-hour recovery from an opened reset link (web: the `recovery.start` block inside the
 * reset form). The reset link is spent by a successful start; a refused start leaves it usable.
 */
@Composable
internal fun RecoveryStartSection(
    vm: MainViewModel,
    device: RecoveryEscrowDevice,
    initialEmail: String,
    onStarted: () -> Unit,
    onRequestNewLink: () -> Unit,
) {
    val retries = vm.authRetries
    val retryNow = authRetryNow()
    val scope = rememberCoroutineScope()
    val uriHandler = LocalUriHandler.current
    var email by remember { mutableStateOf(initialEmail) }
    var link by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var newLink by remember { mutableStateOf(false) }
    // Unknown until read: offered unless the server says it doesn't run the recovery (web
    // `escrowServer !== false`).
    var serverEnabled by remember { mutableStateOf<Boolean?>(null) }
    LaunchedEffect(vm.apiEnv) {
        serverEnabled = try {
            vm.repo.rawApi.vaultEpoch().recovery_escrow_enabled
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            null
        }
    }
    Column(verticalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite }) {
        MutedText(RESET_NO_PHRASE_BODY)
        if (serverEnabled != false) {
            Column(Modifier.fillMaxWidth().testTag("recovery.start"), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(RecoveryEscrowCopy.start_title, style = MaterialTheme.typography.titleSmall)
                MutedText(RecoveryEscrowCopy.entry_body)
                RecoveryEscrowCopy.start_points.forEach { point -> MutedText("• $point") }
                DossierTextField(email, label = "Email", onChange = { email = it; error = null }, enabled = !busy, keyboardType = KeyboardType.Email)
                DossierTextField(link, label = RECOVERY_RESET_LINK_LABEL, onChange = { link = it; error = null; newLink = false }, enabled = !busy, keyboardType = KeyboardType.Uri)
                WriteError(retries.message("recovery-escrow", retryNow) ?: error)
                if (newLink) TextButton(onClick = { link = ""; newLink = false; error = null; onRequestNewLink() }) {
                    Text(RESET_NEW_LINK)
                }
                OutlinedButton(
                    enabled = !busy && email.isNotBlank() && link.isNotBlank() && retries.canRetry("recovery-escrow", retryNow),
                    onClick = {
                        if (!retries.canRetry("recovery-escrow")) return@OutlinedButton
                        val token = resetTokenFromLink(link)
                        if (token == null) {
                            error = RECOVERY_RESET_LINK_INVALID
                            return@OutlinedButton
                        }
                        busy = true
                        error = null
                        newLink = false
                        scope.launch {
                            try {
                                withContext(Dispatchers.Default) { device.start(vm.repo.rawApi, email, token) }
                                retries.clear("recovery-escrow")
                                link = ""
                                onStarted()
                            } catch (e: CancellationException) {
                                throw e
                            } catch (e: RecoveryStartUnconfirmed) {
                                // The server may have opened a hold: say so, keep the device key,
                                // and offer a new link (the retry reuses the same key).
                                e.cause?.let { retries.record("recovery-escrow", it) }
                                newLink = true
                                error = recoveryEscrowErrorMessage(e, RECOVERY_NO_ANSWER)
                            } catch (e: Exception) {
                                if (!retries.record("recovery-escrow", e)) {
                                    val refusal = com.dossiermd.security.recoveryEscrowRefusalOf(e)?.first
                                    newLink = refusal?.outcome == RecoveryEscrowOutcome.NEW_LINK
                                    error = recoveryEscrowErrorMessage(e, RECOVERY_NO_ANSWER)
                                }
                            } finally {
                                busy = false
                            }
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(if (busy) "Starting…" else retries.label("recovery-escrow", RecoveryEscrowCopy.start_button, retryNow)) }
            }
        } else {
            MutedText(RecoveryEscrowCopy.start_unavailable)
        }
        TextButton(onClick = { runCatching { uriHandler.openUri(recoveryHelpUrl(vm.apiEnv)) } }) { Text(RecoveryEscrowCopy.help_link) }
    }
}

private sealed interface RecoveryView {
    data object None : RecoveryView
    data object Closed : RecoveryView
    data object Done : RecoveryView
    data class Request(val request: RecoveryRequest) : RecoveryView
}

/**
 * The 72-hour recovery on the device that started it: waiting until the release time, then a new
 * password to finish. It never shows a request it does not hold, and only the server decides that
 * the wait is over (a release before it answers 425 and the screen keeps waiting).
 */
@Composable
internal fun RecoveryEscrowScreen(
    vm: MainViewModel,
    device: RecoveryEscrowDevice = RecoveryEscrowDevice.of(LocalContext.current),
    onBack: () -> Unit,
) {
    val retries = vm.authRetries
    val retryNow = authRetryNow()
    val scope = rememberCoroutineScope()
    val uriHandler = LocalUriHandler.current
    var view by remember(device) { mutableStateOf<RecoveryView>(device.load()?.let { RecoveryView.Request(it) } ?: RecoveryView.None) }
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    var password by remember { mutableStateOf("") }
    var passwordError by remember { mutableStateOf<String?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    var forgetOpen by remember { mutableStateOf(false) }
    // A start whose answer never came back left its device key here: say so on the empty screen.
    val unconfirmed = remember(device, view) { view == RecoveryView.None && device.hasUnconfirmedStart() }
    val request = (view as? RecoveryView.Request)?.request
    val waiting = request != null && recoveryEscrowPhase(request.releaseAt, now) == RecoveryEscrowPhase.WAITING
    LaunchedEffect(waiting) {
        while (waiting) {
            delay(RECOVERY_TICK_MS)
            now = System.currentTimeMillis()
        }
    }
    fun setReleaseAt(releaseAt: Long) {
        now = System.currentTimeMillis()
        (view as? RecoveryView.Request)?.let { view = RecoveryView.Request(it.request.copy(releaseAt = releaseAt)) }
    }
    fun check() {
        val current = (view as? RecoveryView.Request)?.request ?: return
        if (busy || !retries.canRetry("recovery-check")) return
        busy = true
        error = null
        scope.launch {
            try {
                when (val answer = device.check(vm.repo.rawApi, current)) {
                    RecoveryCheck.Closed -> view = RecoveryView.Closed
                    is RecoveryCheck.Waiting -> setReleaseAt(answer.releaseAt)
                    // Released early (this device's clock was behind): the release time has passed.
                    RecoveryCheck.Ready -> setReleaseAt(System.currentTimeMillis() / 1000)
                }
                retries.clear("recovery-check")
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (!retries.record("recovery-check", e)) error = recoveryEscrowErrorMessage(e, RECOVERY_NO_ANSWER)
            } finally {
                busy = false
            }
        }
    }
    fun finish() {
        if (busy || !retries.canRetry("recovery-finish")) return
        if (password.length < 12 || password.length > 256) {
            passwordError = AuthMessages.PASSWORD_LENGTH_MESSAGE
            return
        }
        busy = true
        error = null
        passwordError = null
        val newPassword = password
        scope.launch {
            try {
                withContext(Dispatchers.Default) {
                    device.finish(vm.repo.rawApi, newPassword, verifyServer = {
                        when (val pin = vm.repo.checkServerPin()) {
                            is VaultCustody.ServerPinCheckResult.Verified -> Unit
                            is VaultCustody.ServerPinCheckResult.Mismatch -> throw VaultCustody.ServerKeyPinMismatchException()
                            is VaultCustody.ServerPinCheckResult.ConfirmationRequired -> {
                                // Ask first; the finish runs again only once the keys are confirmed.
                                withContext(Dispatchers.Main) { vm.promptServerPin(pin) { finish() } }
                                throw ServerPinPromptPending()
                            }
                        }
                    })
                }
                retries.clear("recovery-finish")
                password = ""
                // Every session of the account ended; this device holds none (it is signed out).
                view = RecoveryView.Done
            } catch (e: CancellationException) {
                throw e
            } catch (_: ServerPinPromptPending) {
                // The prompt is showing; nothing was sent.
            } catch (e: Exception) {
                if (retries.record("recovery-finish", e)) return@launch
                val refusal = com.dossiermd.security.recoveryEscrowRefusalOf(e)
                when (refusal?.first?.outcome) {
                    RecoveryEscrowOutcome.CLOSED -> { password = ""; view = RecoveryView.Closed; return@launch }
                    RecoveryEscrowOutcome.WAIT -> pendingReleaseAt(refusal!!.second)?.let { setReleaseAt(it) }
                    else -> Unit
                }
                if (e is RecoveryNotWaitingException) { password = ""; view = RecoveryView.None; return@launch }
                val unknown = refusal == null && (e is java.io.IOException || (e is retrofit2.HttpException && e.code() >= 500))
                error = recoveryEscrowErrorMessage(e, if (unknown) RECOVERY_OUTCOME_UNKNOWN else RECOVERY_NO_ANSWER)
            } finally {
                busy = false
            }
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background)
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        when (val v = view) {
            RecoveryView.Done -> {
                Text(RECOVERY_DONE_TITLE, style = MaterialTheme.typography.headlineSmall)
                MutedText(RECOVERY_DONE_BODY)
                Button(onClick = onBack, modifier = Modifier.fillMaxWidth()) { Text("Sign in") }
            }
            RecoveryView.None, RecoveryView.Closed -> {
                val none = v == RecoveryView.None
                Text(if (none) RecoveryEscrowCopy.none_title else RecoveryEscrowCopy.closed_title, style = MaterialTheme.typography.headlineSmall)
                Column(Modifier.fillMaxWidth().testTag(if (none) "recovery.none" else "recovery.closed"), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    MutedText(if (none) RecoveryEscrowCopy.none_body else RecoveryEscrowCopy.closed_body)
                    if (none && unconfirmed) Box(Modifier.testTag("recovery.unconfirmed")) { MutedText(RecoveryEscrowCopy.start_unconfirmed) }
                    TextButton(onClick = onBack) { Text(RESET_NEW_LINK) }
                    TextButton(onClick = { runCatching { uriHandler.openUri(recoveryHelpUrl(vm.apiEnv)) } }) { Text(RecoveryEscrowCopy.help_link) }
                }
            }
            is RecoveryView.Request -> {
                val release = v.request.releaseLabel()
                if (waiting) {
                    Text(RecoveryEscrowCopy.waiting_title, style = MaterialTheme.typography.headlineSmall)
                    MutedText(withRelease(RecoveryEscrowCopy.waiting_body, release))
                    SectionCard {
                        Column(Modifier.fillMaxWidth().testTag("recovery.waiting"), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            Text(
                                timeRemainingLabel(remainingSeconds(v.request.releaseAt, now)),
                                style = MaterialTheme.typography.titleMedium,
                                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                            )
                            MutedText(RecoveryEscrowCopy.waiting_keep_browser)
                            MutedText(RecoveryEscrowCopy.waiting_cancel_note)
                            WriteError(retries.message("recovery-check", retryNow) ?: error)
                            OutlinedButton(
                                enabled = !busy && retries.canRetry("recovery-check", retryNow),
                                onClick = ::check,
                                modifier = Modifier.fillMaxWidth(),
                            ) { Text(retries.label("recovery-check", RecoveryEscrowCopy.check_button, retryNow)) }
                            TextButton(enabled = !busy, onClick = { forgetOpen = true }) { Text(RecoveryEscrowCopy.forget_button) }
                        }
                    }
                } else {
                    Text(RecoveryEscrowCopy.ready_title, style = MaterialTheme.typography.headlineSmall)
                    MutedText(RecoveryEscrowCopy.ready_body)
                    SectionCard {
                        Column(Modifier.fillMaxWidth().testTag("recovery.ready"), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            DossierTextField(
                                password,
                                label = "New password",
                                onChange = { password = it; passwordError = null },
                                enabled = !busy,
                                password = true,
                                keyboardType = KeyboardType.Password,
                            )
                            WriteError(passwordError)
                            MutedText(RECOVERY_PASSWORD_NOT_SENT)
                            MutedText(RecoveryEscrowCopy.ready_effect)
                            MutedText(RecoveryEscrowCopy.ready_retry_note)
                            WriteError(retries.message("recovery-finish", retryNow) ?: error)
                            Button(
                                enabled = !busy && retries.canRetry("recovery-finish", retryNow),
                                onClick = ::finish,
                                modifier = Modifier.fillMaxWidth(),
                            ) { Text(if (busy) "Finishing…" else retries.label("recovery-finish", RecoveryEscrowCopy.finish_button, retryNow)) }
                            TextButton(enabled = !busy, onClick = { forgetOpen = true }) { Text(RecoveryEscrowCopy.forget_button) }
                        }
                    }
                }
            }
        }
        if (view != RecoveryView.Done) TextButton(onClick = onBack, modifier = Modifier.fillMaxWidth()) { Text("Back to sign in") }
    }
    if (forgetOpen) ConfirmDialog(
        title = RecoveryEscrowCopy.forget_button,
        body = RecoveryEscrowCopy.forget_confirm,
        confirmLabel = RecoveryEscrowCopy.forget_confirm_button,
        destructive = true,
        onConfirm = {
            device.forget()
            forgetOpen = false
            password = ""
            error = null
            view = RecoveryView.None
        },
        onDismiss = { forgetOpen = false },
    )
}

/** The server's keys need the person's confirmation first; the prompt resumes the finish. */
private class ServerPinPromptPending : Exception()
