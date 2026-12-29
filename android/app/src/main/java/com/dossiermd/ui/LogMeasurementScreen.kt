package com.dossiermd.ui

import androidx.compose.material3.Text
import androidx.compose.runtime.*
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.ListReadSkeletonSection
import com.dossiermd.ui.design.TextButton

/** Resolves a measurement reminder to the shared editor. Logging still uses the offline-capable
 * repository and advances the reminder server-side; entering or leaving this route never writes. */
@Composable
fun LogMeasurementScreen(
    repo: DossierMDRepository,
    session: Session,
    eventId: String,
    onDone: () -> Unit,
) {
    key(session.me.id, session.activeFamilyId, eventId) {
        if (!canEdit(session)) {
            ScreenColumn("Log a reading", onBack = onDone) { MutedText("This account has view-only access.") }
        } else {
            val fid = session.activeFamilyId
            var refresh by remember { mutableIntStateOf(0) }
            val events by load(refresh) { repo.api.events(fid) }
            val event = events?.getOrNull()?.firstOrNull { it.id == eventId }
            val metric = event?.metric_type
            val validEvent = event?.event_type == "measurement" && metric != null
            val offline = OfflineState.offline
            val member by key(event?.member_id, refresh, offline) {
                load(validEvent) {
                    if (!validEvent) null
                    else if (offline) repo.api.members(fid).firstOrNull { it.id == event!!.member_id }
                    else repo.api.member(fid, event!!.member_id)
                }
            }
            // A custom series keeps the unit it was last logged in. A failed read only leaves the unit empty.
            val customName = event?.custom_metric?.takeIf { validEvent && metric == "other" && it.isNotBlank() }
            val customUnit by key(event?.member_id, customName) {
                load(customName) {
                    customName?.let {
                        repo.api.measurements(fid, event!!.member_id, "other", customMetric = it, limit = 1).lastOrNull()?.unit
                    }
                }
            }
            val resolvedMember = member?.getOrNull()
            if (validEvent && customUnit != null && resolvedMember != null && resolvedMember.id == event?.member_id) {
                AddMeasurementDialog(
                    memberId = event!!.member_id,
                    memberName = resolvedMember.display_name,
                    memberOptions = listOf(resolvedMember),
                    repo = repo,
                    familyId = fid,
                    defaultMetric = metric!!,
                    lockedMetric = metric,
                    defaultCustom = event.custom_metric ?: "",
                    // Read-safe: see customUnit.
                    initialUnit = customUnit?.getOrNull(),
                    // Blood-glucose default unit follows the account's country.
                    country = session.me.country,
                    onDismiss = onDone,
                    userId = session.me.id,
                    onCreated = onDone,
                    onSave = {},
                )
            } else {
                ScreenColumn("Log a reading", onBack = onDone) {
                    when {
                        events == null -> ListReadLoading(
                            label = "Loading reminder",
                            sections = listOf(ListReadSkeletonSection(rows = 1, leading = false)),
                        )
                        events?.isFailure == true -> {
                            MutedText("Could not load this reminder. Try again.")
                            TextButton(onClick = { refresh++ }) { Text("Try again") }
                        }
                        !validEvent ->
                            MutedText("This reminder couldn't be found, or isn't a measurement reminder.")
                        member == null || (member?.isSuccess == true && customUnit == null) -> ListReadLoading(
                            label = "Loading person",
                            sections = listOf(ListReadSkeletonSection(rows = 1, leading = false)),
                        )
                        else -> {
                            MutedText("Could not load the person for this reminder. Try again.")
                            TextButton(onClick = { refresh++ }) { Text("Try again") }
                        }
                    }
                }
            }
        }
    }
}
