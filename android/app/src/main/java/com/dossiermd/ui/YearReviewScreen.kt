package com.dossiermd.ui

import com.dossiermd.data.episodeHistory
import com.dossiermd.data.workoutSessionHistory
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Assignment
import androidx.compose.material.icons.outlined.AutoAwesome
import androidx.compose.material.icons.outlined.Bedtime
import androidx.compose.material.icons.outlined.Bolt
import androidx.compose.material.icons.outlined.CalendarMonth
import androidx.compose.material.icons.outlined.FitnessCenter
import androidx.compose.material.icons.outlined.Medication
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.ui.design.ReadFact
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.allKnown
import com.dossiermd.ui.design.orThrow
import com.dossiermd.ui.design.readFact
import com.dossiermd.ui.theme.Tone

/**
 * Every list this page counts must have LANDED before it states a total.
 *
 * A one-line wrapper over [allKnown], extracted so the six reads can be named in a test without
 * a Compose harness. It takes [ReadFact]s and not the raw `Result<T>?`s the screen holds
 * because `vararg states: Result<*>?` does not compile — `Result` is a value class, and that is a
 * "Prohibited vararg parameter type".
 */
internal fun yearReviewReadState(vararg states: ReadFact<*>): ReadFact<Unit> = allKnown(*states)

/**
 * Year in review (mirrors the web YearReviewPage) — a readable annual summary for one
 * person, composed entirely client-side from the existing decrypted lists + the shared
 * twin math (workout helpers in ExerciseScreen.kt, episode labels in EpisodesScreen.kt).
 * Nothing is precomputed or stored server-side.
 */
@Composable
fun YearReviewScreen(
    repo: DossierMDRepository,
    session: Session,
    preselectMemberId: String? = null,
) {
    val fid = session.activeFamilyId

    val members by load(fid) { repo.api.members(fid) }
    // The member list only picks WHOSE year this is and names them, so it is deliberately NOT part
    // of the six-read gate below: a failed members read means we do not know the name, never that
    // this family has nobody. It is still not collapsed to an empty list — the `memberId == null`
    // branch reports the failure through `ListState`, which already branches on it.
    val membersFact = members.readFact()
    val memberList = if (membersFact is ReadFact.Known) membersFact.value else null
    val memberId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId
        ?: memberList?.firstOrNull()?.id

    if (memberId == null) {
        ScreenColumn("Year in review", eyebrow = "More · Data") {
            ListState(members, empty = "Add a person first.") { CenteredLoader() }
        }
        return
    }
    val person = memberList?.firstOrNull { it.id == memberId }

    // Threaded into all six load keys so the failure branch below has a retry that actually
    // re-reads rather than redrawing the same error.
    var yearRefresh by remember { mutableStateOf(0) }

    // "Year in review" only ever shows the last 12 months — window the workout fetch to match
    // (workout-sessions has no default window, so this would otherwise pull the entire history).
    val workouts by load(memberId to yearRefresh) {
        // Year totals: the whole year or a failed read, never a prefix.
        repo.api.workoutSessionHistory(
            fid,
            memberId,
            start = todayDate().minusDays(365).toString(),
            end = today(),
        ).completeOrThrow()
    }
    val episodes by load(memberId to yearRefresh) {
        repo.api.episodeHistory(fid, memberId).completeOrThrow()
    }
    val events by load(memberId to yearRefresh) { repo.api.events(fid, memberId) }
    val sleep by load(memberId to yearRefresh) { repo.api.sleepEntries(fid, memberId) }
    val assessments by load(memberId to yearRefresh) { repo.api.assessments(fid, memberId) }
    val supplements by load(memberId to yearRefresh) { repo.api.supplements(fid, memberId) }

    ScreenColumn("Year in review", eyebrow = "More · Data") {
        MutedText(
            person?.let { "The last 12 months of ${it.display_name}'s health data, summarised." }
                ?: "The last 12 months, summarised.",
        )
        val workoutsFact = workouts.readFact()
        val episodesFact = episodes.readFact()
        val eventsFact = events.readFact()
        val sleepFact = sleep.readFact()
        val assessmentsFact = assessments.readFact()
        val supplementsFact = supplements.readFact()
        when (
            yearReviewReadState(
                workoutsFact, episodesFact, eventsFact,
                sleepFact, assessmentsFact, supplementsFact,
            )
        ) {
            ReadFact.Pending -> {
                CenteredLoader()
                return@ScreenColumn
            }
            is ReadFact.Unavailable -> {
                // A year summarised as zero is the most demoralising thing this page can say, and
                // the old gate let a Result.failure through it because a failure is non-null.
                SectionReadError(
                    "We can't summarise this year yet — some of it didn't load. " +
                        "Nothing has been lost.",
                    onRetry = { yearRefresh++ },
                )
                return@ScreenColumn
            }
            is ReadFact.Known -> Unit
        }

        val since = todayDate().minusDays(365).toString()

        // --- Workouts (twin math from ExerciseScreen.kt ↔ web lib/workouts.ts) ------
        // Unwrapped through the SAME facts the gate above proved Known — never back through the
        // raw `Result`, which is what `orThrow` exists to remove.
        val yearWorkouts = workoutsFact.orThrow()
            .filter { it.performed_on >= since && it.status != "planned" }
        val totalMinutes = yearWorkouts.sumOf { sessionMinutes(it) }
        val totalVolume = Math.round(yearWorkouts.sumOf { sessionVolume(it) })
        val totalDistance = yearWorkouts.sumOf { sessionDistanceM(it) }
        val topActivity = yearWorkouts
            .groupingBy { it.activity_type.ifBlank { "other" } }
            .eachCount()
            .maxByOrNull { it.value }

        // --- Episodes ---------------------------------------------------------------
        val yearEpisodes = episodesFact.orThrow()
            .filter { it.started_at.take(10) >= since }
        val topEpisode = yearEpisodes.groupingBy { it.kind }.eachCount().maxByOrNull { it.value }
        // Monthly buckets over the last 12 DEVICE-LOCAL months (TWIN: web episodesPerMonth).
        val nowMonth = java.time.YearMonth.now()
        fun localMonth(iso: String): String =
            java.time.Instant.ofEpochMilli(measuredMillis(iso))
                .atZone(java.time.ZoneId.systemDefault())
                .toLocalDate()
                .toString()
                .take(7)
        val monthly = (11 downTo 0).map { back ->
            val key = nowMonth.minusMonths(back.toLong()).toString() // YYYY-MM
            yearEpisodes.count { localMonth(it.started_at) == key }
        }
        val firstHalf = monthly.take(6).sum()
        val secondHalf = monthly.drop(6).sum()

        // --- Appointments / sleep / supplements / assessments ------------------------
        val yearEvents = eventsFact.orThrow().filter { it.scheduled_for >= since }
        val attended = yearEvents.count { it.status == "completed" }
        val missed = yearEvents.count { it.status == "missed" }
        val nightsLogged = sleepFact.orThrow().count { it.night_of >= since }
        val adherences = supplementsFact.orThrow()
            .filter { it.active }
            .mapNotNull { it.adherence_30d }
        val avgAdherence =
            if (adherences.isEmpty()) null else Math.round(adherences.average() * 100).toInt()
        val yearAssessments = assessmentsFact.orThrow().count { it.taken_on >= since }

        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            StatCard("Workouts", "${yearWorkouts.size}", Icons.Outlined.FitnessCenter, Modifier.weight(1f), tone = Tone.OCHRE)
            StatCard("Episodes", "${yearEpisodes.size}", Icons.Outlined.Bolt, Modifier.weight(1f), tone = Tone.CLAY)
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            StatCard("Attended", "$attended", Icons.Outlined.CalendarMonth, Modifier.weight(1f), tone = Tone.TEAL)
            StatCard("Nights logged", "$nightsLogged", Icons.Outlined.Bedtime, Modifier.weight(1f), tone = Tone.PLUM)
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            StatCard(
                "Adherence",
                avgAdherence?.let { "$it%" } ?: "—",
                Icons.Outlined.Medication,
                Modifier.weight(1f),
                tone = Tone.SAGE,
            )
            StatCard("Assessments", "$yearAssessments", Icons.Outlined.AutoAwesome, Modifier.weight(1f), tone = Tone.STEEL)
        }

        // Highlight sentences — same shapes as the web page.
        val highlights = buildList {
            if (yearWorkouts.isNotEmpty()) {
                add(
                    "${yearWorkouts.size} workouts — ${Math.round(totalMinutes)} minutes" +
                        (topActivity?.let { ", mostly ${activityLabelW(it.key).lowercase()}" } ?: "") +
                        ".",
                )
                if (totalVolume > 0) add("$totalVolume kg total volume lifted.")
                if (totalDistance > 0) add("${formatDistanceW(totalDistance)} covered.")
            }
            if (yearEpisodes.isNotEmpty() && topEpisode != null) {
                val trend = when {
                    firstHalf > 0 && secondHalf < firstHalf ->
                        " — trending down in the last six months"
                    firstHalf > 0 && secondHalf > firstHalf ->
                        " — trending up in the last six months"
                    else -> ""
                }
                add(
                    "${yearEpisodes.size} episodes logged, most often " +
                        "${episodeKindLabel(topEpisode.key).lowercase()}$trend.",
                )
            }
            if (attended > 0) {
                add(
                    "$attended appointment${if (attended == 1) "" else "s"} attended" +
                        (if (missed > 0) " ($missed missed)" else "") + ".",
                )
            }
            if (avgAdherence != null) {
                add("$avgAdherence% average adherence across the current regimen.")
            }
            if (nightsLogged > 0) add("$nightsLogged nights of sleep tracked.")
            if (yearAssessments > 0) {
                add("$yearAssessments questionnaire${if (yearAssessments == 1) "" else "s"} taken.")
            }
        }

        SectionCard("Highlights") {
            if (highlights.isEmpty()) {
                MutedText(
                    "Not enough logged in the last year to summarise yet — workouts, episodes, " +
                        "appointments, sleep and supplements all feed this page.",
                )
            } else {
                highlights.forEach { Text("• $it", style = MaterialTheme.typography.bodyMedium) }
            }
        }

        Text(
            "Composed on your device from your decrypted records — nothing is precomputed " +
                "or stored.",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}
