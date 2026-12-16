import Foundation

// DIY hubs — the two online-only hub writes. Layout edits are never queued, so a transport
// failure is `.Offline`, never a queued write. TWIN: android data/HubWrites.kt.

/// Outcome of saving a hub layout.
enum HubSaveResult: Equatable {
    case Saved(HubOut)
    /// 409 hub_version_conflict — `theirs` is the layout the server holds now.
    case Conflict(theirs: HubOut)
    case Offline
}

// MARK: - pure (begin) — Foundation only; the harness runs this block standalone.

enum HubShareResult: Equatable {
    case Created(ReportLinkOut)
    /// 409 private_source (or the legacy string detail hub_private_condition) — the hub is linked
    /// to a condition marked private.
    case Blocked
    case Offline
    /// No current review receipt (nothing sent), or 409 report_review_required.
    case ReviewRequired
    /// 409 report_changed — the report changed since it was reviewed.
    case ReportChanged
}

/// The hub mint's 409 (fixture `hub_results` in tests/fixtures/report_review_v1.json): only the
/// recognised DossierMD `detail.code`s, plus the legacy STRING detail `hub_private_condition`.
/// Anything else is nil — an ordinary error, never the private-condition copy.
/// TWIN: android data/HubWrites.kt.
func hubShareRefusalOf(status: Int, detail: Any?) -> HubShareResult? {
    guard status == 409 else { return nil }
    switch reviewRefusalOf(status: status, detail: detail) {
    case .reviewRequired: return .ReviewRequired
    case .reportChanged: return .ReportChanged
    case nil: break
    }
    if (detail as? [String: Any])?["code"] as? String == "private_source" { return .Blocked }
    if detail as? String == "hub_private_condition" { return .Blocked }
    return nil
}

// MARK: - pure (end)

/// `hubShareRefusalOf` over DossierMD's own JSON 409 body only.
func hubShareRefusal(_ e: ApiError) -> HubShareResult? {
    guard OfflinePolicy.isApiRejection(e, statusCodes: [409]),
          let data = e.body.data(using: .utf8),
          let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
    return hubShareRefusalOf(status: e.status, detail: object["detail"])
}

/// PUT the layout; on 409 re-READ the hub rather than parse the 409 body (A2 allows either) — the
/// fresh layout is what "Load theirs" shows and what "Keep mine" re-bases onto. A PUT to a virtual
/// id returns the new row's UUID; the caller swaps its route to it.
func saveHubLayout(_ api: ApiService, _ familyId: String, _ hubId: String, _ update: HubUpdate) async throws -> HubSaveResult {
    do {
        return .Saved(try await api.updateHub(familyId, hubId, update))
    } catch let e as ApiError {
        // The exact recovery / busy 503s stay typed failures (status, body,
        // Retry-After) — never Offline, never a version conflict. TWIN: android HubWrites.kt.
        if isRestoreRefusal(e) { throw e }
        guard e.status == 409 else {
            if OfflinePolicy.isUnreachable(e) { return .Offline }
            throw e
        }
        do {
            return .Conflict(theirs: try await api.hub(familyId, hubId))
        } catch {
            if let refused = error as? ApiError, isRestoreRefusal(refused) { throw refused }
            if OfflinePolicy.isUnreachable(error) { return .Offline }
            throw error
        }
    } catch {
        if OfflinePolicy.isUnreachable(error) { return .Offline }
        throw error
    }
}

/// Mint a hub share through the existing report-link endpoint: `hub_ref` +
/// `window_days` (nil = the hub's default window, omitted from the body) and `sections: []` — a hub
/// link is hub-only server-side. Password, expiry, email, hashing and audit are the report
/// link's own. [reviewToken] is the captured current review receipt (required, no
/// default); nil/blank answers `.ReviewRequired` with zero HTTP. Online-only: never queued or vaulted.
func mintHubShare(
    _ api: ApiService,
    _ familyId: String,
    _ memberId: String,
    _ hubId: String,
    windowDays: Int?,
    expiresInDays: Int,
    passwordProtect: Bool,
    recipientEmail: String?,
    reviewToken: String?,
    stepUpToken: String? = nil
) async throws -> HubShareResult {
    guard let reviewToken, !reviewToken.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
        return .ReviewRequired
    }
    var body = ReportLinkCreate(
        sections: [],
        expires_in_days: expiresInDays,
        password_protect: passwordProtect,
        recipient_email: recipientEmail,
        window_days: windowDays
    )
    body.hub_ref = hubId
    body.review_token = reviewToken
    do {
        return .Created(try await api.createReportLink(familyId, memberId, body, stepUpToken: stepUpToken))
    } catch let e as ApiError {
        // Matched FIRST so neither reads as Blocked or Offline; 404/410 rethrow below.
        if isRestoreRefusal(e) { throw e }
        // A busy security-check lane keeps its typed failure and Retry-After too.
        if isForegroundRefusal(e) { throw e }
        if let refused = hubShareRefusal(e) { return refused }
        if OfflinePolicy.isUnreachable(e) { return .Offline }
        throw e
    } catch {
        if OfflinePolicy.isUnreachable(error) { return .Offline }
        throw error
    }
}
