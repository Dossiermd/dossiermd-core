package com.dossiermd.ui.onboarding

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.FamilyMemberCreate
import com.dossiermd.data.NewMemberRelationship
import com.dossiermd.ui.ChipRow
import com.dossiermd.ui.FormActionMessage
import com.dossiermd.ui.MembersRefresh
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.OnboardSaveButton
import com.dossiermd.ui.RecapItem
import com.dossiermd.ui.field
import com.dossiermd.ui.friendlyWriteError
import com.dossiermd.ui.networkFormBlockReason
import com.dossiermd.ui.requestBody
import com.dossiermd.ui.retryAction
import com.dossiermd.ui.startNewAction
import com.dossiermd.ui.todayDate

// TWIN: web/src/components/onboarding/RelativesStep.tsx ↔ iOS Screens/OnboardingSteps*.swift.

const val PEOPLE_LIMIT_COPY =
    "Your plan has reached its limit for people. You can remove someone or upgrade from Settings."
/** A server that sells no plans has nothing to upgrade to. */
const val PEOPLE_LIMIT_NO_BILLING_COPY =
    "This family has reached its limit for people. You can remove someone, or ask whoever runs this server to raise the limit."

/** The person limit is the exact 409 `member_limit_reached`; the user gets the plain
 *  sentence above, never the operator wording. TWIN: web RelativesStep `isLimit` ↔ iOS
 *  OnboardingStepsLogic.swift. */
internal fun isPeopleLimit(e: Throwable): Boolean =
    com.dossiermd.ui.quotaRefusalOf(e) == com.dossiermd.ui.MEMBER_LIMIT_MESSAGE

/** The relatives write's `failureMessage`: the limit sentence, else the usual plain write error.
 *  The limit is read (a body peek) before [friendlyWriteError] consumes the body. The upgrade line
 *  shows only when [billing] ([com.dossiermd.ui.showsBillingEntryPoints]); it is required so a
 *  caller cannot forget it and show the no-billing line on a server that sells plans. */
internal fun relativesFailureMessage(e: Throwable, fallback: String, billing: Boolean): String =
    if (isPeopleLimit(e)) {
        if (billing) PEOPLE_LIMIT_COPY else PEOPLE_LIMIT_NO_BILLING_COPY
    } else {
        friendlyWriteError(e, fallback)
    }

/** One relationship to the signed-in person. For a "parent" edge [newIsParent] says whether the NEW
 *  person is the parent (true) or the child (false). Gendered terms fill in sex at birth. */
internal data class RelativeChoice(val label: String, val sex: String?, val type: String, val newIsParent: Boolean)

/** Parents, siblings and children only (a partner is not a close relative here); the four common
 *  choices first. TWIN: web RelativesStep `CHOICES` over `RELATION_OPTIONS`. */
internal val RELATIVE_CHOICES = listOf(
    RelativeChoice("Mother", "female", "parent", true),
    RelativeChoice("Father", "male", "parent", true),
    RelativeChoice("Sister", "female", "sibling", true),
    RelativeChoice("Brother", "male", "sibling", true),
    RelativeChoice("Parent", null, "parent", true),
    RelativeChoice("Son", "male", "parent", false),
    RelativeChoice("Daughter", "female", "parent", false),
    RelativeChoice("Child", null, "parent", false),
    RelativeChoice("Sibling", null, "sibling", true),
)

/** Nothing is preselected (twin web RelativesStep). The relationship contract's own
 *  sentinels — `""` unselected, `"none"` deliberate no edge — come from ui/Relationships.kt. */
internal val DEFAULT_RELATIVE: String = com.dossiermd.ui.UNSELECTED_RELATIONSHIP

internal val RELATIVE_NO_EDGE = com.dossiermd.ui.NO_RELATIONSHIP to com.dossiermd.ui.NO_RELATIONSHIP_LABEL

/** Blank is fine; otherwise a whole year from 1850 to [thisYear]. */
internal fun birthYearOk(text: String, thisYear: Int): Boolean {
    if (text.isBlank()) return true
    val year = text.toIntOrNull() ?: return false
    return year in 1850..thisYear
}

internal fun relativesDirty(name: String, birthYear: String, term: String): Boolean =
    name.isNotBlank() || birthYear.isNotEmpty() || term != DEFAULT_RELATIVE

internal fun canSaveRelative(name: String, term: String, birthYear: String, thisYear: Int): Boolean =
    name.isNotBlank() && (term == com.dossiermd.ui.NO_RELATIONSHIP || RELATIVE_CHOICES.any { it.label == term }) &&
        birthYearOk(birthYear, thisYear)

/** The POST /members body: the person AND the link to [selfId] in ONE request, so a failure saves
 *  neither (never a person without the link they were added for). */
internal fun relativeBody(selfId: String, name: String, term: String, birthYear: String): FamilyMemberCreate {
    // "none" (or anything unknown) is the deliberate no-edge choice: the person alone, no relationship.
    val choice = RELATIVE_CHOICES.firstOrNull { it.label == term }
    return FamilyMemberCreate(
        display_name = name.trim(),
        sex = choice?.sex,
        birth_year = birthYear.toIntOrNull(),
        relationship = if (choice == null) null else NewMemberRelationship(
            other_member_id = selfId,
            relation_type = choice.type,
            new_is_parent = choice.newIsParent,
            link_shared_parents = true,
            half = false,
            biological = true,
        ),
    )
}

internal fun relativeRecap(id: String, name: String) = RecapItem("relative", id, name.trim(), "person/$id")

/** "Added Ann." plus a running count once there is more than one. */
internal fun relativeSavedLine(saved: List<String>): String =
    "Added ${saved.last()}." + if (saved.size > 1) " ${saved.size} relatives so far." else ""

/** Add close relatives (person + relationship to you in one request), looping with "Add another"
 *  until "Done". */
@Composable
internal fun RelativesStep(scope: FollowUpScope) {
    val write = requireNotNull(scope.write) { "RelativesStep needs the wizard's write" }
    var name by remember { mutableStateOf("") }
    var term by remember { mutableStateOf(DEFAULT_RELATIVE) }
    var birthYear by remember { mutableStateOf("") }
    var saved by remember { mutableStateOf(emptyList<String>()) }
    var justSaved by remember { mutableStateOf(false) }
    val thisYear = todayDate().year
    SideEffect { scope.markDirty(relativesDirty(name, birthYear, term)) }
    val locked = write.editsLocked
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        if (justSaved) {
            Text(relativeSavedLine(saved), modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                OutlinedButton(onClick = { justSaved = false }, modifier = Modifier.weight(1f)) { Text("Add another") }
                Button(onClick = scope.onDone, modifier = Modifier.weight(1f)) { Text("Done") }
            }
            return@Column
        }
        FormActionMessage(write.error, networkFormBlockReason(OfflineState.offline),
            onRetry = write.retryAction, failureRevision = write.failureRevision, onStartNewAfterReview = write.startNewAction)
        field(name, "Their name", enabled = !locked) { name = it }
        Text("Relationship to you")
        ChipRow(RELATIVE_CHOICES.map { it.label to it.label } + RELATIVE_NO_EDGE, term, enabled = !locked) { term = it }
        field(birthYear, "Birth year (optional)", enabled = !locked, keyboardType = KeyboardType.Number) {
            birthYear = it.filter(Char::isDigit)
        }
        OnboardSaveButton(!locked && !OfflineState.offline && canSaveRelative(name, term, birthYear, thisYear)) {
            if (locked) return@OnboardSaveButton
            val body = relativeBody(scope.selfId, name, term, birthYear)
            write.runKeyed(scope.repo, scope.familyId, scope.selfId, "members", body,
                write = { frozen -> scope.repo.api.createMember(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                onSuccess = { created ->
                    MembersRefresh.bump()
                    scope.addRecap(relativeRecap(created.id, body.display_name))
                    saved = saved + body.display_name
                    justSaved = true
                    name = ""; term = DEFAULT_RELATIVE; birthYear = ""
                    scope.markDirty(false)
                })
        }
        if (saved.isNotEmpty()) TextButton(onClick = scope.onDone, modifier = Modifier.fillMaxWidth()) { Text("Done") }
    }
}
