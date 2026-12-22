package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.RegimenDuplicateReviewDetail
import com.dossiermd.ui.design.FormDialog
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

/** One frozen create on the wire, confirmed or not. */
internal suspend fun com.dossiermd.data.DossierMDRepository.addRegimen(frozen: WriteSnapshot) =
    sendRegimen(frozen.bodyJson) { api.addSupplement(frozen.owner.familyId, frozen.copy(bodyJson = it).requestBody(), frozen.key) }
