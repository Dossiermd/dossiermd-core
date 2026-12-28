package com.dossiermd.ui

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.FamilyKeyChange
import com.dossiermd.data.FlagResolution
import com.dossiermd.data.ResetHoldCancelRequest
import com.dossiermd.data.StepUpPasskeys
import androidx.compose.ui.platform.LocalContext
import android.widget.Toast
import com.dossiermd.data.SecurityActivityOut
import com.dossiermd.data.Session
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

// TWIN: web/src/lib/securityActivity.ts ↔ ios/DossierMD/UI/SecurityActivity.swift.
// Exact copy: tests/fixtures/security_activity_v1.json. An action a newer server adds reads as
// the fallback, never as its raw name.
const val SECURITY_ACTIVITY_FALLBACK = "Account activity"
val SECURITY_ACTIVITY_LABELS = mapOf(
    "login" to "Signed in",
    "login_unknown_device" to "Signed in on a new device",
    "login_failed" to "Failed sign-in attempt",
    "twofa_verify_failed" to "Failed second sign-in step",
    "twofa_enable" to "Turned on authenticator app",
    "twofa_disable" to "Turned off authenticator app",
    "twofa_recovery_reissue" to "Created new recovery codes",
    "passkey_create" to "Added a passkey",
    "passkey_delete" to "Removed a passkey",
    "logout" to "Signed out",
    "device_revoke" to "Signed out a device",
    "session_reuse" to "Signed out for your safety",
    "password_change" to "Changed password",
    "email_change" to "Changed email address",
    "password_reset_held" to "Password reset put on hold",
    "password_reset_hold_released" to "Held password reset took effect",
    "password_reset_hold_cancelled" to "Cancelled a password reset",
    "account_rescued" to "Secured account from an email link",
    "api_token_create" to "Created an API token",
    "api_token_revoke" to "Removed an API token",
    "invitation_create" to "Invited someone to your family",
    "invitation_resend" to "Sent an invitation again",
    "share_link_create" to "Shared a document link",
    "report_link_create" to "Shared a report link",
    "intake_link_create" to "Created a form link",
    "report_schedule_create" to "Scheduled a report email",
    "share_create" to "Shared a record with another family",
    "connection_request" to "Asked to connect with a family",
    "connection_respond" to "Answered a connection request",
    "claim_grant_create" to "Let someone claim a person",
    "break_glass_grant" to "Set up emergency access",
)

fun securityActivityLabel(action: String): String = SECURITY_ACTIVITY_LABELS[action] ?: SECURITY_ACTIVITY_FALLBACK

internal const val SECURITY_ACTIVITY_PAGE = 50

/** The `before` cursor of the page after this one; null when this was the last. A short page ends
 *  the history. TWIN: web SecurityActivityCard getNextPageParam ↔ iOS securityActivityCursor. */
internal fun securityActivityCursor(page: List<SecurityActivityOut>): String? =
    page.lastOrNull()?.id?.takeIf { page.size >= SECURITY_ACTIVITY_PAGE }

/** What a row says under its label: the time in the account's format, then client, then IP. */
internal fun securityActivityLines(row: SecurityActivityOut): List<String> = listOfNotNull(
    fmtDateTime(row.at),
    row.client?.takeIf { it.isNotEmpty() },
    row.ip?.takeIf { it.isNotEmpty() }?.let { deviceIpLine(it, "direct") },
)

/** The person's own account history. TWIN: web SecurityCards.tsx ↔ iOS UI/SecurityActivity.swift. */
@Composable
internal fun SecurityActivityCard(repo: DossierMDRepository, accountId: String) = key(repo, accountId, sessionGeneration(repo)) {
    val scope = rememberCoroutineScope()
    var retry by remember { mutableStateOf(0) }
    val first by load(retry) { repo.api.securityActivity(SECURITY_ACTIVITY_PAGE) }
    val more = remember { mutableStateListOf<SecurityActivityOut>() }
    var cursor by remember { mutableStateOf<String?>(null) }
    var moreBusy by remember { mutableStateOf(false) }
    var moreFailed by remember { mutableStateOf(false) }
    LaunchedEffect(first) {
        more.clear()
        cursor = first?.getOrNull()?.let(::securityActivityCursor)
        moreFailed = false
    }
    fun loadMore() {
        val before = cursor ?: return
        if (moreBusy) return
        moreBusy = true
        moreFailed = false
        scope.launch {
            try {
                val page = boundedRead { repo.api.securityActivity(SECURITY_ACTIVITY_PAGE, before) }.getOrThrow()
                more.addAll(page)
                cursor = securityActivityCursor(page)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                moreFailed = true
            } finally {
                moreBusy = false
            }
        }
    }
    SectionCard("Recent activity") {
        MutedText("Sign-ins and changes to your account. If you don't recognise one, change your password and review your devices.")
        ListState(
            first,
            empty = "No activity recorded yet.",
            loadingLabel = "Loading your account activity",
            errorContent = { error ->
                ListReadError(
                    title = "Couldn't load your account activity.",
                    description = "Nothing has been lost — this only reads what is already saved.",
                    error = error,
                    attemptedAt = null,
                    onRetry = { retry++ },
                )
            },
        ) { rows ->
            (rows + more).forEach { row ->
                RowItem(securityActivityLabel(row.action), securityActivityLines(row).joinToString("\n"))
            }
            if (moreFailed) {
                WriteError("Couldn't load more activity.")
                TextButton(onClick = { loadMore() }) { Text("Try again") }
            } else if (cursor != null) {
                OutlinedButton(enabled = !moreBusy, onClick = { loadMore() }, modifier = Modifier.fillMaxWidth()) {
                    Text("Show more")
                }
            }
        }
    }
}

/** A 72-hour recovery gave a device this person's family keys. It stays until the keys change: no
 *  cancel, and no finished reset, takes the copy back. So it has no "dismiss".
 *  TWIN: web SecurityCards.tsx ↔ iOS UI/SecurityActivity.swift. */
@Composable
internal fun KeysReleasedNotice(session: Session) {
    val changeOff = session.flagResolution == FlagResolution.RESOLVED && !session.operatorFlag(FamilyKeyChange.FLAG)
    for ((familyId, releasedAt, canChange) in session.me.keys_released.orEmpty()) SectionCard(tone = Tone.CLAY) {
        val family = session.me.units.firstOrNull { it.id == familyId }?.name ?: "your family"
        Text(keysReleasedNotice(fmtDate(releasedAt), family, familyId == session.activeFamilyId, canChange, changeOff))
    }
}

/** A held password reset, and the one way to stop it from here. The rescue link in the mail opens
 *  on the web. Cancelling proves it's you: the password, or a passkey older than the
 *  reset, through the canonical re-auth prompt. TWIN: web SecurityCards.tsx ↔ iOS UI/SecurityActivity.swift. */
@Composable
internal fun ResetHoldBanner(vm: MainViewModel, releaseAt: String?, passkeys: StepUpPasskeys? = null, kind: String? = null) {
    // `/me.reset_hold_kind`; an older server sends no kind, and a release time alone is a reset
    // hold. The sentence and button come from the recovery twin (`ui/RecoveryEscrow.kt` holdBanner).
    val holdKind = kind ?: if (releaseAt != null) "reset" else null
    val banner = holdBanner(holdKind, releaseAt?.let { fmtDateTime(it) }) ?: return
    // Set by the answer of the cancel; [KeysReleasedNotice] stays on the page with the next step.
    var keysReleased by remember { mutableStateOf(false) }
    val write = rememberFormWrite(releaseAt to holdKind)
    val context = LocalContext.current
    val adapter = remember(passkeys) { passkeys ?: StepUpPasskeys.platform(context) }
    var proving by remember { mutableStateOf(false) }
    val owner = rememberSigninCodeState(vm.repo)
    /** Exactly one proof: [password], or (null) a passkey assertion begun under the active family.
     *  The owner admission is taken after the ceremony, as web's `owner.take()`. */
    fun cancel(password: String?) {
        write.run(RESET_HOLD_CANCEL_FAILED, write = {
            try {
                try {
                    val passkey = if (password != null) null else reauthPasskeyProof(vm.repo.api,
                        (vm.auth as? AuthState.LoggedIn)?.session?.activeFamilyId ?: throw ReauthPasskeyRefusal(RECENT_AUTH_FAILED), adapter)
                    owner.attempt { proof ->
                        keysReleased = vm.repo.api.cancelResetHold(ResetHoldCancelRequest(current_password = password,
                            passkey_handle = passkey?.handle, passkey_assertion = passkey?.assertion,
                            preauth_nonce = proof?.nonce, attempt_grant = proof?.grant)).keys_released
                    }
                }
                // Either way /me knows whether a hold is still waiting.
                finally { withContext(NonCancellable) { runCatching { vm.refreshProfile() } } }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                throw IllegalStateException(reauthRefusalMessage(e) ?: friendlyWriteError(e, RESET_HOLD_CANCEL_FAILED), e)
            }
        }, onSuccess = {
            proving = false
            Toast.makeText(context, when {
                keysReleased -> RecoveryEscrowCopy.cancelled_keys_released
                holdKind == "reset" -> RecoveryEscrowCopy.cancelled_reset
                else -> RecoveryEscrowCopy.cancelled_recovery
            }, Toast.LENGTH_LONG).showUnlessLocked()
        }, deadlineMs = SHARING_WRITE_DEADLINE_MS)
    }
    SectionCard(tone = Tone.CLAY) {
        Text(banner.text, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        if (!proving) WriteError(write.error)
        OutlinedButton(
            enabled = !write.busy && !OfflineState.offline,
            onClick = { write.clear(); proving = true },
            modifier = Modifier.fillMaxWidth(),
        ) { Text(banner.button) }
    }
    if (proving) RecentAuthDialog(
        factorRequired = false,
        busy = write.busy,
        error = write.error,
        passwordEnabled = !owner.busy,
        passkeyEnabled = !owner.busy,
        onPassword = { password, _ -> cancel(password) },
        onPasskey = { _ -> cancel(null) },
        onCancel = { if (!write.busy) { write.clear(); owner.clear(); proving = false } },
        ownerCode = { SigninCodeEntry(vm.repo, owner, enabled = !write.busy, showFactor = false) },
        description = RESET_HOLD_PROOF_REQUIRED,
    )
}
