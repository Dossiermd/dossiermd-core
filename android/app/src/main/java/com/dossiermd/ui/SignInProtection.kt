package com.dossiermd.ui

import android.os.Build
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.size
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.autofill.ContentType
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.ApiEnv
import com.dossiermd.data.ApiEnvironment
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Me
import com.dossiermd.data.PasskeyCreateRefused
import com.dossiermd.data.PasskeyOut
import com.dossiermd.data.PasskeyRegisterBeginRequest
import com.dossiermd.data.PasskeyRegisterCompleteRequest
import com.dossiermd.data.Session
import com.dossiermd.data.StepUpPasskeys
import com.dossiermd.data.StepUpPasskeysUnavailable
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import com.google.gson.JsonParser
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.launch

// TWIN: iOS Screens/SignInProtection.swift; tests/test_sign_in_protection_copy.py compares the two
// files. Web keeps the same two cards on its Security page (SecurityCards.tsx).
const val PROTECT_TITLE = "Protect your sign-in"
const val PROTECT_INTRO = "Add a second check, so a stolen password isn't enough. Choose one, or set up both so losing one doesn't lock you out."
const val PASSKEY_TITLE = "Passkey"
const val PASSKEY_INTRO = "Confirm it's you with your fingerprint, face or screen lock. There is no code to type."
const val PASSKEY_ADD = "Add a passkey"
const val PASSKEY_ADD_ANOTHER = "Add another passkey"
const val PASSKEY_ANOTHER_HELP = "Add one for another device or password manager, so losing one doesn't lock you out."
const val PASSKEY_ADD_NOTE = "You'll confirm with a passkey you already have, then create the new one."
const val PASSKEY_ADDED = "Passkey added"
const val PASSKEY_REMOVED = "Passkey removed"
const val PASSKEY_LIST_FAILED = "Your passkeys couldn't be loaded. Connect to the internet and try again."
const val PASSKEY_ALREADY_ADDED = "This device already has a passkey for your account."
const val PASSKEY_CREATE_FAILED = "This phone couldn't create a passkey. Try again, or use an authenticator app."
const val PASSKEY_NO_PROVIDER = "No password manager on this phone can save a passkey. Turn one on in the phone's settings, then try again."
const val PASSKEY_OWN_SERVER = "This app can't use passkeys with this server. Use an authenticator app instead."
const val PASSKEY_REMOVE_BODY = "This passkey will no longer work to sign in."
const val TOTP_TITLE = "Authenticator app"
const val TOTP_INTRO = "Type a 6-digit code from an app such as Google Authenticator or 1Password."
const val PASSKEY_OLD_ANDROID = "Passkeys in this app need Android 14 or later. Use an authenticator app instead."

/** Why this app can't add a passkey here, or null when it can. A passkey belongs to the server's
 *  domain, and Android offers it to this app only when that domain names the app, which only the
 *  hosted regions' domains do. Never sends the person to the browser instead: a passkey added
 *  there would be asked for at sign-in, where this app could not use it. */
internal fun passkeyBlockedReason(env: ApiEnv = ApiEnvironment.current, sdk: Int = Build.VERSION.SDK_INT): String? = when {
    env !in ApiEnv.REGIONS -> PASSKEY_OWN_SERVER
    sdk < 34 -> PASSKEY_OLD_ANDROID
    else -> null
}

/** Security's way in: what protects the sign-in now, and the screen that changes it. */
@Composable
internal fun SignInProtectionCard(repo: DossierMDRepository, offline: Boolean, onOpen: () -> Unit) {
    val status by load(repo) { repo.api.twofaStatus() }
    val known = status?.getOrNull()
    SectionCard(PROTECT_TITLE) {
        if (offline) MutedText("Connect to the internet to change how you sign in.")
        val open = onOpen.takeUnless { offline }
        // An unread status says nothing: never "Off" for a factor that may be on.
        RowItem(PASSKEY_TITLE, when (known?.has_passkey) { true -> "On"; false -> "Not set up"; null -> null }, onClick = open)
        RowItem(TOTP_TITLE, when (known?.enabled) { true -> "On"; false -> "Not set up"; null -> null }, onClick = open, showDivider = false)
    }
}

/** Where Today's "Protect your health records" card leads: the two second checks, side by side.
 *  While one is being set up the other is put away. */
@Composable
internal fun SignInProtectionScreen(vm: MainViewModel, session: Session, passkeys: StepUpPasskeys? = null) {
    val scope = rememberCoroutineScope()
    var passkeyActive by remember { mutableStateOf(false) }
    var totpActive by remember { mutableStateOf(false) }
    // /me.mfa_enrolled hides the card on Today and tells the re-auth forms what to ask for.
    fun changed() {
        scope.launch {
            try { vm.refreshProfile() }
            catch (cancelled: CancellationException) { throw cancelled }
            catch (_: Exception) { } // The next profile read brings it.
        }
    }
    ScreenColumn(PROTECT_TITLE, eyebrow = "More · System · Security", intro = PROTECT_INTRO) {
        if (!totpActive) SectionCard(PASSKEY_TITLE) {
            PasskeySettings(vm.repo, session.me, session.activeFamilyId, passkeys, onActive = { passkeyActive = it }, onChanged = ::changed)
        }
        if (!passkeyActive) SectionCard(TOTP_TITLE) {
            if (!totpActive) MutedText(TOTP_INTRO)
            TwoFactorSettings(vm.repo, onActive = { totpActive = it }, onChanged = ::changed)
        }
    }
}

/** List, add and remove passkeys. TWIN: web SecurityCards.tsx `PasskeysCard` ↔ iOS `PasskeySettings`. */
@Composable
internal fun PasskeySettings(
    repo: DossierMDRepository,
    me: Me,
    familyId: String,
    passkeys: StepUpPasskeys? = null,
    onActive: ((Boolean) -> Unit)? = null,
    onChanged: (() -> Unit)? = null,
    blocked: String? = passkeyBlockedReason(),
) {
    val context = LocalContext.current
    val adapter = remember(passkeys) { passkeys ?: StepUpPasskeys.platform(context) }
    val owner = rememberSigninCodeState(repo)
    val retries = rememberAuthRetryState(formEpoch(repo))
    val now = authRetryNow()
    var refresh by remember { mutableStateOf(0) }
    val list by load(refresh) { repo.api.listPasskeys() }
    val status by load(refresh) { repo.api.twofaStatus() }
    val totp = status?.getOrNull()?.enabled
    val reauth = rememberReauthPasskey(repo.api, adapter, me, totp)
    var adding by remember { mutableStateOf(false) }
    var removing by remember { mutableStateOf<PasskeyOut?>(null) }
    var password by rememberUntilLock { "" }
    var code by rememberUntilLock { "" }
    var msg by remember { mutableStateOf<String?>(null) }
    var listedBefore by remember { mutableStateOf(0) }
    val write = rememberFormWrite(repo)
    val activity by rememberUpdatedState(onActive)
    LaunchedEffect(adding) { activity?.invoke(adding) }

    fun reset() { owner.clear(); retries.clear(); write.clear(); password = ""; code = ""; adding = false; removing = null }
    fun landed(message: String) { reset(); msg = message; refresh++; onChanged?.invoke() }
    fun ready(action: String) = !write.busy && !owner.busy && password.isNotEmpty() && totp != null &&
        (totp == false || code.isNotBlank()) && (owner.ready || retries.canRetry(action, now))

    /** One change behind the form: every failure is recorded and worded here, and a lost answer reads
     *  the list and `/me` again, since the change may have happened. */
    fun change(action: String, fallback: String, deadlineMs: Long?, onDone: () -> Unit, work: suspend () -> Unit) {
        msg = null
        write.run(fallback, write = {
            try { work() } catch (failure: Exception) {
                if (failure is CancellationException && failure !is TimeoutCancellationException) throw failure
                retries.record(action, failure)
                if (failure !is PasskeyCreateRefused && failure !is ReauthPasskeyRefusal && passwordWriteOutcomeUnknown(failure)) {
                    refresh++
                    onChanged?.invoke()
                }
                throw IllegalStateException(passkeyChangeError(failure, fallback), failure)
            }
        }, onSuccess = onDone, deadlineMs)
    }
    /** The password, plus whichever second factor the account has. The entries are read once, before
     *  anything suspends: a lock empties them. */
    suspend fun <T> confirmed(send: suspend (PasskeyRegisterBeginRequest) -> T): T {
        val entered = PasskeyRegisterBeginRequest(password, totp_code = code.trim().takeIf { totp == true })
        return reauth.send(familyId) { passkey ->
            owner.attempt { proof ->
                send(entered.copy(preauth_nonce = proof?.nonce, attempt_grant = proof?.grant,
                    passkey_handle = passkey?.handle, passkey_assertion = passkey?.assertion))
            }
        }
    }
    fun add() {
        var created = false
        change("add", PASSKEY_CREATE_FAILED, SHARING_WRITE_DEADLINE_MS, onDone = { if (created) { listedBefore = list?.getOrNull()?.size ?: 0; landed(PASSKEY_ADDED) } }) {
            val options = confirmed { repo.api.passkeyRegisterBegin(it) }
            HiddenShell.awaitShown() // the phone's prompt would open over the lock screen
            val credential = try { adapter.create(options.toString()) }
            catch (_: StepUpPasskeysUnavailable) { throw PasskeyCreateRefused(PASSKEY_CREATE_FAILED) }
            // Closing the phone's own prompt is a choice, not an error: the form stays as it was.
            if (credential != null) {
                // Another app may have saved it while this one locked: a request behind the lock is
                // refused, and would leave a passkey the server never learnt about.
                HiddenShell.awaitShown()
                repo.api.passkeyRegisterComplete(PasskeyRegisterCompleteRequest(JsonParser.parseString(credential).asJsonObject, "Android phone"))
                created = true
            }
        }
    }
    fun remove(key: PasskeyOut) = change("remove", "Could not remove the passkey.", reauth.writeDeadlineMs, onDone = { landed(PASSKEY_REMOVED) }) {
        confirmed { body ->
            val answer = repo.api.deletePasskey(key.id, body)
            if (!answer.isSuccessful) throw retrofit2.HttpException(answer)
        }
    }
    val fields: @Composable (String) -> Unit = { action ->
        DossierTextField(password, label = "Current password", onChange = { password = it }, password = true, enabled = !write.busy,
            keyboardType = KeyboardType.Password, contentType = ContentType.Password)
        SecondFactorFields(totp == true, code, { code = it }, reauth, enabled = !write.busy, passkeyNote = if (action == "add") PASSKEY_ADD_NOTE else REAUTH_PASSKEY_NOTE)
        WaitSigninCode(repo, owner, waiting = !retries.canRetry(action, now), enabled = !write.busy)
    }
    val problem = write.error?.let { retries.errorMessage(it, now, "add", "remove") }?.ifBlank { null }

    val keys = list?.getOrNull()
    if (adding) {
        StepTitle(if (keys.isNullOrEmpty()) PASSKEY_ADD else PASSKEY_ADD_ANOTHER)
        MutedText("Type your password first. Your phone then asks for your fingerprint, face or screen lock.")
        fields("add")
        WriteError(problem)
        FormButtons(if (write.busy) "Follow your device prompt…" else retries.label("add", "Continue", now), enabled = ready("add"), busy = write.busy, onConfirm = ::add, onCancel = ::reset)
        return
    }
    MutedText(PASSKEY_INTRO)
    // "Passkey added" gives way to the list once that shows the new one.
    msg?.takeUnless { it == PASSKEY_ADDED && (keys?.size ?: 0) > listedBefore }?.let { MutedText(it) }
    when {
        list == null || (keys != null && status == null) -> CircularProgressIndicator(Modifier.size(18.dp))
        keys == null || status?.isFailure == true -> {
            MutedText(PASSKEY_LIST_FAILED)
            OutlinedButton(onClick = { refresh++ }, modifier = Modifier.fillMaxWidth()) { Text("Retry") }
        }
        else -> {
            keys.forEach { key ->
                val used = key.last_used_at?.let { " · last used ${fmtDate(it)}" }.orEmpty()
                RowItem(key.name, "Added ${fmtDate(key.created_at)}$used", trailing = {
                    TextButton(onClick = { reset(); msg = null; removing = key },
                        modifier = Modifier.semantics { contentDescription = "Remove ${key.name}" }) { Text("Remove") }
                }, showDivider = false)
            }
            if (blocked != null) MutedText(blocked)
            else if (keys.isEmpty()) Button(onClick = { reset(); msg = null; adding = true }, modifier = Modifier.fillMaxWidth()) { Text(PASSKEY_ADD) }
            else {
                MutedText(PASSKEY_ANOTHER_HELP)
                OutlinedButton(onClick = { reset(); msg = null; adding = true }, modifier = Modifier.fillMaxWidth()) { Text(PASSKEY_ADD_ANOTHER) }
            }
        }
    }
    removing?.let { key ->
        ConfirmDialog(
            title = "Remove “${key.name}”?",
            body = PASSKEY_REMOVE_BODY,
            confirmLabel = "Remove passkey",
            onConfirm = { remove(key) },
            onDismiss = ::reset,
            destructive = true,
            busy = write.busy,
            error = problem,
            confirmEnabled = ready("remove"),
            extraContent = { fields("remove") },
            hasFields = true,
        )
    }
}

/** TWIN: iOS Screens/SignInProtection.swift passkeyChangeError. */
internal fun passkeyChangeError(error: Throwable, fallback: String): String =
    authRetryMessage(error) ?: securityHoldMessage(error) ?: reauthRefusalMessage(error)
        ?: (error as? PasskeyCreateRefused)?.message
        ?: (if (error is com.dossiermd.data.offline.KnownOfflineException) OFFLINE_WRITE_MESSAGE else null)
        ?: (if (passwordWriteOutcomeUnknown(error)) UNCONFIRMED_WRITE_MESSAGE else null)
        ?: (error as? retrofit2.HttpException)?.let(::authDetail) ?: fallback
