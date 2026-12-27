package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material.icons.outlined.Group
import androidx.compose.material.icons.outlined.Medication
import androidx.compose.material.icons.outlined.MonitorHeart
import androidx.compose.material.icons.outlined.Science
import androidx.compose.material.icons.outlined.Sync
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.TextButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import com.dossiermd.data.Session
import com.dossiermd.ui.design.AddTarget

// TWIN: web components/home/FirstStepsCard.tsx ↔ iOS Screens/FirstStepsCard.swift.

private val STEP_ICONS = mapOf(
    "medication" to Icons.Outlined.Medication,
    "lab" to Icons.Outlined.Science,
    "person" to Icons.Outlined.Group,
    "document" to Icons.Outlined.Description,
    "device" to Icons.Outlined.Sync,
    "reading" to Icons.Outlined.MonitorHeart,
)

internal fun stepContext(session: Session) = StepContext(
    canManage = session.canManage,
    soloMembers = soloMembers(session.usage),
    medicationsEnabled = session.flag("medications"),
    labsEnabled = session.flag("labs"),
    documentsEnabled = session.flag("documents"),
)

/** Setup put the list on Today and nobody has hidden it. */
internal fun firstStepsWanted(session: Session): Boolean = canEdit(session) && session.onboarding[FIRST_STEPS_KEY] == "done"

/** The app's own form for a step, as the add sheet opens it. Lab results are not in the sheet. */
internal fun firstStepTarget(session: Session, step: String): AddTarget? = when (step) {
    "lab" -> AddTarget("Lab result", "From a report", session.selfMemberId?.let { "labs/$it" } ?: Dest.Labs.route, "lab")
    else -> quickAddTargets(session, session.selfMemberId, rosterResolved = false).firstOrNull { it.key == if (step == "reading") "measurement" else step }
}

/** The things to try first, from the goals picked in setup. A step leaves the list once the account holds one
 *  ([done]), and the card goes with the last. */
@Composable
internal fun FirstStepsCard(session: Session, done: Set<String>, onStep: (String) -> Unit, onHide: () -> Unit) {
    val steps = firstStepKeys(session.me.goals.orEmpty(), stepContext(session))
    val open = steps.filterNot { it in done }
    if (open.isEmpty()) return
    Box(Modifier.testTag("first-steps")) {
        SectionCard("Good first steps", action = { MutedText("${steps.size - open.size} of ${steps.size} done") }) {
            MutedText("Picked from what you told us. Do them in any order.")
            open.forEach { key ->
                val copy = FIRST_STEP_COPY.getValue(key)
                RowItem(copy.title, copy.blurb, onClick = { onStep(key) },
                    leading = { Icon(STEP_ICONS.getValue(key), contentDescription = null, tint = MaterialTheme.colorScheme.primary) })
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.Center) {
                TextButton(onClick = onHide) { Text("Hide this list") }
            }
        }
    }
}
