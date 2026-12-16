package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import java.time.OffsetDateTime

@Composable
internal fun HubTestPanels(
    repo: DossierMDRepository, session: Session, recordId: String,
    captureInstant: () -> String = { OffsetDateTime.now().toString() },
    // A test that pins a capture time must not use a window counted back from the real date:
    // the pinned instant falls out of "90d" once enough days pass, and the test starts failing.
    window: TimeRangeSel = TimeRangeSel("90d"),
) {
    val fid = session.activeFamilyId
    val member by load(fid to "hub-test-member") { repo.api.member(fid, "mem-1") }
    val ctx = HubTileContext(repo, session, fid, "mem-1", recordId, window, "UTC",
        memberName = member?.getOrNull()?.display_name)
    ScreenColumn("Condition hub") {
        if (recordId == "rec-t2d") HubScreeningBody(ctx, listOf("diabetic_eye_screening"))
        else {
            StandTestPanel(repo, session, fid, "mem-1", memberName = ctx.memberName, captureInstant = captureInstant)
            TriggersPanel(repo, session, fid, "mem-1", memberName = ctx.memberName,
                packKey = "pots", recordId = recordId, openCheckin = false, fallbackEpisodeKind = "pots_flare", captureInstant = captureInstant)
            HubEpisodesBody(ctx, listOf("pots_flare"))
            HubMedicationsBody(ctx, emptyList())
        }
    }
}
