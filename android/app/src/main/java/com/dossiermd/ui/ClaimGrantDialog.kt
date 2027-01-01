package com.dossiermd.ui

import com.dossiermd.ui.design.OutlinedButton
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.dossiermd.data.*
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import org.json.JSONObject

// TWIN: web ClaimGrantDialog.tsx / lib/invites.ts ↔ iOS ClaimGrantDialog.swift.
internal fun claimGrantEligible(m: MembershipOut, issuerId: String, memberId: String): Boolean =
    m.user_id != issuerId && m.email_status == "verified" && m.pending_role == null &&
        m.role in setOf("owner", "admin", "member") && m.member_id != memberId

/** TWIN: web lib/invites.ts ↔ iOS ClaimGrantDialog.swift. */
internal const val PERSON_RESERVED_COPY =
    "This person kept a private journal under their previous login, so only that login can be linked to them again."

internal fun claimPermissionError(e: Throwable, mint: Boolean = false): String {
    // A quota refusal (a claim takes a login seat) keeps its fixed copy. Read (a peek)
    // before httpDetail. TWIN: web lib/invites.ts ↔ iOS ClaimGrantDialog.swift.
    quotaRefusalOf(e)?.let { return it }
    val http = e as? retrofit2.HttpException
    val detail = http?.let(::httpDetail).orEmpty()
    val obj = runCatching { JSONObject(detail) }.getOrNull()
    val reason = obj?.optString("code")?.takeIf { it.isNotBlank() } ?: detail.substringBefore(":")
    val message = obj?.optString("message") ?: detail
    return when {
        reason == "claim_unavailable" -> "This claim permission is missing or no longer available. Ask a family owner or admin for a new code."
        reason in setOf("person_has_login", "person_already_claimed") -> "That person is already linked to another login."
        reason == "self_not_empty" -> "Your current profile already has data of its own, so it can't be replaced automatically."
        reason == "person_reserved" -> PERSON_RESERVED_COPY
        reason == "person_linked" -> "This person is linked to their record in a connected family, so they can't be claimed here."
        http?.code() == 404 -> "This person is no longer available."
        reason == "claim_limit" -> "Too many claim attempts. Try again in a minute."
        http?.code() == 503 -> "Security checks are temporarily unavailable. Try again in 5 seconds."
        reason in setOf("reauth_changed", "reauthentication_required") -> "Your sign-in settings changed. Enter your password and code again."
        http?.code() == 429 -> "Too many security checks. Try again later."
        mint && reason == "password_required" -> "Enter your password to allow this claim."
        // Security review: a passkey-only account confirms a claim permission with its passkey too.
        mint && http?.code() == 400 && reason == "passkey_required" -> PASSKEY_REQUIRED
        mint && http?.code() == 400 && reason == "reauth_failed" -> RECENT_AUTH_FAILED
        mint && http?.code() in setOf(400, 403) && message.contains("password", true) -> "That password didn't match."
        mint && http?.code() in setOf(400, 403) && (message.contains("two-factor", true) || message.contains("code", true)) -> "Invalid code. Try again."
        mint -> "Could not create a claim code. Try again."
        http == null -> "We couldn't confirm whether your login was linked. Check this person before trying again."
        else -> "Could not complete the claim."
    }
}

@Composable
fun ClaimGrantDialog(repo: DossierMDRepository, session: Session, familyId: String, memberId: String, onDismiss: () -> Unit) {
    key(repo, session.me.id, familyId, memberId) {
        val owner = rememberSigninCodeState(repo, listOf(familyId, memberId))
        val dismissOwner: () -> Unit = { owner.clear(); onDismiss() }
        var retrySeconds by remember { mutableStateOf(0L) }
        LaunchedEffect(retrySeconds) { if (retrySeconds > 0) { kotlinx.coroutines.delay(retrySeconds * 1000); retrySeconds = 0 } }
        var refresh by remember { mutableStateOf(0) }
        val rosterInFlight = remember { mutableStateOf(true) }
        val factorInFlight = remember { mutableStateOf(true) }
        val roster by load(listOf(familyId, refresh), inFlight = rosterInFlight) { repo.api.memberships(familyId) }
        val factor by load(refresh, inFlight = factorInFlight) { repo.api.twofaStatus() }
        val reauth = rememberReauthPasskey(repo.api, me = session.me, twoFactorEnabled = factor?.getOrNull()?.enabled)
        // Read-safe: the dialog shows its own error when logins fail to load.
        val candidates = roster?.getOrNull().orEmpty().filter { claimGrantEligible(it, session.me.id, memberId) }
        var login by remember { mutableStateOf("") }
        var password by rememberUntilLock { "" }
        var code by rememberUntilLock { "" }
        var result by remember { mutableStateOf<ClaimGrantOut?>(null) }
        var recipient by remember { mutableStateOf("") }
        var cancel by remember { mutableStateOf(false) }
        var message by remember { mutableStateOf<String?>(null) }
        val context = LocalContext.current
        val sharing = rememberSharingAuth(repo, familyId)
        val write = rememberFormWrite(listOf(repo, session.me.id, familyId, memberId), failureMessage = { e, fallback ->
            if ((e as? retrofit2.HttpException)?.code() in setOf(400, 403, 409)) refresh++
            retrySeconds = (e as? retrofit2.HttpException)?.response()?.headers()?.get("Retry-After")?.toLongOrNull()?.coerceAtLeast(0) ?: 0
            if (e is LocalWriteRefusal || e is ReauthPasskeyRefusal) e.message ?: fallback
            else if (fallback == "Could not cancel claim permissions. Try again.") fallback else claimPermissionError(e, mint = true)
        })
        DisposableEffect(Unit) { onDispose { password = ""; code = ""; result = null } }
        val ready = !rosterInFlight.value && !factorInFlight.value && roster?.isSuccess == true && factor?.isSuccess == true
        FormSheet(
            page = true, busy = write.busy, asksToDiscard = result == null,
            onDismissRequest = { if (!write.busy) dismissOwner() },
            title = { Text("Allow a login to claim this person") },
            confirmButton = { OutlinedButton(enabled = !write.busy, onClick = dismissOwner) { Text("Close") } },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    MutedText("Choose the login that belongs to this person. They will use a one-time code to link their login to this record. You cannot authorize your own claim.")
                    val grant = result
                    if (grant != null) {
                        Text("Share this code only with $recipient. It expires in 24 hours and works once. This permission does not verify anyone's medical identity.")
                        Text("Claim code")
                        Text(grant.token)
                        TextButton(onClick = {
                            message = runCatching { copyShareText(context, "Claim code", grant.token, sensitive = true); "Claim code copied." }
                                .getOrElse { "Could not copy the code. Try again." }
                        }) { Text("Copy claim code") }
                        MutedText("This code is shown only once. If you lose it, cancel unused permissions and create a new code.")
                    } else {
                        when {
                            roster == null -> CircularProgressIndicator()
                            roster?.isFailure == true -> { MutedText("Couldn't load logins. Try again."); TextButton(onClick = { refresh++ }) { Text("Try again") } }
                            candidates.isEmpty() -> MutedText("There is no other verified login that can claim this person. Invite them to this family and confirm their access first.")
                        }
                        Text("Login")
                        val changed = com.dossiermd.ui.design.LocalFormChanged.current
                        candidates.forEach { m ->
                            Row {
                                RadioButton(selected = login == m.user_id, enabled = !write.busy, onClick = { changed(); login = m.user_id })
                                TextButton(enabled = !write.busy, onClick = { changed(); login = m.user_id }) { Text("${m.display_name} (${m.email})") }
                            }
                        }
                        DossierTextField(value = password, onChange = { password = it }, label = "Your password", password = true, enabled = !write.busy)
                        when {
                            factorInFlight.value || factor == null -> MutedText("Checking two-factor authentication…")
                            factor?.isFailure == true -> { MutedText("Couldn't check two-factor authentication. Try again."); TextButton(onClick = { refresh++ }) { Text("Try again") } }
                            factor?.getOrNull()?.enabled == true -> {
                                DossierTextField(value = code, onChange = { code = it }, label = "Authentication code", enabled = !write.busy)
                                MutedText("Use an authenticator code or an unused recovery code.")
                            }
                        }
                        ReauthPasskeyNote(reauth)
                        SigninCodeEntry(repo, owner, email = session.me.email, enabled = !write.busy, showFactor = false)
                        TextButton(enabled = !write.busy && !owner.busy && (owner.ready || retrySeconds == 0L) && ready && candidates.any { it.user_id == login } && password.isNotEmpty() && (factor?.getOrNull()?.enabled != true || code.isNotBlank()), onClick = {
                            val body = ClaimGrantCreate(login, password, code.trim().ifBlank { null })
                            recipient = candidates.first { it.user_id == login }.email
                            write.run("Could not create a claim code. Try again.", {
                                var retain = false
                                // With no sharing receipt the server asks for one before it looks at the password, so
                                // a mailed code waits for the send that counts. TWIN: web/iOS ClaimGrantDialog.
                                try { result = reauth.send(familyId) { passkey -> owner.attempt { proof ->
                                    var admission = proof
                                    sharing.runSharing { stepUp ->
                                        if (stepUp == null && admission != null)
                                            return@runSharing repo.api.createClaimGrant(familyId, memberId, body.copy(current_password = ""), null)
                                        val once = admission
                                        admission = null
                                        repo.api.createClaimGrant(familyId, memberId, body.copy(preauth_nonce = once?.nonce, attempt_grant = once?.grant,
                                            passkey_handle = passkey?.handle, passkey_assertion = passkey?.assertion), stepUp)
                                    }
                                } } }
                                // A passkey still owed keeps what was typed: the next Create adds the passkey.
                                catch (failure: Exception) { retain = authRetryMessage(failure) != null || isPasskeyRequired(failure) || failure is ReauthPasskeyRefusal; throw failure }
                                finally { if (!retain) { password = ""; code = "" } }
                            }, {}, deadlineMs = SHARING_WRITE_DEADLINE_MS)
                        }) { Text(if (write.busy && !cancel) "Creating claim code…" else "Create claim code") }
                    }
                    if (cancel) {
                        Text("Cancel all unused claim codes for this person?")
                        TextButton(enabled = !write.busy && retrySeconds == 0L, onClick = {
                            write.run("Could not cancel claim permissions. Try again.", { repo.api.revokeClaimGrants(familyId, memberId) }, {
                                result = null; password = ""; code = ""; cancel = false; message = "Unused claim codes have been cancelled."
                            })
                        }) { Text(if (write.busy) "Cancelling permissions…" else "Cancel permissions") }
                    } else TextButton(enabled = !write.busy, onClick = { cancel = true }) { Text("Cancel claim permissions") }
                    message?.let { Text(it) }
                    write.error?.let { WriteError(if (it == UNCONFIRMED_WRITE_MESSAGE) "Could not create a claim code. Try again." else it) }
                }
            },
        )
    }
}


// TWIN: web lib/invites.ts ↔ iOS ClaimGrantDialog.swift.
internal fun personDepartureMessage(body: String): String? {
    val detail = runCatching { JSONObject(body).opt("detail") }.getOrNull()
    val reason = (detail as? JSONObject)?.optString("code") ?: (detail as? String)?.substringBefore(":")
    return if (reason == "person_has_login") "This person has their own login. They can leave this family from Settings → Families and choose what stays."
    else serverDetail(body)
}
