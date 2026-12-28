package com.dossiermd.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.autofill.ContentType
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.LocalOnCover
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.readableWhenDisabled
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.ControlShape
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/** What the signed-out screen shows: the sign-in form, or one short screen for each other task. */
internal enum class SignInStep { FORM, OTHER_WAYS, EMAIL_CODE, PHRASE, FORGOT, RESET_LINK, SERVER }

internal const val OTHER_WAYS_TO_SIGN_IN = "Other ways to sign in"
internal const val GET_SIGNIN_CODE = "Get a sign-in code by email"
internal const val SIGNIN_CODE_SENT = "If that email has an account, we've sent a code. It can take a minute to arrive."
internal const val USE_RECOVERY_PHRASE = "Use your recovery phrase"
internal const val USE_SECRET_KEY = "Use a Secret Key"
internal const val PASTE_RESET_LINK = "Paste a reset link"

/** The frame of every signed-out screen after the sign-in form: a Back arrow, one title, one line of
 *  explanation, then the content. Each holds one filled button. */
@Composable
internal fun AuthStep(
    title: String,
    onBack: () -> Unit,
    intro: String? = null,
    backEnabled: Boolean = true,
    /** What the phone's own Back does. A step that waits for a code from another app passes [leaveApp]:
     *  going to fetch the code must not discard the step. */
    systemBack: () -> Unit = onBack,
    content: @Composable ColumnScope.() -> Unit,
) {
    BackHandler { if (backEnabled) systemBack() }
    CompositionLocalProvider(LocalContentColor provides MaterialTheme.colorScheme.onBackground) {
        Column(
            Modifier.fillMaxSize()
                .imePadding()
                // Each step opens at its top, also where one caller draws several (sign-up's pages).
                .verticalScroll(key(title) { rememberScrollState() })
                .padding(start = 24.dp, end = 24.dp, top = 8.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            IconButton(onClick = onBack, enabled = backEnabled, modifier = Modifier.offset(x = (-12).dp)) {
                Icon(Icons.AutoMirrored.Outlined.ArrowBack, contentDescription = "Back")
            }
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(title, style = MaterialTheme.typography.headlineMedium, modifier = Modifier.semantics { heading() })
                if (intro != null) AuthNote(intro)
            }
            content()
        }
    }
}

@Composable
internal fun AuthNote(text: String, modifier: Modifier = Modifier) =
    Text(text, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = modifier)

/** The one filled button of a signed-out screen. */
@Composable
internal fun AuthButton(label: String, enabled: Boolean, modifier: Modifier = Modifier, onClick: () -> Unit) =
    Button(onClick, modifier.fillMaxWidth().heightIn(min = 56.dp), enabled = enabled, shape = ControlShape, colors = authButtonColors()) {
        Text(label, style = MaterialTheme.typography.titleMedium)
    }

@Composable
internal fun authButtonColors() = if (!LocalOnCover.current) ButtonDefaults.buttonColors().readableWhenDisabled() else ButtonDefaults.buttonColors(
    containerColor = Cover.cream, contentColor = Cover.ink,
    disabledContainerColor = Cover.cream.copy(alpha = 0.16f), disabledContentColor = Cover.cream.copy(alpha = 0.8f),
)

/** Send the app to the background, keeping the screen as it is. */
@Composable
internal fun leaveApp(): () -> Unit {
    val activity = LocalContext.current.findFragmentActivity()
    return { activity?.moveTaskToBack(true) }
}

/** The less common ways in, each opening its own screen. */
@Composable
internal fun OtherWaysStep(onBack: () -> Unit, onSecretKey: () -> Unit, onOpen: (SignInStep) -> Unit) =
    AuthStep(OTHER_WAYS_TO_SIGN_IN, onBack) {
        Surface(
            shape = CardShape,
            color = MaterialTheme.colorScheme.surface,
            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Column {
                ChoiceRow(GET_SIGNIN_CODE, "Skip the wait after too many tries. You still need your password.") { onOpen(SignInStep.EMAIL_CODE) }
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                ChoiceRow(USE_RECOVERY_PHRASE, "Recover your account and choose a new password.") { onOpen(SignInStep.PHRASE) }
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                ChoiceRow(USE_SECRET_KEY, "For accounts that need a 31-character key as well as the password.", onSecretKey)
            }
        }
    }

@Composable
private fun ChoiceRow(title: String, note: String, onClick: () -> Unit) = Row(
    Modifier.fillMaxWidth().clickable(role = Role.Button, onClick = onClick).padding(16.dp),
    verticalAlignment = Alignment.CenterVertically,
    horizontalArrangement = Arrangement.spacedBy(12.dp),
) {
    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(title, style = MaterialTheme.typography.titleMedium)
        AuthNote(note)
    }
    Icon(Icons.AutoMirrored.Filled.KeyboardArrowRight, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant)
}

/** Ask for a sign-in code, then enter it. An accepted code goes back to the form, which asks for the
 *  password: the code only lifts a wait. */
@Composable
internal fun EmailCodeStep(vm: MainViewModel, state: SigninCodeState, email: String, onEmail: (String) -> Unit, onBack: () -> Unit) {
    // Correcting the address starts a new sign-in attempt, but keeps the code already typed.
    val changeEmail = { next: String ->
        val typed = state.code
        val open = state.entryOpen
        state.bind(next, "primary")
        state.code = typed
        state.entryOpen = open
        onEmail(next)
    }
    val submit = rememberSigninCodeSubmit(vm.repo, state, email, stage = "primary", enabled = !vm.loggingIn)
    val leaveApp = leaveApp()
    AuthStep(
        GET_SIGNIN_CODE,
        onBack,
        "A code lets you sign in without waiting after too many tries. You still need your password.",
        systemBack = if (state.entryOpen) leaveApp else onBack,
    ) {
        // Read where it is drawn: a clock read outside this block can lag a new wait by a tick.
        val now = authRetryNow()
        AuthField("Email", email, changeEmail, KeyboardType.Email, contentType = ContentType.Username, enabled = !state.busy)
        if (state.entryOpen) {
            AuthField("Sign-in code", state.code, { state.code = it }, KeyboardType.Text, enabled = !state.busy)
        }
        // The shared notice names a passkey, which this app's sign-in form doesn't offer.
        if (state.message == EMAIL_LINK_REQUESTED) AuthNote(SIGNIN_CODE_SENT, Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        else SigninCodeMessage(state, now)
        val canSend = email.isNotBlank() && !state.busy && state.retries.canRetry("request", now)
        if (state.entryOpen) {
            AuthButton(
                "Continue",
                enabled = email.isNotBlank() && !state.busy && AuthMessages.normalizeSigninCode(state.code) != null && state.retries.canRetry("exchange", now),
            ) { submit(true) }
            TextButton(enabled = canSend, onClick = { submit(false) }, modifier = Modifier.fillMaxWidth()) { Text("Send a new code") }
        } else {
            AuthButton("Send code", enabled = canSend) { submit(false) }
            TextButton(enabled = !state.busy, onClick = { state.entryOpen = true }, modifier = Modifier.fillMaxWidth()) { Text("I already have a code") }
        }
    }
}

/** Recovery with the phrase alone runs on the web app of the chosen server. */
@Composable
internal fun PhraseStep(vm: MainViewModel, onOpenRecovery: ((String) -> Unit)?, onBack: () -> Unit) {
    val uriHandler = LocalUriHandler.current
    val retries = vm.authRetries
    var failed by remember { mutableStateOf<String?>(null) }
    AuthStep(
        USE_RECOVERY_PHRASE,
        onBack = { retries.clear("recovery"); onBack() },
        intro = "Your browser opens to recover your account and choose a new password. Then come back here to sign in.",
    ) {
        val now = authRetryNow()
        failed?.let { WriteError(retries.errorMessage(it, now, "recovery")) }
        AuthButton(retries.label("recovery", "Continue in browser", now), enabled = retries.canRetry("recovery", now)) {
            if (retries.canRetry("recovery")) try {
                val url = loginRecoveryUrl(vm.apiEnv)
                if (onOpenRecovery != null) onOpenRecovery(url) else uriHandler.openUri(url)
                retries.clear("recovery")
                onBack()
            } catch (e: Exception) {
                retries.record("recovery", e)
                failed = authRetryMessage(e) ?: "Couldn't open recovery. Try again."
            }
        }
    }
}

/** Ask for a reset link by email. TWIN: iOS AppRoot.LoginScreen (deadline copy). */
@Composable
internal fun ForgotPasswordStep(
    vm: MainViewModel,
    owner: SigninCodeState,
    email: String,
    onEmail: (String) -> Unit,
    onPasteLink: () -> Unit,
    onBack: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    val retries = vm.authRetries
    var message by remember { mutableStateOf<String?>(null) }
    var sent by remember { mutableStateOf(false) }
    val busy = owner.busy
    val prior = owner.code.takeIf { it.isNotBlank() }?.let(AuthMessages::normalizeSigninCode)
    val action = if (prior != null) "owner-reset" else "reset"
    AuthStep("Reset your password", onBack = { owner.clear(); onBack() }, intro = "We'll email you a link. Open it on this phone to choose a new password.") {
        val now = authRetryNow()
        AuthField("Email", email, onEmail, KeyboardType.Email, contentType = ContentType.Username, enabled = !busy)
        // A code from an earlier sign-in email gets past a wait, so it is asked for only then.
        if (owner.code.isNotBlank() || !retries.canRetry("reset", now)) {
            AuthField("Prior sign-in code (optional)", owner.code, { owner.code = it }, KeyboardType.Text, enabled = !busy)
        }
        message?.let {
            if (sent) AuthNote(it) else WriteError(retries.errorMessage(it, now, "reset", "owner-reset"))
        }
        AuthButton(
            if (busy) "Requesting…" else if (prior != null) "Email me a new reset link" else retries.label("reset", "Send reset link", now),
            enabled = email.isNotBlank() && !busy && (owner.code.isBlank() || prior != null) && retries.canRetry(action, now),
        ) {
            if (!retries.canRetry(action)) return@AuthButton
            val ticket = owner.begin() ?: return@AuthButton
            message = null
            sent = false
            val address = email.trim()
            scope.launch {
                try {
                    withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                        vm.repo.rawApi.requestReset(com.dossiermd.data.RequestResetRequest(address, prior_signin_code = prior))
                        true
                    } ?: throw java.io.InterruptedIOException("Reset request timed out")
                    if (owner.finish(ticket)) {
                        owner.clear()
                        sent = true
                        message = "If that email has an account, we've sent a reset link. Open it on this phone to choose a new password."
                        retries.clear(action)
                    }
                } catch (e: kotlinx.coroutines.CancellationException) {
                    throw e
                } catch (e: Exception) {
                    if (owner.current(ticket)) {
                        retries.record(action, e)
                        // TWIN: iOS AppRoot.LoginScreen reset deadline copy.
                        message = authRetryMessage(e) ?: if (e is java.io.InterruptedIOException) "DossierMD didn't answer in time. Try again."
                        else "Couldn't request a reset link. Your details are unchanged. Try again."
                    }
                } finally {
                    owner.finish(ticket)
                }
            }
        }
        TextButton(onClick = { owner.clear(); onPasteLink() }, modifier = Modifier.fillMaxWidth()) { Text(PASTE_RESET_LINK) }
    }
}

/** The link opens the app by itself on DossierMD's own servers; a self-hosted server's link (or a
 *  copied one) is pasted here and opens the same screen. */
@Composable
internal fun ResetLinkStep(vm: MainViewModel, onBack: () -> Unit) {
    var link by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    AuthStep(PASTE_RESET_LINK, onBack, "Copy the whole link from the email and paste it here.") {
        AuthField(RECOVERY_RESET_LINK_LABEL, link, { link = it; error = null }, KeyboardType.Uri)
        WriteError(error)
        AuthButton(RESET_USE_LINK, enabled = link.isNotBlank()) {
            when (val pasted = pastedResetLink(link, vm.apiEnv.baseUrl)) {
                is PastedResetLink.Ready -> PendingReset.open(pasted.link)
                is PastedResetLink.Refused -> error = pasted.message
            }
        }
    }
}

@Composable
private fun AuthField(
    label: String,
    value: String,
    onChange: (String) -> Unit,
    type: KeyboardType,
    contentType: ContentType? = null,
    enabled: Boolean = true,
) = DossierTextField(value, label, onChange, enabled = enabled, keyboardType = type, contentType = contentType)
