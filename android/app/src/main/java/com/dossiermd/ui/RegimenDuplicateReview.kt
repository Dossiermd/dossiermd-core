package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.RegimenDuplicateReviewDetail
import com.dossiermd.data.SupplementOut
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.TextButton
import com.google.gson.JsonParser

/** Opens one regimen: its kind, person and id. */
internal typealias OpenRegimen = (kind: String, memberId: String, itemId: String) -> Unit

/** The entries a person already has under this name, before another is added or a stopped one starts
 *  again. It writes nothing itself: the caller sends the confirmation, and "Go back" leaves its form
 *  as typed. [person] is the roster's name for the review's person, null when it isn't known, which
 *  holds the confirmation. [onView] is left out where there is nowhere to go (onboarding).
 *  TWIN: web components/RegimenDuplicateReview.tsx ↔ iOS UI/RegimenDuplicateReview.swift. */
@Composable
internal fun RegimenDuplicateReview(
    review: RegimenDuplicateReviewDetail,
    person: String?,
    restart: Boolean = false,
    personLoading: Boolean = false,
    onConfirm: () -> Unit,
    onBack: () -> Unit,
    onView: OpenRegimen? = null,
) {
    val first = review.candidates.firstOrNull()
    FormDialog(
        onDismissRequest = onBack,
        title = {
            Text(if (restart || first == null) DuplicateReviewCopy.RESTART_TITLE else DuplicateReviewCopy.createTitle(candidateTitle(first)))
        },
        text = {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(DuplicateReviewCopy.SUPPORT)
                if (person != null) Text(DuplicateReviewCopy.person(person), style = MaterialTheme.typography.titleSmall)
                else if (!personLoading) Text(DuplicateReviewCopy.PERSON_UNAVAILABLE, color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                review.candidates.forEach { c ->
                    RowItem(
                        title = c.name,
                        subtitle = listOfNotNull(candidateAmount(c), candidateCourse(c) { fmtDate(it) }).joinToString(" · "),
                        trailing = onView?.let { open ->
                            {
                                TextButton(
                                    onClick = { open(c.kind, c.member_id, c.id) },
                                    modifier = Modifier.semantics { contentDescription = "${DuplicateReviewCopy.VIEW}: ${candidateTitle(c)}" },
                                ) { Text(DuplicateReviewCopy.VIEW) }
                            }
                        },
                    )
                }
            }
        },
        confirmButton = {
            TextButton(enabled = person != null, onClick = onConfirm) {
                Text(if (restart) DuplicateReviewCopy.RESTART else DuplicateReviewCopy.ADD)
            }
        },
        dismissButton = { TextButton(onClick = onBack) { Text(DuplicateReviewCopy.BACK) } },
    )
}

/** A restart the server asked to review first, with the body it was sent with. */
internal data class RestartReview(val regimen: SupplementOut, val bodyJson: String, val review: RegimenDuplicateReviewDetail)

/** How long a course lasts this time, with its last length filled in. Stays open until the restart is
 *  saved, so a refusal keeps what was typed. */
@Composable
internal fun RestartCourseDialog(regimen: SupplementOut, busy: Boolean, error: String?, onDismiss: () -> Unit, onStart: (Int) -> Unit) {
    var typed by rememberSaveable(regimen.id) {
        mutableStateOf(courseLength(courseStart(regimen.started_on, regimen.spans), regimen.ended_on))
    }
    val days = parseCourseDays(typed)
    FormDialog(
        onDismissRequest = onDismiss,
        title = { Text(DuplicateReviewCopy.RESTART_TITLE) },
        text = {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(regimen.name)
                CourseDaysField(typed, enabled = !busy) { typed = it }
                error?.let {
                    Text(it, color = MaterialTheme.colorScheme.error, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                }
            }
        },
        confirmButton = { TextButton(enabled = !busy && days != null, onClick = { days?.let(onStart) }) { Text(DuplicateReviewCopy.RESTART) } },
        dismissButton = { TextButton(enabled = !busy, onClick = onDismiss) { Text(DuplicateReviewCopy.BACK) } },
    )
}

/** The review a keyed create stopped at, over its form: the confirmation goes under the same key
 *  with the same body, and "Go back" reopens the form for editing. Also the way to the entry an
 *  already-saved attempt made. [personOf] names a person from the roster. */
@Composable
internal fun CreateDuplicateReview(
    write: FormWriteState,
    personOf: (String) -> String?,
    personLoading: Boolean = false,
    onView: OpenRegimen? = null,
) {
    val attempt = write.snapshot ?: return
    val failure = write.lastFailure ?: return
    val sent = remember(attempt.bodyJson) { JsonParser.parseString(attempt.bodyJson).asJsonObject }
    val kind = sent["kind"]?.asString ?: "supplement"
    if (write.phase == WritePhase.PARKED && onView != null) savedRegimenEntry(failure)?.let { saved ->
        TextButton(onClick = { onView(kind, saved.member_id, saved.resource_id) }) { Text(DuplicateReviewCopy.VIEW) }
    }
    if (write.phase != WritePhase.FAILED) return
    val review = remember(failure, attempt.bodyJson) { duplicateReview(failure, sent["member_id"]?.asString, kind) } ?: return
    RegimenDuplicateReview(
        review = review, person = personOf(review.member_id), personLoading = personLoading, onView = onView,
        onConfirm = { write.resend(confirmingDuplicate(attempt.bodyJson, review)) },
        onBack = { write.reopen(confirmingDuplicate(attempt.bodyJson, null)) },
    )
}
