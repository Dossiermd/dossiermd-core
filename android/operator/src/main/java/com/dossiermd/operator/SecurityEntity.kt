package com.dossiermd.operator

import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.SectionCard
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone
import java.util.UUID
import kotlin.math.roundToInt

private sealed interface Answer {
    data class Secure(val userId: String) : Answer
    data class Revoke(val tokenId: String) : Answer
    data class Block(val level: String, val networkKey: String) : Answer
}

/** The form a suggestion means, on what is shown here. Null when [entity] isn't its target. */
private fun answerTo(suggested: SuggestedAction, entity: SecopsEntityOut): Answer? = when (suggested.kind) {
    "secure" -> entity.account?.let { Answer.Secure(it.user_id) }
    "revoke" -> entity.token_id?.let { Answer.Revoke(it) }
    "block" -> entity.network?.let { Answer.Block(it.level, it.network_key) }
    else -> null
}

/** An account or a network, with what an operator can do about it. [alertId] is the alert that names
 *  it, or null after a lookup. TWIN: admin/src/pages/security/EntityPanel.tsx. */
@Composable
internal fun EntityPanel(
    page: PageScope,
    entity: SecopsEntityOut,
    alertId: String?,
    suggested: Suggestion? = null,
    onChanged: () -> Unit,
) {
    val meant = suggested?.takeIf { it.outcome == null }?.let { answerTo(it.action, entity) }
    // The suggestion's own form opens at once. The buttons below open the same forms on their own.
    var answer by remember { mutableStateOf(meant) }
    var viaSuggestion by remember { mutableStateOf(meant != null) }
    if (suggested != null) {
        SectionCard(suggested.action.label) {
            suggested.action.notice()
            val outcome = suggested.outcome
            when {
                outcome != null -> Text(outcome)
                meant == null -> Text(suggested.action.mismatch)
                else -> OutlinedButton(onClick = { answer = meant; viaSuggestion = true }, enabled = !page.busy) {
                    Text("Review suggested action")
                }
            }
        }
    }
    val respond = { chosen: Answer -> answer = chosen; viaSuggestion = false }
    entity.account?.let { Account(page, entity, it, alertId, respond) }
    entity.network?.let { Network(page, it, respond) }
    if (entity.account == null && entity.network == null) {
        MutedText(
            if (entity.entity_type == "subject") "No account matches that address." else "Nothing more is known about this entity.",
        )
    }
    ListCard("Open alerts", entity.open_alerts, "No open alerts.") {
        Item(it.title, listOf(SEVERITY_LABEL.name(it.severity) to severityTone(it.severity)), listOf("Last seen ${stamp(it.last_seen_at)}"))
    }

    val close = { answer = null }
    val proposal = suggested?.takeIf { viaSuggestion }
    val onActed: suspend () -> Unit = { proposal?.approve() }
    val onDone: () -> Unit = { onChanged(); proposal?.action?.onDecided?.invoke() }
    // An alert is evidence only for what it names: the console refuses it on anything else.
    when (val chosen = answer) {
        is Answer.Secure ->
            SecureAccountDialog(page, chosen.userId, alertId.takeIf { entity.entity_type == "account" }, close, onActed, onDone)
        is Answer.Revoke -> {
            val named = entity.entity_type == "account" || chosen.tokenId == entity.token_id
            RevokeTokenDialog(page, chosen.tokenId, alertId.takeIf { named }, close, onActed, onDone)
        }
        is Answer.Block -> BlockDialog(
            page, chosen.level, chosen.networkKey, alertId, proposal?.action?.duration ?: "1h", close, onActed, onDone,
        )
        null -> Unit
    }
}

/** What a lookup answered. It can't be read again without a new reason, so a change leaves it as it was. */
@Composable
internal fun FoundEntity(page: PageScope, entity: SecopsEntityOut) {
    var outOfDate by remember { mutableStateOf(false) }
    Text(entity.label)
    if (outOfDate) Text("This view is from before your last action. Look it up again to see the current state.")
    EntityPanel(page, entity, alertId = null) { outOfDate = true }
}

@Composable
private fun Account(page: PageScope, entity: SecopsEntityOut, account: SecopsAccountPanelOut, alertId: String?, respond: (Answer) -> Unit) {
    var email by remember(account.user_id) { mutableStateOf<String?>(null) }
    SectionCard("Account") {
        Fact("Status", if (account.is_active) "Active" else "Inactive")
        Fact("Two-factor", if (account.totp_enabled) "On" else "Off")
        Fact("Email", email ?: "Hidden")
        if (alertId != null && email == null) {
            OutlinedButton(
                enabled = !page.busy,
                onClick = {
                    page.act("Couldn't read the email.") {
                        val shown = page.api.entity(entity.entity_type, entity.entity_key, alertId, revealEmail = true)
                        email = shown.account?.email ?: "Unavailable"
                    }
                },
            ) { Text("Reveal email") }
        }
        Button(onClick = { respond(Answer.Secure(account.user_id)) }, enabled = !page.busy, colors = dangerColors()) {
            Text("Secure this account")
        }
    }
    ListCard("Passkeys", account.passkeys, "No passkeys.") {
        Item("Added ${stamp(it.created_at)}", details = listOf("Last used: ${it.last_used_at?.let(::stamp) ?: "Never"}"))
    }
    ListCard("API tokens", account.tokens, "No API tokens.") { token ->
        val ended = when {
            token.revoked_at != null -> "Revoked ${stamp(token.revoked_at)}"
            token.expires_at != null && isPast(token.expires_at) -> "Expired ${stamp(token.expires_at)}"
            else -> null
        }
        Item(
            "…${token.last_four}",
            listOfNotNull(("Named by this alert" to Tone.OCHRE).takeIf { token.id == entity.token_id }),
            listOf(
                "${if (token.read_only) "Read only" else "Read and write"}, ${plural(token.scope_count, "scope")}",
                "Created ${stamp(token.created_at)}",
                "Last used: ${token.last_used_at?.let(::stamp) ?: "Never"}",
                ended,
            ),
        ) {
            if (ended == null) {
                OutlinedButton(
                    onClick = { respond(Answer.Revoke(token.id)) },
                    enabled = !page.busy,
                    modifier = Modifier.semantics { contentDescription = "Revoke token ending ${token.last_four}" },
                ) { Text("Revoke") }
            }
        }
    }
    ListCard("Devices", account.devices, "No devices.") {
        Item(
            it.platform ?: "Unknown",
            listOf(if (it.revoked_at == null) "Signed in" to Tone.SAGE else "Signed out" to Tone.MUTED),
            listOf("First seen ${stamp(it.first_seen_at)}", "Last seen ${stamp(it.last_seen_at)}"),
        )
    }
    ListCard("Sign-ins", account.signins, "No sign-ins seen.") { signin ->
        Item(
            signin.network_label ?: "Unknown",
            listOfNotNull(
                ("First seen" to Tone.OCHRE).takeIf { signin.first_seen },
                ("New device" to Tone.OCHRE).takeIf { signin.new_device },
            ),
            listOf(stamp(signin.at)),
        ) {
            signin.network_key?.let { networkKey ->
                OutlinedButton(
                    onClick = { respond(Answer.Block("network", networkKey)) },
                    enabled = !page.busy,
                    modifier = Modifier.semantics { contentDescription = "Block ${signin.network_label}" },
                ) { Text("Block") }
            }
        }
    }
    ListCard("Credential changes in 30 days", account.credential_changes, "No credential changes.") {
        Item(CREDENTIAL_LABEL.name(it.action), details = listOf(stamp(it.at)))
    }
    if (account.credential_changes.any { it.action == "key_rewrap_recovery" }) WriteError(REISSUED_PHRASE_NOTE)
}

internal fun blockStatus(block: SecopsBlockOut) = when {
    block.lifted_at != null -> "Lifted"
    isPast(block.expires_at) -> "Expired"
    block.enforced -> "Active"
    else -> "Not enforced"
}

@Composable
private fun Network(page: PageScope, network: SecopsNetworkPanelOut, respond: (Answer) -> Unit) {
    SectionCard("Network") {
        Fact("Network", network.label)
        Fact("Covers", LEVEL_LABEL.name(network.level))
        Fact("Accounts seen on sign-in or refresh", network.accounts_seen_lower_bound?.toString() ?: "Unknown")
        Fact("Successful sign-ins", "${network.successes}")
        Fact("Failed attempts", "${network.failures}")
        Fact("Failure ratio", network.failure_ratio?.let { "${(it * 100).roundToInt()}%" } ?: "No attempts seen")
        Fact("First seen", network.first_seen_at?.let(::stamp) ?: "Unknown")
        MutedText("The number of accounts is a lower bound.")
        Button(
            onClick = { respond(Answer.Block(network.level, network.network_key)) },
            enabled = !page.busy,
            colors = dangerColors(),
        ) { Text("Block this network") }
    }
    ListCard("Block history", network.blocks, "Never blocked.") {
        Item(blockStatus(it), details = listOf("Created ${stamp(it.created_at)}", "Expires ${stamp(it.expires_at)}"))
    }
}

/** TWIN: admin/src/pages/security/EntityLookupDialog.tsx. */
@Composable
internal fun LookUpDialog(page: PageScope, onDismiss: () -> Unit, onFound: (SecopsEntityOut) -> Unit) {
    var kind by remember { mutableStateOf("email") }
    var value by remember { mutableStateOf("") }
    var reason by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    ActionDialog(
        page, "Look up account or network", "Look up", onDismiss,
        enabled = reason.isNotEmpty() && value.trim().length in 3..320,
        error = error,
        onConfirm = {
            error = null
            val target = UUID.randomUUID().toString()
            val body = SecopsEntityLookupRequest(target, kind, value.trim(), reason)
            page.act("Couldn't look this up.", { error = it }) {
                onFound(page.stepUp.confirm("security_response", target, "look this up") { page.api.lookUpEntity(body, it) } ?: return@act)
            }
        },
    ) {
        Text("Lookups are audited, with the reason you choose.")
        Choice("Look up by", listOf("email" to "Email address", "ip" to "IP address"), kind) { kind = it }
        DossierTextField(
            value,
            if (kind == "email") "Email address" else "IP address",
            { value = it },
            keyboardType = if (kind == "email") KeyboardType.Email else KeyboardType.Ascii,
        )
        Choice("Reason", listOf("" to "Choose a reason") + LOOKUP_REASONS.toList(), reason) { reason = it }
    }
}

private fun coverageWarning(preview: SecopsBlockPreviewOut) = when {
    preview.coverage_days == 0 ->
        "No data yet: no event has carried this key at this level, so this block may refuse nobody."
    preview.accounts_seen_lower_bound == null ->
        "No data yet: the account count is unavailable, so nobody can say who this block would hit."
    else -> "No data yet: only ${plural(preview.coverage_days, "day")} of data so far, short of a full week."
}

/** TWIN: admin/src/pages/security/BlockDialog.tsx. */
@Composable
private fun BlockDialog(
    page: PageScope,
    level: String,
    networkKey: String,
    alertId: String?,
    firstDuration: String,
    onDismiss: () -> Unit,
    onActed: suspend () -> Unit,
    onDone: () -> Unit,
) {
    val preview = rememberLoad { page.api.blockPreview(level, networkKey) }
    // One target for this form: a second try after a lost answer is the same block.
    val target = remember { alertId ?: UUID.randomUUID().toString() }
    var duration by remember { mutableStateOf(firstDuration) }
    var typed by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    val phrase = preview.data?.confirmation_phrase
    ActionDialog(
        page, "Block network", "Block network", onDismiss,
        enabled = preview.data != null && (phrase == null || typed == phrase),
        destructive = true,
        error = error,
        onConfirm = {
            error = null
            val body = SecopsBlockRequest(target, alertId, level, networkKey, duration, typed.takeIf { phrase != null })
            // The data can have changed since the preview, and then the phrase has to be asked for.
            page.act("Couldn't block the network.", { error = it; preview.reload() }) {
                val done = page.stepUp.confirm("security_response", target, "block this network") { page.api.createBlock(body, it) }
                    ?: return@act
                page.say("Blocked until ${stamp(done.expires_at)}.")
                onActed()
                onDone()
                onDismiss()
            }
        },
    ) {
        Loaded(preview, "Couldn't load this network's preview.") {
            Fact("Network", it.label)
            Fact("Covers", LEVEL_LABEL.name(level))
            Fact("Accounts seen on sign-in or refresh", it.accounts_seen_lower_bound?.toString() ?: "Unknown")
            MutedText("The number of accounts is a lower bound.")
            MutedText("An IPv6 /64 is easy to step around.")
            MutedText("This key belongs to this level, so it can't be used for a block at the other level.")
            MutedText("On an install that can't verify client addresses, a block refuses nobody. Check the client identity posture.")
            if (!it.coverage_complete) WriteError(coverageWarning(it))
            Choice("Duration", DURATION_LABEL.toList(), duration) { chosen -> duration = chosen }
            if (phrase != null) DossierTextField(typed, "Type \"$phrase\" to confirm", { text -> typed = text })
        }
    }
}

/** TWIN: admin/src/pages/security/RevokeTokenDialog.tsx. */
@Composable
private fun RevokeTokenDialog(
    page: PageScope,
    tokenId: String,
    alertId: String?,
    onDismiss: () -> Unit,
    onActed: suspend () -> Unit,
    onDone: () -> Unit,
) {
    var error by remember { mutableStateOf<String?>(null) }
    var result by remember { mutableStateOf<SecopsRevokeTokenOut?>(null) }
    result?.let {
        ResultDialog("Token revoked", { onDone(); onDismiss() }) {
            Text("Revoked at ${stamp(it.revoked_at)}.")
            Text(NOTICE_COPY.name(it.notice))
        }
        return
    }
    ActionDialog(
        page, "Revoke this token", "Revoke token", onDismiss, destructive = true, error = error,
        onConfirm = {
            error = null
            page.act("Couldn't revoke the token.", { error = it }) {
                val done = page.stepUp.confirm("security_response", tokenId, "revoke this token") {
                    page.api.revokeToken(SecopsRevokeTokenRequest(tokenId, alertId, tokenId), it)
                } ?: return@act
                onActed()
                result = done
            }
        },
    ) { Text("Apps using this token stop working. The person's other tokens and their sign-in stay as they are.") }
}

/** TWIN: `PLANTED_LINES` in admin/src/pages/security/SecureAccountDialog.tsx. */
private val PLANTED_LINES = listOf<Triple<(SecopsPlantedEndedOut) -> Int, String, String>>(
    Triple({ it.document_links }, "document share link", "ended"),
    Triple({ it.report_links }, "report share link", "ended"),
    Triple({ it.intake_links }, "intake link", "ended"),
    Triple({ it.connection_codes }, "connection code", "ended"),
    Triple({ it.claim_grants }, "claim grant", "ended"),
    Triple({ it.emergency_grants }, "break-glass grant", "switched off"),
    Triple({ it.emergency_requests }, "break-glass request", "cancelled"),
    Triple({ it.invitations }, "invitation", "cancelled"),
    Triple({ it.schedules_paused }, "report schedule", "paused"),
)
internal const val PLANTED_NONE = "Nothing else this account set up was still live."
internal const val PLANTED_FAILED =
    "Some of what this account set up could not be ended, so it may still work. Check the person's share links, " +
        "intake links, connection codes, claim grants, break-glass grants and requests, invitations and report schedules."

internal const val CHANGES_STAY =
    "Break-glass grants that other admins set up stay as this account left them. " +
        "You'll see a list, and the admins of each family get a notice to check them."
internal const val CHANGES_INTRO =
    "This account also changed break-glass grants that other admins set up. They stay as it left them. " +
        "The admins of each family got a notice to check them:"
internal const val CHANGES_UNKNOWN =
    "We couldn't list the break-glass grants of other admins that this account changed, so nobody got a notice. " +
        "Secure the account again to get the list."
private val CHANGE_STATE = mapOf("on" to "switched on", "off" to "switched off", "deleted" to "deleted")

internal fun changeLine(change: SecopsEmergencyChangeOut) =
    "Family ${change.family_id}, grant ${change.grant_id}: ${CHANGE_STATE.name(change.state)}, " +
        "last changed ${formatDateTime(change.changed_at)}."

internal fun securedLines(done: SecopsSecureAccountOut): List<String> {
    val planted = PLANTED_LINES.mapNotNull { (count, noun, verb) ->
        count(done.planted).takeIf { it > 0 }?.let { "${plural(it, noun)} $verb." }
    }
    return listOf(
        if (done.sessions_revoked) "Every session was ended." else "Sessions were not ended.",
        "${plural(done.tokens_revoked, "API token")} revoked.",
        "${plural(done.passkeys_removed, "passkey")} removed.",
        if (done.password_invalidated) "The password no longer works." else "The password was not changed.",
    ) + planted.ifEmpty { listOfNotNull(PLANTED_NONE.takeUnless { done.planted.failed }) }
}

@Composable
private fun SecureAccountDialog(
    page: PageScope,
    userId: String,
    alertId: String?,
    onDismiss: () -> Unit,
    onActed: suspend () -> Unit,
    onDone: () -> Unit,
) {
    var error by remember { mutableStateOf<String?>(null) }
    var result by remember { mutableStateOf<SecopsSecureAccountOut?>(null) }
    result?.let { done ->
        ResultDialog("Account secured", { onDone(); onDismiss() }) {
            securedLines(done).forEach { Text(it) }
            if (done.planted.failed) WriteError(PLANTED_FAILED)
            val changes = done.planted.emergency_changes
            if (changes == null) WriteError(CHANGES_UNKNOWN)
            else if (changes.isNotEmpty()) {
                Text(CHANGES_INTRO)
                changes.forEach { Text(changeLine(it)) }
            }
            Text(NOTICE_COPY.name(done.notice))
        }
        return
    }
    ActionDialog(
        page, "Secure this account", "Secure account", onDismiss, destructive = true, error = error,
        onConfirm = {
            error = null
            page.act("Couldn't secure the account.", { error = it }) {
                val done = page.stepUp.confirm("security_response", userId, "secure this account") {
                    page.api.secureAccount(SecopsSecureAccountRequest(userId, alertId, userId), it)
                } ?: return@act
                onActed()
                result = done
            }
        },
    ) {
        Text(
            "This ends every session, revokes every API token, removes every passkey and stops the password " +
                "working. The person gets back in with a mailbox reset.",
        )
        Text(
            "It also ends the share links, intake links, connection codes, claim grants and break-glass grants " +
                "this account set up, cancels the invitations and break-glass requests it sent and pauses its report schedules.",
        )
        MutedText("Unsent entries on this person's phones will be lost, because their devices are signed out.")
        MutedText("Their two-factor setup stays. If an attacker enrolled it, the person will need support.")
        MutedText(REISSUED_PHRASE_NOTE)
        MutedText(CHANGES_STAY)
    }
}

private const val MAX_DAYS = 30
private const val ALERTS = 200
/** 2000 alerts for each state. Past that the form says that its list is short. */
private const val MAX_PAGES = 10

private const val UUID_KEY = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
private const val HASH_KEY = "[0-9a-f]{64}"

/** The keys the console accepts for a mute. TWIN: `MUTE_KEY_FORM` in admin/src/pages/security/MuteDialog.tsx. */
private val MUTE_KEY_FORM = mapOf(
    "account" to UUID_KEY,
    "operator" to UUID_KEY,
    "subject" to HASH_KEY,
    "network" to HASH_KEY,
    "coarse" to HASH_KEY,
    "token" to HASH_KEY,
    "family" to HASH_KEY,
    "instance" to "family|totp|inbound_address|other",
).mapValues { Regex(it.value) }

internal fun canMute(alert: SecopsAlertOut) = MUTE_KEY_FORM[alert.entity_type]?.matches(alert.entity_key) == true

private class Muteable(val alerts: List<SecopsAlertOut>, val cutShort: Boolean)

/** A rule's unresolved alerts: the console can't filter by rule, and only an alert shows an operator a key. */
private suspend fun muteable(api: ConsoleApi, rule: SecopsRuleOut): Muteable {
    var cutShort = false
    val alerts = listOf("open", "acknowledged").flatMap { state ->
        val rows = mutableListOf<SecopsAlertOut>()
        var offset: Int? = 0
        var pages = 0
        while (offset != null && pages++ < MAX_PAGES) {
            val answer = api.alerts(state, category = rule.category, limit = ALERTS, offset = offset)
            rows += answer.items
            offset = answer.next_offset
        }
        cutShort = cutShort || offset != null
        rows
    }
    // Paging over a live list can show one alert twice.
    return Muteable(alerts.filter { it.rule_id == rule.id && canMute(it) }.distinctBy { it.id }, cutShort)
}

@Composable
internal fun MuteDialog(page: PageScope, rule: SecopsRuleOut, onDismiss: () -> Unit, onDone: () -> Unit) {
    val alerts = rememberLoad { muteable(page.api, rule) }
    var scope by remember { mutableStateOf("") }
    var days by remember { mutableStateOf("7") }
    var reason by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    // The target becomes the mute's ID, and the console answers a repeated one with the mute it has. That
    // suits a second try after a lost answer; other choices are another mute.
    val target = remember(scope, days, reason) { UUID.randomUUID().toString() }
    val count = days.takeIf { Regex("[0-9]{1,2}").matches(it) }?.toInt() ?: 0
    ActionDialog(
        page, "Mute ${rule.title}", "Mute", onDismiss,
        enabled = count in 1..MAX_DAYS && reason.isNotEmpty(),
        error = error,
        onConfirm = {
            error = null
            val named = alerts.data?.alerts?.firstOrNull { it.id == scope }
            val body = SecopsMuteRequest(target, rule.id, named?.entity_type, named?.entity_key, count, reason)
            page.act("Couldn't mute the rule.", { error = it }) {
                val done = page.stepUp.confirm("security_response", target, "mute this rule") { page.api.createMute(body, it) }
                    ?: return@act
                page.say("Muted until ${stamp(done.expires_at)}.")
                onDone()
                onDismiss()
            }
        },
    ) {
        Text("New fires go to Suppressed until the mute ends. Alerts already open stay open.")
        if (rule.severity == "high" || rule.severity == "critical") {
            Text("Muting a high or critical rule raises its own alert.")
        }
        Choice("What to mute", listOf("" to "The whole rule") + alerts.data?.alerts.orEmpty().map { it.id to it.entity_label }, scope) { scope = it }
        if (alerts.error != null) MutedText("This rule's alerts are unavailable, so only the whole rule can be muted.")
        if (alerts.data?.cutShort == true) {
            MutedText("Only some of this rule's alerts are listed, so the entity you want may be missing.")
        }
        DossierTextField(days, "Days", { days = it }, keyboardType = KeyboardType.Number)
        MutedText("1 to $MAX_DAYS days.")
        Choice("Reason", listOf("" to "Choose a reason") + MUTE_REASON_LABEL.toList(), reason) { reason = it }
    }
}
