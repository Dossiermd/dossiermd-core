package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.FamilyKeyBlock
import com.dossiermd.data.Session
import com.dossiermd.data.VaultUnlockPrompt
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.security.VaultCustody
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.theme.Space
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/** Copy twins: web `components/FamilyKeyGate.tsx` ↔ iOS `UI/FamilyKeyGate.swift`, pinned by
 *  tests/fixtures/family_key_gate_v1.json. */
internal object FamilyKeyGateCopy {
    const val WAITING_TITLE = "Waiting for a family owner to share access"
    const val WAITING_BODY = "You're signed in, and your account is set up. The records for this family open once an owner or admin shares access with you. They can do that in DossierMD on the web, from Users, under Logins and invitations."
    const val WAITING_STILL = "Access hasn't been shared yet."
    const val CHECK_FAILED = "We couldn't check right now. Try again."
    const val CHECK_AGAIN = "Check again"
    const val UNREADABLE_TITLE = "This family's records can't be opened on this device"
    const val UNREADABLE_BODY = "The key that was saved for you didn't open. Your other families aren't affected. Try again with your password. If that doesn't help, ask an owner of this family to change its keys. If you're the only owner, reset your password with your recovery phrase."
    const val TRY_AGAIN = "Try again"
    const val CHOOSE_TITLE = "Whose records do you want to open?"
    const val CHOOSE_BODY = "You're offline, and the copy saved on this device doesn't say which person you are. Choose someone to open their records."
    const val CHOOSE_EMPTY = "The copy saved on this device has no people in it yet. Connect to the internet to load your records."
}

/** Pages that work without the family's records: the menu, the login's own account, help and support. */
private val OPEN_ROUTES = setOf(
    MORE_ROUTE, Dest.Settings.route, SETTINGS_ROUTE, Dest.Security.route, Dest.SignInProtection.route,
    Dest.Devices.route, Dest.Audit.route, Dest.Help.route,
    Dest.Support.route, "support/{ticketId}",
)

/** Why the pages of [familyId] can only show load errors, or null. Offline the saved copy still shows. */
internal fun familyKeyBlock(familyId: String): FamilyKeyBlock? =
    if (OfflineState.offline) null else VaultUnlockPrompt.blockOf(familyId)

internal fun familyKeyGated(route: String, familyId: String): Boolean =
    route !in OPEN_ROUTES && familyKeyBlock(familyId) != null

/** Which person this login is was not read yet, and nobody is chosen. */
internal fun nobodyKnown(session: Session): Boolean = session.selfUnknown && ActivePerson.standInId == null

/** While [nobodyKnown], a page would take the first person instead, so none opens. */
internal fun selfPending(route: String, session: Session): Boolean =
    route !in OPEN_ROUTES && nobodyKnown(session)

/** The login's own person, or the one chosen in their place: who a new entry falls back to. */
internal val Session.defaultPersonId: String? get() = selfMemberId ?: ActivePerson.standInId.takeIf { selfUnknown }

/** In place of a page while [selfPending]: the password, when the family's key needs it. Then the
 *  shell reads the session again by itself; when that takes too long, it can be asked for. Offline
 *  the person chooses whose saved records to open. TWIN: iOS `SelfPendingPage`. */
@Composable
internal fun SelfPendingPage(repo: DossierMDRepository, familyId: String, onChoose: (String) -> Unit, onRetry: () -> Unit) {
    if (OfflineState.offline) return ChoosePersonPage(repo, familyId, onChoose, onRetry)
    val asks = VaultUnlockPrompt.needed(familyId) != null
    var tries by remember { mutableIntStateOf(0) }
    var late by remember { mutableStateOf(false) }
    LaunchedEffect(tries, asks) {
        late = false
        delay(OfflinePolicy.READ_DEADLINE_MS)
        late = true
    }
    if (asks) {
        ScreenColumn(KeyChangeCopy.PROMPT_TITLE) {
            MutedText(KeyChangeCopy.PROMPT_BODY)
            Button(onClick = VaultUnlockPrompt::show, modifier = Modifier.testTag("keys.pending.password")) {
                Text(KeyChangeCopy.PROMPT_BANNER_ACTION)
            }
        }
        return
    }
    ScreenColumn(SELF_PENDING_TITLE) {
        if (late) {
            SectionReadError(readFailureMessage(ReadFailure(ReadFailureKind.UNAVAILABLE)), onRetry = {
                tries++
                onRetry()
            }, retryLabel = "Try again")
        } else {
            ListReadLoading(SELF_PENDING_TITLE)
        }
    }
}

internal const val SELF_PENDING_TITLE = "Loading your records"

/** TWIN: iOS `ChoosePersonPage`. */
@Composable
private fun ChoosePersonPage(repo: DossierMDRepository, familyId: String, onChoose: (String) -> Unit, onRetry: () -> Unit) {
    var tries by remember { mutableIntStateOf(0) }
    val saved by load(familyId to tries) { repo.api.members(familyId) }
    // Read-safe: without people there is nobody to choose, and the page says that the read failed.
    val everyone = saved?.getOrNull().orEmpty()
    // New entries go to the chosen person, so people shared from another family are offered only
    // when there is nobody else to open.
    val people = everyone.filter { it.linked_unit_name == null }.ifEmpty { everyone }
    ScreenColumn(if (people.isEmpty()) SELF_PENDING_TITLE else FamilyKeyGateCopy.CHOOSE_TITLE) {
        when {
            saved == null -> ListReadLoading(SELF_PENDING_TITLE)
            people.isEmpty() -> SectionReadError(
                if (saved?.isSuccess == true) FamilyKeyGateCopy.CHOOSE_EMPTY else readFailureMessage(ReadFailure(ReadFailureKind.UNAVAILABLE)),
                onRetry = {
                    tries++
                    onRetry()
                },
                retryLabel = "Try again",
            )
            else -> {
                MutedText(FamilyKeyGateCopy.CHOOSE_BODY)
                SectionCard {
                    people.forEachIndexed { index, person ->
                        RowItem(
                            person.display_name,
                            person.linked_unit_name?.let { "Shared from $it" },
                            onClick = { onChoose(person.id) },
                            leading = { MemberAvatar(repo, familyId, person.id, person.display_name, person.has_photo, size = Space.iconTile, photoScanStatus = person.photo_scan_status) },
                            showDivider = index < people.lastIndex,
                        )
                    }
                }
            }
        }
    }
}

/**
 * Ask the server why this phone lacks the current key for [familyId], until it answers: a page's own
 * refusal doesn't say, so without this nothing would ask for the password, and a prompt whose own
 * key read failed would ask for one that opens nothing. TWIN: iOS `checkMissingFamilyKeys`.
 */
internal suspend fun checkMissingFamilyKeys(repo: DossierMDRepository, familyId: String) {
    var wait = OfflinePolicy.RECOVERY_RETRY_INITIAL_MS
    while (true) {
        val needed = VaultUnlockPrompt.needed(familyId) ?: if (VaultUnlockPrompt.blockOf(familyId) == null) 1 else return
        if ((VaultCustody.heldKeyEpoch(familyId) ?: 0) >= needed) return
        // Read-safe: until there is an answer each page keeps its own load error.
        if (boundedRead { repo.checkFamilyKeys(familyId) }.isSuccess) return
        delay(wait)
        wait = (wait * 2).coerceAtMost(OfflinePolicy.RECOVERY_RETRY_MAX_MS)
    }
}

/**
 * In place of a page of a family whose key this login doesn't hold: an owner still has to share it
 * (no password opens it), or the copy sealed to this login doesn't open. Asking again reads the
 * server's answer, then the password dialog opens when there is something to open.
 */
@Composable
internal fun FamilyKeyGate(repo: DossierMDRepository, familyId: String, onOpenSettings: () -> Unit) {
    val unreadable = familyKeyBlock(familyId) == FamilyKeyBlock.UNREADABLE
    val scope = rememberCoroutineScope()
    var busy by remember(familyId) { mutableStateOf(false) }
    var note by remember(familyId) { mutableStateOf("") }
    ScreenColumn(if (unreadable) FamilyKeyGateCopy.UNREADABLE_TITLE else FamilyKeyGateCopy.WAITING_TITLE) {
        MutedText(if (unreadable) FamilyKeyGateCopy.UNREADABLE_BODY else FamilyKeyGateCopy.WAITING_BODY)
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Button(
                enabled = !busy,
                modifier = Modifier.testTag("keys.gate.check"),
                onClick = {
                    busy = true
                    note = ""
                    scope.launch {
                        try {
                            repo.checkFamilyKeys(familyId, asked = true)
                            if (familyKeyBlock(familyId) == FamilyKeyBlock.WAITING) note = FamilyKeyGateCopy.WAITING_STILL
                        } catch (cancelled: CancellationException) {
                            throw cancelled
                        } catch (_: Exception) {
                            note = FamilyKeyGateCopy.CHECK_FAILED
                        } finally {
                            busy = false
                        }
                    }
                },
            ) { Text(if (unreadable) FamilyKeyGateCopy.TRY_AGAIN else FamilyKeyGateCopy.CHECK_AGAIN) }
            OutlinedButton(onClick = onOpenSettings) { Text(Dest.Settings.label) }
        }
        Text(
            note,
            style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        )
    }
}
