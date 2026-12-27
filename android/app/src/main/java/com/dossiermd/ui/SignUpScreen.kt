package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.autofill.ContentType
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.AccountAcceptanceRequest
import com.dossiermd.data.AccountPolicyOut
import com.dossiermd.data.ResendSignupRequest
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.DossierTextField
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/** Fallback copy, byte-identical to web RegisterPage / EmailCodeStep. */
const val SIGNUP_FAILED = "Could not create your account."

/** A code that no longer works because a newer sign-up for the address replaced this one.
 *  TWIN: web pages/RegisterPage.tsx ↔ iOS Screens/SignUpScreen.swift. */
const val SIGNUP_REPLACED =
    "A newer sign-up for this address replaced yours, so that code no longer works. Select Create account to get a new code."

/** Shown under the password after a code step refused it. Byte-identical to web. */
const val SIGNUP_RESTART_HINT = "Choose a different password, then restart signup to get a new code."

/** After the recovery phrase of an account this device could not keep signed in. TWIN: iOS
 *  Screens/SignUpScreen.swift `SIGNUP_SIGN_IN_AFTER`. */
const val SIGNUP_SIGN_IN_AFTER = "Your account was created. Sign in to continue."

/**
 * What a refused sign-up says, and whether the code step is over. Read from DossierMD's own
 * refusal by `detail.code`, never by its words. TWIN: web pages/RegisterPage.tsx (the code step's
 * `onSubmit` and the form's `onSubmit`) ↔ iOS Screens/SignUpScreen.swift `signUpFailure`.
 */
internal data class SignUpFailure(
    /** The form-level line, or null when the failure belongs to a field. */
    val message: String?,
    /** The pending sign-up is spent or no longer this form's: back to the form, keys wiped. */
    val restart: Boolean = false,
    /** A refused password: shown under the password field. */
    val passwordIssue: String? = null,
    /** The terms changed since the form loaded them: read them again before another try. */
    val reloadPolicy: Boolean = false,
)

private fun detailMessage(detail: com.google.gson.JsonElement?): String? = when {
    detail == null -> null
    detail.isJsonPrimitive && detail.asJsonPrimitive.isString -> detail.asString
    detail.isJsonObject -> detail.asJsonObject.get("message")?.takeIf { it.isJsonPrimitive }?.asString
    else -> null
}

internal fun signUpFailure(error: Throwable, atCodeStep: Boolean): SignUpFailure {
    authRetryMessage(error)?.let { return SignUpFailure(it) }
    val http = error as? retrofit2.HttpException
        ?: return SignUpFailure(if (OfflinePolicy.isUnreachable(error)) CANNOT_REACH else SIGNUP_FAILED)
    val detail = com.dossiermd.data.peekErrorDetail(http)
    val code = com.dossiermd.data.errorDetailCode(http)
    AuthMessages.passwordPolicyError(error)?.let { return SignUpFailure(null, restart = atCodeStep, passwordIssue = it.message) }
    if (OfflinePolicy.isUnreachable(error)) return SignUpFailure(CANNOT_REACH)
    if (http.code() == 400) when (code) {
        "account_policy_changed" -> return SignUpFailure(detailMessage(detail) ?: SIGNUP_FAILED, restart = atCodeStep, reloadPolicy = true)
        "password_mismatch" -> return SignUpFailure(SIGNUP_REPLACED, restart = true)
        "signup_unavailable", "email_code_required" -> return SignUpFailure(detailMessage(detail) ?: SIGNUP_FAILED, restart = true)
    }
    if (atCodeStep) return SignUpFailure(codeErrorMessage(error) ?: SIGNUP_FAILED)
    return SignUpFailure(detailMessage(detail) ?: SIGNUP_FAILED)
}

/** The acceptance a sign-up sends: the versions of the policy the person read, this device's zone. */
internal fun signUpAcceptance(policy: AccountPolicyOut, age: Boolean, terms: Boolean, health: Boolean): AccountAcceptanceRequest? =
    if (!age || !terms || !health) null else AccountAcceptanceRequest(
        age_confirmed = true,
        health_consent_version = policy.health_consent_version,
        health_data_consent = true,
        privacy_version = policy.privacy_version,
        terms_accepted = true,
        terms_version = policy.terms_version,
        timezone = java.time.ZoneId.systemDefault().id,
    )

/**
 * "Create account": the form, the emailed code and the recovery phrase, shown once.
 * The account's keys and the recovery phrase are made on this device and the password is never
 * sent ([com.dossiermd.data.DossierMDRepository.startSignup]). The terms come live from
 * `GET /auth/account-policy`; a server that takes invitations only says so instead of asking.
 * TWIN: web pages/RegisterPage.tsx + components/AccountAcceptanceFields.tsx ↔ iOS
 * Screens/SignUpScreen.swift.
 */
@Composable
internal fun SignUpScreen(vm: MainViewModel, onClose: () -> Unit) {
    val scope = rememberCoroutineScope()
    val uri = LocalUriHandler.current
    val retries = rememberAuthRetryState("signup")
    val retryNow = authRetryNow()
    var policy by remember { mutableStateOf<AccountPolicyOut?>(null) }
    var policyError by remember { mutableStateOf(false) }
    var policyRead by remember { mutableStateOf(0) }
    var name by remember { mutableStateOf("") }
    var space by remember { mutableStateOf("") }
    var country by remember { mutableStateOf("") }
    var email by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var age by remember { mutableStateOf(false) }
    var terms by remember { mutableStateOf(false) }
    var health by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var passwordIssue by remember { mutableStateOf<String?>(null) }
    var restartHint by remember { mutableStateOf(false) }
    var code by remember { mutableStateOf("") }
    var resent by remember { mutableStateOf(false) }
    // Two short pages: who and where, then the sign-in details and the agreements.
    var signInPage by remember { mutableStateOf(false) }

    LaunchedEffect(policyRead) {
        policyError = false
        val read = runCatching { withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) { vm.repo.rawApi.accountPolicy() } }.getOrNull()
        if (read == null) policyError = true
        else {
            // New versions are new statements: they are agreed to afresh.
            if (policy != null && policy != read) { age = false; terms = false; health = false }
            policy = read
        }
    }

    fun back() {
        vm.signupPending?.wipe()
        vm.signupPending = null
        code = ""
        resent = false
    }

    fun apply(failure: SignUpFailure) {
        if (failure.restart) back()
        if (failure.reloadPolicy) policyRead++
        failure.passwordIssue?.let { passwordIssue = it; restartHint = vm.signupPending == null && failure.restart }
        error = failure.message
    }

    // A refused finish, read from the view model so it is shown after a rotation too.
    LaunchedEffect(vm.signupFinishFailure) {
        val failure = vm.signupFinishFailure ?: return@LaunchedEffect
        vm.signupFinishFailure = null
        if (failure.step.needsCode) {
            if (!retries.record("confirm", failure.error)) apply(signUpFailure(failure.error, atCodeStep = true))
        } else {
            failure.step.wipe()
            if (!retries.record("register", failure.error)) apply(signUpFailure(failure.error, atCodeStep = false))
        }
    }

    vm.signupDone?.let { outcome ->
        RecoveryPhraseResultDialog(phrase = outcome.recoveryPhrase, title = "Save your recovery phrase", onAcknowledged = {
            vm.signedUp(outcome)
        })
        return
    }

    val step = vm.signupPending
    val leaveApp = leaveApp()
    AuthStep(
        title = if (step != null) "Check your email" else if (signInPage) "How you'll sign in" else "Create your space",
        onBack = if (step != null) ::back else if (signInPage) ({ signInPage = false; error = null }) else onClose,
        intro = when {
            step != null -> codeSentCopy(step.email)
            signInPage -> null
            else -> "Your medical data is encrypted with a key unique to your family."
        },
        backEnabled = !busy && !vm.signupFinishing,
        systemBack = if (step != null) leaveApp else if (signInPage) ({ signInPage = false; error = null }) else onClose,
    ) {
        if (step != null) {
            DossierTextField(code, label = "Code", onChange = { code = normalizeCode(it).take(CODE_LENGTH); error = null },
                enabled = !busy, keyboardType = KeyboardType.Number, modifier = Modifier.fillMaxWidth().testTag("signup.code"))
            error?.let { ErrorLine(it) }
            Button(
                enabled = !busy && !vm.signupFinishing && isCompleteCode(code) && retries.canRetry("confirm", retryNow),
                onClick = {
                    error = null
                    // No deadline here: once the finish is accepted the phrase must come back, and
                    // the request has its own network timeouts.
                    vm.finishSignup(step, code)
                },
                modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp).testTag("signup.confirm"),
                shape = RoundedCornerShape(12.dp),
                colors = authButtonColors(),
            ) { Text(retries.label("confirm", "Continue", retryNow), style = MaterialTheme.typography.titleMedium) }
            LaunchedEffect(resent) {
                if (resent) {
                    delay(30_000)
                    resent = false
                }
            }
            TextButton(enabled = !busy && !resent, onClick = {
                busy = true
                scope.launch {
                    try {
                        vm.repo.rawApi.resendSignup(ResendSignupRequest(step.email))
                        resent = true
                        error = null
                    } catch (e: kotlinx.coroutines.CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        error = codeErrorMessage(e) ?: SIGNUP_FAILED
                    } finally {
                        busy = false
                    }
                }
            }) { Text(if (resent) "Code sent — check your inbox" else RESEND_COPY) }
            if (resent) {
                Text(
                    "Code sent. You can request another in 30 seconds.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                )
            }
            TextButton(enabled = !busy && !vm.signupFinishing, onClick = ::back) { Text("Use a different email") }
            return@AuthStep
        }

        val terms0 = policy
        when {
            terms0 == null && policyError -> {
                ErrorLine(CANNOT_REACH)
                TextButton(onClick = { policyRead++ }) { Text("Try again") }
            }
            terms0 == null -> MutedText("Loading…")
            terms0.signup_closed_message != null ->
                Text(terms0.signup_closed_message, modifier = Modifier.testTag("signup.closed"))
            !signInPage -> {
                DossierTextField(name, label = "Your name", onChange = { name = it }, enabled = !busy, contentType = ContentType.PersonFullName, modifier = Modifier.fillMaxWidth())
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    DossierTextField(space, label = "What should we call your space?", onChange = { space = it }, enabled = !busy, modifier = Modifier.fillMaxWidth())
                    MutedText("e.g. your surname or “The Marshalls”. You can add more later.")
                }
                SearchablePickerField(label = "Country", value = country, options = COUNTRIES, keywords = COUNTRY_ALIASES,
                    onPick = { country = it }, placeholder = "Search countries…", enabled = !busy,
                    supportingText = "Where you live. Affects regional defaults and which features are available.")
                // A refused sign-up after a rotation comes back to this page, with its reason.
                (error ?: passwordIssue)?.let { ErrorLine(it) }
                AuthButton("Continue", enabled = name.isNotBlank() && space.isNotBlank() && country.isNotBlank(), modifier = Modifier.testTag("signup.next")) { error = null; signInPage = true }
                TextButton(onClick = onClose, modifier = Modifier.fillMaxWidth()) { Text("Already have an account? Sign in") }
            }
            else -> {
                DossierTextField(email, label = "Email", onChange = { email = it }, enabled = !busy,
                    keyboardType = KeyboardType.Email, contentType = ContentType.EmailAddress, modifier = Modifier.fillMaxWidth())
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    DossierTextField(password, label = "Password", onChange = { password = it; passwordIssue = null }, enabled = !busy,
                        password = true, keyboardType = KeyboardType.Password, contentType = ContentType.NewPassword, modifier = Modifier.fillMaxWidth())
                    Text(passwordIssue ?: AuthMessages.PASSWORD_HINT, style = MaterialTheme.typography.bodySmall,
                        color = if (passwordIssue != null) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                }
                if (restartHint) MutedText(SIGNUP_RESTART_HINT)
                Column {
                    AcceptanceRow(terms0.age_statement, age, !busy) { age = it }
                    AcceptanceRow(terms0.terms_statement, terms, !busy) { terms = it }
                    AcceptanceRow(terms0.health_consent_statement, health, !busy) { health = it }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    terms0.terms_url?.let(::safeAuthorizeUrl)?.let { url -> TextButton(onClick = { uri.openUri(url) }) { Text("Terms") } }
                    terms0.privacy_url?.let(::safeAuthorizeUrl)?.let { url -> TextButton(onClick = { uri.openUri(url) }) { Text("Privacy policy") } }
                }
                error?.let { ErrorLine(retries.errorMessage(it, retryNow, "register")) }
                val acceptance = signUpAcceptance(terms0, age, terms, health)
                val ready = name.isNotBlank() && space.isNotBlank() && country.isNotBlank() && email.isNotBlank() &&
                    password.isNotEmpty() && acceptance != null
                Button(
                    enabled = ready && !busy && !vm.signupFinishing && retries.canRetry("register", retryNow),
                    onClick = {
                        val accepted = acceptance ?: return@Button
                        busy = true
                        error = null
                        passwordIssue = null
                        scope.launch {
                            try {
                                val started = withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                                    vm.repo.startSignup(email, password, name, space, country, accepted)
                                } ?: throw java.io.InterruptedIOException("sign-up timed out")
                                retries.clear("register")
                                restartHint = false
                                if (started.needsCode) {
                                    vm.signupPending = started
                                } else {
                                    vm.finishSignup(started, emailCode = null)
                                }
                            } catch (e: kotlinx.coroutines.CancellationException) {
                                throw e
                            } catch (pin: com.dossiermd.data.ServerPinConfirmationRequiredException) {
                                // The same "Verify server security keys" prompt sign-in uses; the
                                // person starts again once they have confirmed.
                                vm.promptServerPin(pin.check) {}
                                onClose()
                            } catch (e: Exception) {
                                if (!retries.record("register", e)) apply(signUpFailure(e, atCodeStep = false))
                            } finally {
                                busy = false
                            }
                        }
                    },
                    modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp).testTag("signup.submit"),
                    shape = RoundedCornerShape(12.dp),
                    colors = authButtonColors(),
                ) { Text(retries.label("register", if (restartHint) "Restart signup" else "Create account", retryNow), style = MaterialTheme.typography.titleMedium) }
            }
        }
    }
}

@Composable
private fun AcceptanceRow(statement: String, checked: Boolean, enabled: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        verticalAlignment = Alignment.CenterVertically,
        modifier = Modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .toggleable(value = checked, enabled = enabled, role = Role.Checkbox, onValueChange = onChange),
    ) {
        Checkbox(checked = checked, onCheckedChange = null, enabled = enabled, modifier = Modifier.offset(x = (-12).dp))
        Text(statement, style = MaterialTheme.typography.bodyMedium)
    }
}

@Composable
private fun ErrorLine(text: String) {
    Text(text, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall,
        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Assertive })
}
