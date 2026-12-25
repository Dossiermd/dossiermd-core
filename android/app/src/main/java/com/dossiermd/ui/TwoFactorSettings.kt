package com.dossiermd.ui

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.autofill.ContentType
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TwoFACodeRequest
import com.dossiermd.data.TwoFAEnableRequest
import com.dossiermd.data.TwoFAEnableResponse
import com.dossiermd.data.TwoFASetupRequest
import com.dossiermd.data.TwoFASetupResponse
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.WriteError
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout

// Setup copy. TWIN: iOS Screens/TwoFactorSettings.swift; tests/test_sign_in_protection_copy.py
// compares the two files.
const val TOTP_SETUP = "Set up authenticator app"
const val TOTP_STEP_PASSWORD = "Step 1 of 3: Confirm it's you"
const val TOTP_STEP_APP = "Step 2 of 3: Add DossierMD to your authenticator app"
const val TOTP_STEP_CODE = "Step 3 of 3: Enter the code"
const val TOTP_OPEN_APP = "Open authenticator app"
const val TOTP_NO_APP = "No authenticator app opened. Install one, such as Google Authenticator or 1Password, or use the setup key below."
const val TOTP_KEY_HELP = "If that doesn't work, copy this setup key into your authenticator app."
const val TOTP_COPY_KEY = "Copy setup key"
const val TOTP_KEY_COPIED = "Setup key copied"
const val TOTP_SHOW_QR = "Show QR code for another device"
const val TOTP_QR_HELP = "Scan this with the authenticator app on your other device."
const val TOTP_ADDED = "I've added it"
const val TOTP_CODE_HELP = "Your authenticator app now shows a 6-digit code for DossierMD. Type it here."
const val TOTP_BACK = "Back"
const val TOTP_COPY_CODES = "Copy codes"
const val TOTP_CODES_COPIED = "Recovery codes copied"
const val TOTP_TURN_OFF = "Turn off"

/** Two refreshes that may settle an earlier change, the change's own deadline, then the two that may
 *  ask what became of it (DossierMDRepository.replaceSession). Ending earlier would drop recovery
 *  codes that did arrive. TWIN: iOS `factorChangeDeadline`. */
private const val FACTOR_CHANGE_DEADLINE_MS = OfflinePolicy.FORM_WRITE_DEADLINE_MS + 4 * OfflinePolicy.READ_DEADLINE_MS

private fun recoveryStepOf(answer: TwoFAEnableResponse?): RecoveryStep =
    answer?.let { recoveryStepFrom(it.recovery_codes, it.recovery_generation) } ?: recoveryStepNotShown()

/** Hands the setup link to an authenticator app on this phone; false when none opened. Only the
 *  authenticator scheme: a server-supplied link of any other kind is never opened. */
internal fun openAuthenticatorApp(context: Context, uri: String): Boolean {
    if (!uri.startsWith("otpauth://totp/", ignoreCase = true)) return false
    return try {
        context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(uri)))
        true
    } catch (_: ActivityNotFoundException) {
        false
    }
}

/** One form at a time: setup is three short steps, and an enabled factor offers two actions. */
private enum class TotpForm { NONE, PASSWORD, APP, CODE, REISSUE, DISABLE }

/**
 * Two-factor (TOTP) enrolment/management — Android twin of the web TwoFactorCard and iOS
 * Screens/TwoFactorSettings.swift. [onActive]: a form or unsaved recovery codes are on screen, so
 * the host can put everything else away. [onChanged]: the factor changed on the server.
 */
@Composable
internal fun TwoFactorSettings(
    repo: DossierMDRepository,
    onActive: ((Boolean) -> Unit)? = null,
    onChanged: (() -> Unit)? = null,
) {
    val owner = rememberSigninCodeState(repo)
    val retries = rememberAuthRetryState(formEpoch(repo))
    val retryNow = authRetryNow()
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var refresh by remember { mutableStateOf(0) }
    val status by load(refresh) { repo.api.twofaStatus() }
    val enabled = status?.getOrNull()?.enabled == true
    var form by remember { mutableStateOf(TotpForm.NONE) }
    // Kept at a lock: the person leaves for their authenticator app with it, and it does nothing
    // until the password confirms it.
    var setup by remember { mutableStateOf<TwoFASetupResponse?>(null) }
    var code by rememberUntilLock { "" }
    // Typed once, in step 1, and carried to step 3. A lock clears it, and then step 3 asks again.
    var password by rememberUntilLock { "" }
    var askPassword by remember { mutableStateOf(false) }
    var noApp by remember { mutableStateOf(false) }
    var showQr by remember { mutableStateOf(false) }
    var keyCopied by remember { mutableStateOf(false) }
    // ↔ web lib/twoFactorRecovery.ts ↔ iOS UI/TwoFactorRecovery.swift: codes and generation live
    // only here, after the replacement session published.
    var recovery by remember { mutableStateOf<RecoveryStep?>(null) }
    var acknowledging by remember { mutableStateOf(false) }
    var msg by remember { mutableStateOf<String?>(null) }
    val write = rememberFormWrite(repo)
    val busy = write.busy
    var enableUnknown by remember { mutableStateOf(false) }
    var checkedEnableStatus by remember { mutableStateOf<Result<Boolean>?>(null) }
    val changed by rememberUpdatedState(onChanged)
    val activity by rememberUpdatedState(onActive)
    val active = form != TotpForm.NONE || recovery?.codes?.isNotEmpty() == true
    LaunchedEffect(active) { activity?.invoke(active) }

    fun open(next: TotpForm) { msg = null; write.clear(); code = ""; form = next }
    fun close() {
        owner.clear(); retries.clear(); write.clear()
        setup = null; code = ""; password = ""; askPassword = false; noApp = false; showQr = false; keyCopied = false; msg = null
        form = TotpForm.NONE
    }
    fun landed(message: String?) { close(); enableUnknown = false; msg = message; refresh++; changed?.invoke() }
    fun checkEnableStatus() {
        checkedEnableStatus = null
        scope.launch {
            checkedEnableStatus = try {
                Result.success(withTimeout(OfflinePolicy.SESSION_DEADLINE_MS) { repo.rawApi.twofaStatus().enabled })
            } catch (failure: Exception) {
                if (failure is CancellationException && failure !is TimeoutCancellationException) throw failure
                Result.failure(failure)
            }
        }
    }
    fun begin() {
        if (busy || password.isEmpty() || !retries.canRetry("setup")) return
        msg = null
        write.run("Could not start setup.", write = {
            try { setup = repo.twofaSetup(TwoFASetupRequest(current_password = password)) }
            catch (failure: Exception) {
                retries.record("setup", failure)
                throw if (authRetryMessage(failure) != null) IllegalStateException(authRetryMessage(failure), failure) else passwordWriteFailure(failure,
                    (failure as? retrofit2.HttpException)?.let(::authDetail) ?: "Could not start setup.")
            }
        }, onSuccess = { retries.clear("setup"); open(TotpForm.APP) })
    }
    /** Turns the factor on ("enable"), or replaces its recovery codes ("reissue"): one route. */
    fun enable(action: String) {
        if (busy || owner.busy || code.isBlank() || password.isEmpty() || (!owner.ready && !retries.canRetry(action))) return
        msg = null
        var codes: RecoveryStep? = null
        write.run("Could not enable two-factor authentication.", write = {
            try { codes = owner.attempt { proof -> recoveryStepOf(repo.twofaEnable(TwoFAEnableRequest(code.trim(), password, proof?.nonce, proof?.grant))) } }
            catch (failure: Exception) {
                retries.record(action, failure)
                if (failure is CancellationException && failure !is TimeoutCancellationException) throw failure
                if (action == "enable" && authRetryMessage(failure) == null && passwordWriteOutcomeUnknown(failure)) {
                    enableUnknown = true
                    checkEnableStatus()
                }
                if (failure is CancellationException) throw failure
                val message = twofaEnableError(failure)
                // A refused password must be typed again; a refused code leaves it alone.
                if (message.contains("password", ignoreCase = true)) askPassword = true
                throw IllegalStateException(message, failure)
            }
        }, onSuccess = {
            recovery = codes
            landed(if (action == "enable") "Enabled." else null)
        }, FACTOR_CHANGE_DEADLINE_MS)
    }
    fun disable() {
        if (busy || owner.busy || code.isBlank() || password.isEmpty() || (!owner.ready && !retries.canRetry("disable"))) return
        msg = null
        write.run("Could not disable two-factor authentication.", write = {
            try { owner.attempt { proof -> repo.twofaDisable(TwoFACodeRequest(code.trim(), proof?.nonce, proof?.grant, password)) } }
            catch (failure: Exception) {
                retries.record("disable", failure)
                if (failure is CancellationException && failure !is TimeoutCancellationException) throw failure
                if (authRetryMessage(failure) == null && passwordWriteOutcomeUnknown(failure)) refresh++
                if (failure is CancellationException) throw failure
                throw IllegalStateException(twofaDisableError(failure), failure)
            }
        }, onSuccess = { recovery = null; landed("Disabled.") }, FACTOR_CHANGE_DEADLINE_MS)
    }

    // A turn-off whose answer was lost: the status read after it says it happened.
    LaunchedEffect(status) { if (form == TotpForm.DISABLE && status?.getOrNull()?.enabled == false) landed("Disabled.") }

    msg?.let { MutedText(it) }

    // Explicit acknowledgement of exactly the shown generation, with the published session.
    fun finishRecovery() {
        val step = recovery ?: return
        val body = acknowledgeBody(step) ?: return
        acknowledging = true
        recovery = step.copy(phase = RecoveryPhase.SENDING)
        scope.launch {
            val answer = try { repo.api.twofaAcknowledge(body); 204 }
            catch (failure: retrofit2.HttpException) { failure.code() }
            catch (failure: Exception) {
                if (failure is CancellationException) throw failure
                0
            }
            acknowledging = false
            val next = recovery?.let { afterAcknowledge(it, answer) }
            recovery = if (next?.phase == RecoveryPhase.DONE) null else next
            if (answer == 204) msg = null
            if (answer == 204 || answer == 409) refresh++
        }
    }
    recovery?.let { step ->
        if (step.phase == RecoveryPhase.REPLACED) MutedText(RECOVERY_REPLACED)
        if (step.phase == RecoveryPhase.NOT_SHOWN) MutedText(RECOVERY_NOT_SHOWN)
        if (step.codes.isNotEmpty()) {
            StepTitle("Save your recovery codes")
            MutedText("Each works once if you lose your device — store them safely; shown only now.")
            step.codes.forEach { Text(it, style = MaterialTheme.typography.bodyMedium, fontFamily = FontFamily.Monospace) }
            OutlinedButton(
                modifier = Modifier.fillMaxWidth(),
                onClick = {
                    copyShareText(context, "Recovery codes", step.codes.joinToString("\n"), sensitive = true)
                    msg = TOTP_CODES_COPIED
                },
            ) { Text(TOTP_COPY_CODES) }
            // The whole row (box and label) is one toggle, so tapping the label checks it.
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier.fillMaxWidth().toggleable(
                    value = step.saved,
                    enabled = step.phase != RecoveryPhase.SENDING,
                    role = androidx.compose.ui.semantics.Role.Checkbox,
                    onValueChange = { checked -> recovery = recovery?.copy(saved = checked) },
                ),
            ) {
                androidx.compose.material3.Checkbox(
                    checked = step.saved,
                    enabled = step.phase != RecoveryPhase.SENDING,
                    onCheckedChange = null,
                )
                Text(RECOVERY_SAVED_LABEL, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.padding(start = 8.dp))
            }
            if (step.phase == RecoveryPhase.RETRY) MutedText(RECOVERY_ACK_RETRY)
            Button(enabled = canFinish(step) && !acknowledging, onClick = ::finishRecovery, modifier = Modifier.fillMaxWidth()) { Text(RECOVERY_FINISH) }
            return
        }
    }

    // The emailed sign-in code only lifts a wait after too many tries, so it shows only then.
    val ownerFor = when (form) { TotpForm.CODE -> "enable"; TotpForm.REISSUE -> "reissue"; TotpForm.DISABLE -> "disable"; else -> null }
    val passwordField: @Composable () -> Unit = {
        DossierTextField(password, label = "Current password", onChange = { password = it }, password = true, enabled = !busy,
            keyboardType = KeyboardType.Password, contentType = ContentType.Password)
    }
    val codeField: @Composable (String) -> Unit = { label ->
        DossierTextField(code, label = label, onChange = { code = it }, enabled = !busy, keyboardType = KeyboardType.Number,
            contentType = ContentType.SmsOtpCode)
    }
    val problem: @Composable () -> Unit = {
        WriteError(write.error?.let { retries.errorMessage(it, retryNow, "enable", "disable", "setup", "reissue") }?.ifBlank { null })
        ownerFor?.let { WaitSigninCode(repo, owner, waiting = !retries.canRetry(it, retryNow), enabled = !busy) }
    }
    val sendable = !busy && !owner.busy && code.isNotBlank() && password.isNotEmpty() &&
        ownerFor != null && (owner.ready || retries.canRetry(ownerFor, retryNow))

    when {
        form == TotpForm.PASSWORD -> {
            StepTitle(TOTP_STEP_PASSWORD)
            passwordField()
            problem()
            FormButtons(retries.label("setup", "Continue", retryNow),
                enabled = !busy && password.isNotEmpty() && retries.canRetry("setup", retryNow), busy = busy, onConfirm = ::begin, onCancel = ::close)
        }
        form == TotpForm.APP && setup != null -> {
            val pending = setup!!
            StepTitle(TOTP_STEP_APP)
            Button(modifier = Modifier.fillMaxWidth(), onClick = {
                noApp = !openAuthenticatorApp(context, pending.uri)
                // Back from the authenticator app, the person meets the field its code goes in.
                if (!noApp) open(TotpForm.CODE)
            }) { Text(TOTP_OPEN_APP) }
            if (noApp) WriteError(TOTP_NO_APP)
            MutedText(TOTP_KEY_HELP)
            Text(pending.secret.chunked(4).joinToString(" "), style = MaterialTheme.typography.bodyMedium, fontFamily = FontFamily.Monospace)
            // ↔ iOS Screens/TwoFactorSettings.swift: only the protected Copy path.
            OutlinedButton(modifier = Modifier.fillMaxWidth(), onClick = {
                copyShareText(context, "Setup secret", pending.secret, sensitive = true)
                keyCopied = true
            }) { Text(if (keyCopied) TOTP_KEY_COPIED else TOTP_COPY_KEY) }
            if (showQr) {
                MutedText(TOTP_QR_HELP)
                val qr = remember(pending.uri) { qrBitmap(pending.uri) }
                qr?.let { bmp ->
                    androidx.compose.foundation.Image(
                        bitmap = bmp.asImageBitmap(),
                        contentDescription = "Two-factor QR code",
                        modifier = Modifier.size(200.dp).padding(vertical = 4.dp),
                    )
                }
            } else TextButton(onClick = { showQr = true }) { Text(TOTP_SHOW_QR) }
            FormButtons(TOTP_ADDED, enabled = true, busy = false, onConfirm = { open(TotpForm.CODE) }, onCancel = ::close, prominent = false)
        }
        form == TotpForm.CODE && setup != null -> {
            // A lock while the person was in the authenticator app cleared the password.
            if (password.isEmpty() && !askPassword) SideEffect { askPassword = true }
            StepTitle(TOTP_STEP_CODE)
            MutedText(TOTP_CODE_HELP)
            codeField("6-digit code")
            if (askPassword) passwordField()
            problem()
            if (enableUnknown) {
                when {
                    checkedEnableStatus == null -> CircularProgressIndicator(Modifier.size(18.dp))
                    checkedEnableStatus?.getOrNull() == true -> MutedText("Two-factor authentication is on, but the recovery codes weren't received. Press Get recovery codes to replace them and see the codes that work.")
                    checkedEnableStatus?.getOrNull() == false -> MutedText("Two-factor authentication is off. Press Confirm & enable to try again.")
                    else -> {
                        MutedText("Two-factor status couldn't be checked. Connect to the internet and try again.")
                        TextButton(onClick = ::checkEnableStatus) { Text("Retry") }
                    }
                }
            }
            FormButtons(retries.label("enable", if (enableUnknown && checkedEnableStatus?.getOrNull() == true) "Get recovery codes" else "Confirm & enable", retryNow),
                enabled = sendable, busy = busy || enableUnknown, onConfirm = { enable("enable") }, onCancel = ::close)
            if (!enableUnknown) TextButton(enabled = !busy, onClick = { open(TotpForm.APP) }) { Text(TOTP_BACK) }
        }
        form == TotpForm.REISSUE -> {
            StepTitle(RECOVERY_GET_NEW)
            MutedText(RECOVERY_REISSUE_WARNING)
            codeField("Code from your authenticator app")
            passwordField()
            problem()
            FormButtons(retries.label("reissue", RECOVERY_GET_NEW, retryNow), enabled = sendable, busy = busy, onConfirm = { enable("reissue") }, onCancel = ::close)
        }
        form == TotpForm.DISABLE -> {
            StepTitle("Turn off the authenticator app")
            // A recovery code holds letters, so this keyboard is the full one.
            DossierTextField(code, label = "Authenticator or recovery code", onChange = { code = it }, enabled = !busy)
            passwordField()
            problem()
            FormButtons(retries.label("disable", TOTP_TURN_OFF, retryNow), enabled = sendable, busy = busy, onConfirm = ::disable, onCancel = ::close)
        }
        status == null -> CircularProgressIndicator(Modifier.size(18.dp))
        status?.isFailure == true -> {
            MutedText("Two-factor status couldn't be checked. Connect to the internet and try again.")
            OutlinedButton(onClick = { refresh++ }, modifier = Modifier.fillMaxWidth()) { Text("Retry") }
        }
        enabled -> {
            Text("On — codes are required at sign-in.", style = MaterialTheme.typography.bodyMedium)
            OutlinedButton(onClick = { open(TotpForm.REISSUE) }, modifier = Modifier.fillMaxWidth()) { Text(RECOVERY_GET_NEW) }
            TextButton(onClick = { open(TotpForm.DISABLE) }) { Text(TOTP_TURN_OFF) }
        }
        else -> Button(onClick = { open(TotpForm.PASSWORD) }, modifier = Modifier.fillMaxWidth()) { Text(TOTP_SETUP) }
    }
}

/** The heading of one step, so a screen reader can jump to it. */
@Composable
internal fun StepTitle(text: String) {
    Text(text, style = MaterialTheme.typography.titleMedium, modifier = Modifier.semantics { heading() })
}

/** One form's confirm beside its Cancel. */
@Composable
internal fun FormButtons(
    label: String,
    enabled: Boolean,
    busy: Boolean,
    onConfirm: () -> Unit,
    onCancel: () -> Unit,
    prominent: Boolean = true,
) {
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
        if (prominent) Button(enabled = enabled, onClick = onConfirm, modifier = Modifier.weight(1f)) { Text(label) }
        else OutlinedButton(enabled = enabled, onClick = onConfirm, modifier = Modifier.weight(1f)) { Text(label) }
        TextButton(enabled = !busy, onClick = onCancel) { Text("Cancel") }
    }
}

/** [SigninCodeEntry] once a wait has started: the emailed code lifts the wait and never replaces the
 *  password. It then stays, so the code can still be typed when the wait runs out. */
@Composable
internal fun WaitSigninCode(repo: DossierMDRepository, owner: SigninCodeState, waiting: Boolean, enabled: Boolean) {
    var shown by remember(owner) { mutableStateOf(waiting) }
    if (waiting && !shown) SideEffect { shown = true }
    if (waiting || shown) SigninCodeEntry(repo, owner, enabled = enabled, showFactor = false)
}
