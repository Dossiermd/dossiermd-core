package com.dossiermd.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewModelScope
import com.dossiermd.data.ApiEnv
import com.dossiermd.data.ResetFamilyOut
import com.dossiermd.security.OpaqueResetCeremony
import com.dossiermd.security.RecoveryEscrowDevice
import com.dossiermd.security.ResetBundleMismatchException
import com.dossiermd.security.VaultCustody
import com.dossiermd.security.recoverFamilyBundleFromPhrase
import com.dossiermd.security.startOpaqueReset
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.WriteError
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/*
 * Choose a new password from an opened reset link.
 * TWIN: web `pages/ResetPasswordPage.tsx` + `components/OpaqueResetFlow.tsx` +
 * `components/PasswordResetOutcome.tsx` ↔ iOS `Screens/ResetPasswordScreen.swift` (same names and words).
 */

internal const val RESET_TITLE = "Choose a new password"
internal const val RESET_SUBTITLE = "Enter your email and a new password. You'll need your recovery phrase to keep access to your records."
internal const val RESET_PHRASE_HINT = "The 24 words you saved when this family's records were set up, separated by spaces."
internal const val RESET_SOLE_HOLDER_NOTE =
    "You are the only person who can open this family's records, so resetting your password needs your recovery phrase."
internal const val RESET_OPTIONAL_PHRASE_NOTE =
    "Without your recovery phrase you can still reset your password. You will then wait for another owner to share access to this family's records."
internal const val RESET_MEMBER_NOTE =
    "After the reset, a family owner shares access to the records with you again. Until they do, you can sign in but the records stay closed."
internal const val RESET_HELD_NOTE =
    "Your new password does not take effect straight away. We email you, and it starts working after a waiting period, unless you cancel it."
internal const val RESET_HELD_TITLE = "Your password hasn't changed yet"
internal const val RESET_HELD_CANCEL = "We've emailed you about this. If you didn't ask for it, use the link in that email to cancel it."
internal const val RESET_OUTCOME_UNKNOWN =
    "We couldn't confirm the reset. It may already be waiting: check your email for the date it takes effect. Until then your current password works. If no email arrives, request a new link."
/** A login from before the app's kind of password: only the web page can reset it. */
internal const val RESET_OPEN_IN_BROWSER = "If you've only just asked for this link, open it in your browser instead. This server may need it opened there."
/** The way back to a waiting recovery starts on the sign-in screen, which a signed-in app hides. */
internal const val RESET_RECOVERY_SIGNED_IN =
    "To finish the recovery on this device, sign out, then choose Continue the recovery on the sign-in screen."
/** The sign-in screen's button for a pasted link (phones only: the web opens the link itself). */
internal const val RESET_USE_LINK = "Use this link"

internal fun resetHeldBody(release: String): String =
    "Your new password takes effect on $release. Your current password keeps working until then."
/** A link for the other region: the token is sent to no server until the person moves there. */
internal fun resetOtherServer(region: String, signedIn: Boolean): String =
    if (signedIn) "This reset link is for an account in $region, and you are signed in somewhere else. Sign out first, then open the link again."
    else "This reset link is for an account in $region."
internal fun resetUseRegion(region: String): String = "Continue in $region"

internal fun resetWrongServer(host: String): String =
    "This reset link is for $host. Go back to sign in, choose that server, then paste the link again."

/** An opened reset link and the reset it started. [env] is the official server the link names; null for a pasted link,
 *  which goes to the server chosen on the sign-in screen. In memory only, and held outside the
 *  screen, so turning the phone neither loses a finished reset nor starts it twice. */
internal class ResetLink(val token: String, val env: ApiEnv?) {
    val retries = AuthRetryState()
    val phrases = mutableStateMapOf<String, String>()
    var email by mutableStateOf("")
    var password by mutableStateOf("")
    var passwordError by mutableStateOf<String?>(null)
    var ceremony by mutableStateOf<OpaqueResetCeremony?>(null)
    var noPhrase by mutableStateOf(false)
    var busy by mutableStateOf(false)
    var error by mutableStateOf<String?>(null)
    var openInBrowser by mutableStateOf(false)
    var done by mutableStateOf<ResetDone?>(null)
    var recovering by mutableStateOf(false)
    /** Why starting the 72-hour recovery with this link failed, and whether it needs a new link. */
    var recoveryError by mutableStateOf<String?>(null)
    var recoveryNewLink by mutableStateOf(false)

    /** Under way, and not over: a newer link must not replace it. */
    val started: Boolean get() = busy || ceremony != null

    /** Wipe the keys built for this reset and what was typed. */
    fun wipe() {
        ceremony?.discard()
        ceremony = null
        password = ""
        phrases.clear()
        recoveryError = null
        recoveryNewLink = false
    }

    override fun toString() = "ResetLink(redacted)"
}

/** The reset link being used, held for the process and never saved. TWIN: iOS `PendingReset`. */
internal object PendingReset {
    var link by mutableStateOf<ResetLink?>(null)
        private set

    /** Another opened link replaces this one only while no reset is under way. */
    fun open(next: ResetLink) {
        if (link?.started == true) return
        link?.wipe()
        link = next
    }

    fun close() {
        link?.wipe()
        link = null
    }
}

private val RESET_LINK_TOKEN = Regex("[A-Za-z0-9._~-]{1,2048}")

/** The reset link in an address the system handed us, or null. Checked here again, whatever the
 *  manifest matched: an official server over https, exactly `/reset#token=…` and nothing else.
 *  TWIN: iOS `resetLinkFromUrl`, on the vectors in tests/fixtures/reset_links_v1.json. */
internal fun resetLinkFromUrl(url: String?): ResetLink? {
    val uri = runCatching { java.net.URI(url ?: return null) }.getOrNull() ?: return null
    if (uri.scheme != "https" || uri.rawPath != "/reset" || uri.rawQuery != null) return null
    // The whole authority, so a user name or a port never passes for the host.
    val env = ApiEnv.REGIONS.firstOrNull { java.net.URI(it.baseUrl).host == uri.rawAuthority } ?: return null
    val fragment = uri.rawFragment ?: return null
    if (!fragment.startsWith("token=")) return null
    val token = fragment.removePrefix("token=")
    return if (RESET_LINK_TOKEN.matches(token)) ResetLink(token, env) else null
}

/** The host of an address, with its port unless that is https's own. */
private fun serverOf(url: String): String? {
    val uri = runCatching { java.net.URI(url) }.getOrNull() ?: return null
    val host = uri.host?.lowercase(java.util.Locale.ROOT) ?: return null
    return if (uri.port == -1 || uri.port == 443) host else "$host:${uri.port}"
}

/** A link pasted on the sign-in screen: ready to open, or why not. TWIN: iOS `pastedResetLink`. */
internal sealed interface PastedResetLink {
    class Ready(val link: ResetLink) : PastedResetLink
    class Refused(val message: String) : PastedResetLink
}

/** An official link keeps its region; any other link must name the chosen server ([serverUrl]),
 *  because its token goes there. A bare token names no server and goes to the chosen one. */
internal fun pastedResetLink(text: String, serverUrl: String): PastedResetLink {
    val raw = text.trim()
    resetLinkFromUrl(raw)?.let { return PastedResetLink.Ready(it) }
    val token = resetTokenFromLink(raw) ?: return PastedResetLink.Refused(RECOVERY_RESET_LINK_INVALID)
    if (raw.contains("://")) {
        val named = serverOf(raw) ?: return PastedResetLink.Refused(RECOVERY_RESET_LINK_INVALID)
        if (named != serverOf(serverUrl)) return PastedResetLink.Refused(resetWrongServer(named))
    }
    return PastedResetLink.Ready(ResetLink(token, env = null))
}

/** The sentence for a refused step: DossierMD's own words, this device's, else [unknown]. */
private fun resetErrorMessage(e: Throwable, unknown: String): String = when (e) {
    is ResetBundleMismatchException, is VaultCustody.ServerKeyPinMismatchException,
    is VaultCustody.ServerKeyUnverifiedException -> e.message ?: unknown
    is retrofit2.HttpException -> if (outcomeUnknown(e)) unknown else authDetail(e) ?: unknown
    else -> unknown
}

private fun resetRefusalCode(e: Throwable): String? =
    (e as? retrofit2.HttpException)?.let { com.dossiermd.data.peekErrorDetail(it) }
        ?.takeIf { it.isJsonObject }?.asJsonObject?.get("code")
        ?.takeIf { it.isJsonPrimitive }?.asString

/** A finished reset: when the new password takes effect, or null when it already has. */
internal class ResetDone(val heldUntil: String?)

private fun restartReset(link: ResetLink, message: String?) {
    link.wipe()
    link.noPhrase = false
    link.error = message
}

// Both steps run in the view model's scope: turning the phone must not drop an answer.
private fun beginReset(vm: MainViewModel, link: ResetLink) {
    if (link.busy || !link.retries.canRetry("start")) return
    if (link.password.length < 12 || link.password.length > 256) {
        link.passwordError = AuthMessages.PASSWORD_LENGTH_MESSAGE
        return
    }
    link.busy = true
    link.error = null
    link.openInBrowser = false
    link.passwordError = null
    val email = link.email
    val newPassword = link.password
    vm.viewModelScope.launch {
        try {
            link.ceremony = withContext(Dispatchers.Default) {
                startOpaqueReset(vm.repo.rawApi, email, newPassword, resetToken = link.token,
                    verifyServer = { vm.requireServerPin { beginReset(vm, link) } })
            }
            link.retries.clear("start")
            // The new credential is built; the password is not needed again.
            link.password = ""
        } catch (e: CancellationException) {
            throw e
        } catch (_: ServerPinPromptPending) {
            // The prompt is showing; nothing was sent.
        } catch (e: Exception) {
            if (link.retries.record("start", e)) return@launch
            link.error = resetErrorMessage(e, RECOVERY_NO_ANSWER)
            if (resetRefusalCode(e) == "reset_unavailable") link.openInBrowser = needsBrowserReset(vm)
        } finally {
            link.busy = false
        }
    }
}

/** Whether this server still has logins that only its web page can reset (`tno_mode` compat). */
private suspend fun needsBrowserReset(vm: MainViewModel): Boolean = try {
    vm.repo.rawApi.vaultEpoch().tno_mode == "compat"
} catch (e: CancellationException) {
    throw e
} catch (_: Exception) {
    false
}

private fun finishReset(vm: MainViewModel, link: ResetLink, current: OpaqueResetCeremony) {
    if (link.busy || !link.retries.canRetry("finish")) return
    link.busy = true
    link.error = null
    val typed = link.phrases.toMap()
    vm.viewModelScope.launch {
        val bundles = HashMap<String, ByteArray>()
        try {
            val out = withContext(Dispatchers.Default) {
                for (family in current.families) {
                    val phrase = typed[family.family_id]?.takeIf { it.isNotBlank() } ?: continue
                    bundles[family.family_id] = recoverFamilyBundleFromPhrase(family, phrase)
                }
                current.finish(bundles)
            }
            link.wipe()
            link.done = ResetDone(out.release_at.takeIf { out.held })
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (link.retries.record("finish", e)) return@launch
            val message = resetErrorMessage(e, RESET_OUTCOME_UNKNOWN)
            // A reset that can no longer finish goes back to the first step with the reason.
            if (resetRefusalCode(e) in setOf("stale_credential_version", "reset_unavailable")) restartReset(link, message)
            else link.error = message
        } finally {
            bundles.values.forEach { it.fill(0) }
            link.busy = false
        }
    }
}

/**
 * Two steps: the email and new password start the reset and build a new set of login keys here;
 * then each family's key is recovered with its recovery phrase and wrapped to the new keys. It
 * shows over whatever the app was showing, the app lock included, and uses nothing kept on this
 * device: a reset by link is only staged, so a session here is left exactly as it was.
 */
@Composable
internal fun ResetPasswordScreen(vm: MainViewModel, link: ResetLink, onClose: () -> Unit) = SignInCover { ResetPasswordContent(vm, link, onClose) }

@Composable
private fun ResetPasswordContent(vm: MainViewModel, link: ResetLink, onClose: () -> Unit) {
    val view = LocalView.current
    // Another app drawn over this window must not steer a tap on a password or phrase field.
    DisposableEffect(view) {
        val before = view.filterTouchesWhenObscured
        view.filterTouchesWhenObscured = true
        onDispose { view.filterTouchesWhenObscured = before }
    }
    val signedOut = vm.auth == AuthState.LoggedOut && !vm.locked
    val retries = link.retries
    val retryNow = authRetryNow()

    ServerPinPrompt(vm)
    val backLabel = if (signedOut) "Back to sign in" else "Close"
    if (link.recovering) {
        BackHandler { onClose() }
        RecoveryEscrowScreen(vm, onBack = onClose, backLabel = backLabel, note = if (signedOut) null else RESET_RECOVERY_SIGNED_IN)
        return
    }
    BackHandler { if (!link.busy) onClose() }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(24.dp)
            .testTag("reset.screen"),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        val outcome = link.done
        val current = link.ceremony
        val otherServer = link.env?.takeIf { it != vm.apiEnv }
        when {
            outcome != null -> {
                val held = outcome.heldUntil
                Text(if (held == null) RECOVERY_DONE_TITLE else RESET_HELD_TITLE, style = MaterialTheme.typography.headlineMedium)
                MutedText(if (held == null) RECOVERY_DONE_BODY else resetHeldBody(fmtDateTime(held)))
                if (held != null) MutedText(RESET_HELD_CANCEL)
            }
            // The session may still be opening: decide nothing about servers before it is known.
            otherServer != null && vm.auth == AuthState.Loading && !vm.locked && vm.restoreError == null -> CenteredLoader()
            otherServer != null -> {
                Text(RESET_TITLE, style = MaterialTheme.typography.headlineMedium)
                MutedText(resetOtherServer(otherServer.label, signedIn = !signedOut))
                if (signedOut) Button(onClick = { vm.switchEnvironment(otherServer) }, modifier = Modifier.fillMaxWidth()) {
                    Text(resetUseRegion(otherServer.label))
                }
            }
            current == null -> {
                Text(RESET_TITLE, style = MaterialTheme.typography.headlineMedium)
                MutedText(RESET_SUBTITLE)
                DossierTextField(link.email, label = "Email", onChange = { link.email = it }, enabled = !link.busy, keyboardType = KeyboardType.Email, contentType = androidx.compose.ui.autofill.ContentType.EmailAddress)
                DossierTextField(link.password, label = "New password", onChange = { link.password = it; link.passwordError = null },
                    enabled = !link.busy, isError = link.passwordError != null, password = true, keyboardType = KeyboardType.Password, contentType = androidx.compose.ui.autofill.ContentType.NewPassword)
                WriteError(link.passwordError)
                MutedText(RECOVERY_PASSWORD_NOT_SENT)
                WriteError(retries.message("start", retryNow) ?: link.error)
                if (link.openInBrowser) MutedText(RESET_OPEN_IN_BROWSER)
                Button(
                    enabled = !link.busy && link.email.isNotBlank() && link.password.isNotEmpty() && retries.canRetry("start", retryNow),
                    onClick = { beginReset(vm, link) },
                    modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp),
                    shape = com.dossiermd.ui.theme.ControlShape,
                    colors = authButtonColors(),
                ) { Text(if (link.busy) "Checking…" else retries.label("start", "Continue", retryNow)) }
                // A new link is asked for on the sign-in screen.
                if (link.error != null && signedOut) TextButton(enabled = !link.busy, onClick = onClose) { Text(RESET_NEW_LINK) }
            }
            else -> {
                Text(RESET_TITLE, style = MaterialTheme.typography.headlineMedium)
                ResetPhraseFields(current.families, link.phrases, enabled = !link.busy)
                MutedText(RESET_HELD_NOTE)
                WriteError(retries.message("finish", retryNow) ?: link.error)
                val soleWithoutPhrase = current.families.any { it.sole_key_holder && link.phrases[it.family_id].isNullOrBlank() }
                Button(
                    enabled = !link.busy && !soleWithoutPhrase && retries.canRetry("finish", retryNow),
                    onClick = { finishReset(vm, link, current) },
                    modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp),
                    shape = com.dossiermd.ui.theme.ControlShape,
                    colors = authButtonColors(),
                ) { Text(if (link.busy) "Working…" else retries.label("finish", "Reset my password", retryNow)) }
                if (current.families.any { it.recovery_wrapped != null && (it.sole_key_holder || it.recovery_escrow == true) }) {
                    TextButton(enabled = !link.busy, onClick = { link.noPhrase = !link.noPhrase }) { Text(RESET_NO_PHRASE_TITLE) }
                }
                if (link.noPhrase) RecoveryStartSection(
                    vm,
                    RecoveryEscrowDevice.of(LocalContext.current),
                    link,
                    families = current.families,
                    onStarted = {
                        // The recovery replaces this reset, of which nothing was sent.
                        link.wipe()
                        link.recovering = true
                    },
                    onRequestNewLink = if (signedOut) onClose else null,
                )
                TextButton(enabled = !link.busy, onClick = { restartReset(link, null) }) { Text("Start again") }
            }
        }
        TextButton(enabled = !link.busy, onClick = onClose, modifier = Modifier.fillMaxWidth()) { Text(backLabel) }
    }
}

/** One recovery phrase for each family whose records this login can bring back. */
@Composable
private fun ResetPhraseFields(families: List<ResetFamilyOut>, phrases: MutableMap<String, String>, enabled: Boolean) {
    val owned = families.filter { it.recovery_wrapped != null }
    owned.forEachIndexed { i, family ->
        MutedText(if (family.sole_key_holder) RESET_SOLE_HOLDER_NOTE else RESET_OPTIONAL_PHRASE_NOTE)
        DossierTextField(
            phrases[family.family_id].orEmpty(),
            label = if (owned.size > 1) "Recovery phrase (family ${i + 1} of ${owned.size})" else "Recovery phrase",
            onChange = { phrases[family.family_id] = it },
            enabled = enabled,
            // The keyboard learns nothing typed into a password field; the words stay readable.
            keyboardType = KeyboardType.Password,
        )
        MutedText(RESET_PHRASE_HINT)
    }
    if (owned.size < families.size) MutedText(RESET_MEMBER_NOTE)
}
