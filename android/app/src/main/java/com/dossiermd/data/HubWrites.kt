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

sealed interface HubShareResult {
    data class Created(val link: ReportLinkOut) : HubShareResult

    /** 409 private_source (or the legacy hub_private_condition) — inherited private ancestry. */
    data object Blocked : HubShareResult

    /** No current review receipt (none held, or 409 report_review_required). */
    data object ReviewRequired : HubShareResult

    /** 409 report_changed — the report moved since its review. */
    data object ReportChanged : HubShareResult

    data object Offline : HubShareResult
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

/** Mint a hub share through the existing report-link endpoint: `hub_ref` +
 *  `window_days` (null = the hub's default window) and `sections = []` — a hub link is hub-only
 *  server-side. Password, expiry, email, hashing and audit are the report link's own.
 *  [reviewToken] is the captured current review receipt for exactly this scope; a
 *  null/blank one is [HubShareResult.ReviewRequired] with no request. TWIN: iOS Data/HubWrites.swift. */
suspend fun mintHubShare(
    api: ApiService,
    familyId: String,
    memberId: String,
    hubId: String,
    windowDays: Int?,
    expiresInDays: Int,
    passwordProtect: Boolean,
    recipientEmail: String?,
    reviewToken: String?,
    stepUpToken: String? = null,
): HubShareResult = if (reviewToken.isNullOrBlank()) HubShareResult.ReviewRequired else try {
    HubShareResult.Created(
        api.createReportLink(
            familyId,
            memberId,
            ReportLinkCreate(
                sections = emptyList(),
                hub_ref = hubId,
                window_days = windowDays,
                expires_in_days = expiresInDays,
                password_protect = passwordProtect,
                recipient_email = recipientEmail,
                review_token = reviewToken,
            ),
            stepUpToken,
        ),
    )
} catch (e: HttpException) {
    val recognised = if (e.code() == 409) hubShare409(e) else null
    when {
        // 404/410 fall through to the rethrow below; the exact recovery and busy
        // 503 are matched FIRST so neither reads as Blocked or Offline. The original failure
        // keeps its status, buffered body and Retry-After for the dialog to map.
        isRestoreRefusal(e) -> throw e
        // A busy security-check lane keeps its typed failure and Retry-After too.
        isForegroundRefusal(e) -> throw e
        recognised != null -> recognised
        OfflinePolicy.isUnreachable(e) -> HubShareResult.Offline
        else -> throw e
    }
} catch (e: IOException) {
    HubShareResult.Offline
}

/** The recognised hub-share 409s (fixture `hub_results`): the review codes, `private_source`, or
 *  the legacy string detail `hub_private_condition`. Anything else stays an ordinary error. */
private fun hubShare409(e: HttpException): HubShareResult? {
    val detail = peekErrorDetail(e) ?: return null
    val code = if (detail.isJsonObject) detail.asJsonObject.get("code")
        ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString else null
    return when {
        code == "report_review_required" -> HubShareResult.ReviewRequired
        code == "report_changed" -> HubShareResult.ReportChanged
        code == "private_source" -> HubShareResult.Blocked
        detail.isJsonPrimitive && detail.asJsonPrimitive.isString && detail.asString == "hub_private_condition" ->
            HubShareResult.Blocked
        else -> null
    }
}
