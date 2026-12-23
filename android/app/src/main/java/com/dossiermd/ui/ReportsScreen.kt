package com.dossiermd.ui

import androidx.compose.ui.platform.LocalContext
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.padding
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.saveable.rememberSaveable
import com.dossiermd.data.AppGson
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RowTrail
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.key
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.ReportLabPanelItem
import com.dossiermd.data.ReportLabResultItem
import com.dossiermd.data.ReportNutritionDay
import com.dossiermd.data.MeasurementWindowOut
import com.dossiermd.data.ReportSleepNight
import com.dossiermd.data.ReportSleepSummary
import com.dossiermd.data.ReportOut
import com.dossiermd.data.ReportRecordItem
import com.dossiermd.data.ReportScheduleCreate
import com.dossiermd.data.ReportScheduleOut
import com.dossiermd.data.ReportScheduleUpdate
import com.dossiermd.data.ReportSupplementItem
import com.dossiermd.data.ReportTemplateCreate
import com.dossiermd.data.ReportTemplateOut
import com.dossiermd.data.ReportWorkoutItem
import com.dossiermd.data.Session
import androidx.compose.ui.window.DialogProperties
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.design.ListReadEmpty
import com.dossiermd.ui.design.ReadFactSection
import com.dossiermd.ui.design.readFact
import com.dossiermd.data.ReportScheduleCreated
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.CancellationException

private val WINDOW_OPTIONS =
    listOf("" to "All", "14" to "14d", "30" to "30d", "90" to "90d", "180" to "180d", "365" to "1y")

private val CADENCES = listOf("weekly" to "Weekly", "fortnightly" to "Fortnightly", "monthly" to "Monthly")

// TWIN: iOS Screens/ReportsScreen.swift ReportScheduleWrites. ViewModel-owned, memory only.
internal data class SchedulePassword(
    val password: String,
    val recipient: String,
    val recoveredRecipient: Boolean = false,
    // Made on this device (ADR-0061): DossierMD never had it, so it can't show it again.
    val sealed: Boolean = false,
)

internal class ReportScheduleWrites(private val scope: CoroutineScope) {
    var form by mutableStateOf(FormWriteState(scope))
        private set
    var template by mutableStateOf<ReportTemplateOut?>(null)
        private set
    private var emailState by mutableStateOf("")
    /** The typed recipient; any edit clears the inline recipient error. */
    var email: String
        get() = emailState
        set(value) { emailState = value; recipientError = null }
    /** The inline recipient error (REPORT_RECIPIENT_ERROR) — a new attempt's preflight or a
     *  recognised server 422 at ["body","recipient_email"]. Never the server's own text. */
    var recipientError by mutableStateOf<String?>(null)
        private set
    /** Bumped whenever the dialog should move focus to the recipient field (its inline error). */
    var recipientFocus by mutableStateOf(0)
        private set
    /** The NEW-attempt preflight. A test may swap it to stand in for a body an older build already
     *  sent; an unknown attempt never consults it (its frozen request replays verbatim). */
    @androidx.annotation.VisibleForTesting
    internal var recipientPreflight: (String) -> String? = { reportRecipientError(it, required = true) }
    var cadence by mutableStateOf("monthly")
    var password by mutableStateOf<SchedulePassword?>(null)
        private set
    var replacement by mutableStateOf<ReportScheduleOut?>(null)
    var errorScheduleId by mutableStateOf<String?>(null)
        private set
    var refresh by mutableStateOf(0)
        private set
    // TWIN: web ReportsPage.tsx ScheduleAttempt ↔ iOS ReportsScreen.swift CreateDraft.
    private class CreateAttempt(
        var form: FormWriteState,
    ) {
        var key = newCreateKey()
        // When the request was first frozen: Retry keeps the original age.
        var capturedAtEpochMs: Long? = null
        var email = ""
        var cadence = "monthly"
        var firstRequest: ReportScheduleCreate? = null
        var unknown by mutableStateOf(false)
        // ADR-0061: a sealed family's device-made schedule password and salt, held in memory
        // with the frozen request until shown; the create carries no keys, the bind after it does.
        var sealedSecret: com.dossiermd.data.OutwardShares.ScheduleSecret? = null
    }
    private val createAttempts = mutableMapOf<String, CreateAttempt>()
    private var attempt by mutableStateOf<CreateAttempt?>(null)
    var replacementUnknown by mutableStateOf(false)
        private set
    /** (TWIN: web ReportsPage passwordAdmission): a busy security-check lane is a
     *  per-schedule wait; only an explicit tap retries, and it is a definite refusal. */
    val passwordAdmission = AuthRetryState()
    val createUnknown get() = attempt?.unknown == true
    /** The create's canonical presenter; its Retry resends the frozen request and key. */
    @androidx.compose.runtime.Composable
    fun CreateRecovery() {
        FormActionMessage(form.error ?: refusal, onRetry = form.retryAction,
            failureRevision = form.failureRevision, onStartNewAfterReview = form.startNewAction)
    }
    /** A recovered request's definite refusal, shown once its fresh canonical state is editable. */
    var refusal by mutableStateOf<String?>(null)
        private set
    private var epoch = 0
    private var retired = false
    /** True while this device derives a sealed schedule's keys (Argon2id, off the main thread). */
    var sealingKeys by mutableStateOf(false)
        private set
    val passwordBusy get() = form.busy || password != null || sealingKeys
    fun open(template: ReportTemplateOut) {
        if (retired || passwordBusy) return
        this.template = template
        val draft = createAttempts.getOrPut(template.id) { CreateAttempt(createForm()) }
        attempt = draft
        val frozen = if (draft.unknown) requireNotNull(draft.firstRequest) else null
        email = frozen?.recipient_email ?: draft.email
        cadence = frozen?.cadence ?: draft.cadence
        form = draft.form
        refusal = null
        recipientError = null
        errorScheduleId = null
    }
    fun dismissCreate() {
        if (!form.busy) {
            attempt?.let {
                if (it.unknown) refresh++ else { it.email = email; it.cadence = cadence }
            }
            template = null
        }
    }
    fun done() { password = null }
    fun clear() {
        retired = true
        epoch++
        template = null
        password = null
        replacement = null
        createAttempts.clear()
        passwordAdmission.clear()
        attempt = null
        replacementUnknown = false
        errorScheduleId = null
        recipientError = null
        form = FormWriteState(scope)
    }
    /** The create's canonical keyed state; a definite refusal keeps this flow's own copy. */
    private fun createForm() = FormWriteState(scope, failureMessage = { e, _ ->
        (e as? Exception)?.let { passwordWriteFailure(it, SCHEDULE_CREATE_FAILED).message } ?: SCHEDULE_CREATE_FAILED
    })

    /** The create is one canonical keyed attempt (FormWriteState.runKeyed) over the
     *  frozen request and the draft's key — a lost answer shows the unknown outcome with Retry of
     *  the same bytes and key, and a reopened dialog replays the same request. The replay policy
     *  is unchanged: a definite 400/422 refusal of a recovered request reopens editing under the
     *  same key; a 404/409 drops the key.
     *  The dialog's button and the keyboard action both call this. A NEW attempt runs the
     *  recipient preflight first — a malformed address shows/focuses the inline error and keeps the
     *  draft, before any busy state, request or key. An UNKNOWN attempt skips it and replays its
     *  frozen request and key verbatim (TWIN: web ReportsPage ScheduleDialog / iOS create). */
    fun create(repo: DossierMDRepository, fid: String, sharing: RecentAuthState? = null) {
        val tpl = template ?: return
        if (retired || passwordBusy) return
        val draft = attempt ?: return
        if (!draft.unknown) {
            val invalid = recipientPreflight(email)
            if (invalid != null) {
                draft.email = email
                draft.cadence = cadence
                recipientError = invalid
                recipientFocus++
                return
            }
        }
        // ADR-0061: a sealed family's schedule is created with no keys (they are bound to
        // its id); this device makes the password now and binds its keys once the id exists.
        if (!draft.unknown && com.dossiermd.data.OutwardShares.sealsOnDevice(fid) && draft.sealedSecret == null) {
            draft.sealedSecret = com.dossiermd.data.OutwardShares.newScheduleSecret()
        }
        val request = if (draft.unknown) requireNotNull(draft.firstRequest) else {
            draft.email = email
            draft.cadence = cadence
            ReportScheduleCreate(tpl.id, trimRecipient(email), cadence, shows_password = true)
                .also { draft.firstRequest = it }
        }
        val secret = draft.sealedSecret
        createAttempts[tpl.id] = draft
        refusal = null
        recipientError = null
        val recovering = draft.unknown
        val generation = epoch
        var created: ReportScheduleCreated? = null
        var sealedBound = false
        errorScheduleId = null
        val captured = draft.capturedAtEpochMs ?: com.dossiermd.data.offline.RetryClock.SYSTEM.wallMs().also { draft.capturedAtEpochMs = it }
        val frozen = WriteSnapshot(WriteOwner(null, "", fid, tpl.id, "report-schedules"),
            AppGson.toJson(request), draft.key, captured)
        val sending = form
        sending.runKeyed(frozen, write = { attempt ->
            if (retired || generation != epoch) throw CancellationException("Report schedule owner changed")
            try {
                // ONE sender, so the form-write manifest's single create site covers both paths.
                val send: suspend (String?) -> ReportScheduleCreated = { stepUp ->
                    repo.api.createReportSchedule(attempt.owner.familyId, attempt.requestBody(), attempt.key, stepUp) }
                created = if (sharing == null) send(null) else sharing.runSharing(send = send)
                // The schedule exists, password-required, so it sends nothing yet: set its
                // password with keys wrapped for its real id. If that fails the password is never
                // shown (nobody may rely on it) and the row asks for a new one (RESEAL_REQUIRED).
                if (secret != null) {
                    sealingKeys = true
                    sealedBound = try {
                        com.dossiermd.data.OutwardShares.bindScheduleKeys(repo.api, attempt.owner.familyId,
                            requireNotNull(created).schedule.id, secret)
                        true
                    } catch (e: CancellationException) {
                        throw e
                    } catch (_: Exception) {
                        false
                    } finally {
                        sealingKeys = false
                    }
                }
            }
            catch (e: Exception) {
                if (generation == epoch) {
                    if (OfflinePolicy.isApiRejection(e, setOf(404, 409))) {
                        createAttempts.remove(tpl.id)
                        draft.key = newCreateKey()
                        draft.firstRequest = null
                        draft.sealedSecret = null
                        draft.capturedAtEpochMs = null
                        draft.unknown = false
                    } else if (recovering && OfflinePolicy.isApiRejection(e, setOf(400, 422))) {
                        // TWIN: web ReportsPage.ScheduleDialog / iOS ReportScheduleWrites.create.
                        // Body-only validation before key lookup cannot newly refuse a frozen replay; new 400/422 checks must follow reserve.
                        draft.unknown = false
                        draft.email = request.recipient_email
                        draft.cadence = request.cadence
                        email = draft.email
                        cadence = draft.cadence
                    } else if (passwordWriteOutcomeUnknown(e)) {
                        draft.unknown = true
                        refresh++
                    }
                    if (!passwordWriteOutcomeUnknown(e)) {
                        // A definite refusal stored nothing: once this flight settles the draft
                        // edits again (a fresh canonical state carrying the refusal's copy) under
                        // the draft's key — a new one after a 404/409.
                        val message = passwordWriteFailure(e, SCHEDULE_CREATE_FAILED).message ?: SCHEDULE_CREATE_FAILED
                        // DossierMD's own recipient 422 becomes the field's inline error
                        // (after the outcome/key transitions above); anything else stays the form's.
                        val recipient = recipientValidationError(e)
                        scope.launch {
                            sending.awaitFlight()
                            if (draft.form === sending && generation == epoch && !retired) {
                                draft.form = createForm().also { fresh -> if (this@ReportScheduleWrites.form === sending) this@ReportScheduleWrites.form = fresh }
                                if (recipient != null && this@ReportScheduleWrites.attempt === draft) {
                                    refusal = null
                                    recipientError = recipient
                                    recipientFocus++
                                } else refusal = message
                            }
                        }
                    }
                }
                throw e
            }
            com.dossiermd.data.QuickLogOutcome.SYNCED
        }, onSuccess = {
            if (generation == epoch) {
                val result = requireNotNull(created)
                val sealedPassword = secret?.password?.takeIf { sealedBound }
                draft.sealedSecret = null
                password = (if (secret != null) sealedPassword else result.password)?.takeIf { it.isNotEmpty() }?.let {
                    SchedulePassword(it, result.schedule.recipient_email, recovering &&
                        comparableRecipient(result.schedule.recipient_email) != comparableRecipient(request.recipient_email),
                        sealed = sealedPassword != null)
                }
                template = null
                createAttempts.remove(tpl.id)
                attempt = null
                refresh++
            }
        }, deadlineMs = SHARING_WRITE_DEADLINE_MS)
    }
    fun replace(repo: DossierMDRepository, fid: String, schedule: ReportScheduleOut) {
        if (retired || passwordBusy || !passwordAdmission.canRetry(schedulePasswordAction(schedule.id))) return
        replacement = null
        replacementUnknown = false
        form = FormWriteState(scope)
        errorScheduleId = schedule.id
        val generation = epoch
        var result: String? = null
        form.run(SCHEDULE_PASSWORD_REPLACE_FAILED, write = {
            if (retired || generation != epoch) return@run
            try {
                result = if (schedule.sealed || com.dossiermd.data.OutwardShares.sealsOnDevice(fid)) {
                    // ADR-0061: a sealed schedule's new password is made on this device and
                    // only its derived keys are sent (PATCH sealed_keys).
                    val secret = com.dossiermd.data.OutwardShares.newScheduleSecret()
                    com.dossiermd.data.OutwardShares.bindScheduleKeys(repo.api, fid, schedule.id, secret)
                    secret.password
                } else repo.api.replaceReportSchedulePassword(fid, schedule.id).password
            }
            catch (e: Exception) {
                // Refused before any work: the wait is shown on the row, not an unknown outcome.
                if (generation == epoch && e !is CancellationException &&
                    passwordAdmission.record(schedulePasswordAction(schedule.id), e)
                ) return@run
                if (generation == epoch && passwordWriteOutcomeUnknown(e)) {
                    replacementUnknown = true
                    refresh++
                }
                throw passwordWriteFailure(e, SCHEDULE_PASSWORD_REPLACE_FAILED)
            }
        }, onSuccess = {
            val replaced = result
            if (generation == epoch && replaced != null) {
                passwordAdmission.clear(schedulePasswordAction(schedule.id))
                password = SchedulePassword(replaced, schedule.recipient_email,
                    sealed = schedule.sealed || com.dossiermd.data.OutwardShares.sealsOnDevice(fid))
                refresh++
            }
        })
    }
}

// TWIN: web/src/lib/writeOutcome.ts outcomeUnknown ↔ iOS Screens/ReportsScreen.swift passwordWriteOutcomeUnknown.
// KnownOfflineApi refused before sending; only a request that was sent can have an unknown result.
internal fun passwordWriteOutcomeUnknown(error: Throwable): Boolean {
    if (error is com.dossiermd.data.offline.KnownOfflineException || error is LocalWriteRefusal) return false
    if (error is kotlinx.coroutines.TimeoutCancellationException) return true
    if (error is CancellationException) return false
    val status = (error as? retrofit2.HttpException)?.code()
    return status == null || status >= 500
}
// TWIN: iOS Screens/ReportsScreen.swift passwordWriteFailure.
internal fun passwordWriteFailure(error: Exception, fallback: String): Exception {
    if (error is CancellationException || error is com.dossiermd.data.offline.KnownOfflineException || error is LocalWriteRefusal) return error
    if ((error as? retrofit2.HttpException)?.code() == 404 && friendlyWriteError(error, fallback) == POLICY_DENIED_MESSAGE) {
        return IllegalStateException(POLICY_DENIED_MESSAGE, error)
    }
    return IllegalStateException(if (passwordWriteOutcomeUnknown(error)) UNCONFIRMED_WRITE_MESSAGE else fallback, error)
}

// TWIN: iOS Screens/ReportsScreen.swift reportSchedulePaused; web ReportsPage.tsx schedule row.
internal fun reportSchedulePaused(active: Boolean, passwordSet: Boolean?): Boolean =
    !active || passwordSet == false

/** Reports builder (Data → Reports). Pick a person + sections + a diary window, preview the
 *  physician-ready report live, save it as a template, or schedule a password-protected copy
 *  by email. Twin of web ReportsPage + ReportView. Android mints share links elsewhere
 *  (PersonScreen); this is the builder/templates/schedules surface. */
@Composable
fun ReportsScreen(vm: MainViewModel, session: Session, onOpenData: () -> Unit = {}, onOpenYearReview: () -> Unit = {}) {
    key(vm.repo, session.me.id, session.activeFamilyId, canEdit(session)) { ReportsContent(vm, session, onOpenData, onOpenYearReview) }
}

@Composable
private fun ReportsContent(vm: MainViewModel, session: Session, onOpenData: () -> Unit, onOpenYearReview: () -> Unit) {
    val repo = vm.repo
    val fid = session.activeFamilyId
    val editable = canEdit(session)
    val scope = rememberCoroutineScope()

    val membersState by load(fid) { repo.api.members(fid) }
    // Read-safe: who is on screen; the screen shows its own error when people fail to load.
    val members = membersState?.getOrNull() ?: emptyList()
    var memberId by
        remember(members) {
            mutableStateOf(session.selfMemberId ?: members.firstOrNull()?.id ?: "")
        }
    var builderOpen by rememberSaveable(fid) { mutableStateOf(false) }
    var sectionsOpen by rememberSaveable { mutableStateOf(false) }
    var writeError by remember { mutableStateOf<String?>(null) }
    var writing by remember { mutableStateOf(false) }
    // "Save as template" is one canonical keyed attempt (its frozen body and key).
    val templateWrite = rememberCreateFormWrite(repo, fid, "report-template")
    var previewRefresh by remember { mutableStateOf(0) }
    // A fresh builder opens with the safe defaults this unit's flags allow; sensitive
    // sections are opt-in, and an unavailable one is never offered or sent (the server 404s it).
    val available = availableReportSections(session::operatorFlag)
    var selected by remember { mutableStateOf(initialReportSections(available).toSet()) }
    var windowDays by remember { mutableStateOf("") }
    var refresh by remember { mutableStateOf(0) }
    var saveOpen by remember { mutableStateOf(false) }
    // The one "Share with a doctor" journey, started from this screen's current person.
    var doctorOpen by remember { mutableStateOf(false) }
    val scheduleWrites = vm.reportScheduleWrites(session)

    val sendable = sendableReportSections(selected, available)
    val sectionsCsv = sendable.joinToString(",")
    val preview by
        key(fid, memberId, sectionsCsv, windowDays, builderOpen, previewRefresh, displayZone().id) {
        load(Unit) {
            if (!builderOpen || memberId.isBlank() || sendable.isEmpty()) null
            else
                repo.api.getMemberReport(
                    fid,
                    memberId,
                    sections = sectionsCsv,
                    windowDays = windowDays.ifBlank { null }?.toIntOrNull(),
                    tz = displayZone().id,
                )
        }
        }
    // The deliberate review of exactly this scope. Its reviewed template save is held
    // with the native renderer (row 3); the unreviewed "Save as template" stays as it was.
    val review = rememberReportReview(repo, session.me.id)
    val reviewScope = ReviewScope(reviewOwner(repo, session.me.id), fid, memberId, sendable,
        windowDays.ifBlank { null }?.toIntOrNull(), emptySet(), null, 14, reviewFormat())
    androidx.compose.runtime.LaunchedEffect(reviewScope) { review.scopeChanged(reviewScope) }
    val previewRefusal = preview?.exceptionOrNull()?.let { reportRefusal(it) }
    val previewRetryReady = rememberRetryReady(previewRefusal)
    val templates by load(listOf(fid, refresh, scheduleWrites.refresh)) { repo.api.listReportTemplates(fid) }
    val schedules by load(listOf(fid, refresh, scheduleWrites.refresh)) { repo.api.listReportSchedules(fid) }

    scheduleWrites.password?.let { password ->
        SchedulePasswordDialog(password, scheduleWrites::done)
    }
    if (scheduleWrites.template != null) ScheduleDialog(scheduleWrites, repo, fid)
    scheduleWrites.replacement?.let { schedule ->
        ConfirmDialog(
            title = SCHEDULE_PASSWORD_REPLACE_TITLE,
            body = SCHEDULE_PASSWORD_REPLACE_NOTE,
            confirmLabel = SCHEDULE_PASSWORD_REPLACE_LABEL,
            onConfirm = { scheduleWrites.replace(repo, fid, schedule) },
            onDismiss = { scheduleWrites.replacement = null },
        )
    }

    if (doctorOpen) {
        DoctorSharingFlow(repo, session,
            preset = DoctorSharingPreset(memberId = memberId.ifBlank { null }, sections = null, windowDays = null, hubRef = null),
            onDismiss = { doctorOpen = false })
    }

    if (!builderOpen) {
        ScreenColumn("Reports", eyebrow = "More · Data",
            intro = "Assembled summaries you can hand to a clinician or keep.") {
            Button(onClick = { doctorOpen = true }, shape = RoundedCornerShape(12.dp),
                modifier = Modifier.fillMaxWidth().testTag("doctor.entry")) { Text(DoctorSharingCopy.ENTRY) }
            MutedText(ACCESS_KINDS.first { it.key == "reports" }.copy)
            RecordListBody(listOf(RecordSection("Generate", buildList {
                add(RecordRow("Appointment summary", "One person · last 12 months · choose included sections",
                    RowTrail.Plain("Build"), { windowDays = "365"; builderOpen = true }))
                add(RecordRow("Full record export", "Portable archives and encrypted backups",
                    RowTrail.Plain("Build"), onOpenData))
                if (session.flag("year_review")) add(RecordRow("Year in review", "Choose a year and review your recorded trends",
                    RowTrail.Plain("Build"), onOpenYearReview))
                add(RecordRow("Custom report", "Choose a person, diary window and sections",
                    RowTrail.Plain("Build"), { builderOpen = true }))
            })))
            ReadFactSection(templates.readFact(), "your saved reports", onRetry = { refresh++ }) { list ->
                if (list.isEmpty()) ListReadEmpty("No saved templates yet.")
                if (list.isNotEmpty()) RecordListBody(listOf(RecordSection("Saved templates", list.map { t ->
                    RecordRow(t.name, "${t.sections.size} section${if (t.sections.size == 1) "" else "s"}" + (t.window_days?.let { " · last ${it}d" } ?: " · all recorded dates"),
                        RowTrail.Plain("Build"), {
                            memberId = t.member_id
                            // A saved definition loads exactly as stored (not a fresh review).
                            selected = t.sections.toSet()
                            windowDays = t.window_days?.toString() ?: ""
                            builderOpen = true
                        })
                })))
            }
            MutedText("Templates save your choices. Open a report to preview its contents before sharing.")
        }
        return
    }
    BackHandler { builderOpen = false }
    ScreenColumn("Build report", eyebrow = "More · Data", onBack = { builderOpen = false },
        intro = "Choose what goes into this person's report.") {
        if (membersState?.isFailure == true) MutedText("Could not load people.")
        if (members.size > 1) {
            SectionCard("Person") {
                ChipRow(members.map { it.id to it.display_name }, memberId) { memberId = it }
            }
        }

        TextButton(onClick = { sectionsOpen = !sectionsOpen }) {
            Text("${sendable.size} sections included · ${if (sectionsOpen) "Hide" else "Change"}")
        }
        if (sectionsOpen) SectionCard("Sections") {
            REPORT_SECTIONS.filter { (key, _) -> key in available || key in selected }.forEach { (key, label) ->
                // A loaded template may hold a section that is now off: shown, never sent.
                val off = key !in available
                ToggleRow(
                    label,
                    key in selected && !off,
                    enabled = !off,
                    subtitle = if (off) "Not available" else null,
                ) { on ->
                    selected = if (on) selected + key else selected - key
                }
            }
        }

        SectionCard(if (windowDays.isBlank()) "Diary window · all dates" else "Diary window · last $windowDays days") {
            ChipRow(WINDOW_OPTIONS, windowDays) { windowDays = it }
        }

        writeError?.let { MutedText(it) }
        if (editable) {
            OutlinedButton(
                onClick = { writeError = null; saveOpen = true },
                enabled = memberId.isNotBlank() && sendable.isNotEmpty(),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Save as template")
            }
            if (!review.active) OutlinedButton(
                onClick = { review.start(reviewScope) },
                enabled = memberId.isNotBlank() && sendable.isNotEmpty(),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text(ReportReviewCopy.REVIEW_ACTION)
            }
        }

        SectionCard("Preview") {
            if (review.active) ReportReview(review, available) else when {
                memberId.isBlank() || selected.isEmpty() ->
                    MutedText("Pick a person and at least one section.")
                preview == null -> MutedText("Loading…")
                previewRefusal != null ->
                    // A refusal never leaves an earlier report on screen.
                    ReportRefusalNotice(previewRefusal, previewRetryReady) { previewRefresh++ }
                preview?.isFailure == true -> {
                    MutedText("Couldn't build the preview.")
                    TextButton(onClick = { previewRefresh++ }) { Text("Try preview again") }
                }
                else -> preview?.getOrNull()?.let { ReportView(it) }
            }
        }

        SectionCard("Saved templates") {
            ReadFactSection(templates.readFact(), "your saved reports", onRetry = { refresh++ }) { list ->
                if (list.isEmpty()) ListReadEmpty("No saved templates yet.")
                else Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    list.forEach { t ->
                        RowItem(
                            title = t.name,
                            subtitle =
                                "${t.sections.size} section${if (t.sections.size == 1) "" else "s"}" +
                                    (t.window_days?.let { " · ${it}d window" } ?: ""),
                            onClick = {
                                memberId = t.member_id
                                selected = t.sections.toSet() // loaded exactly as stored
                                windowDays = t.window_days?.toString() ?: ""
                            },
                            trailing = {
                                if (editable) {
                                    var confirmDelete by remember(t.id) { mutableStateOf(false) }
                                    Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                                        // Only a reviewed (doctor-v1) definition may be scheduled.
                                        if (t.selection_policy_version == DOCTOR_SELECTION_POLICY) {
                                            TextButton(enabled = !scheduleWrites.passwordBusy, onClick = { scheduleWrites.open(t) }) { Text("Schedule") }
                                        }
                                        TextButton(onClick = { writeError = null; confirmDelete = true }) { Text("Delete") }
                                    }
                                    if (confirmDelete) {
                                        ConfirmDialog(
                                            title = "Delete this template?",
                                            body = "“${t.name}” will be gone, and any email schedule built from it stops too.",
                                            confirmLabel = "Delete template",
                                            destructive = true,
                                            busy = writing,
                                            error = writeError,
                                            onConfirm = {
                                                if (!writing) {
                                                    writing = true
                                                    writeError = null
                                                    scope.launch {
                                                        try {
                                                            repo.api.deleteReportTemplate(fid, t.id)
                                                            refresh++
                                                            confirmDelete = false
                                                        } catch (e: CancellationException) {
                                                            throw e
                                                        } catch (_: Exception) {
                                                            writeError = "Could not delete the template. Try again."
                                                        } finally {
                                                            writing = false
                                                        }
                                                    }
                                                }
                                            },
                                            onDismiss = { if (!writing) confirmDelete = false },
                                        )
                                    }
                                }
                            },
                        )
                        // A template that is not a reviewed definition is not schedulable here.
                        if (editable && t.selection_policy_version != DOCTOR_SELECTION_POLICY) {
                            MutedText(ReportReviewCopy.NATIVE_RENDERER_HOLD)
                        }
                    }
                }
            }
        }

        SectionCard("Email schedules") {
            ReadFactSection(schedules.readFact(), "your email schedules", onRetry = { refresh++ }) { list ->
                if (list.isEmpty()) ListReadEmpty("No schedules — send yourself a report on a cadence.")
                else Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    // Read-safe: unread templates only keep Resume off.
                    val reviewed = templates?.getOrNull().orEmpty()
                        .filter { it.selection_policy_version == DOCTOR_SELECTION_POLICY }.map { it.id }.toSet()
                    list.forEach { s ->
                        ReportScheduleRow(s, editable, s.template_id in reviewed, repo, fid, scheduleWrites) { refresh++ }
                    }
                }
            }
        }


    }

    if (saveOpen) {
        SaveTemplateDialog(
            onDismiss = { if (!templateWrite.busy) saveOpen = false },
            write = templateWrite,
            onSave = { name ->
                val request = ReportTemplateCreate(
                    member_id = memberId,
                    name = name,
                    sections = sendable,
                    window_days = windowDays.ifBlank { null }?.toIntOrNull(),
                )
                templateWrite.runKeyed(repo, fid, memberId, "report-templates", request,
                    write = { frozen -> repo.api.createReportTemplate(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                    onSuccess = { refresh++; saveOpen = false })
            },
        )
    }


}

@Composable
private fun ReportScheduleRow(
    s: ReportScheduleOut,
    editable: Boolean,
    // Resume is offered only for a reviewed (doctor-v1) template.
    resumable: Boolean,
    repo: DossierMDRepository,
    fid: String,
    scheduleWrites: ReportScheduleWrites,
    onChanged: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    val now = authRetryNow()
    var busy by remember(s.id) { mutableStateOf(false) }
    var error by remember(s.id) { mutableStateOf<String?>(null) }
    fun change(action: suspend () -> Unit) {
        if (busy) return
        busy = true
        error = null
        scope.launch {
            try {
                action()
                onChanged()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = friendlyWriteError(e, "Could not update the schedule. Try again.")
            } finally {
                busy = false
            }
        }
    }
    var confirmDelete by remember(s.id) { mutableStateOf(false) }
    Column {
        RowItem(
            title = s.template_name,
            subtitle = "${s.recipient_email} · ${s.cadence}" +
                (if (reportSchedulePaused(s.active, s.password_set)) " · paused" else
                    " · next ${runCatching { java.time.OffsetDateTime.parse(s.next_run_at).toInstant().toEpochMilli().let(::fmtDay) }.getOrDefault(s.next_run_at)}"),
        )
        // ADR-0061: a sealed schedule with no password set (its keys were never bound, or were
        // dropped) sends nothing until "New password" sets one on this device.
        if (s.sealed && s.password_set == false) MutedText(OutwardSharingCopy.RESEAL_REQUIRED)
        else s.last_status?.takeIf { it.isNotBlank() }?.let {
            MutedText(OutwardSharingCopy.scheduleStatusLine(it, s.recipient_email) ?: policyDeniedMessage(it) ?: it)
        }
        if (editable) Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            // A schedule paused for section review offers no Resume (the server 409s it).
            if (s.active || (resumable && s.last_status != REVIEW_REQUIRED_STATUS)) TextButton(enabled = !busy, onClick = {
                change { repo.api.updateReportSchedule(fid, s.id, ReportScheduleUpdate(active = !s.active)) }
            }) { Text(if (s.active) "Pause" else "Resume") }
            TextButton(
                enabled = !busy && !scheduleWrites.passwordBusy &&
                    scheduleWrites.passwordAdmission.canRetry(schedulePasswordAction(s.id), now),
                onClick = { if (!scheduleWrites.passwordBusy) scheduleWrites.replacement = s },
            ) { Text("New password") }
            TextButton(enabled = !busy, onClick = { error = null; confirmDelete = true }) { Text("Delete schedule") }
        }
        if (editable && !s.active && !resumable && s.last_status != REVIEW_REQUIRED_STATUS) {
            MutedText(ReportReviewCopy.NATIVE_RENDERER_HOLD)
        }
        error?.let { WriteError(it) }
        AuthRetryNotice(scheduleWrites.passwordAdmission, schedulePasswordAction(s.id), "", now)
        if (scheduleWrites.errorScheduleId == s.id) scheduleWrites.form.error?.let {
            WriteError(it)
            if (scheduleWrites.replacementUnknown) MutedText(SCHEDULE_PASSWORD_RETRY_NOTE)
        }
    }
    if (confirmDelete) {
        ConfirmDialog(
            title = "Delete this schedule?",
            body = "“${s.template_name}” stops emailing ${s.recipient_email} on its ${s.cadence} cadence.",
            confirmLabel = "Delete schedule",
            destructive = true,
            busy = busy,
            error = error,
            onConfirm = {
                if (!busy) {
                    busy = true
                    error = null
                    scope.launch {
                        try {
                            repo.api.deleteReportSchedule(fid, s.id)
                            onChanged()
                            confirmDelete = false
                        } catch (e: CancellationException) {
                            throw e
                        } catch (_: Exception) {
                            error = "Could not delete the schedule. Try again."
                        } finally {
                            busy = false
                        }
                    }
                }
            },
            onDismiss = { if (!busy) confirmDelete = false },
        )
    }
}

@Composable
private fun SaveTemplateDialog(onDismiss: () -> Unit, write: FormWriteState, onSave: (String) -> Unit) {
    // A reopened dialog shows the retained attempt's frozen name.
    var name by remember { mutableStateOf(write.snapshot?.decoded<ReportTemplateCreate>()?.name ?: "") }
    val busy = write.editsLocked
    FormDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        confirmButton = {
            Button(enabled = !busy && name.isNotBlank(), shape = RoundedCornerShape(12.dp), onClick = { if (!busy && name.isNotBlank()) onSave(name.trim()) }) { Text(if (write.busy) "Saving…" else "Save") }
        },
        dismissButton = { TextButton(enabled = !write.busy, onClick = { if (!write.busy) onDismiss() }) { Text("Cancel") } },
        title = { Text("Save report template") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()).padding(top = 8.dp)) {
            FormActionMessage(write.error, onRetry = write.retryAction, failureRevision = write.failureRevision,
                onStartNewAfterReview = write.startNewAction)
            OutlinedTextField(
                value = name,
                enabled = !busy,
                onValueChange = { if (!busy) name = it },
                label = { Text("Template name") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            }
        },
    )
}

@Composable
private fun ScheduleDialog(writes: ReportScheduleWrites, repo: DossierMDRepository, fid: String) {
    val template = writes.template ?: return
    val sharing = rememberSharingAuth(repo, fid)
    val busy = writes.form.busy || writes.sealingKeys
    val fieldsReadOnly = busy || writes.createUnknown || writes.form.editsLocked
    val email = writes.email
    val cadence = writes.cadence
    val onDismiss = writes::dismissCreate
    // The button and the keyboard's Done run this ONE submit; the recipient check lives
    // in ReportScheduleWrites.create so both (and a direct call) get the same preflight.
    val submit = { if (!busy) writes.create(repo, fid, sharing) }
    val recipientFocus = remember { androidx.compose.ui.focus.FocusRequester() }
    androidx.compose.runtime.LaunchedEffect(writes.recipientFocus, fieldsReadOnly) {
        if (writes.recipientFocus > 0 && writes.recipientError != null && !fieldsReadOnly) {
            runCatching { recipientFocus.requestFocus() }
        }
    }
    FormDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        confirmButton = {
            Button(enabled = !busy, shape = RoundedCornerShape(12.dp), onClick = submit) {
                Text(if (busy) "Scheduling…" else "Schedule")
            }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = { if (!busy) onDismiss() }) { Text("Cancel") } },
        title = { Text("Schedule \"${template.name}\"") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                writes.CreateRecovery()
                if (writes.sealingKeys) MutedText(OutwardSharingCopy.PREPARING)
                if (writes.createUnknown) MutedText(SCHEDULE_CREATE_RETRY_NOTE)
                MutedText(SCHEDULE_CREATE_NOTE)
                RecipientEmailField(
                    repo, fid, email,
                    label = "Recipient email",
                    enabled = !fieldsReadOnly,
                    error = writes.recipientError,
                    focusRequester = recipientFocus,
                    onSubmit = submit,
                ) { if (!fieldsReadOnly) writes.email = it }
                ChipRow(CADENCES, cadence, enabled = !fieldsReadOnly) { if (!fieldsReadOnly) writes.cadence = it }
            }
        },
    )
}

// ── The renderer (twin of web ReportView.tsx; a pragmatic subset — text rows, not per-metric
// charts). Each section is gated on report.sections. ──────────────────────────────────────

@Composable
internal fun ReportView(r: ReportOut) {
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Column {
            Text(r.member_name, fontWeight = FontWeight.SemiBold, style = androidx.compose.material3.MaterialTheme.typography.titleLarge)
            MutedText(reportDemographicLine(r))
        }

        fun has(s: String) = s in r.sections

        if (has("records")) {
            val allergies = r.records.filter { it.record_type == "allergy" || it.record_type == "intolerance" }
            val active = r.records.filter { it.record_type == "condition" && it.ended_on == null }
            val past = r.records.filter { it.record_type == "condition" && it.ended_on != null }
            val medsFromRecords = r.records.filter { it.record_type == "medication" }
            val medsFromSupps = r.supplements.filter { it.kind == "medication" }
            val other =
                r.records.filter {
                    it.record_type !in setOf("allergy", "intolerance", "condition", "medication")
                }
            ReportRecordGroup("Allergies & intolerances", allergies)
            ReportRecordGroup("Active conditions", active)
            ReportRecordGroup("Past / resolved conditions", past)
            if (medsFromRecords.isNotEmpty() || medsFromSupps.isNotEmpty()) {
                ReportSection("Current medications") {
                    medsFromRecords.forEach { RecordLine(it) }
                    medsFromSupps.forEach { SupplementLine(it) }
                }
            }
            ReportRecordGroup("Other records", other)
        }

        if (has("measurements") && (r.measurements.isNotEmpty() || r.measurement_excluded_unconvertible > 0 || r.measurement_window != null)) {
            ReportSection("Measurements & vitals${windowSuffix(r.window_days)}") {
                r.measurement_window?.let { MutedText(measurementReportPeriod(it)) }
                MutedText(REPORT_MEASUREMENT_SUMMARY_UNAVAILABLE)
                val excluded = r.measurement_excluded_unconvertible
                if (excluded > 0) MutedText("$excluded excluded from calculations — Unit needs review.")
                // Latest reading per metric series (a pragmatic stand-in for the web charts).
                r.measurements
                    .groupBy { prettyMetric(it.metric_type,it.custom_metric) + if(it.metric_type == "other") " (${it.unit.orEmpty()})" else "" }
                    .forEach { (name, rows) ->
                        val original = rows.maxByOrNull { it.measured_at }
                        val latest = original?.let { reportMeasurementForDisplay(it) }
                        if (original != null && latest == null) Text("$name: ${listOfNotNull(original.value,original.value2).joinToString("/") { trimNum(it) }} ${original.original_unit ?: original.unit.orEmpty()} · ${fmtDate(original.measured_at.take(10))} · Unit needs review — excluded from calculations")
                        if (latest != null) {
                            val v =
                                listOfNotNull(latest.value, latest.value2)
                                    .joinToString("/") { trimNum(it) }
                            Text("$name: $v ${latest.unit ?: ""} · ${fmtDate(latest.measured_at)}")
                            if(original != null && (original.value != latest.value || original.value2 != latest.value2 || original.unit != latest.unit)) {
                                MutedText("Entered: ${listOfNotNull(original.value,original.value2).joinToString("/") { trimNum(it) }} ${original.original_unit ?: original.unit.orEmpty()}")
                            }
                        }
                    }
            }
        }

        if (has("labs") && r.labs.isNotEmpty()) {
            ReportSection("Lab / test results") { r.labs.forEach { LabPanel(it) } }
        }

        if (has("records") && r.immunizations.isNotEmpty()) {
            ReportSection("Immunisations") {
                r.immunizations.forEach {
                    Text(
                        it.vaccine_code +
                            (it.dose_number?.let { d -> " · dose $d" } ?: "") +
                            (it.given_on?.let { g -> " · ${fmtDate(g)}" } ?: ""),
                    )
                }
            }
        }

        if (has("supplements")) {
            val supps = r.supplements.filter { it.kind != "medication" }
            if (supps.isNotEmpty()) {
                ReportSection("Supplements") {
                    // The regimen is listed as planned, never as consumed nutrients.
                    MutedText(NUTRIENT_COPY.plannedRegimen)
                    supps.forEach { SupplementLine(it) }
                }
            }
        }

        if (has("lifestyle")) {
            r.lifestyle?.let { l ->
                val lines =
                    buildList {
                        l.smoking_status?.let {
                            add(
                                "Smoking: $it" +
                                    (l.smoke_free_days?.let { d -> " ($d days smoke-free)" } ?: ""),
                            )
                        }
                        l.alcohol_units_per_week?.let { add("Alcohol: ${trimNum(it)} units/week") }
                    }
                if (lines.isNotEmpty()) {
                    ReportSection("Lifestyle / social history") { lines.forEach { Text(it) } }
                }
            }
        }

        if (has("assessments") && r.assessments.isNotEmpty()) {
            ReportSection("Assessment scores") {
                r.assessments.forEach {
                    Text(
                        "${it.label}: ${it.score}/${it.max_score}" +
                            (it.severity?.let { s -> " · $s" } ?: "") +
                            " · ${fmtDate(it.taken_on)}",
                    )
                }
            }
        }

        if (has("nutrition") && r.nutrition.isNotEmpty()) {
            ReportSection("Food diary${windowSuffix(r.window_days)}") {
                FoodNutrientReference(
                    identity = "report:${r.generated_at}",
                    meta = reportFoodInterpretation(r.nutrition),
                    birthYear = r.profile?.birth_year,
                )
                r.nutrition.forEach { NutritionDay(it) }
            }
        }

        if (has("exercise") && r.exercise.isNotEmpty()) {
            ReportSection("Exercise${windowSuffix(r.window_days)}") {
                r.exercise.forEach { Workout(it) }
            }
        }

        if (has("sleep")) {
            r.sleep?.takeIf { it.nights_logged > 0 }?.let { s ->
                ReportSection("Sleep${windowSuffix(r.window_days)}") {
                    Text("${s.nights_logged} nights logged")
                    Text("${reportSleepLabel(s)} · ${fmtDuration(reportSleepMinutes(s))}")
                    MutedText(reportSleepCounts(s))
                    s.avg_quality?.let { Text("Avg quality ${trimNum(it)}/5") }
                    s.nights.orEmpty().forEach { n ->
                        Text(fmtDate(n.night_of), fontWeight = FontWeight.Medium)
                        reportSleepNightLines(n).forEach { Text(it) }
                        n.quality?.let { Text("Quality $it/5") }
                        n.awakenings?.let { Text("$it awakenings") }
                    }
                }
            }
        }

        if (has("hereditary") && r.hereditary.isNotEmpty()) {
            ReportSection("Hereditary risk") {
                r.hereditary.forEach { ReportHereditaryRow(it) }
            }
        }

        if (has("cycle")) {
            r.cycle?.takeIf { it.logged_days > 0 }?.let { c ->
                ReportSection("Menstrual cycle") {
                    Text(
                        "${c.logged_days} days logged" +
                            (c.avg_cycle_length?.let { " · avg cycle ${it}d" } ?: "") +
                            (c.avg_period_length?.let { " · avg period ${it}d" } ?: "") +
                            (c.regularity?.let { " · $it" } ?: ""),
                    )
                    c.last_period_start?.let { Text("Last period started ${fmtDate(it)}") }
                }
            }
        }

        if (has("triggers") && r.triggers.isNotEmpty()) {
            ReportSection("Trigger patterns") {
                r.triggers.forEach { p ->
                    Text(p.label, fontWeight = FontWeight.Medium)
                    if (p.status == "locked") {
                        MutedText("Not enough data yet (${p.attacks_logged}/${p.attacks_needed}).")
                    } else {
                        p.findings.forEach { f ->
                            Text(
                                "• ${f.label} — ${f.tier}" +
                                    (f.odds_ratio?.let { " (OR ${trimNum(it)})" } ?: ""),
                            )
                        }
                    }
                }
            }
        }

        if (has("documents") && r.documents.isNotEmpty()) {
            ReportSection("Documents") {
                r.documents.forEach {
                    Text((it.display_name ?: it.filename) + (it.document_date?.let { d -> " · ${fmtDate(d)}" } ?: ""))
                }
            }
        }

        MutedText(
            "This report was generated by DossierMD from self-recorded data. It is not a medical " +
                "record and may be incomplete.",
        )
    }
}

private fun reportDemographicLine(r: ReportOut): String {
    val p = r.profile ?: return "Report generated ${fmtDate(r.generated_at)}"
    val bits =
        buildList {
            p.sex?.let { add(it.replaceFirstChar { c -> c.uppercase() }) }
            p.birth_year?.let { add("b. $it") }
            p.blood_type?.let { add("blood $it") }
        }
    return bits.joinToString(" · ").ifBlank { "Report" }
}

private fun windowSuffix(days: Int?): String = days?.let { " · last ${it}d" } ?: ""

private fun trimNum(v: Double): String = if (v % 1.0 == 0.0) v.toInt().toString() else v.toString()

@Composable
private fun ReportSection(title: String, content: @Composable () -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
        Text(title, fontWeight = FontWeight.SemiBold)
        content()
    }
}

@Composable
private fun ReportRecordGroup(title: String, records: List<ReportRecordItem>) {
    if (records.isEmpty()) return
    ReportSection(title) { records.forEach { RecordLine(it) } }
}

@Composable
private fun RecordLine(rec: ReportRecordItem) {
    // The canonical record date (ui/Records.kt): a year stays a year; unknown shows nothing.
    val date =
        (if (recordDateGroup(rec.date_precision, rec.occurred_year, rec.occurred_on) == RecordDateGroup.Unknown) ""
        else recordDateLabel(rec.date_precision, rec.occurred_year, rec.occurred_on, rec.occurred_on_approximate)) +
            (rec.ended_on?.let { " – ${fmtDate(it)}" } ?: "")
    val detail =
        rec.details
            ?.let { d ->
                listOfNotNull(d["reaction"], d["severity"], d["dose"], d["frequency"])
                    .joinToString(" · ") { it.toString() }
            }
            ?.takeIf { it.isNotBlank() }
    Text(
        rec.title +
            (if (rec.is_hereditary) " (hereditary)" else "") +
            (detail?.let { " — $it" } ?: "") +
            (if (date.isNotBlank()) "  ·  $date" else ""),
    )
}

@Composable
private fun SupplementLine(s: ReportSupplementItem) {
    val bits =
        listOfNotNull(
            s.dose?.let { "$it ${s.dose_unit ?: ""}".trim() },
            s.frequency,
            s.route,
        )
    Text(s.name + (if (bits.isNotEmpty()) " — ${bits.joinToString(" · ")}" else ""))
}

/** The report line's range, " (3.5–5.1)", with " (suggested)" after a suggested one; "" without a
 *  bound. TWIN: iOS ReportsScreen.swift reportLabRange ↔ web ReportView (referenceText + refSourceSuffix). */
internal fun reportLabRange(res: ReportLabResultItem, locale: String = java.util.Locale.getDefault().toLanguageTag()): String {
    if (res.ref_low == null && res.ref_high == null) return ""
    fun format(v: Double) = formatLabValue(res.analyte, v, res.unit, locale)
    return " (${res.ref_low?.let(::format) ?: ""}–${res.ref_high?.let(::format) ?: ""})" + refSourceSuffix(res.ref_source)
}

@Composable
private fun LabPanel(p: ReportLabPanelItem) {
    Text(
        "${p.panel_name} · ${fmtDate(p.collected_on)}" + (if (p.fasting) " · fasting" else ""),
        fontWeight = FontWeight.Medium,
    )
    p.results.forEach { res ->
        val v = res.value?.let { formatLabValue(res.analyte, it, res.unit) } ?: res.value_text ?: "—"
        val range = reportLabRange(res)
        Row(Modifier.fillMaxWidth()) {
            Text("  ${res.analyte}: $v ${res.unit ?: ""}$range")
            res.flag?.takeIf { it != "normal" }?.let {
                Spacer(Modifier.width(6.dp))
                Text(it.uppercase(), color = androidx.compose.material3.MaterialTheme.colorScheme.error)
            }
        }
    }
}

@Composable
private fun NutritionDay(d: ReportNutritionDay) {
    Text(
        "${fmtDate(d.day)} — ${d.total_calories?.let { trimNum(it) } ?: "?"} kcal" +
            (d.total_protein_g?.let { " · P ${trimNum(it)}g" } ?: "") +
            (d.total_carbs_g?.let { " · C ${trimNum(it)}g" } ?: "") +
            (d.total_fat_g?.let { " · F ${trimNum(it)}g" } ?: ""),
    )
}

@Composable
private fun Workout(w: ReportWorkoutItem) {
    Text(reportWorkoutLine(w))
}

internal fun reportWorkoutLine(w: ReportWorkoutItem): String {
    // TWIN: iOS ReportsScreen.swift / web ReportView.tsx — legacy minutes supply duration only.
    val seconds = w.duration_seconds ?: w.duration_minutes?.let { it * 60.0 }
    val distance = w.distance_km?.let { it * 1000 }
    return "${fmtDate(w.performed_on)} · ${w.activity_type}" +
            (w.title?.let { " · $it" } ?: "") +
            (seconds?.let { " · ${if (it == 0.0) "0s" else formatDurationW(it)}" } ?: "") +
            (distance?.let { " · ${formatDistanceW(it)}" } ?: "") +
            (if (w.duration_seconds != null && w.duration_seconds > 0 && distance != null && distance > 0)
                " · ${formatPaceW(distance, w.duration_seconds)}" else "")
}


@Composable
internal fun SchedulePasswordDialog(result: SchedulePassword, onDismiss: () -> Unit) {
    val password = result.password
    val context = LocalContext.current
    var copied by remember(password) { mutableStateOf(false) }
    FormDialog(
        onDismissRequest = {},
        properties = DialogProperties(dismissOnBackPress = false, dismissOnClickOutside = false),
        title = { Text(SCHEDULE_PASSWORD_TITLE) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(password)
                MutedText(schedulePasswordRecipient(result.recipient))
                if (result.recoveredRecipient) WriteError(scheduleRecoveredRecipient(result.recipient))
                MutedText(if (result.sealed) OutwardSharingCopy.PASSWORD_ONCE else SCHEDULE_PASSWORD_NOTE)
                TextButton(onClick = {
                    copyShareText(context, SCHEDULE_PASSWORD_TITLE, password, sensitive = true)
                    copied = true
                }) { Text("Copy password") }
                if (copied) MutedText("Password copied")
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Done") } },
    )
}

/** Actual measurement period; TWIN: iOS ReportsScreen.measurementReportPeriod. */
private fun measurementReportPeriod(w: MeasurementWindowOut): String {
    val zone = java.time.ZoneId.of(w.tz)
    val start = w.start?.let { java.time.OffsetDateTime.parse(it).atZoneSameInstant(zone).toLocalDate().toString() }
    val last = w.end_exclusive?.let { java.time.OffsetDateTime.parse(it).toInstant().minusNanos(1000).atZone(zone).toLocalDate().toString() }
    val dates = if (start != null && last != null) "${fmtDate(start)} – ${fmtDate(last)}" else "All measurement history"
    return "$dates · ${w.tz}" + if (w.assumed_utc) " (assumed)" else ""
}

// TWIN: iOS Screens/ReportsScreen.swift ↔ web components/ReportView.tsx SleepBlock.
internal fun reportSleepLabel(s: ReportSleepSummary): String = when {
    (s.eligible_nights ?: 0) > 0 -> "Avg time asleep"
    (s.in_bed_nights ?: 0) > 0 -> "Time in bed — asleep time not recorded"
    else -> "Asleep time not recorded"
}

internal fun reportSleepMinutes(s: ReportSleepSummary): Double? = when {
    (s.eligible_nights ?: 0) > 0 -> s.avg_duration_min
    (s.in_bed_nights ?: 0) > 0 -> s.avg_in_bed_min
    else -> null
}

internal fun reportSleepCounts(s: ReportSleepSummary): String =
    "${s.eligible_nights ?: 0} eligible asleep nights · ${s.in_bed_nights ?: 0} timed nights"

internal fun reportSleepNightLines(n: ReportSleepNight): List<String> = buildList {
    val known = n.duration_basis == "device" || n.duration_basis == "reported"
    val label = if (n.duration_basis == "device") "Recorded asleep" else "Reported asleep"
    add(if (known && n.duration_min != null) "$label ${fmtDuration(n.duration_min)}" else "Asleep time not recorded")
    n.in_bed_min?.let { add("Time in bed ${fmtDuration(it)}") }
    sleepLegacyDurationText(n.legacy_duration_min)?.let { add(it) }
    if (known && n.duration_min != null && n.in_bed_min != null && n.duration_min > n.in_bed_min) {
        add("Recorded asleep time exceeds time in bed — excluded from calculations.")
    }
}

/** A schedule's password-replacement action key for its per-action wait (web `password:<id>`). */
internal fun schedulePasswordAction(scheduleId: String): String = "password:$scheduleId"

/** One food-only metadata view over the report's days (each carries its own); null when an older
 *  report carries none, so no limit verdict is invented. TWIN: web ReportView
 *  `reportFoodInterpretation`, iOS ReportsScreen `reportFoodInterpretation`. */
fun reportFoodInterpretation(days: List<com.dossiermd.data.ReportNutritionDay>): com.dossiermd.data.FoodNutrientInterpretationOut? {
    val metas = days.mapNotNull { it.nutrient_interpretation }
    val first = metas.firstOrNull() ?: return null
    return com.dossiermd.data.FoodNutrientInterpretationOut(
        reference_version = first.reference_version,
        references = first.references,
        days = metas.flatMap { it.days }.sortedBy { it.day },
        complete = metas.size == days.size && metas.all { it.complete },
    )
}

/** One hereditary row of the report preview: title — relation · pattern · onset (the age at
 *  onset is independent of any date). Twins: web `ReportView` hereditary row, iOS `ReportHereditaryRow`. */
@Composable
internal fun ReportHereditaryRow(item: com.dossiermd.data.HereditaryRiskItem) {
    Text(
        item.title + " — " +
            listOfNotNull(item.relation, item.inheritance_pattern, onsetAgeLabel(item.onset_age_years, item.onset_age_precision))
                .joinToString(" · "),
    )
}
