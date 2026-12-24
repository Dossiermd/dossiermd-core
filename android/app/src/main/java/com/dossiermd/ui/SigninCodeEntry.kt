package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.*
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.SigninLinkExchangeRequest
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.DossierTextField
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout

// TWIN: web/src/components/OwnerCodeFields.tsx ↔ iOS SigninCodeEntry. Every consuming form passes proof explicitly.
@Composable
internal fun rememberSigninCodeState(repo: DossierMDRepository, scopeKey: Any? = null): SigninCodeState {
    val boundary by repo.tokens.sessionBoundary.collectAsState()
    val state = remember(repo, scopeKey, boundary) { SigninCodeState(repo.tokens::sessionOwnerGeneration, login = { repo.tokens.formEpoch.value }) }
    DisposableEffect(state) { onDispose { state.clear() } }
    return state
}

/** Sends one of the two requests: `true` exchanges the typed code, `false` asks for the email. */
@Composable
internal fun rememberSigninCodeSubmit(
    repo: DossierMDRepository,
    state: SigninCodeState,
    email: String?,
    stage: String,
    enabled: Boolean,
): (exchange: Boolean) -> Unit {
    val scope = rememberCoroutineScope()
    val boundary by repo.tokens.sessionBoundary.collectAsState()
    // A login address edit, lock, sign-out, environment switch or replacement session retires answers.
    state.bind(email.orEmpty(), stage)
    LaunchedEffect(boundary) { state.bind(email.orEmpty(), stage) }
    fun submit(exchange: Boolean) {
        val action = if (exchange) "exchange" else "request"
        if (!enabled || !state.retries.canRetry(action)) return
        val code = if (exchange) AuthMessages.normalizeSigninCode(state.code) ?: return else null
        val ticket = state.begin() ?: return
        val nonce = state.nonce
        state.message = null; state.messageAction = null
        scope.launch {
            try {
                withTimeout(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                    val address = email?.trim() ?: repo.rawApi.me().email
                    if (!state.current(ticket)) return@withTimeout
                    if (exchange) {
                        val response = repo.exchangeSigninLink(SigninLinkExchangeRequest(nonce, stage, email = address, code = code))
                        state.accept(ticket, response)
                    } else {
                        repo.requestSigninLink(address)
                        if (state.finish(ticket)) { state.messageAction = null; state.message = EMAIL_LINK_REQUESTED; state.entryOpen = true }
                    }
                }
            } catch (failure: Exception) {
                if (failure is CancellationException && failure !is kotlinx.coroutines.TimeoutCancellationException) throw failure
                if (state.current(ticket)) {
                    state.retries.record(action, failure)
                    state.messageAction = action
                    state.message = authRetryMessage(failure) ?: if (exchange) "That sign-in code couldn't be used. Request a new link or reset your password." else "Couldn't request a sign-in link. Try again."
                }
            } finally { state.finish(ticket) }
        }
    }
    return ::submit
}

/** What the last request of [state] came to. */
@Composable
internal fun SigninCodeMessage(state: SigninCodeState, now: Double) {
    state.message?.let { message ->
        val displayed = state.messageAction?.let { state.retries.errorMessage(message, now, it) } ?: message
        // Without an action to blame it is news (sent, accepted), not a failure.
        val failed = state.messageAction != null
        FormActionMessage(error = displayed.takeIf { failed && it.isNotBlank() }, blockedReason = displayed.takeIf { !failed })
    }
}

@Composable
internal fun SigninCodeEntry(
    repo: DossierMDRepository,
    state: SigninCodeState,
    email: String? = null,
    stage: String = "reauth",
    enabled: Boolean = true,
    showFactor: Boolean = true,
) {
    val now = authRetryNow()
    val submit = rememberSigninCodeSubmit(repo, state, email, stage, enabled)
    Column {
        TextButton(enabled = enabled && !state.busy && email?.isBlank() != true && state.retries.canRetry("request", now), onClick = { submit(false) }) { Text("Email me a sign-in link") }
        TextButton(enabled = enabled && !state.busy, onClick = { state.entryOpen = true }) { Text("Enter sign-in code") }
        if (state.entryOpen) {
            Text(EMAIL_ALTERNATIVE)
            DossierTextField(state.code, onChange = { state.code = it }, label = "Sign-in code", enabled = enabled && !state.busy)
            OutlinedButton(enabled = enabled && !state.busy && email?.isBlank() != true && AuthMessages.normalizeSigninCode(state.code) != null && state.retries.canRetry("exchange", now), onClick = { submit(true) }) { Text("Continue") }
        }
        if (state.entryOpen || state.busy || state.ready) TextButton(enabled = enabled, onClick = { state.clear() }) { Text("Cancel sign-in code") }
        if (stage == "reauth" && state.ready && showFactor) DossierTextField(state.factor,
            label = "Authenticator or recovery code (if enabled)", onChange = { state.factor = it }, enabled = enabled && !state.busy)
        SigninCodeMessage(state, now)
    }
}
