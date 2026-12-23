package com.dossiermd.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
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
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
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
    "We couldn't confirm the change. Try signing in with your new password. If that doesn't work, request a new link."
/** The sign-in screen's button for a pasted link (phones only: the web opens the link itself). */
internal const val RESET_USE_LINK = "Use this link"

internal fun resetHeldBody(release: String): String =
    "Your new password takes effect on $release. Your current password keeps working until then."
/** A link for the other region: the token is sent to no server until the person moves there. */
internal fun resetOtherServer(region: String, signedIn: Boolean): String =
    if (signedIn) "This reset link is for an account in $region, and you are signed in somewhere else. Sign out first, then open the link again."
    else "This reset link is for an account in $region."
internal fun resetUseRegion(region: String): String = "Continue in $region"

/** An opened reset link. [env] is the official server the link names; null for a pasted link,
 *  which goes to the server chosen on the sign-in screen. The token stays in memory only. */
internal class ResetLink(val token: String, val env: ApiEnv?) {
    override fun toString() = "ResetLink(redacted)"
}

/** The reset link being used, held for the process and never saved. TWIN: iOS `PendingReset`. */
internal object PendingReset {
    var link by mutableStateOf<ResetLink?>(null)
        private set

    /** The person has started with the current link: another opened link does not replace it. */
    var started = false

    fun open(next: ResetLink) {
        if (link == null || !started) {
            started = false
            link = next
        }
    }

    fun close() {
        link = null
        started = false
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
private class ResetDone(val heldUntil: String?)

/**
 * Two steps: the email and new password start the reset and build a new set of login keys here;
 * then each family's key is recovered with its recovery phrase and wrapped to the new keys. It
 * shows over whatever the app was showing, the app lock included, and uses nothing kept on this
 * device: a reset by link is only staged, so a session here is left exactly as it was.
 */
@Composable
internal fun ResetPasswordScreen(vm: MainViewModel, link: ResetLink, onClose: () -> Unit) {
    val view = LocalView.current
    // Another app drawn over this window must not steer a tap on a password or phrase field.
    DisposableEffect(view) {
        val before = view.filterTouchesWhenObscured
        view.filterTouchesWhenObscured = true
        onDispose { view.filterTouchesWhenObscured = before }
    }
    val signedOut = vm.auth == AuthState.LoggedOut
    val retries = rememberAuthRetryState(link)
    val retryNow = authRetryNow()
    val scope = rememberCoroutineScope()
    var email by remember(link) { mutableStateOf("") }
    var password by remember(link) { mutableStateOf("") }
    var passwordError by remember(link) { mutableStateOf<String?>(null) }
    var ceremony by remember(link) { mutableStateOf<OpaqueResetCeremony?>(null) }
    val phrases = remember(link) { mutableStateMapOf<String, String>() }
    var noPhrase by remember(link) { mutableStateOf(false) }
    var busy by remember(link) { mutableStateOf(false) }
    var error by remember(link) { mutableStateOf<String?>(null) }
    var done by remember(link) { mutableStateOf<ResetDone?>(null) }
    var recovering by remember(link) { mutableStateOf(false) }
    // Leaving ends the reset: the keys built for it are wiped, never kept.
    DisposableEffect(link) { onDispose { ceremony?.discard() } }

    ServerPinPrompt(vm)
    val backLabel = if (signedOut) "Back to sign in" else "Close"
    if (recovering) {
        BackHandler { onClose() }
        RecoveryEscrowScreen(vm, onBack = onClose, backLabel = backLabel)
        return
    }
    BackHandler { if (!busy) onClose() }

    fun restart(message: String?) {
        ceremony?.discard()
        ceremony = null
        phrases.clear()
        noPhrase = false
        error = message
        PendingReset.started = false
    }

    fun begin() {
        if (busy || !retries.canRetry("start")) return
        if (password.length < 12 || password.length > 256) {
            passwordError = AuthMessages.PASSWORD_LENGTH_MESSAGE
            return
        }
        busy = true
        PendingReset.started = true
        error = null
        passwordError = null
        val newPassword = password
        scope.launch {
            try {
                val next = withContext(Dispatchers.Default) {
                    startOpaqueReset(vm.repo.rawApi, email, newPassword, resetToken = link.token,
                        verifyServer = { vm.requireServerPin { begin() } })
                }
                retries.clear("start")
                // The new credential is built; the password is not needed again.
                password = ""
                ceremony = next
            } catch (e: CancellationException) {
                throw e
            } catch (_: ServerPinPromptPending) {
                // The prompt is showing; nothing was sent.
            } catch (e: Exception) {
                if (!retries.record("start", e)) error = resetErrorMessage(e, RECOVERY_NO_ANSWER)
            } finally {
                busy = false
                if (ceremony == null) PendingReset.started = false
            }
        }
    }

    fun finish(current: OpaqueResetCeremony) {
        if (busy || !retries.canRetry("finish")) return
        busy = true
        error = null
        val typed = phrases.toMap()
        scope.launch {
            val bundles = HashMap<String, ByteArray>()
            try {
                val out = withContext(Dispatchers.Default) {
                    for (family in current.families) {
                        val phrase = typed[family.family_id]?.takeIf { it.isNotBlank() } ?: continue
                        bundles[family.family_id] = recoverFamilyBundleFromPhrase(family, phrase)
                    }
                    current.finish(bundles)
                }
                phrases.clear()
                ceremony = null
                done = ResetDone(out.release_at.takeIf { out.held })
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (retries.record("finish", e)) return@launch
                val message = resetErrorMessage(e, RESET_OUTCOME_UNKNOWN)
                // A reset that can no longer finish goes back to the first step with the reason.
                if (resetRefusalCode(e) in setOf("stale_credential_version", "reset_unavailable")) restart(message)
                else error = message
            } finally {
                bundles.values.forEach { it.fill(0) }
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
            .padding(24.dp)
            .testTag("reset.screen"),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        val outcome = done
        val current = ceremony
        val otherServer = link.env?.takeIf { it != vm.apiEnv }
        when {
            outcome != null -> {
                val held = outcome.heldUntil
                Text(if (held == null) RECOVERY_DONE_TITLE else RESET_HELD_TITLE, style = MaterialTheme.typography.headlineSmall)
                MutedText(if (held == null) RECOVERY_DONE_BODY else resetHeldBody(fmtDateTime(held)))
                if (held != null) MutedText(RESET_HELD_CANCEL)
            }
            // The session may still be opening: decide nothing about servers before it is known.
            otherServer != null && vm.auth == AuthState.Loading && !vm.locked -> CenteredLoader()
            otherServer != null -> {
                Text(RESET_TITLE, style = MaterialTheme.typography.headlineSmall)
                MutedText(resetOtherServer(otherServer.label, signedIn = !signedOut))
                if (signedOut) Button(onClick = { vm.switchEnvironment(otherServer) }, modifier = Modifier.fillMaxWidth()) {
                    Text(resetUseRegion(otherServer.label))
                }
            }
            current == null -> {
                Text(RESET_TITLE, style = MaterialTheme.typography.headlineSmall)
                MutedText(RESET_SUBTITLE)
                DossierTextField(email, label = "Email", onChange = { email = it }, enabled = !busy, keyboardType = KeyboardType.Email)
                DossierTextField(password, label = "New password", onChange = { password = it; passwordError = null },
                    enabled = !busy, isError = passwordError != null, password = true, keyboardType = KeyboardType.Password)
                WriteError(passwordError)
                MutedText(RECOVERY_PASSWORD_NOT_SENT)
                WriteError(retries.message("start", retryNow) ?: error)
                Button(
                    enabled = !busy && email.isNotBlank() && password.isNotEmpty() && retries.canRetry("start", retryNow),
                    onClick = ::begin,
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(if (busy) "Checking…" else retries.label("start", "Continue", retryNow)) }
                // A new link is asked for on the sign-in screen.
                if (error != null && signedOut) TextButton(enabled = !busy, onClick = onClose) { Text(RESET_NEW_LINK) }
            }
            else -> {
                Text(RESET_TITLE, style = MaterialTheme.typography.headlineSmall)
                ResetPhraseFields(current.families, phrases, enabled = !busy)
                MutedText(RESET_HELD_NOTE)
                WriteError(retries.message("finish", retryNow) ?: error)
                val soleWithoutPhrase = current.families.any { it.sole_key_holder && phrases[it.family_id].isNullOrBlank() }
                Button(
                    enabled = !busy && !soleWithoutPhrase && retries.canRetry("finish", retryNow),
                    onClick = { finish(current) },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(if (busy) "Working…" else retries.label("finish", "Reset my password", retryNow)) }
                if (current.families.any { it.recovery_wrapped != null && (it.sole_key_holder || it.recovery_escrow == true) }) {
                    TextButton(enabled = !busy, onClick = { noPhrase = !noPhrase }) { Text(RESET_NO_PHRASE_TITLE) }
                }
                if (noPhrase) RecoveryStartSection(
                    vm,
                    RecoveryEscrowDevice.of(LocalContext.current),
                    email = email,
                    token = link.token,
                    families = current.families,
                    busy = busy,
                    onBusy = { busy = it },
                    onStarted = {
                        // The recovery replaces this reset, of which nothing was sent.
                        current.discard()
                        ceremony = null
                        recovering = true
                    },
                    onRequestNewLink = if (signedOut) onClose else null,
                )
                TextButton(enabled = !busy, onClick = { restart(null) }) { Text("Start again") }
            }
        }
        TextButton(enabled = !busy, onClick = onClose, modifier = Modifier.fillMaxWidth()) { Text(backLabel) }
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
