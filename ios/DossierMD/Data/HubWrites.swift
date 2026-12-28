import Foundation

// DIY hubs — the online-only hub layout write. Layout edits are never queued, so a transport
// failure is `.Offline`, never a queued write. TWIN: android data/HubWrites.kt.

/// Outcome of saving a hub layout.
enum HubSaveResult: Equatable {
    case Saved(HubOut)
    /// 409 hub_version_conflict — `theirs` is the layout the server holds now.
    case Conflict(theirs: HubOut)
    case Offline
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
