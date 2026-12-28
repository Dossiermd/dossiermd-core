import Foundation

/// The read fallback: the vaulted dataset GETs stay
/// **network-first** while connected, switch to immediate vault reads once known offline, and
/// when the attempt could not reach DossierMD serve the last-synced vault copy and raise the
/// global offline banner ([OfflineState]). Every other endpoint passes straight through, so ALL
/// the app's call sites gain offline reads with zero changes — one concept, one place.
///
/// **Which failures fall back is `OfflinePolicy.isUnreachable`'s answer, not the error type.**
/// "Could not reach DossierMD" is a transport failure (no network, timeout, DNS, TLS), any 5xx (a
/// proxy's 502/503/504 while the server restarts), and a 401/403 that is NOT our API's own JSON (a
/// captive portal's HTML). Everything DossierMD said itself — 400/404/409/422, a JSON 401/403 —
/// is NEVER a fallback trigger: auth and validation problems must surface, not be masked by
/// stale data. The gate used to be `catch let e as URLError`, so every proxy 5xx skipped the
/// snapshot. A CANCELLED read (the user navigated away) is not a failure at all.
///
/// **The network attempt is an INNER bound** (`OfflinePolicy.vaultAttemptDeadline`), strictly
/// shorter than the OUTER bound every screen read has (`UI/Loadable.swift`,
/// `OfflinePolicy.readDeadline`): the screen's timer starts first, so at a tie it would win,
/// cancel this attempt, and the snapshot would never be read. The gap is what reading and
/// decrypting the snapshot has to fit in. Pinned in `OfflineFallbackDeadlineTests`.
///
/// Port of data/offline/OfflineFallbackApi.kt. Platform substitution: Kotlin delegates to an
/// interface (`ApiService by delegate`); Swift's ApiService is a concrete class, so this is a
/// **subclass** overriding just the vaulted GETs — `super` is the delegate (built by
/// `Network.create(tokens:vault:)` with the same session/config as the raw client).
///
/// The vault stores each dataset as the *whole-family* fetch; the caller's query params
/// (member/metric/kind/date window) are re-applied here client-side. `limit`/`offset`/
/// `max_points` are ignored offline — the snapshot is already server-bounded (90-day default
/// windows, 1000-point downsample). Measurement windows compare parsed instants with an exclusive
/// end; the other domains retain their civil-date filters.
/// Hub snapshots are capped at 256 KiB of UTF-8 JSON; larger responses keep the previous snapshot.
/// Tracked as an issue. TWIN: android `HUB_DATA_VAULT_MAX_CHARS`.
let HUB_DATA_VAULT_MAX_CHARS = 262_144

final class OfflineFallbackApi: ApiService, @unchecked Sendable {
    private let vault: OfflineVault
    private let offlineDecoder = JSONDecoder()
    private let attemptDeadline: TimeInterval
    private var hubPublication: @Sendable () -> VaultRefreshGuard?
    // Hears the dataset a write made here has just changed, so its copy is read again.
    private var changed: @Sendable (String) -> Void = { _ in }

    /// [attemptDeadline] is injectable so a test can stall the network without waiting 12 s.
    init(
        tokens: TokenStore,
        session: URLSession = .shared,
        vault: OfflineVault,
        attemptDeadline: TimeInterval = OfflinePolicy.vaultAttemptDeadline,
        publication: @escaping @Sendable () -> VaultRefreshGuard? = { nil }
    ) {
        self.vault = vault
        self.attemptDeadline = attemptDeadline
        self.hubPublication = publication
        super.init(tokens: tokens, session: session, honorKnownOffline: true)
    }

    // Installed once during repository initialization, before the client starts any reads.
    func setHubPublication(_ publication: @escaping @Sendable () -> VaultRefreshGuard?) { hubPublication = publication }
    func setChanged(_ changed: @escaping @Sendable (String) -> Void) { self.changed = changed }

    /// The saved copy, or nil when there is none that covers this read. One that is there and cannot be
    /// opened throws `SavedCopyUnreadableError`: it is never reported as nothing saved.
    private func cached<T>(
        _ familyId: String?,
        _ dataset: String,
        memberId: String?,
        decode: (String) throws -> T?
    ) throws -> (value: T, syncedAt: Int64, json: String)? {
        if tokens.lockedInPlace { throw KnownOfflineError(appLocked: true) }
        guard let scope = vault.activeScope() else { return nil }
        if let familyId, familyId != scope.family { return nil }
        let refused = try vault.refusedPeople.of(scope.user, scope.family)
        if let memberId, let status = refused[memberId] { throw refusal(status) }
        let observation = ReadObservation.current
        // The copy and its note are read as one: a sweep replaces them together (VaultSync.writeCopy).
        let (saved, lacksPrivate) = vault.exclusively {
            (vault.read(scope.user, familyId ?? scope.family, dataset),
             observation != nil && VaultSync.copyLacksPrivate(vault, scope.user, familyId ?? scope.family, dataset))
        }
        guard let stored = saved else {
            if vault.hasSnapshot(scope.user, familyId ?? scope.family, dataset) { throw SavedCopyUnreadableError() }
            return nil
        }
        let json: String
        if refused.isEmpty { json = stored.json } else {
            do {
                guard let kept = try withoutPeople(stored.json, Set(refused.keys), dataset) else { return nil }
                json = kept
            } catch { throw SavedCopyUnreadableError() }
        }
        let decoded: T?
        do { decoded = try decode(json) } catch let error as IncompleteSavedCopyError { throw error }
        catch { throw SavedCopyUnreadableError() }
        guard let value = decoded else {
            return nil
        }
        if lacksPrivate { observation?.recordPrivateLeftOut() }
        return (value, stored.syncedAt, json)
    }

    /// Network first while connected; once known offline, read the vault without touching URLSession.
    private func fallback<T: Decodable & Sendable>(
        _ familyId: String?,
        _ dataset: String,
        filter: (T) throws -> T = { $0 },
        onCached: ((Int64, String) -> Void)? = nil,
        allowCached: Bool = true,
        // The one person this read is about, if it is: a refused one is refused again, never "nothing recorded".
        memberId: String? = nil,
        _ call: @escaping @Sendable () async throws -> T
    ) async throws -> T {
        try await fallback(familyId, dataset, decode: { json in
            let data = try dataset == VaultDatasets.SUPPLEMENT_INTAKES ? intakeRowsData(json) : Data(json.utf8)
            return try filter(try self.offlineDecoder.decode(T.self, from: data))
        }, onCached: onCached, allowCached: allowCached, memberId: memberId, call)
    }

    /// `decode` answers nil when the stored copy does not cover this read, and throws when it can't
    /// be read at all.
    private func fallback<T: Sendable>(
        _ familyId: String?,
        _ dataset: String,
        decode: (String) throws -> T?,
        onCached: ((Int64, String) -> Void)? = nil,
        allowCached: Bool = true,
        memberId: String? = nil,
        _ call: @escaping @Sendable () async throws -> T
    ) async throws -> T {
        // `shortCircuit` is `offline` MINUS a retry the user asked for: on a retry, take the
        // network-first path below rather than answering from the snapshot, or "Retry" never
        // reaches the network and can only repeat the answer it was tapped on.
        let shortCircuit = await MainActor.run { OfflineState.shared.shortCircuit }
        if allowCached && shortCircuit {
            guard let saved = try cached(familyId, dataset, memberId: memberId, decode: decode) else {
                throw URLError(.notConnectedToInternet)
            }
            await MainActor.run { OfflineState.shared.markOffline(saved.syncedAt) }
            onCached?(saved.syncedAt, saved.json)
            ReadObservation.current?.record(failure: ReadFailure(kind: .connection), syncedAt: saved.syncedAt)
            return saved.value
        }

        let failure: Error
        do {
            // A read that never answers is a transport failure with extra steps. URLSession's
            // `timeoutIntervalForRequest` (10 s, Network.swift) does not bound it: it is an
            // INACTIVITY timer, reset by every byte, so a network that associates but never
            // routes — or trickles — holds the read open; only `timeoutIntervalForResource`
            // (600 s) bounds the whole transfer. Bound it here, once, for every vaulted read.
            if let value = try await OfflinePolicy.withDeadline(attemptDeadline, call) {
                // Automatic evidence, so it may not end a young offline episode (the exit dwell).
                await MainActor.run { _ = OfflineState.shared.markReachable() }
                return value
            }
            // What the screen is handed when there is no snapshot: a transport failure, so it
            // reads as "could not reach DossierMD" rather than as an error DossierMD returned.
            failure = URLError(.timedOut)
        } catch {
            // Leaving the screen is not being offline. SwiftUI cancels a read the moment the user
            // navigates away, and URLSession reports that as `URLError(.cancelled)`: serving the
            // vault for it marked the whole app offline, which started the recovery loop.
            if Task.isCancelled || error is CancellationError || (error as? URLError)?.code == .cancelled {
                throw CancellationError()
            }
            guard OfflinePolicy.isUnreachable(error), !isAppLocked(error) else { throw error }
            failure = error
        }
        // Deliberately NOT falling back on DecodingError (isUnreachable is false for it). `execute`
        // turns every non-2xx into ApiError, so a decode failure means a 2xx body our DTOs can't
        // read — i.e. client/server schema drift, a bug that must surface rather than hide behind
        // stale data. It matches the Kotlin twin (Gson's JsonSyntaxException is not an
        // IOException, so it propagates too), and the captive-portal case it would have caught is
        // already handled where it matters: the session-restore path never signs anyone out,
        // whatever the error.
        //
        // The caller may have left while the attempt was failing: no snapshot, no offline flag.
        try Task.checkCancellation()
        guard allowCached else { throw failure }
        let copy: (value: T, syncedAt: Int64, json: String)?
        do { copy = try cached(familyId, dataset, memberId: memberId, decode: decode) } catch {
            // DossierMD itself answered with an error: that, and its request ID, is what went wrong.
            if error is IncompleteSavedCopyError {
                // Known offline now, so a read that can use this copy gets it without waiting again.
                await MainActor.run { OfflineState.shared.markOffline(nil) }
                throw error
            }
            throw readFailure(failure).kind == .server && error is SavedCopyUnreadableError ? failure : error
        }
        guard let saved = copy else { throw failure }
        await MainActor.run { OfflineState.shared.markOffline(saved.syncedAt) }
        onCached?(saved.syncedAt, saved.json)
        ReadObservation.current?.record(failure: readFailure(failure), syncedAt: saved.syncedAt)
        return saved.value
    }

    // Lexicographic ISO window check (dates and datetimes share the sortable prefix).
    private func inWindow(_ value: String?, _ start: String?, _ end: String?) -> Bool {
        guard let value else { return start == nil }
        if let start, value < start { return false }
        if let end, String(value.prefix(end.count)) > end { return false }
        return true
    }

    override func me() async throws -> Me {
        try await fallback(nil, VaultDatasets.ME) { try await super.me() }
    }

    override func featureFlags(_ familyId: String? = nil) async throws -> [String: Bool] {
        try await super.featureFlags(familyId) // Availability for work is always a live read.
    }

    override func members(_ familyId: String) async throws -> [MemberDto] {
        try await fallback(familyId, VaultDatasets.MEMBERS) {
            try await self.asked(familyId, nil) { try await super.members(familyId) }
        }
    }

    /// A live read of people, or of `memberId`: whom DossierMD answers for may be shown from a saved
    /// copy again, and one it refuses may not (`RefusedPeople`).
    private func asked(_ familyId: String, _ memberId: String?, _ read: () async throws -> [MemberDto]) async throws -> [MemberDto] {
        guard let owner = vault.activeScope(), owner.family == familyId else { return try await read() }
        let epoch = vault.refusedPeople.epoch
        let publication = hubPublication()
        func note(_ change: () -> Void) { if let publication { publication.publish(change) } else { change() } }
        do {
            let people = try await read()
            note { vault.refusedPeople.answered(owner.user, familyId, people.map(\.id), asked: epoch) }
            return people
        } catch {
            if let memberId, OfflinePolicy.isPersonRefusal(error), let api = error as? ApiError {
                note { vault.refusedPeople.refuse(owner.user, familyId, memberId, api.status) }
            }
            throw error
        }
    }

    /// Live only: the saved roster is not an answer about one person. What DossierMD last said about
    /// them still stands without a connection.
    override func member(_ familyId: String, _ memberId: String) async throws -> MemberDto {
        do {
            return try await asked(familyId, memberId) { [try await super.member(familyId, memberId)] }[0]
        } catch {
            if OfflinePolicy.isUnreachable(error), !isAppLocked(error), let scope = vault.activeScope(), scope.family == familyId,
               let refused = try? vault.refusedPeople.of(scope.user, familyId), let status = refused[memberId] {
                throw refusal(status)
            }
            throw error
        }
    }

    // The single-record read projects the SAME scoped records snapshot; a missing row
    // is "no saved copy", never another record. Associations stay unvaulted (no override).
    override func record(_ familyId: String, _ recordId: String) async throws -> RecordOut {
        let rows = try await fallback(
            familyId, VaultDatasets.RECORDS,
            decode: { try self.savedRecords($0).rows.filter { $0.id == recordId } }
        ) { [try await super.record(familyId, recordId)] }
        guard let row = rows.first else { throw URLError(.notConnectedToInternet) }
        return row
    }

    override func records(
        _ familyId: String,
        memberId: String?,
        limit: Int?,
        offset: Int?
    ) async throws -> [RecordOut] {
        try await fallback(
            familyId, VaultDatasets.RECORDS,
            decode: { try self.savedRecords($0).rows.filter { memberId == nil || $0.member_id == memberId } },
            // A later page never comes from the copy: that would splice old rows into live ones.
            allowCached: (offset ?? 0) == 0,
            memberId: memberId
        ) { try await super.records(familyId, memberId: memberId, limit: limit, offset: offset) }
    }

    private func savedRecords(_ json: String) throws -> RecordsSnapshot {
        try offlineDecoder.decode(RecordsSnapshot.self, from: Data(json.utf8))
    }

    /// Every page live, or a saved copy that holds them all. One attempt covers every page: when a
    /// later one is late or lost, the whole copy answers inside the screen's own deadline.
    override func allRecords(_ familyId: String, memberId: String? = nil) async throws -> [RecordOut] {
        try await fallback(
            familyId, VaultDatasets.RECORDS,
            decode: { json in
                let copy = try self.savedRecords(json)
                guard copy.complete, memberId != nil || copy.people_left_out != true else { throw IncompleteSavedCopyError() }
                return copy.rows.filter { memberId == nil || $0.member_id == memberId }
            },
            memberId: memberId
        ) {
            try await collectAllRecords(leftOutAnswers: { PrivateOmitted.shared.answers("records", memberId) }, readPage: { limit, offset in
                try await super.records(familyId, memberId: memberId, limit: limit, offset: offset)
            })
        }
    }

    override func careProviders(_ familyId: String, memberId: String?, limit: Int, cursor: String?) async throws -> HistoryPage<CareProviderOut> {
        try await fallback(
            familyId, VaultDatasets.CARE_PROVIDERS,
            decode: { json in
                HistoryPage(items: try self.offlineDecoder.decode([CareProviderOut].self, from: Data(json.utf8))
                    .filter { memberId == nil || $0.member_id == memberId })
            },
            allowCached: cursor == nil,
            memberId: memberId
        ) { try await super.careProviders(familyId, memberId: memberId, limit: limit, cursor: cursor) }
    }

    override func createCareProvider(_ familyId: String, idempotencyKey: String? = nil, _ body: CareProviderCreate) async throws -> CareProviderOut {
        let saved = try await super.createCareProvider(familyId, idempotencyKey: idempotencyKey, body)
        rowChanged(familyId, VaultDatasets.CARE_PROVIDERS, saved.id, saved)
        return saved
    }

    override func createCareProvider(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CareProviderOut {
        let saved = try await super.createCareProvider(familyId, idempotencyKey: idempotencyKey, bodyJson: bodyJson)
        rowChanged(familyId, VaultDatasets.CARE_PROVIDERS, saved.id, saved)
        return saved
    }

    override func updateCareProvider(_ familyId: String, _ providerId: String, _ body: CareProviderCreate) async throws -> CareProviderOut {
        let saved = try await super.updateCareProvider(familyId, providerId, body)
        rowChanged(familyId, VaultDatasets.CARE_PROVIDERS, providerId, saved)
        return saved
    }

    override func deleteCareProvider(_ familyId: String, _ providerId: String) async throws {
        try await rowDeleted(familyId, VaultDatasets.CARE_PROVIDERS, providerId) { try await super.deleteCareProvider(familyId, providerId) }
    }

    /// An old phone number, allergy or dose is worse than none: the saved copy takes a confirmed change at
    /// once, then is read again. The change stands whatever happens here.
    private func rowChanged<Row: Encodable>(_ familyId: String, _ dataset: String, _ id: String, _ row: Row?) {
        if let scope = vault.activeScope(), scope.family == familyId {
            let write = { self.vault.editRows(scope.user, familyId, dataset, id, row) }
            if let publication = hubPublication() { publication.publish(write) } else { write() }
        }
        changed(dataset)
    }

    private func rowDeleted(_ familyId: String, _ dataset: String, _ id: String, _ delete: () async throws -> Void) async throws {
        do {
            try await delete()
        } catch {
            // Already gone: the answer to an earlier delete was lost, or it was deleted elsewhere.
            if OfflinePolicy.isApiRejection(error, statusCodes: [404]) { rowChanged(familyId, dataset, id, String?.none) }
            throw error
        }
        rowChanged(familyId, dataset, id, String?.none)
    }

    override func createRecord(_ familyId: String, idempotencyKey: String? = nil, _ body: RecordCreate) async throws -> RecordOut {
        let saved = try await super.createRecord(familyId, idempotencyKey: idempotencyKey, body)
        rowChanged(familyId, VaultDatasets.RECORDS, saved.id, saved)
        return saved
    }

    override func createRecord(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> RecordOut {
        let saved = try await super.createRecord(familyId, idempotencyKey: idempotencyKey, bodyJson: bodyJson)
        rowChanged(familyId, VaultDatasets.RECORDS, saved.id, saved)
        return saved
    }

    override func updateRecord(_ familyId: String, _ recordId: String, _ body: RecordCreate) async throws -> RecordOut {
        let saved = try await super.updateRecord(familyId, recordId, body)
        rowChanged(familyId, VaultDatasets.RECORDS, recordId, saved)
        return saved
    }

    override func deleteRecord(_ familyId: String, _ recordId: String) async throws {
        try await rowDeleted(familyId, VaultDatasets.RECORDS, recordId) { try await super.deleteRecord(familyId, recordId) }
    }

    override func addSupplement(_ familyId: String, idempotencyKey: String? = nil, _ body: SupplementCreate) async throws -> SupplementOut {
        let saved = try await super.addSupplement(familyId, idempotencyKey: idempotencyKey, body)
        rowChanged(familyId, VaultDatasets.SUPPLEMENTS, saved.id, saved)
        return saved
    }

    override func addSupplement(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> SupplementOut {
        let saved = try await super.addSupplement(familyId, idempotencyKey: idempotencyKey, bodyJson: bodyJson)
        rowChanged(familyId, VaultDatasets.SUPPLEMENTS, saved.id, saved)
        return saved
    }

    override func updateSupplement(_ familyId: String, _ supplementId: String, idempotencyKey: String? = nil, _ body: SupplementUpdate) async throws -> SupplementOut {
        let saved = try await super.updateSupplement(familyId, supplementId, idempotencyKey: idempotencyKey, body)
        rowChanged(familyId, VaultDatasets.SUPPLEMENTS, supplementId, saved)
        return saved
    }

    override func deleteSupplement(_ familyId: String, _ supplementId: String) async throws {
        try await rowDeleted(familyId, VaultDatasets.SUPPLEMENTS, supplementId) { try await super.deleteSupplement(familyId, supplementId) }
    }

    override func recordSupplyStock(_ familyId: String, _ supplementId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> SupplementOut {
        let saved = try await super.recordSupplyStock(familyId, supplementId, idempotencyKey: idempotencyKey, bodyJson: bodyJson)
        rowChanged(familyId, VaultDatasets.SUPPLEMENTS, supplementId, saved)
        return saved
    }

    override func deleteSupplyStock(_ familyId: String, _ supplementId: String, _ eventId: String) async throws -> SupplementOut {
        let saved = try await super.deleteSupplyStock(familyId, supplementId, eventId)
        rowChanged(familyId, VaultDatasets.SUPPLEMENTS, supplementId, saved)
        return saved
    }

    /// An email can be filed with new or changed medications. The answer names them but does not hold them.
    override func fileInboxItem(_ familyId: String, _ itemId: String, _ body: InboxFileRequest) async throws -> InboxFileResult {
        let filed = try await super.fileInboxItem(familyId, itemId, body)
        if filed.supplement_ids?.isEmpty == false {
            vault.noteEdit(VaultDatasets.SUPPLEMENTS)
            changed(VaultDatasets.SUPPLEMENTS)
        }
        return filed
    }

    override func supplements(
        _ familyId: String,
        memberId: String?,
        includeInactive: Bool,
        kind: String?
    ) async throws -> [SupplementOut] {
        try await fallback(
            familyId, VaultDatasets.SUPPLEMENTS,
            filter: { list in
                list.filter {
                    (memberId == nil || $0.member_id == memberId) &&
                        (kind == nil || $0.kind == kind) &&
                        (includeInactive || $0.active)
                }
            },
            memberId: memberId
        ) { try await super.supplements(familyId, memberId: memberId, includeInactive: includeInactive, kind: kind) }
    }

    override func supplementIntakes(
        _ familyId: String,
        supplementId: String?,
        memberId: String?,
        start: String?,
        end: String?,
        limit: Int?,
        dayTimezone: String?
    ) async throws -> [SupplementIntakeOut] {
        try await supplementIntakesCovered(familyId, supplementId: supplementId, memberId: memberId, start: start,
                                           end: end, limit: limit, dayTimezone: dayTimezone).rows
    }

    /// The intake read with the coverage metadata of THIS answer. With `dayTimezone` a
    /// timestamped row belongs to its day in that zone and a date-only row to its `taken_on`; a
    /// saved snapshot keeps every matching known row (a lower bound, including rows whose day is
    /// unreadable, so the nutrient reducer marks itself incomplete) but certifies the zoned read
    /// only when it was saved on exactly that basis and zone — the taken_on sweep never is.
    /// TWIN: Android OfflineFallbackApi.supplementIntakesCovered.
    func supplementIntakesCovered(_ familyId: String, supplementId: String? = nil, memberId: String? = nil,
        start: String? = nil, end: String? = nil, limit: Int? = nil,
        dayTimezone: String? = nil) async throws -> IntakeHistoryRead {
        let day = LocalDate.now(in: .current)
        let fetchStart = start ?? day.minusDays(366).description
        let fetchEnd = end ?? day.description
        var coverage: IntakeCoverage? = liveIntakeCoverage(fetchStart, fetchEnd, limit: limit, dayTimezone: dayTimezone)
        let rows: [SupplementIntakeOut] = try await fallback(
            familyId, VaultDatasets.SUPPLEMENT_INTAKES,
            filter: { list in
                list.filter {
                    guard (supplementId == nil || $0.supplement_id == supplementId) &&
                        (memberId == nil || $0.member_id == memberId) else { return false }
                    guard let dayTimezone else { return self.inWindow($0.taken_on, start, end) }
                    guard let rowDay = intakeEvidenceDay($0.taken_on, $0.taken_at, dayTimezone) else { return true }
                    return self.inWindow(rowDay, start, end)
                }
            },
            onCached: { stamp, json in
                let saved = savedIntakeCoverage(json, stamp)
                coverage = dayTimezone == nil || saved.certifies(dayTimezone) ? saved : nil
            },
            memberId: memberId
        ) {
            try await super.supplementIntakes(
                familyId, supplementId: supplementId, memberId: memberId, start: fetchStart, end: fetchEnd,
                limit: limit, dayTimezone: dayTimezone
            )
        }
        return IntakeHistoryRead(rows: rows, coverage: coverage)
    }

    override func measurements(
        _ familyId: String,
        memberId: String?,
        metricType: String?,
        customMetric: String?,
        start: String?,
        end: String?,
        limit: Int?,
        offset: Int?,
        maxPoints: Int?,
        tz: String?
    ) async throws -> [MeasurementOut] {
        let window = try measurementRequestBounds(start: start, end: end, tz: tz)
        return try await fallback(
            familyId, VaultDatasets.MEASUREMENTS,
            filter: { list in
                list.filter {
                    (memberId == nil || $0.member_id == memberId) &&
                        (metricType == nil || $0.metric_type == metricType) &&
                        (customMetric == nil || $0.custom_metric == customMetric) &&
                        inMeasurementWindow($0.measured_at, window.start, window.end)
                }
            },
            memberId: memberId
        ) {
            try await super.measurements(
                familyId, memberId: memberId, metricType: metricType, customMetric: customMetric,
                start: window.start, end: window.end, limit: limit, offset: offset, maxPoints: maxPoints, tz: window.tz
            )
        }
    }

    /// The saved measurements are the last 90 days, so a saved answer is a whole index.
    private struct SavedIndex: Decodable, Sendable {
        var index: MeasurementIndexOut
        init(_ index: MeasurementIndexOut) { self.index = index }
        init(from decoder: Decoder) throws {
            index = MeasurementIndexOut(complete: true, readings: try [MeasurementOut](from: decoder))
        }
    }

    /// The index read, or the plain read while the server's limiter is down or on an older server without it. A window too dense for
    /// either is refused (`raw_window_too_large`), and each caller answers that.
    /// TWIN: Android OfflineFallbackApi `measurementIndex` / `liveMeasurementIndex`.
    override func measurementIndex(_ familyId: String, memberId: String) async throws -> MeasurementIndexOut {
        try await fallback(familyId, VaultDatasets.MEASUREMENTS, filter: { saved in
            SavedIndex(MeasurementIndexOut(complete: true, readings: saved.index.readings.filter { $0.member_id == memberId }))
        }, memberId: memberId) {
            do {
                return SavedIndex(try await super.measurementIndex(familyId, memberId: memberId))
            } catch let error as ApiError {
                // The index needs the server's limiter; the plain read does not. TWIN: web `listMeasurementIndex`.
                let limiterDown = error.status == 503 && error.structuredDetail?["code"] as? String == "security_store_unavailable"
                // An older self-hosted server has no index route: 405, because the path reads as a measurement's ID.
                guard limiterDown || error.status == 405 else { throw error }
                let bounds = try measurementRequestBounds()
                // Thinned, so never whole: the series on screen is still read on its own.
                return SavedIndex(MeasurementIndexOut(complete: false, readings: try await super.measurements(
                    familyId, memberId: memberId, maxPoints: 1000, tz: bounds.tz)))
            }
        }.index
    }

    override func events(
        _ familyId: String,
        memberId: String?,
        start: String?,
        end: String?,
        limit: Int?
    ) async throws -> [EventOut] {
        try await fallback(
            familyId, VaultDatasets.EVENTS,
            filter: { list in
                list.filter {
                    (memberId == nil || $0.member_id == memberId) &&
                        self.inWindow($0.scheduled_for, start, end)
                }
            },
            memberId: memberId
        ) { try await super.events(familyId, memberId: memberId, start: start, end: end, limit: limit) }
    }

    override func doses(
        _ familyId: String,
        memberId: String?,
        kind: String?,
        start: String?,
        end: String?,
        limit: Int?
    ) async throws -> [DoseLogOut] {
        try await fallback(
            familyId, VaultDatasets.DOSES,
            filter: { list in
                list.filter {
                    (memberId == nil || $0.member_id == memberId) &&
                        (kind == nil || $0.kind == kind) &&
                        self.inWindow($0.taken_at, start, end)
                }
            },
            memberId: memberId
        ) { try await super.doses(familyId, memberId: memberId, kind: kind, start: start, end: end, limit: limit) }
    }

    override func sleepEntries(
        _ familyId: String,
        memberId: String?,
        start: String?,
        end: String?,
        limit: Int?
    ) async throws -> [SleepEntryOut] {
        try await fallback(
            familyId, VaultDatasets.SLEEP_ENTRIES,
            filter: { list in
                list.filter {
                    (memberId == nil || $0.member_id == memberId) &&
                        self.inWindow($0.night_of, start, end)
                }
            },
            memberId: memberId
        ) { try await super.sleepEntries(familyId, memberId: memberId, start: start, end: end, limit: limit) }
    }

    override func notifications(_ familyId: String) async throws -> [NotificationOut] {
        try await fallback(familyId, VaultDatasets.NOTIFICATIONS) { try await super.notifications(familyId) }
    }

    // The stored diary answers only for days it holds: any other day is "not saved", never empty.
    // A read with an open start or end asks for days no copy holds.
    private func readableFood(_ json: String) throws -> FoodSnapshot {
        guard let copy = foodSnapshot(json) else { throw SavedCopyUnreadableError() }
        return copy
    }


    private func foodCovering(_ json: String, _ start: String?, _ end: String?) throws -> FoodSnapshot? {
        let copy = try readableFood(json)
        guard let start, let end, start >= copy.start, end <= copy.end else { return nil }
        return copy
    }

    override func foodEntries(
        _ familyId: String,
        memberId: String?,
        start: String?,
        end: String?,
        limit: Int,
        cursor: String?
    ) async throws -> HistoryPage<FoodEntryOut> {
        try await fallback(
            familyId, VaultDatasets.FOOD_ENTRIES,
            decode: { json in
                try self.foodCovering(json, start, end).map { copy in
                    HistoryPage(items: copy.rows.filter {
                        (memberId == nil || $0.member_id == memberId) && self.inWindow($0.logged_on, start, end)
                    })
                }
            },
            allowCached: cursor == nil,
            memberId: memberId
        ) { try await super.foodEntries(familyId, memberId: memberId, start: start, end: end, limit: limit, cursor: cursor) }
    }

    /// The whole diary from `start` to `end`, or from the first day the saved copy holds: a day inside
    /// the copy stays readable when the look-back behind it is not. `end` itself must be covered.
    /// `partial` accepts whichever rows there are: a saved copy from an earlier day, or the newest
    /// pages when an older one fails. Everyone else gets the failure.
    /// TWIN: Android OfflineFallbackApi.foodHistory.
    func foodHistory(_ familyId: String, memberId: String, start: String, end: String,
                     partial: Bool = false) async throws -> FoodHistoryRead {
        let asOf = Int64(Date().timeIntervalSince1970 * 1000)
        var savedAt: Int64?
        // The first live page, or the saved copy: `super`, because `foodEntries` would report saved
        // rows as a live answer.
        let first: FoodFirstPage = try await fallback(
            familyId, VaultDatasets.FOOD_ENTRIES,
            decode: { json in
                try (partial ? self.readableFood(json) : self.foodCovering(json, end, end)).map { copy -> FoodFirstPage in
                    func mine(_ rows: [FoodEntryOut]) -> [FoodEntryOut] {
                        rows.filter { $0.member_id == memberId && self.inWindow($0.logged_on, start, end) }
                    }
                    return .saved(FoodHistoryRead(
                        rows: mine(copy.rows),
                        start: max(start, copy.start), asOf: copy.fetched_at,
                        edits: (copy.edits ?? []).map { FoodEdit(at: $0.at, removed: $0.removed, added: mine($0.added)) }))
                }
            },
            onCached: { stamp, _ in savedAt = stamp },
            memberId: memberId
        ) {
            .live(try await super.foodEntries(familyId, memberId: memberId, start: start, end: end,
                                              limit: historyPageLimit, cursor: nil))
        }
        switch first {
        case .saved(var read):
            read.savedAt = savedAt
            return read
        case .live(let page):
            // The later pages, each with its own deadline: a long history on a slow link is not offline.
            let live = try await collectHistoryWindow(idOf: { (row: FoodEntryOut) in row.id }) { cursor in
                guard let cursor else { return page }
                return try await self.foodEntries(familyId, memberId: memberId, start: start, end: end,
                                                  limit: historyPageLimit, cursor: cursor)
            }
            return FoodHistoryRead(rows: try partial ? live.items : live.completeOrThrow(), start: start, asOf: asOf)
        }
    }

    private enum FoodFirstPage: Sendable {
        case saved(FoodHistoryRead)
        case live(HistoryPage<FoodEntryOut>)
    }

    override func deleteFood(_ familyId: String, _ entryId: String) async throws {
        do {
            try await super.deleteFood(familyId, entryId)
        } catch {
            // Already gone: the answer to an earlier delete was lost, or it was deleted elsewhere.
            if OfflinePolicy.isApiRejection(error, statusCodes: [404]) { await removeSavedFood(familyId, entryId) }
            throw error
        }
        await removeSavedFood(familyId, entryId)
    }

    private func removeSavedFood(_ familyId: String, _ entryId: String) async {
        await foodChanged(familyId, FoodEdit(at: Int64(Date().timeIntervalSince1970 * 1000), removed: entryId))
    }

    override func logFoodBatch(_ familyId: String, idempotencyKey: String? = nil, _ body: FoodEntryBatch) async throws -> FoodBatchCreateResult {
        let saved = try await super.logFoodBatch(familyId, idempotencyKey: idempotencyKey, body)
        await batchLogged(familyId, saved)
        return saved
    }

    override func logFoodBatch(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> FoodBatchCreateResult {
        let saved = try await super.logFoodBatch(familyId, idempotencyKey: idempotencyKey, bodyJson: bodyJson)
        await batchLogged(familyId, saved)
        return saved
    }

    private func batchLogged(_ familyId: String, _ answer: FoodBatchCreateResult) async {
        // A replayed answer has no rows: only the next read holds them.
        var edit: FoodEdit?
        if case .created(let rows) = answer { edit = FoodEdit(at: Int64(Date().timeIntervalSince1970 * 1000), added: rows) }
        await foodChanged(familyId, edit)
    }

    /// DossierMD confirmed a food write that is not a capture: the saved copy takes it at once, then
    /// is read again. The write stands whatever happens here.
    private func foodChanged(_ familyId: String, _ edit: FoodEdit?) async {
        if let edit, let scope = vault.activeScope(), scope.family == familyId {
            let write = { self.vault.editFood(scope.user, familyId, edit) }
            if let publication = hubPublication() { publication.publish(write) } else { write() }
            if let removed = edit.removed { try? await vault.queue(scope.user).forgetDeleted(familyId, removed) }
        }
        changed(VaultDatasets.FOOD_ENTRIES)
    }

    override func voiceIntentApplyBatch(_ familyId: String, _ idempotencyKey: String, _ body: VoiceApplyBatch) async throws -> VoiceApplyBatchOut {
        let answer = try await super.voiceIntentApplyBatch(familyId, idempotencyKey, body)
        voiceApplied(answer)
        return answer
    }

    override func voiceIntentApplyBatch(_ familyId: String, _ idempotencyKey: String, bodyJson: String) async throws -> VoiceApplyBatchOut {
        let answer = try await super.voiceIntentApplyBatch(familyId, idempotencyKey, bodyJson: bodyJson)
        voiceApplied(answer)
        return answer
    }

    private func voiceApplied(_ answer: VoiceApplyBatchOut) {
        // A replayed answer does not say what it wrote.
        if answer.idempotent_replay || answer.results.contains(where: { $0.resource == "nutrition" }) {
            changed(VaultDatasets.FOOD_ENTRIES)
        }
    }

    // DIY hubs: only live successes write through, under the scope captured BEFORE the read.
    // Draft previews have no hub_id and never use the vault. TWIN: Android OfflineFallbackApi.
    override func conditionPackCatalog(_ familyId: String) async throws -> ConditionPackCatalog {
        let stamp = vault.scopeStamp()
        let epoch = hubPublication()
        return try await fallback(familyId, VaultDatasets.CONDITION_PACK_CATALOG) {
            let fresh = try await super.conditionPackCatalog(familyId)
            self.rememberSnapshot(stamp, epoch, familyId, VaultDatasets.CONDITION_PACK_CATALOG, fresh)
            return fresh
        }
    }

    override func memberHubs(_ familyId: String, _ memberId: String) async throws -> [HubSummaryOut] {
        let stamp = vault.scopeStamp()
        let epoch = hubPublication()
        return try await fallback(familyId, VaultDatasets.hubList(memberId), memberId: memberId) {
            let answers = PrivateOmitted.shared.answers("hubs")
            let fresh = try await super.memberHubs(familyId, memberId)
            self.rememberSnapshot(stamp, epoch, familyId, VaultDatasets.hubList(memberId), fresh,
                                  omitted: PrivateOmitted.shared.answers("hubs") != answers)
            return fresh
        }
    }

    override func hub(_ familyId: String, _ hubId: String) async throws -> HubOut {
        let stamp = vault.scopeStamp()
        let epoch = hubPublication()
        return try await fallback(familyId, VaultDatasets.hubLayout(hubId)) {
            let answers = PrivateOmitted.shared.answers("hubs")
            let fresh = try await super.hub(familyId, hubId)
            self.rememberSnapshot(stamp, epoch, familyId, VaultDatasets.hubLayout(hubId), fresh,
                                  omitted: PrivateOmitted.shared.answers("hubs") != answers)
            return fresh
        }
    }

    // TWIN: Android OfflineFallbackApi.hubData ↔ web useHubs.useHubData. A denial quarantines
    // every window/source for this reader/family/person, including across process restarts.
    // Fresh responses recover live access even if storage fails; offline access requires
    // both the fresh snapshot and its authorization marker to be persisted successfully.
    private func hubAccess(_ user: String, _ family: String, _ member: String) throws -> HubAccessState? {
        if let state = vault.hubAccessState(user, family, member) { return state }
        let key = VaultDatasets.hubAccess(member)
        guard let stored = vault.read(user, family, key) else {
            if vault.hasActiveSnapshot(key) { throw URLError(.cannotDecodeContentData) }
            return nil
        }
        let state = try JSONDecoder().decode(HubAccessState.self, from: Data(stored.json.utf8))
        vault.setHubAccessState(user, family, member, state)
        return state
    }

    /// What DossierMD said about a person, said again while it can't be reached.
    private func refusal(_ status: Int) -> ApiError {
        .http(status: status, body: #"{"detail":"This person isn't available."}"#, contentType: "application/json")
    }

    private func hubDenial(_ status: Int) -> ApiError {
        .http(status: status, body: #"{"detail":"You don't have access to this."}"#, contentType: "application/json")
    }

    /// A personal target change makes every saved summary of the family stale (its policy).
    private func retireSummaries(_ familyId: String) {
        guard let owner = vault.activeScope(), owner.family == familyId else { return }
        let retire = {
            if let now = self.vault.activeScope(), now.user == owner.user, now.family == familyId {
                MeasurementSummaryVault.invalidate(self.vault, owner.user, familyId)
            }
        }
        if let publication = hubPublication() { publication.publish(retire) } else { retire() }
    }

    override func setMetricRange(_ familyId: String, _ body: MetricRangeUpsert) async throws -> MetricRangeOut {
        let saved = try await super.setMetricRange(familyId, body)
        retireSummaries(familyId)
        return saved
    }

    override func deleteMetricRange(_ familyId: String, _ rangeId: String) async throws {
        try await super.deleteMetricRange(familyId, rangeId)
        retireSummaries(familyId)
    }

    // A confirmed record (a condition sets the condition target) or roster change also retires
    // the family's saved summaries, after the server accepted it and before any refetch.
    // TWIN: Android VaultSync.refreshDataset for RECORDS/MEMBERS (the single-dataset top-up the
    // Android write paths call after these same writes).
    override func createRecord(_ familyId: String, idempotencyKey: String? = nil, _ body: RecordCreate) async throws -> RecordOut {
        let saved = try await super.createRecord(familyId, idempotencyKey: idempotencyKey, body)
        retireSummaries(familyId)
        return saved
    }

    override func createRecord(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> RecordOut {
        let saved = try await super.createRecord(familyId, idempotencyKey: idempotencyKey, bodyJson: bodyJson)
        retireSummaries(familyId)
        return saved
    }

    override func updateRecord(_ familyId: String, _ recordId: String, _ body: RecordCreate) async throws -> RecordOut {
        let saved = try await super.updateRecord(familyId, recordId, body)
        retireSummaries(familyId)
        return saved
    }

    override func deleteRecord(_ familyId: String, _ recordId: String) async throws {
        try await super.deleteRecord(familyId, recordId)
        retireSummaries(familyId)
    }

    override func createMember(_ familyId: String, idempotencyKey: String? = nil, _ body: FamilyMemberCreate) async throws -> MemberDto {
        let saved = try await super.createMember(familyId, idempotencyKey: idempotencyKey, body)
        retireSummaries(familyId)
        return saved
    }

    override func createMember(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> MemberDto {
        let saved = try await super.createMember(familyId, idempotencyKey: idempotencyKey, bodyJson: bodyJson)
        retireSummaries(familyId)
        return saved
    }

    override func updateMemberAbout(_ familyId: String, _ memberId: String, _ body: MemberAboutUpdate) async throws -> MemberDto {
        let saved = try await super.updateMemberAbout(familyId, memberId, body)
        retireSummaries(familyId)
        return saved
    }

    override func updateMemberProfile(_ familyId: String, _ memberId: String, _ body: FamilyMemberCreate,
                                      previousBirthDate: String?) async throws -> MemberDto {
        let saved = try await super.updateMemberProfile(familyId, memberId, body, previousBirthDate: previousBirthDate)
        retireSummaries(familyId)
        return saved
    }

    override func deleteMember(_ familyId: String, _ memberId: String, _ body: MemberDeleteRequest) async throws -> ErasureAcceptedOut? {
        let accepted = try await super.deleteMember(familyId, memberId, body)
        retireSummaries(familyId)
        return accepted
    }

    /// One EXACT summary scope, network-first. A successful answer is written
    /// through as that scope's envelope (an answer without the series proves it absent: an empty
    /// envelope). When DossierMD cannot be reached — or is already known unreachable — the saved
    /// envelope for exactly this scope answers, with the offline banner stamped at its sync time;
    /// none throws `SUMMARY_UNAVAILABLE_OFFLINE`. A typed refusal always surfaces.
    /// TWIN: Android OfflineFallbackApi.measurementSummariesFor.
    func measurementSummaries(for familyId: String, _ scope: SummaryScope) async throws -> [SeriesSummaryOut] {
        let call: @Sendable () async throws -> [SeriesSummaryOut] = {
            try await super.measurementsSummary(familyId, memberId: scope.memberId, metricType: scope.metric,
                customMetric: scope.customMetric, start: scope.window.start, end: scope.window.end, tz: scope.window.tz,
                histBins: scope.histBins, agpSlots: scope.agpSlots)
        }
        let stamp = vault.scopeStamp()
        guard let user = stamp.user, stamp.family == familyId else { return try await call() }
        // Captured BEFORE the request: an invalidation while it is on the wire moves the epoch, and
        // the pre-change answer is then returned but never saved. TWIN: Android measurementSummariesFor.
        let epoch = vault.summaryEpoch(user, familyId)
        func saved(_ failure: Error) async throws -> [SeriesSummaryOut] {
            if tokens.lockedInPlace { throw KnownOfflineError(appLocked: true) }
            if let status = try vault.refusedPeople.of(user, familyId)[scope.memberId] { throw refusal(status) }
            guard vault.scopeStamp() == stamp,
                  let hit = MeasurementSummaryVault.read(vault, user, familyId, scope) else {
                throw MeasurementSummaryOffline()
            }
            await MainActor.run { OfflineState.shared.markOffline(hit.1) }
            ReadObservation.current?.record(failure: readFailure(failure), syncedAt: hit.1)
            return hit.0.summaries ?? []
        }
        if await MainActor.run(body: { OfflineState.shared.shortCircuit }) {
            return try await saved(URLError(.notConnectedToInternet))
        }
        let failure: Error
        do {
            if let fresh = try await OfflinePolicy.withDeadline(attemptDeadline, call) {
                await MainActor.run { _ = OfflineState.shared.markReachable() }
                let envelope = summarySnapshotFor(familyId, scope, selectScopeSummary(fresh, scope).map { [$0] } ?? [])
                // Only a complete current answer for this exact scope (or a proven-empty one) is saved.
                if summarySnapshotMatches(envelope, familyId, scope) {
                    let write = { _ = try? self.vault.withScope(stamp) { MeasurementSummaryVault.save(self.vault, user, familyId, [(scope, envelope)], epoch: epoch) } }
                    if let publication = hubPublication() { publication.publish(write) } else { write() }
                }
                return fresh
            }
            failure = URLError(.timedOut)
        } catch {
            if Task.isCancelled || error is CancellationError || (error as? URLError)?.code == .cancelled {
                throw CancellationError()
            }
            guard OfflinePolicy.isUnreachable(error), !isAppLocked(error) else { throw error }
            failure = error
        }
        try Task.checkCancellation()
        return try await saved(failure)
    }

    override func hubData(_ familyId: String, _ memberId: String, _ body: HubDataRequest) async throws -> HubDataOut {
        try await hubDataRead(familyId, memberId, body).data
    }

    // Carry the read's epoch to mounted consumers without adding local metadata to the API DTO.
    func hubDataRead(_ familyId: String, _ memberId: String, _ body: HubDataRequest) async throws -> (data: HubDataOut, epoch: String?) {
        let stamp = vault.scopeStamp()
        guard let user = stamp.user, stamp.family == familyId else {
            return (try await super.hubData(familyId, memberId, body), nil)
        }
        let dataset = body.egress != true ? body.hub_id.flatMap { id in
            body.window?.preset.map { VaultDatasets.hubData(id, $0) }
        } : nil
        let accessKey = VaultDatasets.hubAccess(memberId)
        let start = try vault.withScope(stamp) { try hubAccess(user, familyId, memberId) }
        let publication = hubPublication()
        var fresh = true
        let resource = "hub-data/\(body.hub_id ?? "")"
        let answers = PrivateOmitted.shared.answers(resource)
        do {
            let result: HubDataOut
            if let dataset {
                result = try await fallback(
                    familyId, dataset,
                    // Asked when the copy is about to be shown. Unlike a refused hub, a refused person is not
                    // remembered here (`RefusedPeople`), so there is no saved copy rather than a refusal.
                    decode: { json in
                        guard try self.vault.refusedPeople.of(user, familyId)[memberId] == nil else { return nil }
                        return try self.offlineDecoder.decode(HubDataOut.self, from: Data(json.utf8))
                    },
                    onCached: { _, _ in fresh = false },
                    allowCached: start == nil || (start?.denied == nil && start?.authorized.contains(dataset) == true)
                ) { try await super.hubData(familyId, memberId, body) }
            } else {
                result = try await super.hubData(familyId, memberId, body)
            }
            try Task.checkCancellation()
            // Publish the snapshot and its authorization under the same scope lock. No delayed
            // write can reintroduce data from an epoch preceding a denial.
            var publishError: Error?
            let publish = {
                do {
                    try self.vault.withScope(stamp) {
                        let current = try self.hubAccess(user, familyId, memberId)
                        guard current?.epoch == start?.epoch else { throw CancellationError() }
                        if !fresh, let denied = current?.denied { throw self.hubDenial(denied) }
                        if fresh {
                            let data = try JSONEncoder().encode(result)
                            var authorized = current
                            if let dataset, data.count <= HUB_DATA_VAULT_MAX_CHARS,
                               VaultSync.writeCopy(self.vault, user, familyId, dataset, String(decoding: data, as: UTF8.self),
                                   omitted: PrivateOmitted.shared.answers(resource) != answers, resource: resource) {
                                authorized?.authorized.insert(dataset)
                            }
                            authorized?.denied = nil
                            if let authorized, var recovered = current {
                                // A cache failure cannot revoke this live response. Keep unsaved
                                // windows quarantined until both writes succeed (Android twin).
                                recovered.denied = nil
                                let state = try JSONEncoder().encode(authorized)
                                let persisted = self.vault.write(user, familyId, accessKey, String(decoding: state, as: UTF8.self))
                                self.vault.setHubAccessState(user, familyId, memberId, persisted ? authorized : recovered)
                            }
                        }
                    }
                } catch { publishError = error }
            }
            // Keep the established scope-switch behavior: stale reads cannot write.
            if vault.scopeStamp() == stamp {
                if let publication { publication.publish(publish) } else { publish() }
                // Validate even when the publication guard retired without running publish.
                try vault.withScope(stamp) {
                    guard try hubAccess(user, familyId, memberId)?.epoch == start?.epoch else { throw CancellationError() }
                }
            }
            if let publishError { throw publishError }
            return (result, start?.epoch)
        } catch {
            if Task.isCancelled || error is CancellationError { throw CancellationError() }
            try vault.withScope(stamp) {
                let current = try hubAccess(user, familyId, memberId)
                guard current?.epoch == start?.epoch else { throw CancellationError() }
                if OfflinePolicy.isApiRejection(error), let api = error as? ApiError {
                    let state = HubAccessState(epoch: UUID().uuidString, denied: api.status, authorized: [])
                    vault.setHubAccessState(user, familyId, memberId, state)
                    let encoded = try JSONEncoder().encode(state)
                    // A full disk must not turn a denial into cache permission or mask the 403.
                    vault.write(user, familyId, accessKey, String(decoding: encoded, as: UTF8.self))
                } else if let denied = current?.denied { throw hubDenial(denied) }
            }
            throw error
        }
    }

    private func rememberSnapshot<T: Encodable>(_ stamp: OfflineVault.ScopeStamp, _ epoch: VaultRefreshGuard?, _ familyId: String, _ dataset: String, _ fresh: T, omitted: Bool = false, maxBytes: Int = Int.max) {
        guard !Task.isCancelled, let user = stamp.user, stamp.family == familyId,
              let data = try? JSONEncoder().encode(fresh), data.count <= maxBytes,
              let json = String(data: data, encoding: .utf8) else { return }
        // Scope generation prevents even a switch away and back from adopting a late response.
        let write = { _ = try? self.vault.withScope(stamp) { VaultSync.writeCopy(self.vault, user, familyId, dataset, json, omitted: omitted) } }
        if let epoch { epoch.publish(write) } else { write() }
    }
}

/// Measurement-only half-open membership. TWIN: Android OfflineFallbackApi.inMeasurementWindow.
func measurementInstant(_ value: String) -> Date? {
    // Parse fractional seconds separately: Foundation formatters may reduce them to milliseconds.
    if let range = value.range(of: "\\.\\d+(?=Z|[+-]\\d{2}:\\d{2}$)", options: .regularExpression) {
        let fraction = Double("0" + String(value[range]))!
        var whole = value
        whole.removeSubrange(range)
        return ISO8601DateFormatter().date(from: whole)?.addingTimeInterval(fraction)
    }
    return ISO8601DateFormatter().date(from: value)
}

func inMeasurementWindow(_ value: String, _ start: String?, _ end: String?) -> Bool {
    guard let at = measurementInstant(value) else { return false }
    if let start { guard let first = measurementInstant(start), at >= first else { return false } }
    if let end { guard let after = measurementInstant(end), at < after else { return false } }
    return true
}
