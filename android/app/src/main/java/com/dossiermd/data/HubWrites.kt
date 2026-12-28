package com.dossiermd.data

import com.dossiermd.data.offline.OfflinePolicy
import java.io.IOException
import retrofit2.HttpException

/** Outcome of saving a hub layout. Editing is online-only (no queued layout edits), so
 *  a transport failure is [Offline], never a queued write. */
sealed interface HubSaveResult {
    data class Saved(val hub: HubOut) : HubSaveResult

    /** 409 hub_version_conflict — [theirs] is the layout the server holds now. */
    data class Conflict(val theirs: HubOut) : HubSaveResult

    data object Offline : HubSaveResult
}

/** PUT the layout; on 409 re-READ the hub rather than parse the 409 body (A2 allows either; the
 *  `HubVersionConflict` body isn't modelled on mobile) — the fresh layout is what "Load theirs"
 *  shows and what "Keep mine" re-bases onto. A PUT to a virtual id returns the new row's UUID;
 *  the caller swaps its route to it. */
suspend fun saveHubLayout(api: ApiService, familyId: String, hubId: String, update: HubUpdate): HubSaveResult =
    try {
        HubSaveResult.Saved(api.updateHub(familyId, hubId, update))
    } catch (e: HttpException) {
        // The exact recovery / busy 503s stay typed failures (status, body, Retry-After)
        // — never Offline, never a version conflict.
        if (isRestoreRefusal(e)) throw e
        if (OfflinePolicy.isUnreachable(e)) HubSaveResult.Offline else {
            if (e.code() != 409) throw e
            try {
                HubSaveResult.Conflict(api.hub(familyId, hubId))
            } catch (failure: Exception) {
                if (failure is HttpException && isRestoreRefusal(failure)) throw failure
                if (OfflinePolicy.isUnreachable(failure)) HubSaveResult.Offline else throw failure
            }
        }
    } catch (e: IOException) {
        HubSaveResult.Offline
    }
