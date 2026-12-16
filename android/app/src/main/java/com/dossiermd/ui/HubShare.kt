package com.dossiermd.ui

import androidx.compose.runtime.Composable
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.HubOut
import com.dossiermd.data.Session

/**
 * Share a hub with a clinician. A stateless preset adapter into the ONE
 * [DoctorSharingFlow] — hub-only scope, the hub's person, and the window the hub shows (null = its
 * own default). The flow resolves the hub and its share-preview drop list under the CURRENT
 * session's family, owns the review/hold, recipient, protection and result, and never mints while
 * the native renderer hold is in force. The family is `session.activeFamilyId`; there is no
 * separate family argument. TWIN: web `HubShareDialog` → `ReportShareDialog`, iOS `UI/HubShare.swift`.
 */
@Composable
fun HubShareDialog(
    repo: DossierMDRepository,
    session: Session,
    hub: HubOut,
    window: TimeRangeSel,
    onDismiss: () -> Unit,
) {
    DoctorSharingFlow(repo, session, hubDoctorSharingPreset(hub, window), onDismiss)
}

/** The hub share's Create action key for its per-action wait (used by [DoctorSharingFlow]). */
internal const val HUB_SHARE_ACTION = "hub-share"
