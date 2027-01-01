package com.dossiermd.ui

import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.key
import com.dossiermd.data.AppGson
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.WriteError
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import com.dossiermd.ui.theme.tabular
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.PregnancyCreate
import com.dossiermd.data.PregnancyLogCreate
import com.dossiermd.data.PregnancyLogOut
import com.dossiermd.data.PregnancyOut
import com.dossiermd.data.PregnancyUpdate
import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.Session
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.SectionLoading
import kotlinx.coroutines.delay

// ===========================================================================
// Pregnancy math + week-by-week reference content.
//
// TWIN: this ports web/src/lib/pregnancy.ts byte-for-byte — gestational age (from LMP),
// the EDD = LMP + 280-day countdown, trimester, the WEEKS development table, and the
// kick/contraction analytics are all derived CLIENT-SIDE (the server stores only Tier-0
// dates + an encrypted note). Change both files together so the two clients show identical
// weeks/sizes/countdowns (CLAUDE.md "shared client logic twins" rule).
// ===========================================================================

const val GESTATION_DAYS = 280L // 40 weeks

private fun pregAddDaysIso(iso: String, n: Long): String =
    java.time.LocalDate.parse(iso).plusDays(n).toString()

/** pregDaysBetween(a, b) = a − b in whole days. */
private fun pregDaysBetween(aIso: String, bIso: String): Int =
    java.time.temporal.ChronoUnit.DAYS.between(
        java.time.LocalDate.parse(bIso),
        java.time.LocalDate.parse(aIso),
    ).toInt()

private fun pregTodayIso(): String = today()

/** The estimated due date (ISO) — explicit due_date, else LMP + 280 days, else null. */
fun dueDate(p: PregnancyOut): String? {
    if (!p.due_date.isNullOrBlank()) return p.due_date
    if (!p.last_period_date.isNullOrBlank()) return pregAddDaysIso(p.last_period_date, GESTATION_DAYS)
    return null
}

/** The effective LMP (ISO) — explicit last_period_date, else EDD − 280, else null. */
fun lmpDate(p: PregnancyOut): String? {
    if (!p.last_period_date.isNullOrBlank()) return p.last_period_date
    if (!p.due_date.isNullOrBlank()) return pregAddDaysIso(p.due_date, -GESTATION_DAYS)
    return null
}

data class GestAge(
    val totalDays: Int,
    val weeks: Int,
    val days: Int, // remainder days into the current week (0–6)
    val trimester: Int, // 1 | 2 | 3
    val daysUntilDue: Int?,
    val progress: Double, // 0–1 across the 40 weeks
)

/** Gestational age + trimester + countdown on [todayIso]. Null if no date anchor. */
fun gestationalAge(p: PregnancyOut, todayIso: String): GestAge? {
    val lmp = lmpDate(p) ?: return null
    // Clamp to the end-of-tracking date if the pregnancy is over.
    val ref = if (p.active != true && !p.ended_on.isNullOrBlank()) p.ended_on else todayIso
    val totalDays = maxOf(0, pregDaysBetween(ref, lmp))
    val weeks = totalDays / 7
    val days = totalDays % 7
    val trimester = if (weeks < 14) 1 else if (weeks < 28) 2 else 3
    val edd = dueDate(p)
    val daysUntilDue = edd?.let { pregDaysBetween(it, todayIso) }
    return GestAge(
        totalDays = totalDays,
        weeks = weeks,
        days = days,
        trimester = trimester,
        daysUntilDue = daysUntilDue,
        progress = minOf(1.0, maxOf(0.0, totalDays.toDouble() / GESTATION_DAYS)),
    )
}

data class WeekInfo(
    val week: Int,
    val size: String, // fruit/veg comparison
    val lengthCm: Double?,
    val weightG: Int?,
    val note: String,
)

// Week-by-week development (approximate, crown-to-rump then crown-to-heel later; widely-used
// fruit/veg size comparisons). Reference content only — not medical advice.
val WEEKS: List<WeekInfo> = listOf(
    WeekInfo(4, "poppy seed", 0.1, null, "The embryo implants; the neural tube (brain & spine) begins to form."),
    WeekInfo(5, "sesame seed", 0.2, null, "The heart starts to beat and major organs begin developing."),
    WeekInfo(6, "lentil", 0.5, null, "Facial features and limb buds appear; the heartbeat may be visible on ultrasound."),
    WeekInfo(7, "blueberry", 1.0, null, "Hands and feet emerge as paddles; the brain grows rapidly."),
    WeekInfo(8, "kidney bean", 1.6, 1, "Fingers and toes form; the embryo starts to move (too small to feel)."),
    WeekInfo(9, "grape", 2.3, 2, "Essential organs are in place; the tail is gone — now a fetus."),
    WeekInfo(10, "kumquat", 3.1, 4, "Vital organs are working; nails and hair follicles form."),
    WeekInfo(11, "fig", 4.1, 7, "The baby can open and close fists; tooth buds appear."),
    WeekInfo(12, "lime", 5.4, 14, "Reflexes develop; the kidneys begin producing urine. End of the first trimester."),
    WeekInfo(13, "pea pod", 7.4, 23, "Vocal cords form; fingerprints appear on the tiny fingers."),
    WeekInfo(14, "lemon", 8.7, 43, "The baby can squint and frown; the body grows faster than the head now."),
    WeekInfo(15, "apple", 10.1, 70, "Bones harden; the baby senses light through closed eyelids."),
    WeekInfo(16, "avocado", 11.6, 100, "You may soon feel the first flutters (quickening); the heart pumps lots of blood."),
    WeekInfo(17, "turnip", 13.0, 140, "Fat stores begin; the skeleton shifts from cartilage to bone."),
    WeekInfo(18, "bell pepper", 14.2, 190, "The ears are in position; the baby yawns and hiccups."),
    WeekInfo(19, "mango", 15.3, 240, "A waxy coating (vernix) protects the skin; sensory development peaks."),
    WeekInfo(20, "banana", 16.4, 300, "Halfway there. The anatomy scan is usually around now."),
    WeekInfo(21, "carrot", 26.7, 360, "The baby swallows amniotic fluid; rapid weight gain begins (length now crown-to-heel)."),
    WeekInfo(22, "spaghetti squash", 27.8, 430, "Senses sharpen; the baby looks like a miniature newborn."),
    WeekInfo(23, "large mango", 28.9, 500, "Hearing improves — the baby may respond to loud sounds."),
    WeekInfo(24, "ear of corn", 30.0, 600, "Lungs develop air sacs; the baby reaches viability with medical support."),
    WeekInfo(25, "rutabaga", 34.6, 660, "The baby responds to your voice; hair gains colour."),
    WeekInfo(26, "scallion bunch", 35.6, 760, "Eyes begin to open; lungs practice breathing movements."),
    WeekInfo(27, "cauliflower", 36.6, 875, "Brain activity ramps up. End of the second trimester."),
    WeekInfo(28, "eggplant", 37.6, 1005, "The baby can blink and dream (REM sleep); third trimester begins."),
    WeekInfo(29, "butternut squash", 38.6, 1150, "Muscles and lungs mature; bones fully develop (still soft)."),
    WeekInfo(30, "cabbage", 39.9, 1320, "Brain grows quickly; the baby can regulate its own temperature a little."),
    WeekInfo(31, "coconut", 41.1, 1500, "All five senses work; the baby moves often within a tighter space."),
    WeekInfo(32, "jicama", 42.4, 1700, "Toenails and real hair grow; the baby practises breathing."),
    WeekInfo(33, "pineapple", 43.7, 1920, "Bones harden (the skull stays soft for birth); the immune system strengthens."),
    WeekInfo(34, "cantaloupe", 45.0, 2150, "The central nervous system and lungs mature; the baby may settle head-down."),
    WeekInfo(35, "honeydew melon", 46.2, 2380, "Kidneys are fully developed; the liver processes some waste."),
    WeekInfo(36, "romaine head", 47.4, 2620, "The baby drops lower; most are head-down now, gaining ~28 g a day."),
    WeekInfo(37, "swiss chard", 48.6, 2860, "Considered early term; the baby practises grasping and breathing."),
    WeekInfo(38, "leek", 49.8, 3080, "Organs are ready; lanugo (fine hair) and vernix shed."),
    WeekInfo(39, "mini watermelon", 50.7, 3290, "Full term. The baby's brain and lungs continue to mature."),
    WeekInfo(40, "small pumpkin", 51.2, 3460, "Your due date. Most babies arrive within a week either side."),
)

fun weekInfo(week: Int): WeekInfo? {
    if (week < WEEKS.first().week) return null
    // Clamp to the last known week (40+).
    val clamped = minOf(week, WEEKS.last().week)
    return WEEKS.firstOrNull { it.week == clamped }
}

val TRIMESTER_LABEL = mapOf(
    1 to "First trimester",
    2 to "Second trimester",
    3 to "Third trimester",
)

// --- kick / contraction analytics over the logs ------------------------------

data class KickStats(val sessions: Int, val lastCount: Int?, val lastDurationMin: Int?)

private fun parseInstantMs(s: String?): Long? {
    if (s.isNullOrBlank()) return null
    return runCatching { java.time.Instant.parse(s).toEpochMilli() }
        .recoverCatching { java.time.OffsetDateTime.parse(s).toInstant().toEpochMilli() }
        .getOrNull()
}

fun kickStats(logs: List<PregnancyLogOut>): KickStats {
    val sessions = logs.filter { it.kind == "kick_session" }
    val last = sessions.firstOrNull() // logs come newest-first
    val start = parseInstantMs(last?.started_at)
    val end = parseInstantMs(last?.ended_at)
    val durMin = if (start != null && end != null) Math.round((end - start) / 60000.0).toInt() else null
    return KickStats(
        sessions = sessions.size,
        lastCount = last?.count,
        lastDurationMin = durMin,
    )
}

/** A kick session / contraction captured offline, read back as the row the synced list would have
 *  shown, so it counts in the 5-1-1 summary and the recent log exactly as a sent one does. The
 *  queued body carries only the pregnancy, so the person comes from the pregnancy being viewed. */
internal fun queuedPregnancyRow(queued: QueuedWrite<PregnancyLogCreate>, memberId: String): PregnancyLogOut =
    PregnancyLogOut(
        id = queued.id,
        member_id = memberId,
        pregnancy_id = queued.body.pregnancy_id,
        kind = queued.body.kind,
        started_at = queued.body.started_at,
        ended_at = queued.body.ended_at,
        count = queued.body.count,
        intensity = queued.body.intensity,
        notes = queued.body.notes,
    )

data class ContractionStats(
    val count: Int,
    val avgDurationSec: Int?,
    val avgIntervalMin: Double?, // average time between consecutive contraction starts
)

/** Frequency/duration over the recent contractions (within the last ~2h), the numbers the
 *  "5-1-1 rule" (5 min apart, 1 min long, for 1 hour) is judged against. */
fun contractionStats(logs: List<PregnancyLogOut>, windowMs: Long = 2 * 3600_000L): ContractionStats {
    val all = logs.filter { it.kind == "contraction" }
        .mapNotNull { l ->
            val start = parseInstantMs(l.started_at) ?: return@mapNotNull null
            start to parseInstantMs(l.ended_at)
        }
        .sortedBy { it.first }
    if (all.isEmpty()) return ContractionStats(0, null, null)
    val latest = all.last().first
    val recent = all.filter { latest - it.first <= windowMs }
    val durations = recent.mapNotNull { (start, end) -> end?.let { it - start } }
    val intervals = mutableListOf<Long>()
    for (i in 1 until recent.size) intervals.add(recent[i].first - recent[i - 1].first)
    fun avg(xs: List<Long>): Double? = if (xs.isEmpty()) null else xs.sum().toDouble() / xs.size
    val avgDur = avg(durations)
    val avgInt = avg(intervals)
    return ContractionStats(
        count = recent.size,
        avgDurationSec = avgDur?.let { Math.round(it / 1000).toInt() },
        avgIntervalMin = avgInt?.let { Math.round(it / 60000.0 * 10) / 10.0 },
    )
}

// ===========================================================================
// Screen
// ===========================================================================

@Composable
fun PregnancyScreen(
    repo: DossierMDRepository,
    session: Session,
    preselectMemberId: String? = null,
    onOpenMeasurements: (String) -> Unit = {},
    currentDay: String = pregTodayIso(),
    nowMillis: () -> Long = System::currentTimeMillis,
) {
    key(session.me.id, session.activeFamilyId, preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId) {
        PregnancyContent(repo, session, preselectMemberId, onOpenMeasurements, currentDay, nowMillis)
    }
}

@Composable
private fun PregnancyContent(
    repo: DossierMDRepository, session: Session, preselectMemberId: String?,
    onOpenMeasurements: (String) -> Unit, currentDay: String, nowMillis: () -> Long,
) {
    val fid = session.activeFamilyId
    val editable = canEdit(session) // read-only viewers get no write affordances
    var refresh by remember { mutableStateOf(0) }

    var membersRetry by remember { mutableStateOf(0) }
    val membersState by load(fid to membersRetry) { repo.api.members(fid) }
    // Read-safe: who is on screen; the screen shows its own error when people fail to load.
    val members = (membersState?.getOrNull()) ?: emptyList()

    // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
    val memberId = preselectMemberId
        ?: ActivePerson.memberId
        ?: session.selfMemberId
        ?: members.firstOrNull()?.id

    val pregState by load(Triple(fid, memberId, refresh)) {
        // Whole list or a failed read: "no active pregnancy" from a prefix would be false.
        if (memberId == null) emptyList() else repo.pregnancies(fid, memberId).completeOrThrow()
    }
    val startMemory = rememberCreateFormMemory(repo, fid, listOf(memberId, "pregnancy-start"))
    // Read-safe: a failed read is shown before "no active pregnancy".
    val pregnancies = (pregState?.getOrNull()) ?: emptyList()
    val active = pregnancies.firstOrNull { it.active == true && it.member_id == memberId }

    val logsState by load(Triple(fid, active?.id, refresh)) {
        // Newest first: the collected window holds every recent session the cards read.
        if (active == null) emptyList() else repo.pregnancyLogs(fid, active.id).items
    }
    // Sessions captured offline are merged into the same list every card reads, so the 5-1-1
    // summary and the recent log count what was actually recorded.
    // The queue keys pregnancy logs by PREGNANCY, not by person — that is what the body carries.
    val captureRead = rememberPendingCaptures(repo, fid, session.me.id)
    val pending = captureRead.writes
    OnCaptureConfirmed(pending, fid, setOf("pregnancy_log")) { refresh++ }
    var receipt by remember { mutableStateOf<CaptureReceipt?>(null) }
    var reviewSession by remember { mutableStateOf<com.dossiermd.data.offline.OfflineQueue.PendingWrite?>(null) }
    // Each timer's finished session is one retained keyed attempt: its recorded interval is
    // frozen once and Retry resends it, never a re-timed session. TWIN: web PregnancyPage.
    val kickWrite = rememberCreateFormWrite(repo, fid, "pregnancy-kicks/$memberId")
    val contractionWrite = rememberCreateFormWrite(repo, fid, "pregnancy-contraction/$memberId")
    // Read-safe: ids already synced; none known keeps every queued row.
    val queuedLogs = if (active == null) emptyList() else queuedPregnancyLogs(pending.filter { it.failureStatus == null && it.confirmedId !in logsState?.getOrNull().orEmpty().map { row -> row.id } }, fid, active.id)
    val queuedById = queuedLogs.associateBy { it.id }
    // Read-safe: the log cards show a failed read.
    val logs = ((logsState?.getOrNull()) ?: emptyList())
        .plus(queuedLogs.map { queuedPregnancyRow(it, active?.member_id.orEmpty()) })
        // kickStats reads the newest session first, so the merged list keeps that order.
        .sortedByDescending { parseInstantMs(it.started_at) ?: Long.MIN_VALUE }

    reviewSession?.takeIf { saved -> pending.any { it.idempotencyKey == saved.idempotencyKey && it.failureStatus != null } }?.let { refused ->
        ReviewPregnancySession(repo, fid, refused, onDismiss = { reviewSession = null }, onSaved = {
            receipt = it; reviewSession = null; if (it.outcome == QuickLogOutcome.SYNCED) refresh++
        })
    }
    ScreenColumn("Pregnancy", eyebrow = "Track · Life stages") {

        if (memberId == null) {
            ListState(membersState, empty = "Add a person to start tracking.", onRetry = { membersRetry++ }) { SectionLoading() }
            return@ScreenColumn
        }

        // "No pregnancy is being tracked" is an answer only a SUCCESSFUL read can give. A read
        // that failed — and a capture made offline fails the very next read — used to land on the
        // same "Start tracking" form as a person who has never tracked one, inviting a second
        // pregnancy record over the top of the live one. A read still in flight is not an answer
        // either, so neither renders the form.
            StartPregnancyCard(
                past = pregnancies,
                editable = editable,
                currentDay = currentDay,
                repo = repo, fid = fid, memberId = memberId.orEmpty(), onSaved = { refresh++ }, memory = startMemory,
                defaultPrivate = session.usage?.default_private,
                available = memberId != null && pregState?.isSuccess == true && active == null,
            )
        val pregFailure = pregState?.exceptionOrNull()
        if (pregState == null) {
            SectionLoading()
            return@ScreenColumn
        }
        if (pregFailure != null) {
            ListReadError(
                "Could not load pregnancy tracking",
                "This person's pregnancy record could not be read, so nothing here is up to date. " +
                    "Try again before starting or changing anything.",
                pregFailure,
                attemptedAt = null,
                onRetry = { refresh++ },
            )
            return@ScreenColumn
        }

        if (active != null) {
            val ga = gestationalAge(active, currentDay)
            ga?.let { StatusCard(active, it) }
            ga?.let { ThisWeekCard(it) }

            // The kick counter / contraction timer are live logging tools — writes, so
            // read-only viewers don't get them (stored logs stay visible below).
            if (editable) androidx.compose.runtime.key(session.me.id, fid, memberId, active.id) {
                receipt?.text(pending)?.let { MutedText(it) }
                queuedPregnancyLogs(pending.filter { it.failureStatus != null }, fid, active.id).forEach { q ->
                    val refused = pending.first { it.idempotencyKey == q.idempotencyKey }
                    RefusedCaptureReceipt(repo, refused, "Pregnancy session refused", "session",
                        reviewLabel = "Review session", onReview = { reviewSession = refused })
                    val seconds = ((parseInstantMs(q.body.ended_at) ?: 0L) - (parseInstantMs(q.body.started_at) ?: 0L)) / 1000
                    MutedText("Recorded duration: ${clock(seconds)}")
                    MutedText("Started: ${fmtDateTime(q.body.started_at)}")
                    q.body.ended_at?.let { MutedText("Ended: ${fmtDateTime(it)}") }
                    q.body.count?.let { MutedText("Recorded kicks: $it") }
                }
                KickCounterCard(
                    nowMillis = nowMillis,
                    write = kickWrite,
                    onSave = { create, onSaved ->
                        kickWrite.runKeyed(kickWrite.snapshotFor(repo, fid, active.member_id, "pregnancy-logs", create.copy(pregnancy_id = active.id)),
                            write = { frozen ->
                                captureWithReceipt {
                                    repo.logPregnancyEvent(frozen.owner.familyId, frozen.decoded<PregnancyLogCreate>(), idempotencyKey = frozen.key)
                                }.also { receipt = it }.outcome
                            },
                            onSuccess = { outcome -> if (outcome == QuickLogOutcome.SYNCED) refresh++; onSaved() })
                    },
                )
                ContractionTimerCard(
                    logs = logs,
                    nowMillis = nowMillis,
                    write = contractionWrite,
                    onSave = { create, onSaved ->
                        contractionWrite.runKeyed(contractionWrite.snapshotFor(repo, fid, active.member_id, "pregnancy-logs", create.copy(pregnancy_id = active.id)),
                            write = { frozen ->
                                captureWithReceipt {
                                    repo.logPregnancyEvent(frozen.owner.familyId, frozen.decoded<PregnancyLogCreate>(), idempotencyKey = frozen.key)
                                }.also { receipt = it }.outcome
                            },
                            onSuccess = { outcome -> if (outcome == QuickLogOutcome.SYNCED) refresh++; onSaved() })
                    },
                )
            }

            WeightCard(onOpen = { onOpenMeasurements(memberId) })

            RecentLogsCard(
                logs = logs,
                queued = queuedById,
                // Deleting a log is a write — viewers get the read-only list.
                onDelete = if (!editable) {
                    null
                } else {
                    { id ->
                        repo.deletePregnancyLog(fid, id)
                        refresh++
                    }
                },
                readFailed = logsState?.isFailure == true,
                onRetry = { refresh++ },
            )

            if (editable) {
                var manageOpen by remember(active.id) { mutableStateOf(false) }
                val manageWrite = rememberFormWrite("pregnancy-manage/${active.id}")
                TextButton(enabled = !manageWrite.busy, onClick = { manageOpen = !manageOpen }, modifier = Modifier.fillMaxWidth()) {
                    Text(if (manageOpen) "Hide pregnancy settings" else "Pregnancy settings")
                }
                if (manageOpen) ManageCard(
                    write = manageWrite,
                    currentDay = currentDay,
                    p = active,
                    onUpdate = { update ->
                        repo.updatePregnancy(fid, active.id, update)
                        refresh++
                    },
                    onDelete = {
                        repo.deletePregnancy(fid, active.id)
                        refresh++
                    },
                )
            }
        }

        MutedText(
            "Week-by-week development is general information, not medical advice. For kick-count or " +
                "contraction concerns (e.g. reduced movements, or contractions before 37 weeks), contact " +
                "your midwife or doctor.",
        )
    }
}

/** A 1-second ticker (epoch millis) that runs only while [active]. */
@Composable
private fun rememberTicker(active: Boolean, nowMillis: () -> Long = System::currentTimeMillis): Long {
    var now by remember { mutableStateOf(nowMillis()) }
    LaunchedEffect(active) {
        while (active) {
            now = nowMillis()
            delay(1000)
        }
    }
    return now
}

private fun clock(seconds: Long): String {
    val s = maxOf(0L, seconds)
    return "${s / 60}:${(s % 60).toString().padStart(2, '0')}"
}

private fun isoOf(millis: Long): String = java.time.Instant.ofEpochMilli(millis).toString()

private const val KEEP_PRIVATE_HINT =
    "Leave this pregnancy out of shared reports and summaries. It stays visible to you here."

@Composable
private fun StartPregnancyCard(past: List<PregnancyOut>, editable: Boolean, currentDay: String,
    repo: DossierMDRepository, fid: String, memberId: String, onSaved: () -> Unit, memory: CreateFormMemory, defaultPrivate: Boolean?, available: Boolean) {
    val write = rememberCreateFormWrite(repo, fid, listOf(memberId, "pregnancy-start"), memory = memory)
    var mode by memory.state("mode") { "due" } // "due" | "lmp"
    var due by memory.state("due") { "" }
    var lmp by memory.state("lmp") { "" }
    var notes by memory.state("notes") { "" }
    // Null until the person chooses: a new pregnancy then follows the family's "Private by default",
    // shown on while that is not known. An "off" nobody chose is left out of the save, so an
    // out-of-date answer can't make it shared. TWIN: web / iOS StartPregnancy.
    var chosenPrivacy by memory.state<Boolean?>("keepPrivate") { null }
    // While a save has no confirmed answer the form shows what that save sent.
    val keepPrivate = write.sentPrivacy ?: chosenPrivacy ?: defaultPrivate ?: true

    if (!available && write.snapshot == null) return
    if (editable) {
        SectionCard(title = "Start tracking a pregnancy") {
            FormActionMessage(error = write.error, blockedReason = networkFormBlockReason(OfflineState.offline),
                onRetry = if (write.canRetry) write::retry else null, retryEnabled = !write.busy, failureRevision = write.failureRevision,
                onStartNewAfterReview = if (write.phase == WritePhase.PARKED) write::startNewAfterReview else null)
            ChipRow(
                options = listOf("due" to "I know the due date", "lmp" to "First day of last period"),
                selected = mode, enabled = !write.editsLocked,
                onSelect = { mode = it },
            )
            if (mode == "due") {
                DateField("Estimated due date", due, enabled = !write.editsLocked) { due = it }
            } else {
                DateField("First day of last period (LMP)", lmp, maxDate = currentDay, enabled = !write.editsLocked) { lmp = it }
                MutedText("We'll estimate the due date as 40 weeks (280 days) from this date.")
            }
            OutlinedTextField(
                enabled = !write.editsLocked,
                value = notes,
                onValueChange = { notes = it },
                label = { Text("Notes (optional)") },
                modifier = Modifier.fillMaxWidth(),
            )
            ToggleRow("Keep private", keepPrivate, enabled = !write.editsLocked, subtitle = KEEP_PRIVATE_HINT) { chosenPrivacy = it }
            val ready = if (mode == "due") due.isNotBlank() else lmp.isNotBlank()
            Button(
                onClick = {
                    val captured = PregnancyCreate(
                            member_id = memberId,
                            due_date = if (mode == "due") due.ifBlank { null } else null,
                            last_period_date = if (mode == "lmp") lmp.ifBlank { null } else null,
                            notes = notes.trim().ifBlank { null },
                            exclude_from_processing = chosenPrivacy ?: true.takeIf { keepPrivate },
                        )
                    write.runKeyed(repo, fid, memberId, "pregnancies", captured,
                        write = { frozen -> repo.api.createPregnancy(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                        onSuccess = { chosenPrivacy = null; onSaved() })
                },
                enabled = ready && !write.editsLocked,
                modifier = Modifier.fillMaxWidth(),
            ) { Text(if (write.busy) "Saving…" else "Start tracking") }
        }
    } else {
        // Neutral copy for read-only viewers (no start form to act on).
        MutedText("No pregnancy is being tracked right now.")
    }

    val pastEnded = past.filter { it.active != true }
    if (pastEnded.isNotEmpty()) {
        SectionCard(title = "Past pregnancies") {
            pastEnded.forEach { p ->
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text(
                        buildString {
                            append(if (!p.started_on.isBlank()) fmtDate(p.started_on) else "—")
                            if (!p.ended_on.isNullOrBlank()) append(" → ${fmtDate(p.ended_on)}")
                        },
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    dueDate(p)?.let { MutedText("due ${fmtDate(it)}") }
                }
            }
        }
    }
}

@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
private fun StatusCard(p: PregnancyOut, ga: GestAge) {
    val edd = dueDate(p)
    SectionCard {
        androidx.compose.foundation.layout.FlowRow(horizontalArrangement = Arrangement.spacedBy(24.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Column {
                Row(verticalAlignment = Alignment.Bottom) {
                    Text("${ga.weeks}", style = MaterialTheme.typography.headlineLarge.tabular(), fontWeight = FontWeight.Bold)
                    Text("w", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                    Spacer(Modifier.width(6.dp))
                    Text("${ga.days}", style = MaterialTheme.typography.headlineLarge.tabular(), fontWeight = FontWeight.Bold)
                    Text("d", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                }
                MutedText(TRIMESTER_LABEL[ga.trimester] ?: "")
            }
            ga.daysUntilDue?.let { d ->
                Column {
                    Text(
                        when {
                            d > 0 -> "$d days to go"
                            d == 0 -> "Due today"
                            else -> "${-d} days overdue"
                        },
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                    edd?.let { MutedText("Due ${fmtDate(it)}") }
                }
            }
        }
        LinearProgressIndicator(
            progress = { ga.progress.toFloat() },
            modifier = Modifier.fillMaxWidth().height(5.dp),
            gapSize = 0.dp,
            drawStopIndicator = {},
        )
        MutedText("${Math.round(ga.progress * 100)}% · week ${ga.weeks} of 40")
    }
}

internal fun pregnancySizeArticle(size: String): String =
    if (size.firstOrNull()?.lowercaseChar() in setOf('a', 'e', 'i', 'o', 'u')) "an" else "a"

@Composable
private fun ThisWeekCard(ga: GestAge) {
    val info = weekInfo(ga.weeks)
    if (info == null) {
        SectionCard(title = "This week") {
            MutedText("Development highlights appear from week 4.")
        }
        return
    }
    SectionCard(title = "Week ${info.week}") {
        val sizeLine = buildString {
            append("About the size of ${pregnancySizeArticle(info.size)} ${info.size}")
            info.lengthCm?.let { append(" · ~$it cm") }
            info.weightG?.let { w ->
                append(if (w >= 1000) " · ~${"%.2f".format(w / 1000.0)} kg" else " · ~$w g")
            }
            append(".")
        }
        Text(sizeLine, style = MaterialTheme.typography.bodyMedium)
        MutedText(info.note)
    }
}

@Composable
private fun KickCounterCard(nowMillis: () -> Long, write: FormWriteState, onSave: (PregnancyLogCreate, onSaved: () -> Unit) -> Unit) {
    var startedAt by remember { mutableStateOf<Long?>(null) }
    var count by remember { mutableStateOf(0) }
    // The frozen session while its save is in flight or unresolved; the timer stops on it.
    val pending = write.snapshot?.decoded<PregnancyLogCreate>()?.takeIf { it.started_at == startedAt?.let(::isoOf) }
    val locked = write.editsLocked
    val now = rememberTicker(startedAt != null && pending == null, nowMillis)

    SectionCard(title = "Kick counter") {
        val start = startedAt
        if (start == null) {
            MutedText("Count your baby's movements — many providers suggest timing how long 10 kicks take.")
            Button(
                onClick = { startedAt = nowMillis(); count = 1 },
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(12.dp),
            ) { Text("Start & count first kick") }
        } else {
            val elapsed = ((parseInstantMs(pending?.ended_at) ?: now) - start) / 1000
            Row(verticalAlignment = Alignment.Bottom, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Text("${pending?.count ?: count}", style = MaterialTheme.typography.displaySmall.tabular(), fontWeight = FontWeight.Bold)
                MutedText("kicks · ${clock(elapsed)}")
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(enabled = !locked && pending == null, onClick = { count += 1 }, modifier = Modifier.weight(1f), shape = RoundedCornerShape(12.dp)) { Text("Record a kick") }
                OutlinedButton(
                    enabled = !locked,
                    onClick = {
                        onSave(
                            pending ?: PregnancyLogCreate(
                                pregnancy_id = "", // filled by caller
                                kind = "kick_session",
                                started_at = isoOf(start),
                                ended_at = isoOf(nowMillis()),
                                count = count,
                            ),
                        ) { startedAt = null; count = 0 }
                    },
                    modifier = Modifier.weight(1f),
                    shape = RoundedCornerShape(12.dp),
                ) { Text(if (write.busy) "Saving…" else "Finish & save") }
            }
            // An unresolved session cannot be dropped and re-timed; only a review starts a new one.
            // One that was refused is saved nowhere, so it can be.
            if (!locked) TextButton(onClick = {
                // A refused session from before this count is not this one, and keeps its Retry.
                if (pending != null) write.clear()
                startedAt = null; count = 0
            }) {
                Text(if (pending == null) "Cancel" else "Discard session")
            }
        }
        FormActionMessage(write.error, onRetry = write.replayAction,
            failureRevision = write.failureRevision, onStartNewAfterReview = write.startNewAction)
    }
}

@Composable
private fun ContractionTimerCard(logs: List<PregnancyLogOut>, nowMillis: () -> Long, write: FormWriteState,
    onSave: (PregnancyLogCreate, onSaved: () -> Unit) -> Unit) {
    var startedAt by remember { mutableStateOf<Long?>(null) }
    // The stopped contraction, frozen the same way.
    val pending = write.snapshot?.decoded<PregnancyLogCreate>()?.takeIf { it.started_at == startedAt?.let(::isoOf) }
    val locked = write.editsLocked
    val now = rememberTicker(startedAt != null && pending == null, nowMillis)
    val stats = remember(logs) { contractionStats(logs) }

    SectionCard(title = "Contraction timer") {
        val start = startedAt
        if (start == null) {
            Button(onClick = { startedAt = nowMillis() }, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(12.dp)) {
                Text("Start a contraction")
            }
        } else {
            val elapsed = ((parseInstantMs(pending?.ended_at) ?: now) - start) / 1000
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(clock(elapsed), style = MaterialTheme.typography.headlineMedium.tabular(), fontWeight = FontWeight.Bold)
                OutlinedButton(enabled = !locked, shape = RoundedCornerShape(12.dp), onClick = {
                    onSave(
                        pending ?: PregnancyLogCreate(
                            pregnancy_id = "", // filled by caller
                            kind = "contraction",
                            started_at = isoOf(start),
                            ended_at = isoOf(nowMillis()),
                        ),
                    ) { startedAt = null }
                }) { Text(if (write.busy) "Saving…" else "Stop") }
            }
            if (pending != null && !locked) TextButton(onClick = { write.clear(); startedAt = null }) { Text("Discard") }
        }
        FormActionMessage(write.error, onRetry = write.replayAction,
            failureRevision = write.failureRevision, onStartNewAfterReview = write.startNewAction)
        if (stats.count > 0) {
            Column(
                Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(8.dp))
                    .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.4f))
                    .padding(10.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(
                    buildString {
                        append("${stats.count} within 2h of the latest contraction")
                        stats.avgIntervalMin?.let { append(" · ~$it min apart") }
                        stats.avgDurationSec?.let { append(" · ~${it}s long") }
                    },
                    style = MaterialTheme.typography.bodyMedium,
                )
                MutedText(
                    "The \"5-1-1 rule\" (≈5 min apart, ≈1 min long, for 1 hour) is a common sign to call " +
                        "your provider — follow their guidance.",
                )
            }
        }
    }
}

@Composable
private fun WeightCard(onOpen: () -> Unit) {
    SectionCard(title = "Weight") {
        MutedText(
            "Track pregnancy weight with the rest of your measurements — charted over time with the " +
                "same tools.",
        )
        OutlinedButton(onClick = onOpen, modifier = Modifier.fillMaxWidth()) {
            Text("Open weight tracking")
        }
    }
}

@Composable
// Null onDelete = read-only (viewer): the list renders without delete actions.
private fun RecentLogsCard(
    logs: List<PregnancyLogOut>,
    queued: Map<String, QueuedWrite<PregnancyLogCreate>>,
    onDelete: (suspend (String) -> Unit)?,
    readFailed: Boolean,
    onRetry: () -> Unit,
) {
    val write = rememberFormWrite("pregnancy-log-delete")
    val ks = remember(logs) { kickStats(logs) }
    var confirmDelete by remember { mutableStateOf<PregnancyLogOut?>(null) }
    SectionCard(title = "Recent logs") {
        ks.lastCount?.let { c ->
            MutedText(
                buildString {
                    append("Last kick session: $c kicks")
                    ks.lastDurationMin?.let { append(" in $it min") }
                    append(".")
                },
            )
        }
        if (logs.isEmpty()) {
            // A read that failed is not a pregnancy with nothing logged — say which it is, and
            // never claim the second when the first is what happened.
            if (readFailed) SectionReadError("Recent logs could not be loaded.", onRetry)
            else MutedText("No logs yet.")
            return@SectionCard
        }
        // Sessions captured on this device still render; the notice says the rest is missing.
        if (readFailed) MutedText("Couldn't load earlier sessions — showing what is saved on this device.")
        logs.take(12).forEach { l ->
            val start = parseInstantMs(l.started_at)
            val end = parseInstantMs(l.ended_at)
            val durSec = if (start != null && end != null) ((end - start) / 1000).toInt() else null
            val trailing = if (l.kind == "kick_session") {
                "${l.count ?: 0} kicks" + (durSec?.let { " · ${Math.round(it / 60.0)}m" } ?: "")
            } else {
                durSec?.let { "${it}s" } ?: ""
            }
            Row(
                Modifier.fillMaxWidth().padding(vertical = 2.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Column(Modifier.weight(1f)) {
                    Text(
                        if (l.kind == "kick_session") "🦶 Kicks" else "⏱ Contraction",
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    MutedText(start?.let { fmtInstant(it) } ?: fmtDate(l.started_at))
                }
                if (trailing.isNotBlank()) MutedText(trailing)
                val queuedRow = queued[l.id]
                // A session still on this device has no server row to delete yet — it is tagged.
                if (queuedRow != null) {
                    StatusTag(queuedRow.statusLabel, queuedRow.tone)
                } else if (onDelete != null) {
                    IconButton(enabled = !write.busy, onClick = { write.clear(); confirmDelete = l }) {
                        Icon(Icons.Outlined.Delete, contentDescription = "Delete log")
                    }
                }
            }
        }
    }

    confirmDelete?.let { l ->
        FormDialog(
            onDismissRequest = { if (!write.busy) { confirmDelete = null; write.clear() } },
            confirmButton = {
                TextButton(enabled = !write.busy, onClick = {
                    write.run("Couldn't delete this log.", write = { onDelete?.invoke(l.id) }, onSuccess = { confirmDelete = null })
                }) {
                    Text("Delete", color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = { TextButton(enabled = !write.busy, onClick = { confirmDelete = null; write.clear() }) { Text("Cancel") } },
            title = {
                Text(
                    if (l.kind == "kick_session") "Delete this kick count?" else "Delete this contraction?",
                )
            },
            text = { Column {
                write.error?.let { WriteError(it) }
                MutedText("The timing and count are removed. This can't be undone.")
            } },
        )
    }
}

@Composable
private fun ManageCard(
    p: PregnancyOut,
    write: FormWriteState,
    currentDay: String,
    onUpdate: suspend (PregnancyUpdate) -> Unit,
    onDelete: suspend () -> Unit,
) {
    var due by remember(p.id) { mutableStateOf(p.due_date ?: "") }
    var confirmDelete by remember(p.id) { mutableStateOf(false) }
    var pendingEnd by remember(p.id) { mutableStateOf<PregnancyUpdate?>(null) }
    // The tapped choice, shown until the pregnancy is read again or the save fails.
    var pendingPrivacy by remember(p) { mutableStateOf<Boolean?>(null) }

    SectionCard(title = "Manage") {
        if (!confirmDelete) write.error?.let { WriteError(it) }
        if (write.busy) MutedText("Due date: ${fmtDate(due)}")
        else DateField("Due date", due) { due = it; pendingEnd = null; write.clear() }
        Button(
            onClick = {
                pendingEnd = null
                val captured = PregnancyUpdate(due_date = due.ifBlank { null })
                write.run("Couldn't save the due date.", write = { onUpdate(captured) }, onSuccess = {})
            },
            enabled = !write.busy && due != (p.due_date ?: ""),
            modifier = Modifier.fillMaxWidth(),
        ) { Text(if (write.busy) "Saving…" else "Save due date") }
        ToggleRow("Keep private", pendingPrivacy ?: p.exclude_from_processing, enabled = !write.busy, subtitle = KEEP_PRIVATE_HINT) { on ->
            pendingEnd = null
            pendingPrivacy = on
            write.run("Couldn't change Keep private.",
                write = {
                    try { onUpdate(PregnancyUpdate(exclude_from_processing = on)) }
                    catch (e: Exception) { pendingPrivacy = null; throw e }
                },
                onSuccess = {})
        }
        OutlinedButton(
            enabled = !write.busy,
            onClick = {
                val captured = pendingEnd ?: PregnancyUpdate(active = false, ended_on = currentDay)
                pendingEnd = captured
                write.run("Couldn't mark this pregnancy ended.", write = { onUpdate(captured) }, onSuccess = { pendingEnd = null })
            },
            modifier = Modifier.fillMaxWidth(),
        ) { Text("Mark pregnancy ended") }
        TextButton(enabled = !write.busy, onClick = { write.clear(); confirmDelete = true }, modifier = Modifier.fillMaxWidth()) {
            Text("Delete", color = MaterialTheme.colorScheme.error)
        }
        MutedText("Ending keeps the record in your history; deleting removes it and its logs.")
    }

    if (confirmDelete) {
        FormDialog(
            onDismissRequest = { if (!write.busy) { confirmDelete = false; write.clear() } },
            title = { Text("Delete pregnancy?") },
            text = { Column {
                write.error?.let { WriteError(it) }
                MutedText("This removes the pregnancy and all its kick/contraction logs.")
            } },
            confirmButton = {
                TextButton(enabled = !write.busy, onClick = {
                    write.run("Couldn't delete this pregnancy.", write = onDelete, onSuccess = { confirmDelete = false })
                }) {
                    Text("Delete", color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = { TextButton(enabled = !write.busy, onClick = { confirmDelete = false; write.clear() }) { Text("Cancel") } },
        )
    }
}

/** TWIN: iOS ReviewPregnancySession. Review the frozen interval rather than timing a retry;
 * clearing either required wall clock keeps an empty draft and blocks saving on both clients. */
@Composable
private fun ReviewPregnancySession(repo: DossierMDRepository, fid: String,
    refused: com.dossiermd.data.offline.OfflineQueue.PendingWrite,
    onDismiss: () -> Unit, onSaved: (CaptureReceipt) -> Unit,
) {
    val original = remember(refused.idempotencyKey) { AppGson.fromJson(refused.bodyJson, PregnancyLogCreate::class.java) }
    fun local(iso: String) = java.time.Instant.ofEpochMilli(measuredMillis(iso)).atZone(displayZone())
    val start = local(original.started_at)
    val end = local(original.ended_at ?: original.started_at)
    var startDate by remember { mutableStateOf(start.toLocalDate().toString()) }
    var startTime by remember { mutableStateOf(start.toLocalTime().toString().take(5)) }
    var endDate by remember { mutableStateOf(end.toLocalDate().toString()) }
    var endTime by remember { mutableStateOf(end.toLocalTime().toString().take(5)) }
    var count by remember { mutableStateOf(original.count?.toString().orEmpty()) }
    // The corrected session is a NEW intent with its own retained keyed attempt; the refused
    // original is removed once the replacement is durably captured.
    val write = rememberCreateFormWrite(repo, fid, "pregnancy-review/${refused.idempotencyKey}")
    val locked = write.editsLocked
    val timesPresent = startTime.isNotBlank() && endTime.isNotBlank()
    val started = if (startTime.isBlank() || (startDate == start.toLocalDate().toString() && startTime == start.toLocalTime().toString().take(5))) original.started_at else episodeWindow(startDate, startTime, null).first
    val ended = if (endTime.isBlank() || (endDate == end.toLocalDate().toString() && endTime == end.toLocalTime().toString().take(5))) original.ended_at else episodeWindow(endDate, endTime, null).first
    val valid = timesPresent && measuredMillis(ended ?: started) >= measuredMillis(started) && (original.kind != "kick_session" || (count.toIntOrNull() ?: 0) > 0)
    val close = leaveGuard(write, busy = write.busy, onDismiss = onDismiss)
    FormSheet(write = write, onDismissRequest = close, title = { Text("Review session") },
        confirmButton = { Button(enabled = !locked && valid, onClick = {
            if (!valid || locked) return@Button
            val body = original.copy(started_at = started, ended_at = ended, count = count.toIntOrNull())
            var captured: CaptureReceipt? = null
            write.runKeyed(write.snapshotFor(repo, fid, body.pregnancy_id, "pregnancy-logs", body),
                write = { frozen ->
                    captured = captureWithReceipt { replaceReviewed(repo, refused) {
                        repo.logPregnancyEvent(frozen.owner.familyId, frozen.decoded<PregnancyLogCreate>(), idempotencyKey = frozen.key)
                    } }
                    captured!!.outcome
                },
                onSuccess = { onSaved(captured!!) })
        }) { Text(if (write.busy) "Saving…" else "Save session") } },
        dismissButton = { TextButton(enabled = !write.busy, onClick = close) { Text("Cancel") } },
        text = { Column(Modifier.verticalScroll(rememberScrollState())) {
            DateField("Started date", startDate, enabled = !locked) { startDate = it }; TimeField("Started time", startTime, enabled = !locked) { startTime = it }
            DateField("Ended date", endDate, enabled = !locked) { endDate = it }; TimeField("Ended time", endTime, enabled = !locked) { endTime = it }
            if (original.kind == "kick_session") OutlinedTextField(count, { count = it }, enabled = !locked, label = { Text("Kicks") })
            if (!timesPresent) MutedText("Choose a start and end time.")
            else if (!valid) MutedText("End time must follow the start, and a kick session needs a recorded kick.")
            FormActionMessage(write.error, onRetry = write.retryAction,
                failureRevision = write.failureRevision, onStartNewAfterReview = write.startNewAction)
        } })
}
