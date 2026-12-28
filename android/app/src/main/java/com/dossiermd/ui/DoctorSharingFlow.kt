package com.dossiermd.ui

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.HubOut
import com.dossiermd.data.HubShareResult
import com.dossiermd.data.OutwardShares
import com.dossiermd.data.ReportLinkPrepare
import com.dossiermd.data.ReportLinkCreate
import com.dossiermd.data.ReportLinkOut
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.sectionReadError
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout

/*
 * The ONE native "Share with a doctor" consumer: Person → Sections → Review → Share.
 * Reports, Sharing & access, the person page, its Documents "Share these with a physician" and a
 * hub's Share all mount this flow with a [DoctorSharingPreset]. Until rollout row 3 supplies a
 * complete native renderer, NATIVE_RENDERER_COMPLETE holds every final action (link, email,
 * reviewed template, print): the review is reachable, nothing is minted.
 * TWIN: iOS UI/DoctorSharingFlow.swift; web components/ReportShareDialog.tsx.
 * FROZEN CONTRACT: the preset type, both adapters and the
 * DoctorSharingFlow signature.
 */


/** Byte-identical with tests/fixtures/doctor_sharing_v1.json. TWIN: web lib/doctorSharing.ts
 *  DOCTOR_SHARING_COPY ↔ iOS UI/DoctorSharingFlow.swift DoctorSharingCopy. */
object DoctorSharingCopy {
    const val ENTRY = "Share with a doctor"
    const val STEP_PERSON = "Person"
    const val STEP_SECTIONS = "Sections"
    const val STEP_REVIEW = "Review"
    const val STEP_SHARE = "Share"
    const val PERSON_LABEL = "Person"
    const val PERSON_PLACEHOLDER = "Choose a person"
    const val PERSON_REQUIRED = "Choose who this report is about."
    const val NO_PERSON = "Add a person to your family before sharing a report."
    const val CONTINUE = "Continue"
    const val BACK = "Back"
    const val CONTINUE_TO_DELIVERY = "Continue to delivery"
    const val DELIVERY_HEADING = "How do you want to share it?"
    const val DELIVERY_LINK = "Protected link"
    const val DELIVERY_PRINT = "Print / PDF"
    const val DELIVERY_EMAIL = "Email a care-team contact"
    const val CREATE_LINK = "Create protected link"
    const val SEND_LINK = "Send protected link"
    const val PRINT_ACTION = "Print / Save PDF"
    const val EMAIL_LINK_ONLY = "We email the link only. Send the password separately."
    const val EMAIL_UNCONFIRMED = "Link created. Email delivery is unconfirmed; copy the link to share it."
    const val MINT_UNCONFIRMED = "We couldn't confirm whether the link was created. Refresh the active links to check before you try again."
    const val REFRESH_LINKS = "Refresh links"
    const val SUMMARY_HEADING = "Before you share"
    const val SUMMARY_SEND_TO = "Send to"
    const val SUMMARY_PERSON = "Person"
    const val SUMMARY_EXPIRES = "Expires"
    const val SUMMARY_PROTECTION = "Protection"
    const val PROTECTION_PASSWORD = "A password is needed to open it."
    const val PROTECTION_NONE = "No password: anyone holding the link can open it."
    const val PRINT_SCOPE_UNSUPPORTED = "Printing this selection is not available here yet. Your selection has been kept."
    const val INVENTORY_HEADING = "Logins and invitations"
}

data class AccessKind(val key: String, val label: String, val copy: String)

/** The four access distinctions (Sharing, Reports, Users introductions and the sharing help). */
val ACCESS_KINDS: List<AccessKind> = listOf(
    AccessKind("reports", "Reports", "Choose parts of one person’s record to show a doctor, as a protected link or a printed copy."),
    AccessKind("connections", "Connections", "Connect separate family accounts to share the records and family-history details you choose."),
    AccessKind("logins", "Users and logins", "Give someone their own sign-in to this family’s records, with the role you choose."),
    AccessKind("schedules", "Scheduled reports", "Send a fresh protected report link automatically; each link remains active until it expires or you revoke it."),
)

/** A caller's starting scope. No credential, receipt, report or secret ever rides here.
 *  [sections] null = the fresh safe defaults; an explicit empty list is a hub-only scope. */
data class DoctorSharingPreset(
    val memberId: String?,
    val sections: List<String>?,
    val conditionIds: List<String> = emptyList(),
    val windowDays: Int?,
    val hubRef: String?,
)

/** Documents tab "Share these with a physician": documents only, the filtered conditions sorted. */
fun documentDoctorSharingPreset(memberId: String, conditionIds: Set<String>): DoctorSharingPreset =
    DoctorSharingPreset(memberId, listOf("documents"), conditionIds.sorted(), null, null)

/** A hub's Share: hub-only scope (no ordinary sections), the hub's person, and the window the
 *  hub shows — null when it is the hub's own default (the server resolves it, All included). */
fun hubDoctorSharingPreset(hub: HubOut, window: TimeRangeSel): DoctorSharingPreset =
    DoctorSharingPreset(hub.member_id, emptyList(), emptyList(), shareWindowDays(window, hub.default_window), hub.id)

/** Review: whether a failed mint may still have created a live link — and, for email,
 *  sent it. The report-link mint has no Idempotency-Key replay (and a replay could not return the
 *  shown-once URL and password: tokens are hashed at rest), so after such an answer the final
 *  action stays OFF until the person refreshes the active links or restarts the review. A lost
 *  answer, the deadline, a 5xx or an appliance's non-JSON reply is unknown; DossierMD's own 4xx
 *  refused up front. TWIN: iOS UI/DoctorSharingFlow.swift mintOutcomeUnconfirmed; web
 *  ReportShareDialog's `outcomeUnknown` latch. */
internal fun mintOutcomeUnconfirmed(error: Throwable): Boolean =
    // A declined/failed step-up prompt (LocalWriteRefusal) sent nothing: definite, never a latch.
    // Nor does a sealed share that failed before its activate was sent (ADR-0061): the link it
    // reserved stays pending and is never live.
    error !is LocalWriteRefusal && error !is OutwardShares.NotActivatedException &&
        error !is OutwardShares.CollectionChangedException &&
        (error is TimeoutCancellationException || outcomeUnknown(error))

/** The address an emailed doctor link is sent to: trimmed by the recipient twin's fixture set
 *  ([trimRecipient]), never platform `trim()` (which keeps U+FEFF and differs per language), so
 *  the address sent is the one [reportRecipientError] validated. Null for link/print delivery.
 *  TWIN: iOS UI/DoctorSharingFlow.swift doctorRecipient; web ReportShareDialog (String.trim,
 *  which IS the fixture set). */
internal fun doctorRecipient(delivery: DoctorDelivery, raw: String): String? =
    if (delivery == DoctorDelivery.EMAIL) trimRecipient(raw).ifEmpty { null } else null

/** The Share step's one final-action gate (link and email; print is held natively). Unreachable
 *  while NATIVE_RENDERER_COMPLETE is false, and correct for when row 3 lifts the hold: an
 *  unconfirmed mint ([mintUnconfirmed]) keeps it off. TWIN: iOS doctorFinalEnabled; web
 *  ReportShareDialog `finalDisabled`. */
internal fun doctorFinalEnabled(
    finishable: Boolean,
    delivery: DoctorDelivery,
    busy: Boolean,
    retryReady: Boolean,
    created: Boolean,
    canRetry: Boolean,
    mintUnconfirmed: Boolean,
): Boolean = finishable && delivery != DoctorDelivery.PRINT && !busy && retryReady && !created && canRetry && !mintUnconfirmed

/** The flow's four steps (Person → Sections → Review → Share). Review and Share are the canonical
 *  [ReportReviewModel]'s REVIEW and DELIVERY phases; Person and Sections are local. */
internal enum class DoctorStep(val label: String) {
    PERSON(DoctorSharingCopy.STEP_PERSON),
    SECTIONS(DoctorSharingCopy.STEP_SECTIONS),
    REVIEW(DoctorSharingCopy.STEP_REVIEW),
    SHARE(DoctorSharingCopy.STEP_SHARE),
}

/** In-memory delivery choice (never saved): link, print or email the protected link. */
internal enum class DoctorDelivery(val label: String) {
    LINK(DoctorSharingCopy.DELIVERY_LINK),
    PRINT(DoctorSharingCopy.DELIVERY_PRINT),
    EMAIL(DoctorSharingCopy.DELIVERY_EMAIL),
}

@Composable
fun DoctorSharingFlow(
    repo: DossierMDRepository,
    session: Session,
    preset: DoctorSharingPreset?,
    onDismiss: () -> Unit,
    onReadFailure: (Throwable) -> Unit = {},
) {
    // One owner generation. A login, family, role, accepted-session or token-boundary change (or a
    // new preset) remounts the whole flow: every draft, review receipt and shown-once secret of
    // the previous owner is dropped, and a late reply resumes into a disposed scope. Nothing here
    // is saved (no rememberSaveable, SavedStateHandle, prefs, vault, queue or URL).
    val boundary by repo.tokens.sessionBoundary.collectAsState()
    key(session.me.id, session.activeFamilyId, session.role, session.sessionEpoch, boundary, preset) {
        DoctorSharingFlowBody(repo, session, preset, onDismiss, onReadFailure)
    }
}

@Composable
private fun DoctorSharingFlowBody(
    repo: DossierMDRepository,
    session: Session,
    preset: DoctorSharingPreset?,
    onDismiss: () -> Unit,
    onReadFailure: (Throwable) -> Unit,
) {
    val fid = session.activeFamilyId
    val scope = rememberCoroutineScope()
    val sharing = rememberSharingAuth(repo, fid)
    val available = availableReportSections(session::operatorFlag)
    val hubRef = preset?.hubRef
    val hubOnly = hubRef != null

    // --- Person -------------------------------------------------------------------------------
    var membersRetry by remember { mutableStateOf(0) }
    val membersState by load(listOf(fid, membersRetry)) { documentsOwnedRequest(onReadFailure) { repo.api.members(fid) } }
    // Read-safe: who is on screen; the screen shows its own error when people fail to load.
    val roster = membersState?.getOrNull().orEmpty().filter { it.linked_unit_name == null }
    // The preset's person is preselected only while it is in the current roster; Sharing passes
    // no preset, so nothing is chosen until the person picks.
    var picked by remember { mutableStateOf(preset?.memberId) }
    val hubState = if (hubRef != null) {
        load(listOf(fid, hubRef, HubsRefresh.layout)) { documentsOwnedRequest(onReadFailure) { repo.api.hub(fid, hubRef) } }.value
    } else null
    val hub = hubState?.getOrNull()
    // A hub belongs to one person: its share is that person's, never another's.
    val memberId = (hub?.member_id ?: picked)?.takeIf { id -> roster.any { it.id == id } }
    val member = roster.firstOrNull { it.id == memberId }
    var personError by remember { mutableStateOf<String?>(null) }
    var localStep by remember { mutableStateOf(DoctorStep.PERSON) }

    // --- Sections -----------------------------------------------------------------------------
    val selected = remember {
        mutableStateListOf(*(if (hubOnly) emptyList() else initialReportSections(available, preset?.sections)).toTypedArray())
    }
    var cycleAck by remember { mutableStateOf(false) }
    val cycleIncluded = selected.contains("cycle")
    // A preset's conditions belong to its person; choosing someone else starts unscoped.
    var conditionIds by remember(memberId) {
        mutableStateOf(if (memberId != null && memberId == preset?.memberId) preset?.conditionIds.orEmpty().toSet() else emptySet())
    }
    var expiryDays by remember { mutableStateOf("14") }
    val expiry = expiryDays.toIntOrNull()?.coerceIn(1, 365) ?: 14
    var recordsRetry by remember { mutableStateOf(0) }
    val records by featureLoad(session, emptyList(), listOf(memberId, hubOnly, recordsRetry)) {
        if (memberId == null || hubOnly) RecordsRead(emptyList(), complete = true)
        else documentsOwnedRequest(onReadFailure) {
            val read = withReadObservation("records", memberId) { readPersonRecords(repo.api, fid, memberId) }
            RecordsRead(read.value, complete = true, live = read.observation.failure == null && !read.observation.privateLeftOut)
        }
    }
    // Read-safe: a failed read shows an error where the condition filter would be.
    val conditions = records?.getOrNull()?.rows.orEmpty().filter { it.record_type == "condition" }
    // Effective scope: a preset condition that is not this person's condition is never sent.
    val effectiveConditions = keptConditionSelection(conditionIds, records, conditions.map { ConditionOption(it.id, it.title) })
    val sendable = if (hubOnly) emptyList() else sendableReportSections(selected, available)

    // --- Hub disclosure (additional, never receipt authority) -----------------------------------
    var previewRefresh by remember { mutableStateOf(0) }
    val sharePreviewState by load(listOf(fid, hub?.id, hub?.version, "hub-share-preview", previewRefresh)) {
        hub?.let { h -> documentsOwnedRequest(onReadFailure) { repo.api.hubSharePreview(fid, h.id) } }
    }
    val sharePreview = sharePreviewState?.getOrNull()
    var blocked by remember { mutableStateOf(false) }
    val hubBlocked = hub != null && (hub.inherited_private || blocked || sharePreview?.blocked == true)
    // Null = each section's (or the hub's own) default window, All included.
    val days = preset?.windowDays

    // --- Review (the canonical consumer) ---------------------------------------------------
    val review = rememberReportReview(repo, session.me.id) { s, request ->
        documentsOwnedRequest(onReadFailure) { repo.api.previewReport(s.familyId, s.memberId, request) }
    }
    val owner = reviewOwner(repo, session.me.id)
    val reviewScope = memberId?.let {
        ReviewScope(owner, fid, it, sendable, days, if (hubOnly) emptySet() else effectiveConditions,
            hub?.id ?: hubRef, expiry, reviewFormat())
    }
    LaunchedEffect(reviewScope) { reviewScope?.let(review::scopeChanged) ?: review.clear() }
    // A new hub version is a different report: a review of the old one is void.
    var reviewedVersion by remember { mutableStateOf<Int?>(null) }
    LaunchedEffect(hub?.version) {
        if (reviewedVersion != null && hub?.version != reviewedVersion) review.clear()
        reviewedVersion = hub?.version
    }
    val step = when {
        review.active && review.state.phase == ReviewPhase.DELIVERY -> DoctorStep.SHARE
        review.active -> DoctorStep.REVIEW
        else -> localStep
    }

    // --- Share (delivery; held natively until row 3) -------------------------------------------
    var delivery by remember(memberId) { mutableStateOf(DoctorDelivery.LINK) }
    var recipientEmail by remember(memberId) { mutableStateOf("") }
    var recipientError by remember(memberId) { mutableStateOf<String?>(null) }
    var passwordProtect by remember(memberId) { mutableStateOf(true) }
    var busy by remember { mutableStateOf(false) }
    var shareError by remember { mutableStateOf<String?>(null) }
    // The just-created link is the ONLY one whose raw url/password we ever hold (the list omits
    // them; tokens are hashed at rest), and only in memory for this owner and person.
    var created by remember(memberId) { mutableStateOf<ReportLinkOut?>(null) }
    // Set by an answer that may have minted ([mintOutcomeUnconfirmed]); released only by a
    // deliberate links refresh that lands, or by leaving delivery (a restarted review).
    var mintUnconfirmed by remember(memberId) { mutableStateOf(false) }
    // ADR-0061: a family whose keys this device holds seals the report here (prepare → seal →
    // upload → activate); the link key exists only in the URL fragment of [created]. Email
    // delivery is not offered for it (the link key is never emailed).
    val sealedFamily = remember(fid) { OutwardShares.sealsOnDevice(fid) }
    LaunchedEffect(sealedFamily) { if (sealedFamily && delivery == DoctorDelivery.EMAIL) delivery = DoctorDelivery.LINK }
    var sealing by remember { mutableStateOf(false) }
    var refreshingLinks by remember { mutableStateOf(false) }
    LaunchedEffect(review.state.phase) { if (review.state.phase != ReviewPhase.DELIVERY) mintUnconfirmed = false }
    var linksRefresh by remember { mutableStateOf(0) }
    val links by load(listOf(fid, memberId, linksRefresh, SharingRefresh.version)) {
        memberId?.let { id -> documentsOwnedRequest(onReadFailure) { repo.api.reportLinks(fid, id) } } ?: emptyList()
    }
    // A report refusal (withdrawn 404/410, recovery 503, busy 503) retires the shown link
    // and password at once; [linkGeneration] stops an older success from re-showing them.
    var refusal by remember { mutableStateOf<ReportRefusal?>(null) }
    var refusalFromRead by remember { mutableStateOf(false) }
    var linkGeneration by remember { mutableStateOf(0) }
    fun publishRefusal(next: ReportRefusal, fromRead: Boolean) {
        linkGeneration++
        created = null
        shareError = null
        refusal = next
        refusalFromRead = fromRead
    }
    LaunchedEffect(links) { links?.exceptionOrNull()?.let { reportRefusal(it) }?.let { publishRefusal(it, true) } }
    LaunchedEffect(sharePreviewState) {
        sharePreviewState?.exceptionOrNull()?.let { reportRefusal(it) }?.let { publishRefusal(it, true) }
    }
    val retryReady = rememberRetryReady(refusal)
    // (TWIN: web ReportShareDialog's useAuthRetry): a busy security-check lane disables
    // the final action until its receipt-anchored deadline; expiry only re-enables it.
    val action = if (hubOnly) HUB_SHARE_ACTION else REPORT_LINK_ACTION
    val mintRetries = rememberAuthRetryState(listOf(fid, memberId, hubRef))
    val now = authRetryNow()
    val finishable = canFinishReview(review.state, NATIVE_RENDERER_COMPLETE)

    // The ONE native mint (person, documents and hub alike), reachable only from a finished
    // review of exactly this scope — and, while NATIVE_RENDERER_COMPLETE is false, never.
    fun mint() {
        val reviewed = review.state.scope ?: return
        if (busy || mintUnconfirmed || delivery == DoctorDelivery.PRINT || !canFinishReview(review.state, NATIVE_RENDERER_COMPLETE) ||
            !mintRetries.canRetry(action)) return
        val recipient = doctorRecipient(delivery, recipientEmail)
        if (delivery == DoctorDelivery.EMAIL) {
            recipientError = reportRecipientError(recipientEmail, required = true)
            if (recipientError != null) return
        }
        val receipt = review.token
        busy = true
        shareError = null
        refusal = null
        created = null
        val started = linkGeneration
        // A sealed share's steps before its activate cannot leave a live link; only from the
        // activate on does an unanswered request latch [mintUnconfirmed].
        var activating = false
        scope.launch {
            try {
                val result = withTimeout(SHARING_WRITE_DEADLINE_MS) {
                    documentsOwnedRequest(onReadFailure) {
                        // A sealed send (prepare, seal, upload, activate) runs past the form deadline.
                        val sendDeadline = if (reviewed.hubRef == null && sealedFamily) {
                            com.dossiermd.data.offline.OfflinePolicy.LONG_REQUEST_DEADLINE_MS
                        } else com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS
                        sharing.runSharing(sendDeadline) { stepUp ->
                            if (reviewed.hubRef == null && sealedFamily) {
                                sealing = true
                                val link = OutwardShares.shareReport(
                                    repo.api, fid, reviewed.memberId,
                                    ReportLinkPrepare(
                                        sections = reviewed.sections,
                                        condition_ids = reviewed.conditionIds.toList(),
                                        expires_in_days = reviewed.expiresInDays,
                                        password = passwordProtect,
                                        window_days = reviewed.windowDays,
                                        review_token = receipt,
                                    ),
                                    subjectLabel = null,
                                    stepUp = stepUp,
                                    onActivating = { activating = true },
                                )
                                HubShareResult.Created(ReportLinkOut(
                                    id = link.linkId, url = link.url, password = link.password,
                                    password_protected = link.password != null, expires_at = link.expiresAt,
                                    created_at = link.asOf, member_id = reviewed.memberId,
                                ))
                            } else if (reviewed.hubRef != null) {
                                repo.shareHub(fid, reviewed.memberId, reviewed.hubRef, reviewed.windowDays,
                                    reviewed.expiresInDays, passwordProtect, recipient, receipt, stepUp)
                            } else {
                                HubShareResult.Created(repo.api.createReportLink(fid, reviewed.memberId,
                                    ReportLinkCreate(
                                        // ALWAYS explicit: the reviewed ticks are the scope (the server refuses []).
                                        sections = reviewed.sections,
                                        condition_ids = reviewed.conditionIds.toList(),
                                        expires_in_days = reviewed.expiresInDays,
                                        password_protect = passwordProtect,
                                        recipient_email = recipient,
                                        window_days = reviewed.windowDays,
                                        review_token = receipt,
                                    ), stepUp))
                            }
                        }
                    }
                }
                if (started != linkGeneration) return@launch
                mintRetries.clear(action)
                when (result) {
                    is HubShareResult.Created -> created = result.link
                    HubShareResult.Blocked -> { blocked = true; review.clear() }
                    // Never the private-condition copy: drop the receipt and offer a deliberate review.
                    HubShareResult.ReviewRequired -> review.refuse(ReviewRefusalKind.REVIEW_REQUIRED)
                    HubShareResult.ReportChanged -> review.refuse(ReviewRefusalKind.REPORT_CHANGED)
                    // An unreachable answer AFTER the request went out: it may have minted.
                    HubShareResult.Offline -> mintUnconfirmed = true
                }
                linksRefresh++
            } catch (timeout: TimeoutCancellationException) {
                if (!sealedFamily || activating) mintUnconfirmed = true
                else shareError = friendlyWriteError(timeout, "Couldn't create the link.")
                linksRefresh++
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                val reviewRefused = reviewRefusalOf(error)
                val refused = reportRefusal(error)
                when {
                    // A form state, never a session end: drop the receipt, keep the draft.
                    reviewRefused != null -> review.refuse(reviewRefused)
                    refused != null -> publishRefusal(refused, false)
                    OfflinePolicy.isSessionRejected(error) -> Unit
                    else -> {
                        recipientError = recipientValidationError(error) ?: recipientError
                        shareError = when {
                            mintRetries.record(action, error) -> null
                            mintOutcomeUnconfirmed(error) -> { mintUnconfirmed = true; null }
                            else -> friendlyWriteError(OutwardShares.userFacing(error), "Couldn't create the link.")
                        }
                    }
                }
                // An ambiguous answer may still have created a link: refresh the listing, never
                // mint a second one automatically.
                linksRefresh++
            } finally {
                busy = false
                sealing = false
            }
        }
    }

    val sectionsReady = memberId != null && !busy && retryReady && canEdit(session) && !OfflineState.offline &&
        (if (hubOnly) hub != null && sharePreview != null && !hubBlocked else sendable.isNotEmpty() && !(cycleIncluded && !cycleAck))

    FormDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        modifier = Modifier.testTag("doctor.flow"),
        confirmButton = {
            when (step) {
                DoctorStep.PERSON -> Button(
                    enabled = membersState?.isSuccess == true && roster.isNotEmpty(),
                    onClick = {
                        // Pointer and keyboard share this one validator.
                        if (memberId == null) personError = DoctorSharingCopy.PERSON_REQUIRED
                        else { personError = null; localStep = DoctorStep.SECTIONS }
                    },
                ) { Text(DoctorSharingCopy.CONTINUE) }
                DoctorStep.SECTIONS -> Button(enabled = sectionsReady, onClick = { reviewScope?.let(review::start) }) {
                    Text(ReportReviewCopy.REVIEW_ACTION)
                }
                DoctorStep.REVIEW -> Unit
                DoctorStep.SHARE -> {
                    val label = when (delivery) {
                        DoctorDelivery.LINK -> DoctorSharingCopy.CREATE_LINK
                        DoctorDelivery.EMAIL -> DoctorSharingCopy.SEND_LINK
                        DoctorDelivery.PRINT -> DoctorSharingCopy.PRINT_ACTION
                    }
                    Button(
                        enabled = doctorFinalEnabled(finishable, delivery, busy, retryReady, created != null,
                            mintRetries.canRetry(action, now), mintUnconfirmed),
                        onClick = { mint() },
                    ) { Text(mintRetries.label(action, label, now)) }
                }
            }
        },
        dismissButton = {
            Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                TextButton(enabled = !busy, onClick = onDismiss) { Text("Close") }
                when (step) {
                    DoctorStep.PERSON -> Unit
                    DoctorStep.SECTIONS -> TextButton(enabled = !busy, onClick = { localStep = DoctorStep.PERSON }) {
                        Text(DoctorSharingCopy.BACK)
                    }
                    DoctorStep.REVIEW, DoctorStep.SHARE -> TextButton(enabled = !busy, onClick = { review.edit() }) {
                        Text(DoctorSharingCopy.BACK)
                    }
                }
            }
        },
        title = { Text(DoctorSharingCopy.ENTRY) },
        text = {
            Column(
                Modifier.fillMaxWidth().verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    "Step ${step.ordinal + 1} of ${DoctorStep.entries.size} · ${step.label}",
                    style = MaterialTheme.typography.labelLarge,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.semantics { heading() },
                )
                when (step) {
                    DoctorStep.PERSON -> {
                        val ms = membersState
                        when {
                            ms == null -> CircularProgressIndicator(Modifier.size(20.dp))
                            ms.isFailure -> SectionReadError(
                                "The people in this family could not be loaded, so none can be chosen.",
                                onRetry = { membersRetry++ },
                            )
                            roster.isEmpty() -> MutedText(DoctorSharingCopy.NO_PERSON)
                            else -> {
                                Box(Modifier.testTag("doctor.person")) {
                                    SearchablePickerField(
                                        label = DoctorSharingCopy.PERSON_LABEL,
                                        value = memberId.orEmpty(),
                                        options = roster.map { it.id to it.display_name },
                                        onPick = { picked = it; personError = null },
                                        enabled = !hubOnly,
                                        placeholder = DoctorSharingCopy.PERSON_PLACEHOLDER,
                                    )
                                }
                                personError?.let {
                                    Text(it, color = MaterialTheme.colorScheme.error,
                                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                                }
                            }
                        }
                    }
                    DoctorStep.SECTIONS -> {
                        DoctorFact(DoctorSharingCopy.SUMMARY_PERSON, member?.display_name.orEmpty())
                        if (hubOnly) {
                            hub?.let { h ->
                                DoctorFact("Hub", h.title)
                                MutedText(
                                    "A clinician opens this hub in a browser. It shows the data logged " +
                                        "${shareWindowPhrase(days, h.default_window)}, up to date whenever they open it, " +
                                        "until the link expires. Only this hub is shared — nothing else from the record.",
                                )
                            }
                            val ps = sharePreviewState
                            when {
                                hubState == null || (hub != null && ps == null) -> CircularProgressIndicator(Modifier.size(20.dp))
                                hubState.isFailure || ps?.isFailure == true ->
                                    MutedText("Couldn't check what the link would include — try again when you're connected.")
                                hubBlocked -> Text(HubCopy.SHARE_BLOCKED, color = MaterialTheme.colorScheme.error)
                                ps != null && hub != null -> {
                                    val drops = ps.getOrNull()?.let { shareDrops(it, hub.tiles) }.orEmpty()
                                    if (drops.isNotEmpty()) {
                                        SectionLabel(HubCopy.LEFT_OUT)
                                        drops.forEach { (name, reason) -> RowItem(title = name, subtitle = reason) }
                                    }
                                }
                            }
                        } else {
                            MutedText("Choose what the link shows. The report opens in a browser and expires automatically.")
                            SectionLabel(ReportReviewCopy.SECTIONS_HEADING)
                            REPORT_SECTIONS.filter { (key, _) -> key in available && key in SAFE_REPORT_SECTIONS }.forEach { (key, label) ->
                                ToggleRow(label, selected.contains(key)) { on -> if (on) selected.add(key) else selected.remove(key) }
                            }
                            val optIn = REPORT_SECTIONS.filter { (key, _) -> key in available && key in DEFAULT_OFF_REPORT_SECTIONS }
                            if (optIn.isNotEmpty()) {
                                MutedText(ReportReviewCopy.SENSITIVE_GROUP)
                                optIn.forEach { (key, label) ->
                                    ToggleRow(label, selected.contains(key)) { on -> if (on) selected.add(key) else selected.remove(key) }
                                }
                            }
                            if (cycleIncluded) CycleShareAcknowledgment(cycleAck) { cycleAck = it }
                            // Without the list there is no way to share less, so its absence is said.
                            if (records?.isFailure == true) {
                                SectionReadError(sectionReadError("this person's conditions"), onRetry = { recordsRetry++ })
                            }
                            if (conditions.isNotEmpty()) {
                                MutedText("Limit to conditions (optional)")
                                MutedText(
                                    "Pick conditions to share only those + their linked documents — a " +
                                        "more private report. None = whole profile.",
                                )
                                Row(
                                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                                ) {
                                    conditions.forEach { c ->
                                        FilterChip(
                                            selected = c.id in effectiveConditions,
                                            onClick = {
                                                conditionIds = if (c.id in effectiveConditions) effectiveConditions - c.id
                                                    else effectiveConditions + c.id
                                            },
                                            label = { Text(c.title) },
                                        )
                                    }
                                }
                            }
                            MutedText(ReportReviewCopy.UNSUPPORTED_DOMAINS)
                        }
                        OutlinedTextField(
                            value = expiryDays,
                            onValueChange = { expiryDays = it.filter(Char::isDigit).take(3) },
                            label = { Text("Expires in (days)") },
                            singleLine = true,
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                            modifier = Modifier.fillMaxWidth(),
                        )
                        if (OfflineState.offline) MutedText(HubCopy.OFFLINE)
                    }
                    DoctorStep.REVIEW, DoctorStep.SHARE -> {
                        Box(Modifier.testTag("doctor.review")) {
                            ReportReview(
                                review,
                                available = if (hubOnly) emptyList() else available,
                                hubTitle = hub?.title,
                                continueLabel = DoctorSharingCopy.CONTINUE_TO_DELIVERY,
                                // Delivery opens only where it could finish: never natively until row 3.
                                continueEnabled = canFinishReview(continueReview(review.state), NATIVE_RENDERER_COMPLETE),
                                tagPrefix = "doctor",
                            )
                        }
                        if (step == DoctorStep.SHARE) {
                            DoctorDeliveryChoices(
                                repo, fid, delivery, { delivery = it; recipientError = null },
                                recipientEmail, { recipientEmail = it; recipientError = null }, recipientError,
                                passwordProtect, { passwordProtect = it }, onReadFailure,
                                sealed = sealedFamily && !hubOnly,
                            ) { mint() }
                            DoctorSummary(delivery, recipientEmail, member?.display_name.orEmpty(), expiry, passwordProtect)
                        }
                    }
                }
                shareError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                if (mintUnconfirmed && memberId != null) {
                    Text(DoctorSharingCopy.MINT_UNCONFIRMED, color = MaterialTheme.colorScheme.error,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                    TextButton(
                        enabled = !refreshingLinks,
                        onClick = {
                            refreshingLinks = true
                            scope.launch {
                                // Only a list read that actually lands releases the latch.
                                try {
                                    documentsOwnedRequest(onReadFailure) { repo.api.reportLinks(fid, memberId) }
                                    mintUnconfirmed = false
                                } catch (cancelled: kotlinx.coroutines.CancellationException) {
                                    throw cancelled
                                } catch (error: Exception) {
                                    // Still unknown: the latch stays and the list shows its own state.
                                } finally {
                                    refreshingLinks = false
                                    linksRefresh++
                                }
                            }
                        },
                    ) { Text(DoctorSharingCopy.REFRESH_LINKS) }
                }
                if (sealing) MutedText(OutwardSharingCopy.PREPARING)
                AuthRetryNotice(mintRetries, action, "", now)
                refusal?.let { refused ->
                    ReportRefusalNotice(refused, retryReady && !busy) {
                        if (refusalFromRead) {
                            refusal = null
                            linksRefresh++
                            previewRefresh++
                        } else {
                            mint()
                        }
                    }
                }
                // The link's full URL + generated password are shown ONCE, right after creation.
                created?.let { link ->
                    if (link.url != null && delivery == DoctorDelivery.EMAIL && !link.emailed) {
                        Text(DoctorSharingCopy.EMAIL_UNCONFIRMED, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                    }
                    CreatedReportLink(link, chooserTitle = if (hubOnly) "Share hub link" else "Share report link")
                }
                if (memberId != null) {
                    // Existing links stay manageable on every step, whatever the hold.
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                    // Read-safe: the header claims active links only when some were read.
                    MutedText(activeLinksHeader(links?.getOrNull().orEmpty().any { it.revoked_at == null && it.can_revoke != false }))
                    ListState(links, empty = "No active links.") { list ->
                        list.filter { it.revoked_at == null }.forEach { link ->
                            ReportLinkRow(
                                link = link,
                                onRevoke = {
                                    scope.launch {
                                        // A new revoke retires an earlier refusal's sentence (twin: iOS DoctorSharingFlow).
                                        shareError = null
                                        try {
                                            // A refused revoke (not this login's link) is not access withdrawn;
                                            // the refresh below then shows the row as not revocable.
                                            documentsOwnedRequest(onReadFailure) { revokeLinkRequest { repo.api.deleteReportLink(fid, link.id) } }
                                            if (created?.id == link.id) created = null
                                            linksRefresh++
                                        } catch (cancelled: kotlinx.coroutines.CancellationException) {
                                            throw cancelled
                                        } catch (error: Exception) {
                                            // Preserve the existing quiet failure contract and retain the
                                            // active link for an explicit retry. A refusal says the
                                            // server's own sentence (twin: iOS DoctorSharingFlow).
                                            if (error is LinkRevokeRefused) {
                                                shareError = error.message
                                                linksRefresh++
                                            }
                                        }
                                    }
                                },
                            )
                        }
                    }
                }
            }
        },
    )
}

@Composable
private fun DoctorFact(label: String, value: String) {
    Column(Modifier.fillMaxWidth().semantics(mergeDescendants = true) {}) {
        Text(label, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Text(value, style = MaterialTheme.typography.bodyMedium)
    }
}

/** Turning the menstrual-cycle section ON is the moment to ask, exactly as the hereditary section
 *  does for a third party's data — the one category where a mis-share is not recoverable. */
@Composable
private fun CycleShareAcknowledgment(checked: Boolean, onChange: (Boolean) -> Unit) {
    Surface(
        color = MaterialTheme.colorScheme.tertiaryContainer,
        shape = MaterialTheme.shapes.medium,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(
                "This report includes menstrual-cycle data",
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.Medium,
                color = MaterialTheme.colorScheme.onTertiaryContainer,
            )
            Text(
                "Period dates, cycle averages and symptom frequencies. Anyone " +
                    "with the link can read them until it expires, and revoking " +
                    "it later does not un-read what was already opened.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onTertiaryContainer,
            )
            ToggleRow("I mean to share menstrual-cycle data in this report.", checked, onChange = onChange)
        }
    }
}

/** The Share step's controls: delivery choice, the email recipient (the protected link only,
 *  never the report or its password) and protection. None of them changes the reviewed scope. */
@Composable
private fun DoctorDeliveryChoices(
    repo: DossierMDRepository,
    familyId: String,
    delivery: DoctorDelivery,
    onDelivery: (DoctorDelivery) -> Unit,
    recipientEmail: String,
    onRecipient: (String) -> Unit,
    recipientError: String?,
    passwordProtect: Boolean,
    onProtect: (Boolean) -> Unit,
    onReadFailure: (Throwable) -> Unit,
    sealed: Boolean = false,
    onSubmit: () -> Unit,
) {
    Text(DoctorSharingCopy.DELIVERY_HEADING, style = MaterialTheme.typography.titleSmall,
        modifier = Modifier.semantics { heading() })
    // A device-sealed link is never emailed (ADR-0061): its key travels only in the URL the
    // person copies or shares themselves.
    val offered = DoctorDelivery.entries.filter { !(sealed && it == DoctorDelivery.EMAIL) }
    ChipRow(offered.map { it.name to it.label }, delivery.name) { onDelivery(DoctorDelivery.valueOf(it)) }
    when (delivery) {
        // Native print waits for the complete renderer (row 3); the selection is kept.
        DoctorDelivery.PRINT -> MutedText(DoctorSharingCopy.PRINT_SCOPE_UNSUPPORTED)
        DoctorDelivery.EMAIL -> {
            RecipientEmailField(
                repo, familyId, recipientEmail,
                onReadFailure = onReadFailure,
                error = recipientError,
                onSubmit = onSubmit,
                onChange = onRecipient,
            )
            MutedText(DoctorSharingCopy.EMAIL_LINK_ONLY)
        }
        DoctorDelivery.LINK -> Unit
    }
    if (delivery != DoctorDelivery.PRINT) {
        ToggleRow("Password protect (recommended)", passwordProtect, onChange = onProtect)
    }
}

/** "Before you share": exactly what the final action will do, immediately above it. */
@Composable
private fun DoctorSummary(delivery: DoctorDelivery, recipientEmail: String, person: String, expiry: Int, passwordProtect: Boolean) {
    Text(DoctorSharingCopy.SUMMARY_HEADING, style = MaterialTheme.typography.titleSmall,
        modifier = Modifier.semantics { heading() })
    if (delivery == DoctorDelivery.EMAIL) DoctorFact(DoctorSharingCopy.SUMMARY_SEND_TO, trimRecipient(recipientEmail))
    DoctorFact(DoctorSharingCopy.SUMMARY_PERSON, person)
    if (delivery != DoctorDelivery.PRINT) {
        DoctorFact(DoctorSharingCopy.SUMMARY_EXPIRES, if (expiry == 1) "In 1 day" else "In $expiry days")
        DoctorFact(
            DoctorSharingCopy.SUMMARY_PROTECTION,
            if (passwordProtect) DoctorSharingCopy.PROTECTION_PASSWORD else DoctorSharingCopy.PROTECTION_NONE,
        )
    }
}
