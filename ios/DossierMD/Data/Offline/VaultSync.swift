import Foundation

/// Refreshes the offline vault: re-GETs each dataset in the table
/// for the active family and rewrites its file. Per-dataset failures are swallowed — a failed
/// fetch leaves the previous file untouched, so the snapshot only ever moves forward.
///
/// MUST be fed the RAW client ([DossierMDRepository.rawApi]), never the [OfflineFallbackApi]
/// wrapper — otherwise an offline "fetch" would be served from the vault and re-written as
/// freshly synced, silently re-stamping stale data.
///
/// Port of data/offline/VaultSync.kt.
enum VaultSync {
    /// Windows mirroring the design table: intakes 30d; the rest use the server's default
    /// windows (measurements 90d + LTTB downsample to 1000 points).
    private static let INTAKE_LOOKBACK_DAYS = 30
    private static let MEASUREMENT_MAX_POINTS = 1000
    /// Visible hub layouts vaulted per person — each GET is a server decrypt on every refresh.
    static let HUB_LAYOUT_VAULT_CAP = 20

    /// Each dataset's bound: past it the read is abandoned, its previous file stays and the sweep
    /// moves on, instead of waiting out URLSession's 600 s resource timeout. A `var` only so tests
    /// can shorten it. Twin of Android VaultSync's per-dataset LONG_REQUEST_DEADLINE_MS.
    static var fetchDeadline: TimeInterval = OfflinePolicy.longRequestDeadline

    // TWIN: Android VaultSync.fetchIntakeSnapshot. Keep the request's calendar at fetch start.
    static func fetchIntakeSnapshot(_ api: ApiService, _ fid: String, day: LocalDate = LocalDate.now(in: .current)) async throws -> IntakeSnapshot {
        let start = day.minusDays(INTAKE_LOOKBACK_DAYS).description
        let rows = try await api.supplementIntakes(fid, start: start, end: day.description)
        // Explicitly taken_on: this snapshot never certifies an account-day (zoned) read.
        return IntakeSnapshot(rows: rows, coverage: IntakeCoverage(start: start, end: day.minusDays(1).description,
                                                                   basis: INTAKE_BASIS_TAKEN_ON))
    }

    /// One sweep request shape: all series at the label options, glucose also with its profile.
    /// TWIN: Android VaultSync.SUMMARY_SWEEP_OPTIONS.
    struct SummarySweepOption { let metric: String?; let histBins: Int; let agpSlots: Int }
    static let summarySweepOptions = [
        SummarySweepOption(metric: nil, histBins: SUMMARY_HIST_BINS, agpSlots: 0),
        SummarySweepOption(metric: "blood_glucose", histBins: SUMMARY_HIST_BINS, agpSlots: SUMMARY_AGP_SLOTS),
    ]

    /// The current and previous 14 account days in the account's zone (half-open windows).
    /// TWIN: Android VaultSync.summarySweepWindows.
    static func summarySweepWindows(zone: TimeZone = displayZone()) -> [MeasurementWindow] {
        let today = LocalDate.now(in: zone)
        return [
            measurementFetchBounds(TimeRangeSel(preset: "custom", start: today.minusDays(13).description, end: today.description), zone: zone),
            measurementFetchBounds(TimeRangeSel(preset: "custom", start: today.minusDays(27).description, end: today.minusDays(14).description), zone: zone),
        ]
    }

    // TWIN: Android VaultSync.datasetForQuickLog (projected vaulted kinds).
    static func datasetForQuickLog(_ kind: String) -> String? {
        switch kind {
        case "measurement": return VaultDatasets.MEASUREMENTS
        case "supplement_intake": return VaultDatasets.SUPPLEMENT_INTAKES
        case "sleep": return VaultDatasets.SLEEP_ENTRIES
        case "dose": return VaultDatasets.DOSES
        default: return nil
        }
    }

    /// The whole-vault sweep. Returns how many datasets it wrote: none means nothing was
    /// refreshed, which the repository's throttle must not count as a refresh.
    ///
    /// [publication] is the caller's own guard (the recovery loop's); [epoch] is the repository's
    /// guard for the current sign-in, which every write also goes through, so a wipe that retires it
    /// first waits for a write already sealing. Twin of Android VaultSync.refresh.
    @discardableResult
    static func refresh(api: ApiService, vault: OfflineVault, session: Session, publication: VaultRefreshGuard? = nil, queueOwner: OfflineQueue? = nil, epoch: VaultRefreshGuard? = nil, mePublication: VaultRefreshGuard? = nil) async -> Int {
        let uid = session.me.id
        let fid = session.activeFamilyId
        var written = 0
        func route(_ write: () -> Void) {
            if let queueOwner { _ = vault.publishForQueue(queueOwner, uid, fid, write) }
            else if let publication { publication.publish(write) } else { write() }
        }
        // Point the offline cold-start path at this (user, family) before any fetch.
        func publish(_ write: () -> Void) {
            if let epoch { epoch.publish { route(write) } } else { route(write) }
        }
        guard !Task.isCancelled else { return 0 }
        publish { vault.setActiveScope(uid, fid) }

        func put<T: Encodable>(_ dataset: String, _ fetch: @escaping @Sendable () async throws -> T) async {
            if let queueOwner, !vault.publishForQueue(queueOwner, uid, fid, {}) { return }
            // Encoded inside the bounded work, so only Data crosses the deadline race; an expired
            // read is nil here and leaves the previous file untouched.
            guard !Task.isCancelled, publication?.active != false, epoch?.active != false,
                  let data = try? await OfflinePolicy.withDeadline(fetchDeadline, {
                      try JSONEncoder().encode(try await fetch())
                  }),
                  let json = String(data: data, encoding: .utf8), !Task.isCancelled else { return }
            // A wipe that finished while this fetch was on the wire left no active scope, and
            // `write` re-checks the scope under the vault's lock before it asks for the key: no
            // dataset file, and no fresh Keychain key minted to seal one, for a signed-out account.
            publish {
                let write = { if vault.write(uid, fid, dataset, json) { written += 1 } }
                // TWIN: Android VaultSync.put. Keep all non-ME publications alive during a save.
                if dataset == VaultDatasets.ME, let mePublication { mePublication.publish(write) } else { write() }
            }
            guard vault.activeScope()?.user == uid, vault.activeScope()?.family == fid,
                  vault.read(uid, fid, dataset)?.json == json,
                  let kind = VAULTED_CAPTURE_KINDS.first(where: { datasetForQuickLog($0) == dataset }),
                  !data.isEmpty else { return }
            try? await vault.queue(uid).reconcileSnapshot(kind, fid, json)
        }
        await put(VaultDatasets.ME) { try await api.me() }
        await put(VaultDatasets.FEATURE_FLAGS) { try await api.featureFlags(fid) }
        var roster: [MemberDto] = []
        await put(VaultDatasets.MEMBERS) {
            let people = try await api.members(fid)
            roster = people
            return people
        }
        await put(VaultDatasets.RECORDS) { try await api.records(fid) }
        // Full stack incl. inactive; the fallback re-applies each caller's filters.
        await put(VaultDatasets.SUPPLEMENTS) { try await api.supplements(fid, includeInactive: true) }
        await put(VaultDatasets.SUPPLEMENT_INTAKES) { try await fetchIntakeSnapshot(api, fid) }
        await put(VaultDatasets.MEASUREMENTS) { try await api.measurements(fid, maxPoints: MEASUREMENT_MAX_POINTS) }
        await put(VaultDatasets.EVENTS) { try await api.events(fid) }
        await put(VaultDatasets.DOSES) { try await api.doses(fid) }
        await put(VaultDatasets.SLEEP_ENTRIES) { try await api.sleepEntries(fid) }
        await put(VaultDatasets.NOTIFICATIONS) { try await api.notifications(fid) }
        // Lists/layouts use the sweep's deadline and publication guards; resolver data is visited-only.
        if session.flag("condition_hubs") {
            if session.flag("trigger_finder") {
                await put(VaultDatasets.CONDITION_PACK_CATALOG) { try await api.conditionPackCatalog(fid) }
            }
            for m in roster.filter({ $0.linked_unit_name == nil }) {
                var hubs: [HubSummaryOut] = []
                await put(VaultDatasets.hubList(m.id)) {
                    let list = try await api.memberHubs(fid, m.id)
                    hubs = list
                    return list
                }
                for h in hubs.filter({ !$0.hidden }).prefix(HUB_LAYOUT_VAULT_CAP) {
                    await put(VaultDatasets.hubLayout(h.id)) { try await api.hub(fid, h.id) }
                }
            }
        }
        // Complete summaries for every readable person's current and previous 14
        // account days, so a cold offline Home/metric/person read needs no earlier visit. After a
        // replay drain the old ones are retired first: a queued reading just became a real one.
        if queueOwner != nil { publish { MeasurementSummaryVault.invalidate(vault, uid, fid) } }
        // Captured before any summary request: an invalidation during the sweep (a target write, a
        // measurement acknowledgement, a record/roster write) moves it, and nothing below is saved.
        let summaryEpoch = vault.summaryEpoch(uid, fid)
        let sweepWindows = summarySweepWindows()
        // Envelopes by priority, saved in ONE call lowest priority first, so the cap evicts the
        // lowest first: the current window outranks the previous, the label options (0 slots) the
        // glucose profile, and an earlier roster member a later one. TWIN: Android VaultSync.refresh.
        var ranked: [(rank: Int, envelopes: [(SummaryScope, MeasurementSummarySnapshot)])] = []
        for (memberIndex, m) in roster.filter({ $0.linked_unit_name == nil }).enumerated() {
            for (optionIndex, option) in summarySweepOptions.enumerated() {
                guard !Task.isCancelled, publication?.active != false, epoch?.active != false else { break }
                var answered: [(MeasurementWindow, [SeriesSummaryOut]?)] = []
                for window in sweepWindows {
                    let rows = try? await OfflinePolicy.withDeadline(fetchDeadline, {
                        try await api.measurementsSummary(fid, memberId: m.id, metricType: option.metric,
                            start: window.start, end: window.end, tz: window.tz,
                            histBins: option.histBins, agpSlots: option.agpSlots)
                    })
                    answered.append((window, rows))
                }
                // Only a successful, fully valid same-option response names series (and so proves the
                // other window's absence); a failed or invalid batch saves and proves nothing.
                let valid = answered.compactMap { window, rows -> (MeasurementWindow, [SeriesSummaryOut])? in
                    guard let rows, rows.isEmpty || !summaryEnvelopes(fid, m.id, window, option.histBins, option.agpSlots, rows).isEmpty
                    else { return nil }
                    return (window, rows)
                }
                let seen = Set(valid.flatMap { $0.1.map(\.seriesId) })
                for (window, rows) in valid {
                    let envelopes = summaryEnvelopes(fid, m.id, window, option.histBins, option.agpSlots, rows, absent: seen)
                    guard !envelopes.isEmpty else { continue }
                    // Higher rank = higher priority: window (current 0 beats previous 1), option, member.
                    let windowIndex = sweepWindows.firstIndex(where: { $0.start == window.start }) ?? 0
                    ranked.append((rank: -(windowIndex * 1_000_000 + optionIndex * 10_000 + memberIndex), envelopes: envelopes))
                }
            }
        }
        let ordered = ranked.sorted { $0.rank < $1.rank }.flatMap { $0.envelopes }
        if !ordered.isEmpty {
            publish {
                if vault.activeScope()?.user == uid, vault.activeScope()?.family == fid,
                   MeasurementSummaryVault.save(vault, uid, fid, ordered, epoch: summaryEpoch) {
                    written += 1
                }
            }
        }
        // Revalidate only already-read ids; no explanation prefetch. Bounded like each dataset
        // above; its failure or expiry (a scope change included) never fails the sweep.
        _ = try? await OfflinePolicy.withDeadline(fetchDeadline, {
            try await RecordExplanationAccess(api, vault).revalidate()
        })
        return written
    }
}
