package com.dossiermd.ui.onboarding

import androidx.compose.runtime.Composable
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.ui.FollowUpKey
import com.dossiermd.ui.MainViewModel
import com.dossiermd.ui.FormWriteState
import com.dossiermd.ui.RecapItem
import com.dossiermd.data.Session

// TWIN: web/src/components/onboarding/ (one file per step) ↔ iOS Screens/OnboardingSteps*.swift.
//
// The follow-up steps the goal gate can add. One registry, one file per step: a step's file holds
// its whole form, so adding a step never touches the wizard shell.

/** What a follow-up step gets from the wizard. Follow-up steps write to the user's own profile only. */
internal class FollowUpScope(
    val familyId: String,
    /** The signed-in user's own member id. */
    val selfId: String,
    /** The step saved: the wizard moves on. */
    val onDone: () -> Unit,
    /** Report unsaved typed input (true) or a pristine form (false), for the discard guard. */
    val markDirty: (Boolean) -> Unit,
    /** Add something saved to the closing recap. */
    val addRecap: (RecapItem) -> Unit,
    /** The app's view model (its repository, health sync and upload path) and the live session. */
    val vm: MainViewModel,
    val session: Session,
    val repo: DossierMDRepository,
    /** The step's retained keyed write, owned by the wizard so an unconfirmed save survives the
     *  sheet being left and reopened, and the wizard can ask before leaving it. Null for a step
     *  that writes through its own surface. */
    val write: FormWriteState? = null,
    /** The space's "Keep private" default for a new item; true until the setting is known. */
    val defaultPrivate: Boolean = true,
    /** Whether this instance really sends email (the invite step's intro). */
    val emailConfigured: Boolean = true,
    /** The roles the signed-in person may grant (Owner only for an owner). */
    val grantableRoles: List<String> = emptyList(),
)

internal class FollowUpDef(
    val title: String,
    val description: String,
    val content: @Composable (FollowUpScope) -> Unit,
)

/** The step for a [FollowUpKey] value. An unknown key is a programming error: `followUpKeys` only
 *  ever returns the keys below. */
internal fun followUpDef(key: String): FollowUpDef = when (key) {
    FollowUpKey.MEDICATION -> FollowUpDef(
        "Add a medication", "Add its name and how often you take it.") { MedicationStep(it) }
    FollowUpKey.LAB -> FollowUpDef(
        "Add a lab result", "Type in one result from a recent test. You can add the full report later.") { LabStep(it) }
    FollowUpKey.RELATIVES -> FollowUpDef(
        "Add your close relatives", "Parents and siblings help show health patterns that run in a family.") { RelativesStep(it) }
    FollowUpKey.INVITE -> FollowUpDef(
        "Invite someone to join", "Give a partner or relative their own login to this space.") { InviteStep(it) }
    FollowUpKey.MORE_DOCUMENTS -> FollowUpDef(
        "Upload more documents", "Letters, results and scans stay together, encrypted before they're stored.") { MoreDocumentsStep(it) }
    FollowUpKey.EMAIL_IN -> FollowUpDef(
        "Set up your email-in address", "Forward letters and results to a private address and they arrive in your inbox here.") { EmailInStep(it) }
    FollowUpKey.DEVICE -> FollowUpDef(
        "Connect a device", "Bring in readings from a watch, a scale or a health app.") { DeviceStep(it) }
    FollowUpKey.TARGETS -> FollowUpDef(
        "Set your targets", "Pick daily goals for steps, sleep, calories and weight. All optional.") { TargetsStep(it) }
    else -> error("Unknown follow-up step: $key")
}
