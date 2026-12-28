import SwiftUI

// Port of android ui/MeasurementsScreen.kt.
//
// Dedicated Measurements screen (mirrors the web MeasurementsPage): pick a person +
// metric, chart the series with its reference band (per-person override → built-in
// default), edit that range inline, and review/delete recent readings. The chart, range
// editor, and series helpers are shared with the person-screen Measurements card.
// (The Kotlin file's `seriesKeyOf` delegates to the already-ported `seriesKey` in
// UI/MeasurementChart.swift — one definition, Kotlin name preserved below.)

/// Stable load-key text for a window selection (the Kotlin load keys fold `windowSel` in
/// directly; `loadTask` ids are strings here).
private func windowKey(_ sel: TimeRangeSel) -> String {
    "\(sel.preset):\(sel.start ?? ""):\(sel.end ?? "")"
}

// --- custom series names (pure; twin: android PersonScreen.kt customMetricNames) -------------

/// Two custom series names the server treats as one (trim, collapse spaces, ignore case), so "keytones" and "Keytones " are one suggestion.
func sameMetricName(_ a: String, _ b: String) -> Bool {
    func norm(_ s: String) -> String {
        s.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ").lowercased()
    }
    return norm(a) == norm(b)
}

/// The person's existing custom series names (metric "other"), one spelling per series, sorted
/// ignoring case — the reading dialog's "Other" suggestions, so a new reading joins its series
/// instead of starting a second spelling. Names now tracked as a first-class metric are left out.
func customMetricNames(_ readings: [MeasurementOut]) -> [String] {
    var out: [String] = []
    for m in readings {
        let name = (m.custom_metric ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if m.metric_type != "other" || name.isEmpty || promotedMetricFor(name) != nil { continue }
        if !out.contains(where: { sameMetricName($0, name) }) { out.append(name) }
    }
    return out.sorted { $0.lowercased() < $1.lowercased() }
}

/// The all-time newest-readings probe, tagged with the person + series it was asked for
/// and whether the SERVER answered: the offline vault ignores `limit` and holds 90 days, so a
/// vault-served row count says nothing about the all-time total.
private struct SeriesProbe {
    let key: String
    let rows: [MeasurementOut]
    let live: Bool
}

/// The bucket fetch plus — when it counted a sparse window — that whole window's RAW readings,
/// decided in the SAME load: a separate load could act on the previous window's count.
private struct RollupLoad {
    let daily: MeasurementDailyResponse
    let promoted: [MeasurementOut]?
}

/// The ACTIVE series' own raw window, read alone because the all-metric index was refused
/// (`needsSeriesRawRead`): its rows, or `refused` when the series itself is too dense to read raw.
/// Tagged with the (member, refresh, window, series) it was asked for. Twin: android
/// MeasurementsRead `seriesRaw`.
private struct SeriesRawLoad {
    let key: String
    let rows: [MeasurementOut]?
    let refused: Bool
}

/// What draws the snapshot tiles of a dense history: its day buckets, or its raw window.
private struct TileLines {
    let task: String
    var days: [MeasurementDailyOut]? = nil
    var raw: [MeasurementOut]? = nil
}

/// The summary load's answer — the active series' true reading count (`summaryCountFor`), tagged
/// with the (member, refresh, window, series) it was asked for, so another window's count never
/// reaches the chart. Twin: android `SummaryCount`.
private struct SummaryCount {
    let key: String
    let n: Int?
    var excluded: Int = 0
    var unavailableReason: String? = nil
}

/// The ACTIVE series' true reading count from a `/measurements/summary` answer: the row
/// for `metric` — and, for a custom series, `custom` — or nil when the window holds none of it (no
/// count rather than 0, so the chart keeps its payload's). Twin: android `summaryCountFor`, web
/// MeasurementsPage `activeSummary`.
func summaryCountFor(_ rows: [SeriesSummaryOut], _ metric: String, _ custom: String?) -> Int? {
    rows.first { $0.metric_type == metric && (custom == nil || $0.custom_metric == custom) }?.n
}

/// The count the Measurements screen hands its chart as the window's TRUE reading count:
/// the summary's `n` only when it answered for the window on screen (`current`), and only for a raw,
/// un-promoted, non-cumulative chart — a bucket is not a reading, a promoted window is every reading
/// (never decimated), and a cumulative chart's points are day totals. Nil keeps the payload count.
/// Twin: android `chartReadingCount`, web MeasurementsPage `readingCount`.
func chartReadingCount(
    _ n: Int?,
    current: Bool,
    grain: Grain,
    promoted: Bool,
    cumulative: Bool
) -> Int? {
    guard let n, current, grain == .raw, !promoted, !cumulative else { return nil }
    return n
}

/// The END of the window the chart's notes may reach: the later of the chart domain's end and
/// the UTC end of the window's last date. A note added here is stamped `<date>T12:00:00Z` — after
/// "now" for a note dated today in most zones — while "now" covers a note another client stamped at a
/// real instant in a UTC-minus evening. Twin: android `notesUntilMs`, web MeasurementsPage `notesUntil`.
func notesUntilMs(_ domainEndMs: Int64, _ winEnd: String) -> Int64 {
    max(domainEndMs, dateEndMillis(winEnd))
}

/// How many of the newest readings the "recent readings" list shows; the rest are one tap away in
/// the Data table. Twin: android `RECENT_ROWS_SHOWN`, web MeasurementsPage (`recent.slice(0, 12)`).
let recentRowsShown = 12

/// The recent-readings toggle, counting the rows it SHOWS: "(50)" over 12 rows promised
/// rows the list didn't hold. Twin: android `recentReadingsLabel`.
func recentReadingsLabel(_ open: Bool, _ total: Int) -> String {
    "\(open ? "Hide" : "Show") recent readings (\(min(total, recentRowsShown)))"
}

/// A recent reading's line under its value: its date AND time in the account's zone and format, so
/// two same-day readings can be told apart (it was the bare UTC date), then its source.
/// Twin: android `recentReadingLine`.
func recentReadingLine(_ m: MeasurementOut) -> String {
    [fmtInstant(measuredMillis(m.measured_at)), sourceLabel(m.source, m.source_label, m.source_app)]
        .filter { !$0.isEmpty }.joined(separator: " · ")
}

/// The documents that some rows were read from: the names that were read, and the ids of those
/// deleted since the readings were loaded.
struct ReadingDocuments {
    var names: [String: String] = [:]
    var gone: Set<String> = []
}

/// Rows of readings with the documents they were read from, each asked for once however many rows
/// share it. Twin: android `rememberReadingDocuments`.
struct ReadingDocumentRows<Content: View>: View {
    let repo: DossierMDRepository
    let session: Session
    let rows: [MeasurementOut]
    @ViewBuilder let content: (ReadingDocuments) -> Content

    @State private var documents: LoadState<ReadingDocuments> = .loading

    var body: some View {
        let fid = session.activeFamilyId
        let ids = Set(rows.compactMap(\.document_id)).sorted()
        // The spacing of the SectionCard around it.
        VStack(alignment: .leading, spacing: 8) { content(documents.value ?? ReadingDocuments()) }
            .loadTask(id: ([fid] + ids).joined(separator: "|"), session: session, flags: ["documents"], into: $documents) {
                var read = ReadingDocuments()
                for id in ids {
                    do {
                        read.names[id] = try await repo.api.document(fid, id).displayName
                    } catch let error as ApiError where error.status == 404 {
                        read.gone.insert(id)
                    } catch {
                        // Only the name is missing; the link still opens the document.
                        try Task.checkCancellation()
                    }
                }
                return read
            }
    }
}

/// Where a reading saved from document review came from, under its source line: "From <document>"
/// opens the document. Without the name (still loading, or the read failed) it says "From a
/// document"; a document deleted since the readings were loaded has no link.
/// Twin: android `ReadingDocumentLink`, web components/ReadingDocument.tsx.
struct ReadingDocumentLink: View {
    let session: Session
    let documents: ReadingDocuments
    let documentId: String
    let onOpen: (String) -> Void

    var body: some View {
        if session.flag("documents"), !documents.gone.contains(documentId) {
            Button {
                onOpen(documentId)
            } label: {
                Text(readingDocumentLabel(documents.names[documentId]))
                    .font(.subheadline)
                    .multilineTextAlignment(.leading)
            }
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
        }
    }
}

func readingDocumentLabel(_ name: String?) -> String {
    name.map { "From \($0)" } ?? "From a document"
}

/// The delete confirmation's body — the same date and time as the row it came from.
/// Twin: android `deleteReadingPrompt`.
func deleteReadingPrompt(_ m: MeasurementOut) -> String {
    "\(m.display()) on \(fmtInstant(measuredMillis(m.measured_at))) will be removed."
}

struct MeasurementsScreen: View {
    let vm: MainViewModel
    let session: Session
    var preselectMemberId: String? = nil
    var preselectMetric: String? = nil
    var onOpenData: () -> Void = {}

    @ObservedObject private var activePerson = ActivePerson.shared
    @ObservedObject private var connection = OfflineState.shared

    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var membersRetry = 0
    @State private var measurements: LoadState<[MeasurementOut]> = .loading
    @State private var ranges: LoadState<[MetricRangeOut]> = .loading
    @State private var annotations: LoadState<[MeasurementAnnotationOut]> = .loading
    // Regimen overlay. Off by default and the fetches are gated on it: /doses and /episodes
    // decrypt their whole window and write an audit row on every GET.
    @State private var showRegimen = false
    @State private var regimenSupps: LoadState<[SupplementOut]> = .loading
    @State private var regimenIntakes: LoadState<[SupplementIntakeOut]> = .loading
    @State private var regimenDoses: LoadState<[DoseLogOut]> = .loading
    @State private var regimenEpisodes: LoadState<[EpisodeOut]> = .loading
    @State private var dailyRollup: LoadState<RollupLoad> = .loading
    // The member-fetch task id whose all-metric index the server refused (422 `raw_window_too_large`
    // — any one dense metric does it). It only switches the picker to the index fallback and reads
    // the active series alone (`seriesRaw`); only THAT read's refusal charts buckets
    // (UI/Rollup.swift `needsSeriesRawRead`). TWIN: android MeasurementsRead ↔ web useMeasurementSeries.
    @State private var indexRefusedTask: String? = nil
    // Set to the task whose index named a dense history without all of its readings. The snapshot
    // tiles then have a read of their own, which the chart and the picker never wait for.
    @State private var sparseIndexTask: String? = nil
    @State private var tileLines: LoadState<TileLines> = .loading
    @State private var seriesRaw: LoadState<SeriesRawLoad> = .loading
    // Per-reading identity/provenance is RAW-only (delete by id, source label, notes), so the
    // recent list has its own small newest-first fetch that works at any window.
    @State private var chosenCustomUnit: String? = nil
    @State private var recentReadings: LoadState<[MeasurementOut]> = .loading
    // The active series' newest readings of ALL time — where its latest reading is (auto-fit, the
    // empty-window jump) and, when short of its limit, its exact total (the sparse nudge).
    @State private var probe: LoadState<SeriesProbe> = .loading
    // The TRUE reading count of a raw (≤14-day) chart's window, from /measurements/summary — the
    // member fetch sends maxPoints 1000, so its payload can be a sample.
    @State private var rawSummary: LoadState<SummaryCount> = .loading
    // The window's complete label summary — the SERVER-RESOLVED band (no local resolution).
    @State private var policyState: LoadState<ScopedSummaryState> = .loading
    // Reading-level analytics (distribution, median/IQR, time-of-day, time-in-range) are RAW-only
    // too — bounded to the last `rawAnalyticsDays` days of the window (glucose: `rawTirDays`)
    // when the chart is bucketed.
    @State private var analyticsRaw: LoadState<[MeasurementOut]> = .loading
    @State private var workouts: LoadState<[WorkoutSessionOut]> = .loading

    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var editRangeOpen = false
    @State private var addOpen = false
    // Focus return for the reading and range sheets: "Log a reading" / "Edit
    // range" are captured before each opens; the sheet's onDismiss finishes after it has gone. A
    // routed quick-add "Measurement" claims the shell's Add launch, so that chain's final close
    // returns to Add.
    @Environment(\.focusHandoff) private var focusHost
    @Environment(\.focusRoute) private var focusRoute
    @StateObject private var logAnchor = FocusAnchor()
    @StateObject private var rangeAnchor = FocusAnchor()
    @StateObject private var readingSheet = FocusPresentation()
    @StateObject private var rangeSheet = FocusPresentation()
    // The reading's save in flight, and the error shown inside the shared form.
    @State private var deleteReading: MeasurementOut? = nil
    @State private var confirmDeleteNote: MeasurementAnnotationOut? = nil
    @State private var showTrend = false
    // The window selector owns the fetched range (server-side windowing) — reset per member
    // (Kotlin `remember(memberId)`).
    @State private var windowSel = TimeRangeSel(preset: "90d")
    // Auto-fit: until the person picks a window themselves this visit — a chip, a
    // custom range, the empty window's "Show …" button — the window follows the ACTIVE series.
    // Deliberately per visit, not per member (twin: android `windowPicked`).
    @State private var windowTouched = false
    // The person + series auto-fit last fitted. Only a series or person change fits again — a
    // reading logged here moves the newest reading, and re-fitting then would snap the window
    // out from under the person.
    @State private var fittedKey = ""
    @State private var selectedMetric: String?
    // Recent-readings disclosure + chart-note editor state — reset per metric
    // (Kotlin `remember(activeKey)`).
    @State private var showRecent = false
    @State private var noteDate = today()
    @State private var noteText = ""
    // A chart note's attempt, per person and series, in the session's CreateSubmitStore (a person
    // switch hides it, returning restores it with the same key).
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private func noteOwner(_ fid: String, _ memberId: String) -> WriteOwner {
        formWriteOwner(vm.repo, fid, memberId, "measurement-annotations")
    }
    /// A held note for [owner]'s [series] (the active metric key) reseeds the editor; nil when none.
    private func reseedNote(_ owner: WriteOwner, _ series: String) -> Bool {
        guard let sent = try? submitStore.peek(owner, row: series)?.snapshot?.decoded(MeasurementAnnotationCreate.self) else { return false }
        noteText = sent.note; noteDate = String(sent.at.prefix(10))
        return true
    }
    @State private var noteQuery = ""
    @State private var noteVisible = 25

    init(
        vm: MainViewModel,
        session: Session,
        preselectMemberId: String? = nil,
        preselectMetric: String? = nil,
        onOpenData: @escaping () -> Void = {},
        onNavigate: @escaping (String) -> Void = { _ in }
    ) {
        self.onNavigate = onNavigate
        self.vm = vm
        self.session = session
        self.preselectMemberId = preselectMemberId
        self.preselectMetric = preselectMetric
        self.onOpenData = onOpenData
        self._selectedMetric = State(initialValue: preselectMetric)
    }

    /// Open the reading sheet from `anchor` (nil: a routed quick add claims the shell's Add launch,
    /// or a launcher that is not registered falls back to the Measurements heading).
    private func openReading(from anchor: FocusAnchor?, mode: MeasurementEntryMode = .single) {
        focusHost?.open(readingSheet, from: anchor?.target, route: focusRoute)
        addMode = mode
        addOpen = true
    }
    /// The same sheet in its day-sheet mode, and the in-app importer route.
    let onNavigate: (String) -> Void
    @State private var addMode: MeasurementEntryMode = .single

    var body: some View {
        let memberList = members.value ?? []
        // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
        let memberId = preselectMemberId ?? activePerson.memberId ?? session.selfMemberId
            ?? memberList.first?.id

        Group {
            if let memberId {
                content(memberId: memberId, memberList: memberList)
            } else {
                ScreenColumn("Measurements") {
                    ListState(state: members, empty: "Add a person first.", onRetry: { membersRetry += 1 }) { (_: [MemberDto]) in
                        CenteredLoader()
                    }
                }
            }
        }
        .loadTask(id: "\(session.activeFamilyId)|\(membersRetry)", into: $members) {
            try await vm.repo.api.members(session.activeFamilyId)
        }
    }

    // MARK: - Loaded body (member resolved)

    @ViewBuilder
    private func content(memberId: String, memberList: [MemberDto]) -> some View {
        if validMeasurementRange(windowSel) {
            resolvedContent(memberId: memberId, memberList: memberList)
        } else {
            ScreenColumn("Measurements") {
                TimeRangeChips(value: windowSel, onChange: { windowSel = $0 })
                MutedText("Choose valid measurement dates.")
            }
        }
    }

    @ViewBuilder
    private func resolvedContent(memberId: String, memberList: [MemberDto]) -> some View {
        let fid = session.activeFamilyId
        let editable = canEdit(session) // read-only viewers get no write affordances
        let memberName = memberList.first { $0.id == memberId }?.display_name ?? ""
        let activeMemberDto = memberList.first { $0.id == memberId }
        let memberSex = activeMemberDto?.sex
        let memberAge = memberAgeYears(activeMemberDto?.birth_date, activeMemberDto?.birth_year,
                                       activeMemberDto?.is_deceased == true, activeMemberDto?.deceased_on)
        // A known child's BMI points to their Growth centiles instead of an adult category.
        let growthOpener: (() -> Void)? = session.flag("growth") ? { onNavigate("growth/\(memberId)") } : nil

        // Window the fetch to the selected range and refetch when it changes — the server now
        // defaults to the last 90 days, so "1Y"/"All" MUST pass an explicit (far-past) start.
        // The chart, sparklines and picker all follow this window. Twin of the web
        // MeasurementsPage onRangeChange wiring.
        // (No tuple destructuring — result-builder bodies only take simple `let`s.)
        let requestedWindow = measurementFetchBounds(windowSel)
        let winStart = requestedWindow.calendarDays == nil ? nil : requestedWindow.startDate
        let winEnd = requestedWindow.endDate
        let bucketWindow = clampMeasurementWindow(requestedWindow, maxDays: bucketMaxDays)
        let measurementKey = "\(requestedWindow.start)|\(requestedWindow.end)|\(requestedWindow.tz)"
        let measurementsTask = ("\(memberId)|\(refresh)|\(measurementKey)|m") + "|\(displayZone().identifier)"
        let indexRefused = indexRefusedTask == measurementsTask
        let spanGrain: Grain = grainForSpan(requestedWindow.calendarDays ?? bucketMaxDays + 1)
        // The coverage fallback's member read: a year at most, decimated like every member read.
        let rawWindow = clampMeasurementWindow(requestedWindow, maxDays: rawEscapeDays)
        let startIso = requestedWindow.start
        let endIso = requestedWindow.end
        let fetchStartIso = rawWindow.start

        let readings = measurements.value ?? []
        let overrides = ranges.value ?? []

        // The metric picker offers every standard metric (so a range is settable before any
        // reading) plus any custom series the person already has.
        let customKeys: [String] = {
            var seen: [String] = []
            for m in readings where m.metric_type == "other" {
                if let custom = m.custom_metric, !custom.isEmpty {
                    let key = "other:\(custom)"
                    if !seen.contains(key) { seen.append(key) }
                }
            }
            return seen
        }()
        let metricKeys = METRIC_LABELS.map { $0.0 } + customKeys
        let latestKey = readings.max { $0.measured_at < $1.measured_at }.map { seriesKey($0) }
        let activeKey: String = {
            if let sel = selectedMetric, metricKeys.contains(sel) { return sel }
            if let latestKey, metricKeys.contains(latestKey) { return latestKey }
            return "weight"
        }()

        let isOther = activeKey.hasPrefix("other:")
        let activeMetric = isOther ? "other" : activeKey
        let activeCustom = isOther ? String(activeKey.dropFirst("other:".count)) : nil
        // The ACTIVE series' own raw window refused: a raw-grain one is read at its bucket grain.
        let seriesRawKey = "\(measurementsTask)|\(activeKey)|series"
        let seriesRawAnswer: SeriesRawLoad? = seriesRaw.value?.key == seriesRawKey ? seriesRaw.value : nil
        let rawRefused = seriesRawAnswer?.refused == true
        let wantGrain: Grain = rawRefused && spanGrain == .raw
            ? grainAfterRawRefusal(requestedWindow.calendarDays ?? bucketMaxDays + 1) : spanGrain
        // UTC-keyed buckets for every whole UTC day/hour, exact edge slices for the partial ones
        // (UI/Rollup.swift bucketPlan): every zone gets the whole window at bucket resolution.
        let plan = bucketPlan(bucketWindow, grain: wantGrain)
        let customUnits=measurementCustomUnits(readings+(dailyRollup.value?.promoted ?? [])+(recentReadings.value ?? []),dailyRollup.value?.daily.days ?? [],activeKey)
        // A known metric is SHOWN in the account's unit (one conversion, `measurementForDisplay`);
        // a custom series on its own selected scale. TWIN: web MeasurementsPage / Android MeasurementsScreen.
        let computationUnit: String? = isOther ? (chosenCustomUnit.flatMap { customUnits.contains($0) ? $0 : nil } ?? customUnits.first ?? "") : accountDisplayUnit(activeMetric, session.me) ?? metricDefinition(activeMetric)?.canonical_unit

        let cumulative = isCumulativeMetric(activeMetric, activeCustom)
        // CHART routing (UI/Rollup.swift): the grain follows the VISIBLE SPAN, so ≤14 days keeps
        // reading-level detail, 15–90 days reads exact hour buckets and a wider window exact day
        // buckets — an all-time view never decrypts raw rows. Cumulative metrics are bucketed
        // too and plot the bucket's exact SUM, so a 5-year steps chart is not a raw decrypt.
        // "All" has no start of its own; the endpoint refuses a span wider than ~10 years, so
        // clamp rather than asking for everything since 1900 (a 422).
        let bucketStart = plan.start
        let bucketEnd = plan.end
        // A promoted fetch keeps a custom range's own end; a preset's stays open, because an end
        // DATE reads as midnight and would drop today's readings.
        let promotedEndIso: String? = endIso
        let seriesDays = (dailyRollup.value?.daily.days ?? []).filter { activeCustom == nil || $0.custom_metric == activeCustom }
        // Canonical buckets converted once into the display unit; a mixed-scale day (an older
        // server's single unitless row) belongs to no scale and sends the window to raw below.
        let buckets = seriesDays
            .filter { activeCustom == nil || (!$0.mixed_units && ($0.unit ?? "") == computationUnit) }
            .compactMap { isOther ? $0 : measurementDailyForDisplay($0, computationUnit ?? "") }
            .sorted { ($0.day, $0.hour ?? -1) < ($1.day, $1.hour ?? -1) }
        let coverage = dailyRollup.value?.daily.coverage
        let mixedUnits = seriesDays.contains { $0.mixed_units }
        // Never draw an aggregate the server says isn't there: a restored/imported/upgraded unit
        // is still building its rollups, and a bucket that mixed units (lb and kg) must not be
        // converted. Either way we fall back to RAW within the bounded member fetch and say so.
        let bucketsUsable = wantGrain != .raw && canRenderBuckets(coverage) && !mixedUnits
        // Promoted: a usable bucketed window holding at most `rawPromoteMaxReadings`
        // readings was re-fetched RAW over the whole window in the same load, so it charts — and
        // is analysed — at reading level, never as "hourly mean · n = 1 hour".
        let promotedRaw: [MeasurementOut]? = bucketsUsable ? dailyRollup.value?.promoted : nil
        // With the index refused, a raw chart (a raw-grain window, or buckets that cannot stand in)
        // reads the series alone; the index fallback is never charted.
        let needsSeriesRaw = needsSeriesRawRead(indexRefused, spanGrain,
                                                bucketsUsable: spanGrain != .raw && (dailyRollup.isLoading || bucketsUsable))
        let seriesRawPending = needsSeriesRaw && seriesRawAnswer == nil && seriesRaw.error == nil
        let chartRows: [MeasurementOut] = indexRefused ? (seriesRawAnswer?.rows ?? []) : readings
        let chartGrain: Grain = bucketsUsable && promotedRaw == nil ? wantGrain : .raw
        let rollupPending = wantGrain != .raw && dailyRollup.isLoading
        let coverageNote: String? = {
            if wantGrain == .raw || dailyRollup.isLoading { return nil }
            if rawRefused && spanGrain == .raw && chartGrain != .raw { return rawRefusedNote(chartGrain) }
            guard let coverage else { return nil } // fetch failed — the raw chart already stands in
            if !canRenderBuckets(coverage) {
                return coverage.rebuilding
                    ? "Rebuilding history — showing individual readings from the last year until " +
                        "the summary is ready."
                    : "History summary isn't ready yet — showing individual readings from the " +
                        "last year."
            }
            if mixedUnits {
                return "This window mixes units, so it isn't summarised — showing individual " +
                    "readings from the last year."
            }
            if coverage.truncated {
                return "The oldest summaries were dropped — this chart doesn't reach the very " +
                    "start of your history."
            }
            return nil
        }()
        let series: [MeasurementOut] = {
            if chartGrain != .raw { return buckets.compactMap { bucketToPoint($0, cumulative: cumulative, within: bucketWindow) } }
            return (promotedRaw ?? chartRows).filter { seriesKey($0) == activeKey && ($0.metric_type != "other" || ($0.unit ?? "") == computationUnit) }
                .compactMap { measurementForDisplay($0,computationUnit) }.sorted { $0.measured_at < $1.measured_at }
        }()
        // TWIN: Android MeasurementsScreen. Recent/local rows are separate from the chart's
        // fetched inputs and cannot establish why a usable bucket response has no points.
        let chartHasExclusions = chartGrain == .raw
            ? (promotedRaw ?? chartRows).contains {
                seriesKey($0) == activeKey && ($0.metric_type != "other" || ($0.unit ?? "") == computationUnit)
                    && measurementForDisplay($0,computationUnit) == nil
            }
            : buckets.contains { $0.excluded_unconvertible > 0 || $0.unavailable_reason != nil }
        // The window the chart's points were actually FETCHED over — never the selected
        // range: a coverage fallback holds only the ≤366-day member fetch while the chips say 1Y.
        // "All" has no start of its own (nil → the first reading); a promoted or bucketed window
        // starts where its buckets did; the raw paths at the member fetch's ≤366-day floor.
        let fetchedWindow = chartGrain != .raw || promotedRaw != nil ? bucketWindow : rawWindow
        let chartDomain = ChartDomain(
            startMs: requestedWindow.calendarDays == nil ? nil : Int64(fetchedWindow.startInstant.timeIntervalSince1970 * 1000),
            endMs: Int64(fetchedWindow.endExclusiveInstant.timeIntervalSince1970 * 1000)
        )
        // A note dated after the newest reading still draws — up to the end of the window
        // fetched, so a future-dated note never stretches the axis.
        let annotationsUntil = notesUntilMs(chartDomain.endMs, winEnd)
        // The TRUE reading count behind a raw-by-design (≤14-day) chart, whose member fetch sends
        // maxPoints 1000 — summarised over exactly that fetch's start/end and series.
        // Never on the coverage fallback (a ≤366-day summary would decrypt the window a second time)
        // and never for a promoted window (never decimated): both have wantGrain != .raw. Offline the
        // summary isn't vaulted, so it fails and the chart keeps its payload count. The answer
        // carries its key, so another window's count never reaches the chart.
        // Twin: android MeasurementsScreen, web MeasurementsPage `readingCount`.
        let summaryKey = "\(memberId)|\(refresh)|\(measurementKey)|\(activeKey)|\(computationUnit ?? "")"
        // Until the member fetch lands, the active series is a placeholder — don't summarise it.
        let readingsReady = measurements.value != nil
        let readingCount = chartReadingCount(
            rawSummary.value?.n,
            current: rawSummary.value?.key == summaryKey,
            grain: chartGrain,
            promoted: promotedRaw != nil,
            cumulative: cumulative
        )
        let chartBands: [ChartBand] = chartGrain == .raw ? []
            : buckets.compactMap { bucketToBand($0, cumulative: cumulative, within: bucketWindow) }
        // The buckets' TRUE extremes (min of mins, max of maxes) — the "daily range" figure,
        // which the mean line's own min/max would understate.
        let bucketExtent: (Double, Double)? = {
            if chartGrain == .raw { return nil }
            guard let lo = buckets.compactMap({ $0.min }).min(),
                  let hi = buckets.compactMap({ $0.max }).max() else { return nil }
            return (lo, hi)
        }()
        // The window's exact mean OF READINGS — a mean of the bucket means would weight a day
        // holding 2 readings the same as a day holding 288.
        let bucketMean: Double? = chartGrain == .raw ? nil : bucketWeightedMean(buckets)
        // Recent readings + analytics are RAW call sites at every window (see UI/Rollup.swift).
        let recent = (recentReadings.value ?? [])
            .filter { seriesKey($0) == activeKey && ($0.metric_type != "other" || ($0.unit ?? "") == computationUnit) }
            .sorted { $0.measured_at < $1.measured_at }
        // Bounded RAW window for the analytics panel — full resolution (no decimation), because a
        // distribution or a time-in-range computed over sampled/aggregated values is a lie.
        // Glucose gets the wider TIR window (its time-in-range integrates between readings).
        let analyticsDays = activeMetric == "blood_glucose" ? rawTirDays : rawAnalyticsDays
        let analyticsWindow = clampMeasurementWindow(requestedWindow, maxDays: analyticsDays)
        let analyticsStart = analyticsWindow.startDate
        let analyticsStartIso = analyticsWindow.start
        // Twin of web `analyticsNarrowed`: the bounded window only needs saying when it covers
        // LESS than the chart (a 30-day window's analytics already cover all of it).
        let analyticsNarrowed = analyticsStart != winStart
        let analyticsOriginals = (promotedRaw ?? analyticsRaw.value ?? [])
            .filter { seriesKey($0) == activeKey && ($0.metric_type != "other" || ($0.unit ?? "") == computationUnit) }
            .sorted { $0.measured_at < $1.measured_at }
        let rawAnalytics = analyticsOriginals.compactMap { measurementForDisplay($0,computationUnit) }
        // The panel gets RAW readings whenever there are any; only a window whose last
        // `analyticsDays` days are empty falls back to the (gated, relabelled) bucket series. A
        // promoted chart is raw, so its analytics cover its WHOLE window, with no note.
        let analyticsPoints = !analyticsOriginals.isEmpty ? rawAnalytics : (chartGrain == .raw ? [] : series)
        let analyticsGrain: Grain = (chartGrain == .raw || !analyticsOriginals.isEmpty) ? .raw : chartGrain
        let analyticsNote: String? = (chartGrain != .raw && analyticsGrain == .raw && analyticsNarrowed)
            ? "Analytics cover the last \(analyticsDays) days of readings — reading-level " +
                "statistics can't be derived from the summarised history the chart above uses."
            : nil
        // The panel's own tier from the same inputs: below two readings the screen
        // drops the panel AND its disclaimer — no stray surroundings. Never tiered when bucketed.
        let panelHidden = analyticsGrain == .raw &&
            analyticsTier(analyticsTierCount(analyzeSeries(analyticsPoints, cumulative), readingCount)) == .hidden
        // The all-time probe, read only once it answered for THIS person + series: its
        // newest row places the series in time; its row count is the exact all-time total only
        // when it came back short of its limit AND from the server.
        let probeKey = "\(memberId)|\(activeKey)|\(requestedWindow.tz)"
        let probed: SeriesProbe? = probe.value?.key == probeKey ? probe.value : nil
        let probeRows = (probed?.rows ?? []).filter { seriesKey($0) == activeKey }
        let newest = probeRows.max { $0.measured_at < $1.measured_at }
        let knownTotal: Int? = probed.flatMap {
            seriesProbeTotal(returned: $0.rows.count, seriesCount: probeRows.count, live: $0.live)
        }
        // Auto-fit: the narrowest window at or above the 90D default holding the
        // newest reading — decided only on a SETTLED page. While the picker's readings load,
        // activeKey falls back to "weight", and fitting that transient series would flip the
        // window back and forth.
        let newestMs = newest.map { measuredMillis($0.measured_at) }
        let fitPreset: String? = (measurements.value == nil || probed == nil) ? nil
            : autoFitPreset(newestMs, floor: "90d")
        // The newest reading PREDATES the chosen window, so the window is provably
        // empty — only then does an empty chart point at it. Never inferred from an empty fetch:
        // a coverage-fallback clamp can empty it while readings sit inside the window.
        let newestOutside = newestMs.map { requestedWindow.calendarDays != nil && $0 < Int64(requestedWindow.startInstant.timeIntervalSince1970 * 1000) } ?? false
        let unit = computationUnit
        let `override` = findRangeOverride(overrides, activeMetric, activeCustom)
        // ONE complete label summary for the exact selected window carries the band
        // (personal → eligible condition → general, resolved on the server). TWIN: web
        // MeasurementsPage `pageScope` ↔ Android MeasurementsScreen `policyScope`.
        let policyScope = summaryScope(memberId, activeMetric, activeCustom, isOther ? computationUnit : nil, requestedWindow)
        let policyKey = summaryScopeKey(fid, policyScope)
        let policy: SummaryState = policyState.value.flatMap { $0.key == policyKey ? $0.state : nil } ?? .unavailable(SUMMARY_UNAVAILABLE)
        let policyRange: ResolvedRangeOut? = { if case .ready(let delivered) = policy { return delivered.resolved_range }; return nil }()
        // What the server SUGGESTS where no range is set (canonical unit, as received); nil otherwise.
        let policySuggestion: ResolvedRangeOut? = { if case .ready(let delivered) = policy { return delivered.suggested_range }; return nil }()
        // Whether a ready summary arrived at all: only without one does the range editor fall back to the built-in band.
        let policyDelivered: Bool = { if case .ready = policy { return true }; return false }()
        let resolved = effectiveRange(policyRange, activeMetric, unit)
        let eff = drawableBand(resolved)
        let personal = resolved?.label == "Personal target"
        let seriesAnnotations = (annotations.value ?? []).filter {
            $0.metric_type == activeMetric &&
                (activeMetric != "other" || ($0.custom_metric ?? "") == (activeCustom ?? ""))
        }
        // Workouts: power the exercise-type breakdown card (last 90 days) and, for heart rate,
        // shade workout periods on the chart. Bounded to the last 90 days — was an unbounded
        // all-time fetch on every open. (HR shading beyond a 90-day window isn't drawn;
        // acceptable for a vitals chart.)
        let workoutStart = LocalDate.now().minusDays(90).description
        let activityRanges: [(Int64, Int64)] = activeMetric != "heart_rate" ? [] :
            (workouts.value ?? []).compactMap { w in
                guard let sIso = w.started_at, let s = isoMillis(sIso),
                      let eIso = w.ended_at, let e = isoMillis(eIso)
                else { return nil }
                return (s, e)
            }
        // PRIVACY: is_self, NOT a family-unit owner check — the latter would show a
        // teenager's "Keep private" medication lane to the unit owner.
        let isSelfMember = (members.value ?? []).first { $0.id == memberId }?.is_self == true
        let regimenLanes: [RegimenLane] = !showRegimen ? [] : buildRegimenLanes(
            RegimenInput(
                supplements: regimenSupps.value ?? [],
                intakes: regimenIntakes.value ?? [],
                doses: regimenDoses.value ?? [],
                episodes: regimenEpisodes.value ?? []
            ),
            RegimenWindow(
                startMs: Int64(fetchedWindow.startInstant.timeIntervalSince1970 * 1000),
                endMs: Int64(fetchedWindow.endExclusiveInstant.timeIntervalSince1970 * 1000) - 1
            ),
            BuildOptions(
                includePrivate: isSelfMember,
                nowMs: Int64(Date().timeIntervalSince1970 * 1000)
            )
        )

        // First-run setup takes over the page for a fresh, editable account with no readings —
        // parity with the web page, which hides the chart section during first-run. Tapping the
        // CTA opens the add dialog (a sheet on the screen).
        let measFirstRun = measurements.value != nil && readings.isEmpty && knownTotal == 0 &&
            onboardingActive(session, "measurements")

        let columnView = AnyView(
        ScreenColumn("Measurements") {
            actionRow(editable: editable)
            if editable {
                // Beside the chart, for an empty or sparse history too. TWIN: Android
                // MeasurementBackEntryLinks ↔ web MeasurementsPage back-entry row.
                MeasurementBackEntryLinks(
                    onEnterSeveral: { openReading(from: nil, mode: .day) },
                    importRoute: fileImportEnabled(session) ? measurementImportPath(memberId: memberId, seriesKey: activeKey) : nil,
                    onNavigate: onNavigate)
            }

            // TWIN: web MeasurementsPage / Android MeasurementsScreen — a failed all-time
            // probe is unreadable history, even when every bounded window is empty.
            // A refused raw window with no usable buckets to stand in: the refusal is the answer
            // (the bounded raw fallback would be refused too) — never an empty chart.
            if let budget = readBudgetRefusal(measurements.error) ?? readBudgetRefusal(dailyRollup.error)
                ?? (rawRefused && chartGrain == .raw && !dailyRollup.isLoading
                    ? readBudgetMessage(422, "raw_window_too_large") : nil) {
                // A window too large to read is an answer, not a failure to retry — the
                // window stays changeable, the copy says what to change.
                TimeRangeChips(value: windowSel) {
                    windowSel = $0
                    windowTouched = true
                }
                MutedText(budget)
            } else if measurements.error != nil || probe.error != nil || (wantGrain != .raw && dailyRollup.error != nil)
                        || (needsSeriesRaw && seriesRaw.error != nil) {
                PollReadError(message: "Could not load measurement history.", checking: false) {
                    retryRead { refresh += 1 }
                }
            } else if measurements.isLoading || seriesRawPending {
                ProgressView()
            } else if measFirstRun {
                PageSetup(
                    session: session,
                    pageKey: "measurements",
                    title: "Track your first measurement",
                    description: "Weight, blood pressure, glucose and more — log a reading to " +
                        "start a trend, with charts and insights like the preview behind this.",
                    primaryLabel: "Track your first measurement",
                    onPrimary: { openReading(from: nil) },
                    onSkip: { vm.markOnboarding("measurements", "skipped") },
                    icon: "waveform.path.ecg",
                    sample: .CHART
                )
            } else {
                if !readings.isEmpty {
                    let onToggleFavorite: ((String, String?, Bool) -> Void)? = !editable ? nil : { mt, cm, fav in
                    actions.setFavorite(vm.repo, fid, MetricRangeFavorite(member_id: memberId, metric_type: mt, custom_metric: cm, favorite: fav)) { refresh += 1 }
                    }
                    let lines = tileLines.value?.task == measurementsTask ? tileLines.value : nil
                    MeasurementSparklines(
                        points: lines?.raw ?? readings,
                        days: sparseIndexTask != measurementsTask || lines?.raw != nil ? nil : lines?.days ?? [],
                        onPick: { selectedMetric = $0 },
                        overrides: overrides,
                        onToggleFavorite: onToggleFavorite,
                        favoriteBusy: actions.busy(ActionWrites.FAVORITE),
                        me: session.me,
                        repo: vm.repo,
                        familyId: fid
                    )
                }

                let excluded = rawSummary.value?.key == summaryKey ? rawSummary.value?.excluded ?? 0 : 0
                let bucketExcluded = buckets.reduce(0) { $0 + $1.excluded_unconvertible }
                if max(excluded, bucketExcluded) > 0 {
                    MutedText("\(max(excluded, bucketExcluded)) excluded from calculations — Unit needs review.")
                }
                if rawSummary.value?.key == summaryKey && rawSummary.value?.unavailableReason != nil {
                    MutedText("Measurement summary unavailable.")
                }
                if rawSummary.error != nil {
                    PollReadError(message: "Could not load measurement statistics.", checking: false) {
                        retryRead { refresh += 1 }
                    }
                }

                if isOther && customUnits.count > 1 {
                    ChipRow(options:customUnits.map { ($0,$0.isEmpty ? "Unitless" : $0) },selected:computationUnit ?? "") { chosenCustomUnit=$0 }
                }
                if let note=measurementExclusionNote(recent) { MutedText(note) }
                if let newest=recent.last, measurementForComputation(newest) == nil { MutedText("Latest reading unavailable — Unit needs review — excluded from calculations") }
                metricCard(
                    editable: editable,
                    metricKeys: metricKeys,
                    activeKey: activeKey,
                    isOther: isOther,
                    activeMetric: activeMetric,
                    activeCustom: activeCustom,
                    unit: unit,
                    eff: eff,
                    personal: personal,
                    targetLabel: resolved?.label,
                    suggestion: policySuggestion,
                    series: series,
                    chartHasExclusions: chartHasExclusions,
                    seriesAnnotations: seriesAnnotations,
                    activityRanges: activityRanges,
                    chartGrain: chartGrain,
                    chartBands: chartBands,
                    coverageNote: coverageNote,
                    rollupPending: rollupPending,
                    recent: recent,
                    regimenLanes: regimenLanes,
                    // Raw points only: a bucket is not a reading.
                    chartDomain: chartGrain == .raw ? chartDomain : nil,
                    // The points the chart HOLDS (a bucket is one point) — the count web's
                    // `sparseChart` and this chart's own trend caption use, so the moving average
                    // is never drawn through 3–4 bucket means while the trend is withheld.
                    sparseWindow: series.count < sparseReadings,
                    newestOutside: newestOutside ? newest : nil,
                    knownTotal: knownTotal,
                    annotationsUntil: annotationsUntil,
                    readingCount: readingCount,
                    measurementWindow: fetchedWindow
                ).onChange(of:customUnits,initial:true) { _,units in
                    if chosenCustomUnit == nil || !units.contains(chosenCustomUnit!) { chosenCustomUnit=units.first }
                }

                // BMI + its body-shape alternatives, derived from latest readings — shown for the
                // body metrics (mirrors the web Measurements page BodyComposition block).
                if ["weight", "height", "bmi", "waist", "hip"].contains(activeMetric) {
                    BodyCompositionCard(readings: readings, sex: memberSex, minor: minorIfRead(activeMemberDto), onOpenGrowth: growthOpener)
                }

                // Per-metric analytics below the chart: glucose gets its richer card, every other
                // metric a bespoke/generic stats panel. Both read the RAW window resolved above —
                // never the chart's buckets, whose means would quietly redefine every statistic.
                if let note=measurementExclusionNote((promotedRaw ?? analyticsRaw.value ?? []).filter { seriesKey($0) == activeKey }) { MutedText(note) }
                if !analyticsOriginals.isEmpty && rawAnalytics.isEmpty { MutedText("Measurement summary unavailable — no eligible readings.") }
                let bucketUnavailable = analyticsGrain != .raw && buckets.contains { $0.unavailable_reason != nil || ($0.count > 0 && bucketToPoint($0, cumulative: cumulative) == nil) }
                if bucketUnavailable { MutedText("Measurement summary unavailable.") }
                if analyticsRaw.error != nil {
                    PollReadError(message: "Could not load measurement statistics.", checking: false) {
                        retryRead { refresh += 1 }
                    }
                } else if !series.isEmpty && rawSummary.error == nil && rawSummary.value?.unavailableReason == nil && !bucketUnavailable {
                    if activeMetric == "blood_glucose" {
                        // Pinned to RAW: time-weighted time-in-range integrates BETWEEN readings.
                        if analyticsGrain == .raw {
                            GlucoseAnalyticsCard(points: (promotedRaw ?? analyticsRaw.value ?? []).filter { seriesKey($0) == activeKey }, unit: accountGlucoseUnit(session.me), windowNote: analyticsNote)
                        } else {
                            MutedText(
                                "Time in range, GMI and CV need individual readings — there are " +
                                    "none in the last \(analyticsDays) days of this window."
                            )
                        }
                    } else if !panelHidden {
                        MetricAnalyticsPanel(
                            series: analyticsPoints,
                            metric: activeMetric,
                            customMetric: activeCustom,
                            unit: unit,
                            low: eff.low,
                            high: eff.high,
                            cumulative: cumulative,
                            sex: (memberSex == "male" || memberSex == "female") ? memberSex : nil,
                            ageYears: memberAge,
                            grain: analyticsGrain,
                            bucketExtent: bucketExtent,
                            bucketMean: bucketMean,
                            windowNote: analyticsNote,
                            // The diastolic band, so BP's range bar and diastolic histogram judge
                            // it too. Declared last on the panel, so passed last here.
                            low2: eff.value2Low,
                            high2: eff.value2High,
                            // The chart's true count: a raw chart's points ARE the panel's
                            // (analyticsPoints = series), so the panel says "4032 readings" beside
                            // the chart's "n = 4032 (showing 1000)", never the payload's 1000.
                            //Nil off a raw chart. Declared after high2.
                            readingCount: readingCount,
                            onOpenGrowth: growthOpener,
                            minor: minorIfRead(activeMemberDto)
                        )
                        MedicalDisclaimer(
                            "Categories and reference ranges (e.g. blood-pressure or BMI " +
                                "classifications) are general guidance, not a diagnosis. Talk to " +
                                "a healthcare professional about any reading."
                        )
                    }
                    let since = LocalDate.now().minusDays(90).description
                    ActivityBreakdownCard(
                        sessions: (workouts.value ?? []).filter { $0.performed_on >= since }
                    )
                }

                notesCard(
                    fid: fid,
                    memberId: memberId,
                    editable: editable,
                    activeMetric: activeMetric,
                    activeCustom: activeCustom,
                    seriesAnnotations: seriesAnnotations
                )
            }
        }
        .actionWriteErrors(actions)
        .consumeQuickAdd("measurement") { openReading(from: nil) }
        )
        let withReads = AnyView(
        columnView
        .loadTask(id: measurementsTask, into: $measurements) {
            // The index read holds every series of its 90 days without a dense one in full; a longer or
            // earlier window still needs the raw read. Incomplete, it only names the series, as a
            // refused one, and the tiles read their own lines below. TWIN: android MeasurementsRead.
            var held: MeasurementIndexOut?
            if indexHolds(requestedWindow) {
                // Too dense even for the index: the window itself may still be read raw below.
                do { held = try await vm.repo.api.measurementIndex(fid, memberId: memberId) }
                catch { guard isRawWindowRefusal(error) else { throw error } }
            }
            if let index = held {
                let inWindow = index.readings.filter { measurementContains($0.measured_at, requestedWindow) }
                try Task.checkCancellation()
                await MainActor.run {
                    if !index.complete { indexRefusedTask = measurementsTask }
                    else if indexRefusedTask == measurementsTask { indexRefusedTask = nil }
                    sparseIndexTask = index.complete ? nil : measurementsTask
                }
                return inWindow
            }
            await MainActor.run { sparseIndexTask = nil }
            do {
                let rows = try await vm.repo.api.measurements(
                    // Every metric of the person, so always decimated: exact counts come from the
                    // summary below or a single-series read capped at rawPromoteMaxReadings.
                    fid, memberId: memberId, start: fetchStartIso, end: endIso, maxPoints: 1000, tz: requestedWindow.tz
                )
                await MainActor.run { if indexRefusedTask == measurementsTask { indexRefusedTask = nil } }
                return rows
            } catch {
                // A window too dense to read raw is an answer, not a failure — the chart
                // is drawn from buckets (the rollup task re-keys on the new grain).
                guard isRawWindowRefusal(error) else { throw error }
                await MainActor.run { indexRefusedTask = measurementsTask }
                // The refused index names no series; the newest 50 of ALL time (a limited read,
                // never refused) do — the picker's index only, never charted. TWIN: android
                // MeasurementsRead ↔ web `listMeasurementIndex` (the same all-time newest-50 read).
                return try await vm.repo.api.measurements(fid, memberId: memberId, limit: 50, tz: requestedWindow.tz)
            }
        }
        // The tiles' lines over a dense history: day buckets, else the raw window. Until they land, or
        // where neither can be read, the tiles keep their latest figures.
        .loadTask(id: "\(measurementsTask)|\(sparseIndexTask == measurementsTask)|t", into: $tileLines) {
            guard sparseIndexTask == measurementsTask else { return TileLines(task: measurementsTask) }
            let utc = TimeZone(secondsFromGMT: 0)!
            if let days = try await vm.repo.tileBuckets(fid, memberId, start: isoDate(requestedWindow.startInstant, in: utc), end: isoDate(Date(), in: utc)) {
                return TileLines(task: measurementsTask, days: days)
            }
            return TileLines(task: measurementsTask, raw: try await vm.repo.api.measurements(
                fid, memberId: memberId, start: fetchStartIso, end: endIso, maxPoints: 1000, tz: requestedWindow.tz))
        }
        // The active series' own raw window, only when the index was refused and a raw chart needs
        // it. Its refusal alone is "too many readings" (UI/Rollup.swift `needsSeriesRawRead`).
        .loadTask(id: "\(seriesRawKey)|\(needsSeriesRaw)", into: $seriesRaw) {
            guard needsSeriesRaw else { return SeriesRawLoad(key: seriesRawKey, rows: nil, refused: false) }
            do {
                let rows = try await vm.repo.api.measurements(
                    fid, memberId: memberId, metricType: activeMetric, customMetric: activeCustom,
                    start: fetchStartIso, end: endIso, maxPoints: 1000, tz: requestedWindow.tz
                ).filter { seriesKey($0) == activeKey }
                return SeriesRawLoad(key: seriesRawKey, rows: rows, refused: false)
            } catch {
                guard isRawWindowRefusal(error) else { throw error }
                return SeriesRawLoad(key: seriesRawKey, rows: nil, refused: true)
            }
        }
        .loadTask(id: "\(memberId)|\(refresh)|r", into: $ranges) {
            try await vm.repo.api.metricRanges(fid, memberId: memberId)
        }
        .loadTask(id: "\(memberId)|\(refresh)|a", into: $annotations) {
            try await vm.repo.api.measurementAnnotations(fid, memberId: memberId)
        }
        .loadTask(id: "\(memberId)|\(refresh)|\(showRegimen)|rs", into: $regimenSupps) {
            showRegimen
                ? try await vm.repo.api.supplements(fid, memberId: memberId, includeInactive: true)
                : []
        }
        .loadTask(
            id: "\(memberId)|\(refresh)|\(showRegimen)|\(measurementKey)|ri",
            into: $regimenIntakes
        ) {
            showRegimen
                ? try await vm.repo.api.supplementIntakes(fid, memberId: memberId)
                : []
        }
        .loadTask(
            id: "\(memberId)|\(refresh)|\(showRegimen)|\(measurementKey)|rd",
            into: $regimenDoses
        ) {
            showRegimen ? try await vm.repo.api.doses(fid, memberId: memberId) : []
        }
        .loadTask(
            id: "\(memberId)|\(refresh)|\(showRegimen)|\(measurementKey)|re",
            into: $regimenEpisodes
        ) {
            // The whole history or a failed read, never a prefix.
            showRegimen ? try await vm.repo.api.episodeHistory(fid, memberId: memberId).completeOrThrow() : []
        }
        // `refresh` is in the key (it wasn't, so buckets never refetched after a log or delete —
        // Android's key has it): a reading logged from the sparse nudge must reach the promoted
        // chart.
        .loadTask(
            id: ("\(memberId)|\(refresh)|\(measurementKey)|\(activeKey)|\(wantGrain.rawValue)|roll") + "|\(displayZone().identifier)",
            into: $dailyRollup
        ) {
            // Raw window: no buckets, and a coverage that reads "not renderable" by construction.
            if wantGrain == .raw {
                return RollupLoad(daily: MeasurementDailyResponse(coverage: RollupCoverage()), promoted: nil)
            }
            async let dailyRead = vm.repo.api.measurementsDaily(
                fid,
                memberId: memberId,
                metricType: activeMetric,
                customMetric: activeCustom,
                grain: wantGrain.rawValue,
                start: bucketStart,
                end: bucketEnd
            )
            // The window's buckets are the /daily answer AND its edge slices: neither alone is the
            // window. Each partial first/last UTC bucket is summarised over exactly its slice.
            // Twin: web useMeasurementSeries, android MeasurementsRead.
            var edgeDays: [MeasurementDailyOut] = []
            let iso = ISO8601DateFormatter()
            for edge in plan.edges {
                let rows = try await vm.repo.api.measurementsSummary(
                    fid, memberId: memberId, metricType: activeMetric, customMetric: activeCustom,
                    start: iso.string(from: Date(timeIntervalSince1970: Double(edge.startMs) / 1000)),
                    end: iso.string(from: Date(timeIntervalSince1970: Double(edge.endMs) / 1000)),
                    tz: requestedWindow.tz
                )
                edgeDays += rows
                    .filter { $0.metric_type == activeMetric && (activeCustom == nil || $0.custom_metric == activeCustom) }
                    .map { edgeBucket($0, edge, grain: wantGrain) }
            }
            var daily = try await dailyRead
            daily.days = windowBuckets(daily.days, bucketWindow, edgeDays)
            // Promotion is decided HERE, from the counts this load just fetched — a
            // separate load could act on the previous window's count and fire a decade-wide raw
            // fetch for a dense series. Only a usable, untruncated count is trusted (what was
            // counted is what is fetched): an incomplete cache's counts aren't reliable, a
            // mixed-unit window already falls back to raw, and a truncated one didn't count the
            // window's oldest readings. Twin: android MeasurementsScreen.
            let counted = daily.days.filter { activeCustom == nil || $0.custom_metric == activeCustom }
            // Never promote a refused window back into raw: raw is exactly what was refused.
            guard !rawRefused, canRenderBuckets(daily.coverage), !daily.coverage.truncated,
                  !counted.contains(where: { $0.mixed_units }), shouldPromoteToRaw(counted)
            else { return RollupLoad(daily: daily, promoted: nil) }
            // From the bucket fetch's own start; the cap equals the promotion threshold, so the
            // payload is never decimated. TWIN: Android MeasurementsRead — 409 is a read
            // failure, never permission to substitute buckets for unreadable history.
            let raw: [MeasurementOut]?
            do {
                raw = try await vm.repo.api.measurements(
                    fid, memberId: memberId, metricType: activeMetric, customMetric: activeCustom,
                    start: bucketWindow.start, end: promotedEndIso, maxPoints: rawPromoteMaxReadings, tz: requestedWindow.tz
                )
            } catch {
                if let api = error as? ApiError, [401, 403, 409, 422].contains(api.status) { throw error }
                raw = nil
            }
            try Task.checkCancellation()
            // A vault-served answer (the network dropped between the two calls) holds 90 days, not
            // this window — keep the live buckets rather than present it as the whole window.
            let live = await MainActor.run { !OfflineState.shared.offline }
            return RollupLoad(daily: daily, promoted: live ? raw : nil)
        }
        // Newest-N raw readings for the recent list (per-reading identity/provenance).
        .loadTask(
            id: ("\(memberId)|\(refresh)|\(measurementKey)|\(activeKey)|recent") + "|\(displayZone().identifier)",
            into: $recentReadings
        ) {
            // `customMetric` narrows `other` to THIS series, so its newest 50 are its own rather
            // than whatever sibling custom series logged most.
            try await vm.repo.api.measurements(
                fid, memberId: memberId, metricType: activeMetric, customMetric: activeCustom,
                start: startIso, end: endIso, limit: 50, tz: requestedWindow.tz
            )
        }
        // The all-time probe: newest `seriesProbeLimit` rows of THIS series and no window
        // — a limit alone lifts the server's 90-day default. Keyed on person + series (+ refresh,
        // so a reading logged from the nudge updates its count), NEVER the window: auto-fit changes
        // the window, and a window-keyed probe would refit itself in a loop.
        .loadTask(id: ("\(probeKey)|\(refresh)|probe") + "|\(displayZone().identifier)", into: $probe) {
            let rows = try await vm.repo.api.measurements(
                fid, memberId: memberId, metricType: activeMetric, customMetric: activeCustom,
                limit: seriesProbeLimit, tz: requestedWindow.tz
            )
            // The offline fallback serves the vault, which ignores `limit` — flag it so its row
            // count is never read as an all-time total.
            let live = await MainActor.run { !OfflineState.shared.offline }
            return SeriesProbe(key: probeKey, rows: rows, live: live)
        }
        .loadTask(id: policyKey + "|policy|\(refresh)", into: $policyState) {
            ScopedSummaryState(key: policyKey, state: await vm.repo.measurementSummaryState(fid, policyScope))
        }
        // The raw window's true count — see `summaryKey`. `readingsReady` is in the id so
        // the summary runs once the member fetch has named the active series.
        .loadTask(id: ("\(summaryKey)|\(readingsReady)|sum") + "|\(displayZone().identifier)", into: $rawSummary) {
            guard wantGrain == .raw, readingsReady else { return SummaryCount(key: summaryKey, n: nil) }
            let rows = try await vm.repo.api.measurementsSummary(
                fid, memberId: memberId, metricType: activeMetric, customMetric: activeCustom,
                start: fetchStartIso, end: endIso, tz: requestedWindow.tz
            )
            let active = rows.first { $0.metric_type == activeMetric && (activeCustom == nil || ($0.custom_metric == activeCustom && ($0.unit ?? "") == computationUnit)) }
            return SummaryCount(key: summaryKey, n: active?.n, excluded: active?.excluded_unconvertible ?? 0, unavailableReason: active?.unavailable_reason)
        }
        // Bounded RAW window for the analytics panel + the glucose card — FULL resolution (no
        // `maxPoints`): a distribution, a median or a time-in-range computed over a decimated
        // series is a lie, and min/max decimation deliberately over-samples the extremes.
        .loadTask(
            id: ("\(memberId)|\(refresh)|\(measurementKey)|\(activeKey)|\(chartGrain.rawValue)|an") + "|\(displayZone().identifier)",
            into: $analyticsRaw
        ) {
            // A raw chart already IS the reading-level series — no second request for it. A refused
            // raw-grain window is never re-asked raw: its analytics window is that window.
            if chartGrain == .raw || (rawRefused && spanGrain == .raw) { return [] }
            return try await vm.repo.api.measurements(
                fid, memberId: memberId, metricType: activeMetric, customMetric: activeCustom,
                start: analyticsStartIso, end: endIso, tz: requestedWindow.tz
            )
        }
        .loadTask(id: "\(memberId)|\(refresh)|w", into: $workouts) {
            try await vm.repo.api.workoutSessionHistory(
                fid, memberId: memberId, start: workoutStart, end: isoDate()
            ).completeOrThrow()
        }
        )
        // Erased in stages: as one expression this page passed the type checker's time limit.
        withReads
        .onChange(of: "\(session.me.id)|\(fid)|\(memberId)") { _, _ in
            // Kotlin remember(memberId): a member switch resets the window + metric selection.
            windowSel = TimeRangeSel(preset: "90d")
            selectedMetric = preselectMetric
        }
        // Auto-fit runs once per person + series — on first load and on every metric
        // or person change — until the person picks a window themselves. Only a real change is
        // written: every fetch keyed on the window would otherwise re-run for nothing.
        .onChange(of: fitPreset ?? "", initial: true) { _, next in
            guard !next.isEmpty, !windowTouched, fittedKey != probeKey else { return }
            fittedKey = probeKey
            if windowSel.preset != next { windowSel = TimeRangeSel(preset: next) }
        }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: vm.repo.tokens).receive(on: DispatchQueue.main)) { _ in
            noteText = ""; noteDate = today()
        }
        // A person switch hides that person's notes (CreateSubmitStore); the shown person's held
        // note for this series reseeds the editor, else it starts afresh.
        .retainsCreateSubmit(owner: noteOwner(fid, memberId), row: activeKey, onShow: { _ in
            if !reseedNote(noteOwner(fid, memberId), activeKey) { noteText = ""; noteDate = today() }
        })
        .onChange(of: activeKey) { _, next in
            // Kotlin remember(activeMetric/activeKey): metric switch resets disclosure + notes; each
            // series keeps its own held note.
            showRecent = false
            if !reseedNote(noteOwner(fid, memberId), next) { noteDate = today(); noteText = "" }
            noteQuery = ""
            noteVisible = 25
        }
        .sheet(isPresented: $editRangeOpen, onDismiss: { focusHost?.dismissed(rangeSheet) }) {
            EditRangeDialog(
                repo: vm.repo,
                familyId: fid,
                memberId: memberId,
                memberName: memberName,
                metric: activeMetric,
                customMetric: activeCustom,
                unit: unit,
                override: `override`,
                suggestion: policySuggestion,
                summaryDelivered: policyDelivered,
                minor: mayBeMinor(activeMemberDto),
                onDismiss: { editRangeOpen = false },
                onSaved: {
                    editRangeOpen = false
                    refresh += 1
                }
            )
            .focusPresented(rangeSheet)
        }
        // The host's onDismiss (after the sheet has gone) is the final close, never Save itself.
        .sheet(isPresented: $addOpen, onDismiss: { focusHost?.dismissed(readingSheet) }) {
            AddMeasurementDialog(
                memberId: memberId,
                onDismiss: { addOpen = false },
                onSave: { _ in },
                defaultMetric: activeMetric,
                // The RAW custom name (never the humanised label), so "+ Log Mood" logs to `mood`.
                // Opened from a custom series' tab this logs into THAT series (the web page's
                // defaultCustom), not a blank "Other" that invites a second spelling.
                defaultCustom: activeCustom ?? "",
                country: session.me.country,
                // The dialog fetches the series' previous reading for its big-jump check.
                repo: vm.repo,
                familyId: fid,
                // "Other" also offers the person's existing custom names (the quick-add reading
                // lands here too).
                customSuggestions: customMetricNames(readings),
                userId: session.me.id,
                onCreated: { addOpen = false },
                // The chart's unit wins over the remembered one (a unitless custom series is "");
                // a kept-open save only refreshes, it never closes the sheet.
                initialMode: addMode,
                initialUnit: computationUnit ?? (isOther ? "" : nil),
                onReadingSaved: {
                    refresh += 1
                    if session.onboarding["measurements"] == nil { vm.markOnboarding("measurements", "done") }
                },
                importRoute: fileImportEnabled(session) ? measurementImportPath(memberId: memberId, seriesKey: activeKey) : nil,
                onImport: { route in addOpen = false; onNavigate(route) },
                memberName: memberName
            )
            .focusPresented(readingSheet)
        }
        .alert(
            "Delete reading?",
            isPresented: Binding(
                get: { deleteReading != nil },
                set: { if !$0 { deleteReading = nil } }
            ),
            presenting: deleteReading
        ) { m in
            Button("Delete", role: .destructive) {
                // A delete never silently changes which series is shown: latch the
                // series on screen — an implicit pick (the newest series) would otherwise
                // re-resolve to whichever series is newest once this reading is gone.
                // Twin: android MeasurementsScreen, web MeasurementsPage `del.onMutate`.
                selectedMetric = activeKey
                actions.run("delete|\(m.id)", "Couldn't delete this reading.", deleting: true) {
                    try await vm.repo.api.deleteMeasurement(fid, m.id)
                } onDone: { refresh += 1 }
            }
            Button("Cancel", role: .cancel) {}
        } message: { m in
            Text(deleteReadingPrompt(m))
        }
        .confirmDialog(
            "Delete chart note?",
            isPresented: Binding(get: { confirmDeleteNote != nil }, set: { if !$0 { confirmDeleteNote = nil } }),
            message: "This removes the note from the chart. This can't be undone.",
            confirmLabel: "Delete"
        ) {
            if let a = confirmDeleteNote {
                actions.run("note|\(a.id)", "Could not delete chart note. Try again.", deleting: true) {
                    try await vm.repo.api.deleteAnnotation(fid, a.id)
                } onDone: { refresh += 1 }
            }
        }
    }

    // MARK: - Pieces

    @ViewBuilder
    private func actionRow(editable: Bool) -> some View {
        HStack(spacing: 8) {
            // Primary action filled (design), secondary outlined.
            if editable {
                Button {
                    openReading(from: logAnchor)
                } label: {
                    Text("Log a reading").frame(maxWidth: .infinity)
                }
                .buttonStyle(.brandProminent)
                .focusReturnTarget(logAnchor)
            }
            Button(action: onOpenData) {
                Text("Data table").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
        }
    }

    @ViewBuilder
    private func metricCard(
        editable: Bool,
        metricKeys: [String],
        activeKey: String,
        isOther: Bool,
        activeMetric: String,
        activeCustom: String?,
        unit: String?,
        eff: DrawableBand,
        personal: Bool,
        targetLabel: String?,
        suggestion: ResolvedRangeOut?,
        series: [MeasurementOut],
        chartHasExclusions: Bool,
        seriesAnnotations: [MeasurementAnnotationOut],
        activityRanges: [(Int64, Int64)],
        chartGrain: Grain,
        chartBands: [ChartBand],
        coverageNote: String?,
        rollupPending: Bool,
        recent: [MeasurementOut],
        regimenLanes: [RegimenLane],
        chartDomain: ChartDomain?,
        sparseWindow: Bool,
        newestOutside: MeasurementOut?,
        knownTotal: Int?,
        annotationsUntil: Int64,
        readingCount: Int?,
        measurementWindow: MeasurementWindow
    ) -> some View {
        // The nudge: while the series' exact all-time total is under five, say so and
        // offer to log the next one. Wholly write-gated — "log another" isn't something a viewer
        // can do — and never from vault data (the probe's total is nil offline).
        let nudge: String? = editable ? sparseNudge(knownTotal) : nil
        SectionCard {
            // Metric picker (scrolls horizontally via ChipRow).
            ChipRow(
                options: metricKeys.map { k in
                    (k, k.hasPrefix("other:") ? String(k.dropFirst("other:".count)) : metricLabel(k))
                },
                selected: activeKey,
                onSelect: { selectedMetric = $0 }
            )
            Spacer().frame(height: 8)

            HStack(alignment: .center) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(isOther ? (activeCustom ?? "Custom") : metricLabel(activeMetric))
                        .font(.headline)
                        .fontWeight(.semibold)
                    let rangeText: String = rangeCaptionText(eff, unit: unit) ?? "No reference range"
                    MutedText(rangeText + (eff.target.map { " · target \(fmtReadingValue($0))" } ?? ""))
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                if editable {
                    Button {
                        focusHost?.open(rangeSheet, from: rangeAnchor.target, route: focusRoute)
                        editRangeOpen = true
                    } label: {
                        // The 44 pt hit frame is inside the label, so the measured frame is real.
                        // "Choose a range" while the server has a suggestion to offer.
                        let action = rangeActionLabel(suggestion, activeMetric, unit)
                        Text(action)
                            .font(.subheadline)
                            .frame(minHeight: 44)
                            .contentShape(Rectangle())
                            .accessibilityLabel(rangeActionAccessibilityLabel(action, isOther ? (activeCustom ?? "Custom") : metricLabel(activeMetric)))
                    }
                    .focusReturnTarget(rangeAnchor)
                }
            }

            // The window selector owns the fetched range (server-side windowing) AND the chart
            // span, so it stays visible even when the current window has no readings (widen to
            // "All" to see older data). The chart's own preset row is hidden (it takes `range`).
            // A pick (chip or custom range) sticks for the visit: auto-fit stops moving the window.
            TimeRangeChips(value: windowSel) {
                windowSel = $0
                windowTouched = true
            }
            // Coverage is never silently papered over: a rebuilding/missing summary, a mixed-unit
            // window, or dropped oldest buckets are all stated here.
            if let coverageNote {
                MutedText(coverageNote)
            }
            Spacer().frame(height: 8)

            if rollupPending {
                CenteredLoader()
            } else if series.isEmpty && chartHasExclusions {
                MutedText("Measurement chart unavailable — retained readings need review.")
            } else if series.isEmpty, let newestOutside {
                // The window is empty but the series isn't: say where its latest reading
                // is and offer the narrowest window holding it — a bare "No readings in this range"
                // over a history that exists reads as lost data. Twin: android MeasurementsScreen.
                let newestMs = measuredMillis(newestOutside.measured_at)
                let jump = autoFitPreset(newestMs, floor: "90d")
                MutedText(
                    "No \(seriesLabel(activeKey)) readings \(windowPhrase(windowSel)) · " +
                        "latest \(newestOutside.display()) on \(fmtDay(newestMs))"
                )
                if jump != windowSel.preset {
                    Button(showWindowLabel(jump)) {
                        windowSel = TimeRangeSel(preset: jump)
                        windowTouched = true
                    }
                    .buttonStyle(.bordered)
                }
                if let nudge {
                    SparseNudge(text: nudge, label: seriesLabel(activeKey)) { openReading(from: nil) }
                }
            } else if series.isEmpty {
                BlurredPreview(
                    title: "No readings in this range",
                    description: "Log a reading — or widen the window above — to start charting. " +
                        "Your trend and insights appear like the preview behind this.",
                    sample: .CHART
                )
                // The total is about the series, not the window.
                if let nudge {
                    SparseNudge(text: nudge, label: seriesLabel(activeKey)) { openReading(from: nil) }
                }
            } else {
                // Under `sparseReadings` readings there is no moving average to show (a 7-day mean
                // of three readings is the readings) — gate the switch AND the line below, or a
                // toggle left on would still draw it with no visible control.
                if !isCumulativeMetric(activeMetric, activeCustom) && !sparseWindow {
                    HStack {
                        MutedText("7-day moving average")
                        Spacer(minLength: 0)
                        Toggle("", isOn: $showTrend)
                            .labelsHidden()
                            .accessibilityLabel("7-day moving average")
                    }
                }
                // A READ affordance — available to a viewer-role co-member too.
                HStack {
                    MutedText("Show medications & supplements")
                    Spacer(minLength: 0)
                    Toggle("", isOn: $showRegimen)
                        .labelsHidden()
                        .accessibilityLabel("Show medications and supplements on the chart")
                }
                MeasurementChart(
                    points: series,
                    range: windowSel,
                    refLow: eff.low,
                    refHigh: eff.high,
                    target: eff.target,
                    refLabel: personal ? "your range" : targetLabel == "Condition-based target" ? "target range" : "typical range",
                    annotationsAt: seriesAnnotations.map { annotationMillis($0.at) },
                    // Declaration order: between annotationsAt and activityRanges.
                    annotationsUntil: annotationsUntil,
                    activityRanges: activityRanges,
                    cumulative: isCumulativeMetric(activeMetric, activeCustom),
                    trendLine: showTrend && !sparseWindow,
                    // A unitless custom metric used to get no Y-axis title at all.
                    yLabel: seriesAxisTitle(activeKey, unit),
                    grain: chartGrain,
                    bands: chartBands,
                    regimenLanes: regimenLanes,
                    domain: chartDomain,
                    // Blood pressure's diastolic band (the person's override, else built-in), then
                    // the true count — declared after `domain`, in this order.
                    ref2Low: eff.value2Low,
                    ref2High: eff.value2High,
                    readingCount: readingCount,
                    measurementWindow: measurementWindow
                )
                if let nudge {
                    SparseNudge(text: nudge, label: seriesLabel(activeKey)) { openReading(from: nil) }
                }
                // Recent readings — collapsed by default (parity with the web Disclosure). Always
                // individual readings (their id, unit, source and note are per-reading), whatever
                // grain the chart above is drawn at.
                // The label counts the rows shown; the rest are a tap away in the Data table.
                Button {
                    showRecent.toggle()
                } label: {
                    Text(recentReadingsLabel(showRecent, recent.count))
                        .font(.subheadline)
                        .frame(maxWidth: .infinity)
                }
                if showRecent {
                    let shown = Array(recent.reversed().prefix(recentRowsShown))
                    ReadingDocumentRows(repo: vm.repo, session: session, rows: shown) { documents in
                        ForEach(shown, id: \.id) { m in
                            RowItem(
                                title: m.display(),
                                subtitle: recentReadingLine(m) + (measurementForComputation(m) == nil ? " · Unit needs review — excluded from calculations" : ""),
                                trailing: {
                                    if editable {
                                        RowDeleteButton(description: "Delete \(m.display()) of \(fmtInstant(measuredMillis(m.measured_at)))") { deleteReading = m }
                                    }
                                }
                            )
                            .below {
                                if let id = m.document_id {
                                    ReadingDocumentLink(session: session, documents: documents, documentId: id) { onNavigate("document/\($0)") }
                                }
                            }
                        }
                    }
                    if recent.count > recentRowsShown {
                        Button(action: onOpenData) {
                            Text("View all readings in the data table")
                                .font(.subheadline)
                                .frame(maxWidth: .infinity)
                        }
                    }
                }
            }
        }
    }

    private func dispatchNote(_ proposal: WriteSnapshot, series: String) {
        var write = submitStore[proposal.owner, row: series]
        guard !OfflineState.shared.offline, formWriteCurrent(proposal, repo: vm.repo), let frozen = write.begin(snapshot: proposal) else { return }
        submitStore[proposal.owner, row: series] = write
        let attempt = write.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                _ = try await vm.repo.api.createAnnotation(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                return .SYNCED
            }
            // A note hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard formWriteCurrent(frozen, repo: vm.repo),
                  submitStore.settle(frozen, row: series, attempt: attempt, result) else { return }
            if result.outcome == .SYNCED { noteText = ""; refresh += 1 }
        }
    }

    /// Timeline notes — markers on the chart above; add/remove here.
    @ViewBuilder
    private func notesCard(
        fid: String,
        memberId: String,
        editable: Bool,
        activeMetric: String,
        activeCustom: String?,
        seriesAnnotations: [MeasurementAnnotationOut]
    ) -> some View {
        let owner = noteOwner(fid, memberId)
        let series = activeMetric == "other" ? "other:\(activeCustom ?? "")" : activeMetric
        let noteSubmit = submitStore[owner, row: series]
        SectionCard("Chart notes") {
            if editable {
                DateField("Date", value: noteDate) { if !$0.isEmpty { noteDate = $0 } }.disabled(noteSubmit.editsLocked)
                Field("Note (e.g. started insulin)", text: $noteText).disabled(noteSubmit.editsLocked)
                Button {
                    let body = MeasurementAnnotationCreate(member_id: memberId, metric_type: activeMetric,
                        custom_metric: activeMetric == "other" ? activeCustom : nil, at: "\(noteDate)T12:00:00Z", note: noteText.trimmingCharacters(in: .whitespacesAndNewlines))
                    do { dispatchNote(try formWriteSnapshot(body, owner: owner, submit: noteSubmit), series: series) }
                    catch { submitStore[owner, row: series].end(formWriteFailureMessage(error, "Could not prepare this note.")) }
                } label: {
                    Text("Add note").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(noteText.trimmingCharacters(in: .whitespaces).isEmpty || noteSubmit.editsLocked || OfflineState.shared.offline)
                FormActionMessage(error: noteSubmit.error, blockedReason: networkFormBlockReason(offline: OfflineState.shared.offline),
                    onRetry: noteSubmit.canRetry ? { if let snapshot = noteSubmit.snapshot { dispatchNote(snapshot, series: series) } } : nil,
                    failureRevision: noteSubmit.failureRevision,
                    onStartNewAfterReview: noteSubmit.phase == .PARKED ? { submitStore[owner, row: series].startNewAfterReview() } : nil)
            }
            if seriesAnnotations.isEmpty {
                MutedText("No notes on this chart yet.")
            } else {
                // Scale: search + incremental reveal so hundreds of notes stay readable/fast.
                if seriesAnnotations.count > 8 {
                    Field(
                        "Search notes",
                        text: Binding(
                            get: { noteQuery },
                            set: { noteQuery = $0; noteVisible = 25 }
                        )
                    )
                }
                let matches = seriesAnnotations
                    .filter {
                        noteQuery.trimmingCharacters(in: .whitespaces).isEmpty ||
                            $0.note.range(of: noteQuery, options: .caseInsensitive) != nil
                    }
                    .sorted { $0.at > $1.at }
                ForEach(Array(matches.prefix(noteVisible)), id: \.id) { a in
                    RowItem(
                        title: a.note,
                        subtitle: fmtDate(a.at),
                        trailing: {
                            if editable {
                                RowDeleteButton(description: "Delete note of \(fmtDate(a.at))") { confirmDeleteNote = a }
                            }
                        }
                    )
                }
                if matches.count > noteVisible {
                    Button {
                        noteVisible += 50
                    } label: {
                        Text("Show more (\(matches.count - noteVisible) hidden)")
                            .font(.subheadline)
                            .frame(maxWidth: .infinity)
                    }
                } else if matches.isEmpty {
                    MutedText("No notes match \"\(noteQuery)\".")
                }
            }
        }
    }
}

/// The sparse nudge under the chart: "1 reading so far · …" + a button that opens the
/// add dialog pre-set to this series. The caller write-gates it. Twin: android `SparseNudge`.
private struct SparseNudge: View {
    let text: String
    let label: String
    let onLog: () -> Void

    var body: some View {
        HStack(alignment: .center, spacing: 8) {
            MutedText(text)
                .frame(maxWidth: .infinity, alignment: .leading)
            Button("+ Log \(label)", action: onLog)
                .buttonStyle(.bordered)
        }
        .padding(.top, 4)
    }
}

// MARK: - Sparklines

/// At-a-glance snapshot tiles: the 5 most recently-updated metric series, each with its
/// latest value + a sparkline. Tapping a tile calls `onPick`. Mirrors the web
/// MeasurementSparklines; shown on the person screen and atop the Measurements screen.
struct MeasurementSparklines: View {
    let points: [MeasurementOut]
    /// The lines of a dense history (`PersonReadings.days`); nil when `points` holds every reading.
    var days: [MeasurementDailyOut]? = nil
    let onPick: (String) -> Void
    var overrides: [MetricRangeOut] = []
    var onToggleFavorite: ((_ metricType: String, _ custom: String?, _ favorite: Bool) -> Void)? = nil
    /// A pin is being sent: the stars wait for its answer.
    var favoriteBusy = false
    /// The signed-in account: tiles show checked values in its display unit (`measurementForAccount`).
    var me: Me? = nil
    /// Each tile's latest label is judged against the delivered server policy covering it.
    var repo: DossierMDRepository? = nil
    var familyId: String? = nil
    @State private var policies: [String: SummaryState] = [:]
    @State private var policiesReadFor: String? = nil

    init(
        points: [MeasurementOut],
        days: [MeasurementDailyOut]? = nil,
        onPick: @escaping (String) -> Void,
        overrides: [MetricRangeOut] = [],
        onToggleFavorite: ((_ metricType: String, _ custom: String?, _ favorite: Bool) -> Void)? = nil,
        favoriteBusy: Bool = false,
        me: Me? = nil,
        repo: DossierMDRepository? = nil,
        familyId: String? = nil
    ) {
        self.points = points
        self.days = days
        self.onPick = onPick
        self.overrides = overrides
        self.onToggleFavorite = onToggleFavorite
        self.favoriteBusy = favoriteBusy
        self.me = me
        self.repo = repo
        self.familyId = familyId
    }

    /// Each series' latest original — what its tile is judged on.
    private var latestOriginals: [MeasurementOut] {
        Dictionary(grouping: points, by: measurementComputationKey).values
            .compactMap { rows in rows.max { measuredMillis($0.measured_at) < measuredMillis($1.measured_at) } }
    }
    private var policyKey: String {
        (familyId ?? "") + "|" + latestOriginals.map { "\($0.id)@\($0.measured_at)" }.sorted().joined(separator: ",")
            // A bucketed day total comes from the policy read, so a changed history must read it again.
            + (days.map { own in "|\(points.count)|\(own.reduce(0) { $0 + $1.n_total })|\(own.reduce(0.0) { $0 + ($1.total ?? 0) })" } ?? "")
    }

    private var allTiles: [SparkTile] {
        // Group by series identity, preserving encounter order (Kotlin groupBy = LinkedHashMap).
        var order: [String] = []
        var groups: [String: [MeasurementOut]] = [:]
        for m in points {
            let key = measurementComputationKey(m)
            if groups[key] == nil { order.append(key) }
            groups[key, default: []].append(m)
        }
        let tiles: [SparkTile] = order.map { key in
            let rows = groups[key]!
            let sorted = rows.compactMap { measurementForAccount($0, me) }.sorted { measuredMillis($0.measured_at) < measuredMillis($1.measured_at) }
            let original = rows.max { measuredMillis($0.measured_at) < measuredMillis($1.measured_at) }!
            let label = prettyMetric(original.metric_type,original.custom_metric) + (original.metric_type == "other" ? " (\(original.unit ?? ""))" : "")
            guard let latest=measurementForAccount(original, me) else {
                return SparkTile(key:key,label:label,headline:"—",vals:[],count:rows.count,latestAt:original.measured_at,statusLabel:"Unit needs review — excluded from calculations",statusTone:"neutral",metricType:original.metric_type,customMetric:original.custom_metric)
            }
            if let own = lineDays(rows, days) {
                return bucketTile(key, label, original, latest, rows.count,
                                  bucketTileLine(own, original, accountDisplayUnit(original.metric_type, me)))
            }
            // Cumulative metrics (steps/distance/calories) chart as DAILY TOTALS — the tile
            // must match, else it shows the last partial reading (~0) vs the chart's total.
            if isCumulativeMetric(latest.metric_type, latest.custom_metric) {
                var dayOrder: [String] = []
                var byDay: [String: Double] = [:]
                let dayOf = { (m: MeasurementOut) in measuredDay(m, in: .current) }
                for m in countedInDayTotal(sorted, dayOf) {
                    let d = dayOf(m)
                    if byDay[d] == nil { dayOrder.append(d) }
                    byDay[d] = (byDay[d] ?? 0.0) + m.value
                }
                let totals = dayOrder.compactMap { byDay[$0] }
                let u = latest.unit.map { " \($0)" } ?? ""
                let (sl, st) = sparkStatus(
                    latest.metric_type, latest.custom_metric, latest.unit,
                    totals.last ?? 0.0, nil, original, policyFor(policies, original)
                )
                return SparkTile(
                    key: key, label: label,
                    headline: "\(fmtReadingValue(totals.last ?? 0.0))\(u)",
                    vals: totals, count: rows.count, latestAt: latest.measured_at,
                    statusLabel: sl, statusTone: st,
                    metricType: latest.metric_type, customMetric: latest.custom_metric
                )
            } else {
                let vals = sorted.map { $0.value }
                let (sl, st) = sparkStatus(
                    latest.metric_type, latest.custom_metric, latest.unit,
                    latest.value, latest.value2, original, policyFor(policies, original)
                )
                return SparkTile(
                    key: key, label: label, headline: latest.display(),
                    vals: vals, count: rows.count, latestAt: latest.measured_at,
                    statusLabel: sl, statusTone: st,
                    metricType: latest.metric_type, customMetric: latest.custom_metric
                )
            }
        }
        return tiles.sorted { $0.latestAt > $1.latestAt }
    }

    /// A dense series' tile: its line from day buckets, its headline from its newest reading. A day
    /// bucket is a UTC day, so a cumulative headline is the account's own day, from the server.
    private func bucketTile(_ key: String, _ label: String, _ original: MeasurementOut, _ latest: MeasurementOut,
                            _ held: Int, _ line: TileLine) -> SparkTile {
        let policy = policyFor(policies, original)
        let cumulative = isCumulativeMetric(latest.metric_type, latest.custom_metric)
        var total: Double? = nil
        if cumulative, case .ready(let summary) = policy { total = summary.daily_totals?.last }
        let (sl, st): (String, String) = cumulative && total == nil ? (policiesReadFor == policyKey ? DAY_TOTAL_UNAVAILABLE : "", "neutral") : sparkStatus(
            latest.metric_type, latest.custom_metric, latest.unit,
            total ?? latest.value, cumulative ? nil : latest.value2, original, policy
        )
        let headline = !cumulative ? latest.display()
            : total.map { fmtReadingValue($0) + (latest.unit.map { " \($0)" } ?? "") } ?? "—"
        return SparkTile(
            key: key, label: label, headline: headline,
            vals: line.values, count: max(line.count, held), latestAt: latest.measured_at,
            statusLabel: sl, statusTone: st,
            metricType: latest.metric_type, customMetric: latest.custom_metric
        )
    }

    var body: some View {
        if !points.isEmpty {
            let allTiles = self.allTiles
            // Favourited series are pinned first (always shown); the rest fill the snapshot by
            // recency.
            let favs = allTiles.filter { isMetricFavorite(overrides, $0.metricType, $0.customMetric) }
            let rest = allTiles.filter { !isMetricFavorite(overrides, $0.metricType, $0.customMetric) }
            let series = Array((favs + rest).prefix(max(5, favs.count)))
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    ForEach(series, id: \.key) { tile in
                        tileView(tile)
                    }
                }
            }
            .task(id: policyKey) {
                let loaded = await loadReadingPolicies(repo, familyId, latestOriginals)
                if !Task.isCancelled { policies = loaded; policiesReadFor = policyKey }
            }
        }
    }

    @ViewBuilder
    private func tileView(_ tile: SparkTile) -> some View {
        let fav = isMetricFavorite(overrides, tile.metricType, tile.customMetric)
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .center) {
                Text(tile.label)
                    .font(.caption)
                    .foregroundStyle(Color.brandMutedFg)
                    .lineLimit(2, reservesSpace: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if let onToggleFavorite {
                    Button {
                        onToggleFavorite(tile.metricType, tile.customMetric, !fav)
                    } label: {
                        Image(systemName: fav ? "star.fill" : "star")
                            .font(.system(size: 13))
                            .foregroundStyle(fav ? composeColor(0xFFF59E0B) : Color.brandMutedFg)
                    }
                    .buttonStyle(.plain)
                    .disabled(favoriteBusy)
                    .accessibilityLabel(
                        fav ? "Unpin \(tile.label) from sparklines"
                            : "Pin \(tile.label) to sparklines"
                    )
                }
            }
            Text(tile.headline)
                .font(.subheadline)
                .fontWeight(.bold)
                .lineLimit(1)
            Spacer().frame(height: 4)
            let vals = Array(tile.vals.suffix(24))
            if vals.count < 2 {
                // A line needs two points: say what there is instead of an empty box.
                // A band status below still shows. Shrinks rather than truncates the date.
                Text(singleReadingTileLine(tile.count, tile.latestAt))
                    .font(.caption2)
                    .foregroundStyle(Color.brandMutedFg)
                    .lineLimit(1)
                    .minimumScaleFactor(0.75)
                    .frame(maxWidth: .infinity, minHeight: 28, alignment: .leading)
            } else {
                Canvas { context, size in
                    let mn = vals.min()!
                    let mx = vals.max()!
                    let rng = (mx - mn) > 0.0 ? (mx - mn) : 1.0
                    // Vertical padding so small variation isn't stretched to full height
                    // (the editorial subtle sparkline, matching web MeasurementSparklines).
                    let pad = size.height * 0.22
                    var path = Path()
                    for (i, v) in vals.enumerated() {
                        let x = CGFloat(i) / CGFloat(vals.count - 1) * size.width
                        let y = pad + (1 - CGFloat((v - mn) / rng)) * (size.height - 2 * pad)
                        if i == 0 { path.move(to: CGPoint(x: x, y: y)) }
                        else { path.addLine(to: CGPoint(x: x, y: y)) }
                    }
                    context.stroke(path, with: .color(Color.brandPrimary.opacity(0.7)), lineWidth: 2)
                }
                .frame(height: 28)
                .frame(maxWidth: .infinity)
                // Decorative — the headline value + status line carry the information.
                .accessibilityHidden(true)
            }
            if !tile.statusLabel.isEmpty {
                Text(tile.statusLabel)
                    .font(.caption2)
                    .foregroundStyle(sparkToneColor(tile.statusTone))
                    .lineLimit(1)
            }
        }
        .padding(10)
        .frame(width: 132, alignment: .leading)
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.brandBorder, lineWidth: 1))
        .contentShape(RoundedRectangle(cornerRadius: 10))
        .onTapGesture { onPick(tile.key.components(separatedBy:"\u{001f}")[0]) }
        .accessibilityAddTraits(.isButton)
    }
}

/// One snapshot tile (headline value + sparkline points), cumulative-aware.
private struct SparkTile {
    let key: String
    let label: String
    let headline: String
    let vals: [Double]
    /// READINGS in the tile's data — not `vals.count`, which is days for a cumulative metric.
    let count: Int
    let latestAt: String
    let statusLabel: String
    let statusTone: String // "good" | "warn" | "neutral"
    let metricType: String
    let customMetric: String?
}

/// The line a sparkline tile shows instead of an empty box when it has fewer than two values (spec
/// 3b/A9): "1 reading · <date>", or "Latest · <date>" when several readings fold into one value (a
/// cumulative day total). The date is the newest reading's SHORT date (`fmtShortDay` — "25 Aug",
/// with the year only when it isn't this year's), on the user's calendar and in their date order.
/// Twin: web MeasurementSparklines, android `singleReadingTileLine`.
func singleReadingTileLine(
    _ count: Int,
    _ latestAt: String,
    nowMs: Int64 = Int64(Date().timeIntervalSince1970 * 1000)
) -> String {
    let day = fmtShortDay(measuredMillis(latestAt), nowMs: nowMs)
    return count == 1 ? "1 reading · \(day)" : "Latest · \(day)"
}

/// The status line under a sparkline / on a row: Below/Within/Above your range + the delivered band.
///
/// A reading is judged on its OWN canonical values (`original`) against the SERVER-RESOLVED policy
/// of a summary covering it (`readingStatus`); a cumulative tile judges its day total (`value`,
/// display unit) against the projected per-day band. Blood pressure reacts to both values and
/// names both bands ("90–120/60–80"). No policy → no status, and no sampled Rising/Falling stand-in.
/// Mirrors web MeasurementSparklines; twin: android `sparkStatus`.
func sparkStatus(
    _ metricType: String,
    _ customMetric: String?,
    _ unit: String?,
    _ value: Double,
    _ value2: Double?,
    _ original: MeasurementOut?,
    _ policy: SummaryState
) -> (String, String) {
    var range: ResolvedRangeOut? = nil
    if case .ready(let summary) = policy { range = summary.resolved_range }
    let resolved = effectiveRange(range, metricType, unit)
    let verdict: String?
    if isCumulativeMetric(metricType, customMetric) {
        verdict = resolved.flatMap { classifyRange(value, nil, $0) }
    } else {
        verdict = original.flatMap { readingStatus($0, policy) }
    }
    guard let verdict else { return ("", "neutral") }
    let band = drawableBand(resolved)
    var bands: String? = nil
    if let lo = band.low, let hi = band.high {
        bands = metricType == "blood_pressure" ? fmtBand(lo, hi, band.value2Low, band.value2High) : fmtBand(lo, hi)
    }
    let word = rangeVerdictText(verdict)
    return (bands.map { "\(word) · \($0)" } ?? word, verdict == "normal" ? "good" : "warn")
}

/// A row's status word: the verdict of `sparkStatus` without its band — "Above your range" /
/// "Within your range" / "Below your range" for every metric, blood pressure included.
/// Twin: android `measurementRowStatus`.
func measurementRowStatus(_ metricType: String, _ status: String) -> String {
    status.components(separatedBy: " ·").first ?? status
}

/// Status-line tone → colour (Compose primary/tertiary/blue mapping, matching Analytics.swift).
private func sparkToneColor(_ tone: String) -> Color {
    switch tone {
    case "good": return Color.brandPrimary
    case "warn", "bad": return toneColor(Tone.OCHRE) // Compose colorScheme.tertiary
    case "neutral": return composeColor(0xFF2563EB) // blue: direction not meaningful for this metric
    default: return Color.brandMutedFg
    }
}

/// A measurement's series identity (mirrors web measurementSeriesKey) — the Kotlin public
/// `seriesKeyOf`, delegating to the shared `seriesKey` (UI/MeasurementChart.swift; one
/// definition). Kept under its Kotlin name because other screens (HubScreen)
/// consume it by this name.
func seriesKeyOf(_ m: MeasurementOut) -> String { seriesKey(m) }

/// Parse an annotation's ISO `at` to epoch ms (for placing its chart marker) — the same
/// instant → date-only fallback chain as the shared `measuredMillis` (0 when unparseable).
private func annotationMillis(_ iso: String) -> Int64 { measuredMillis(iso) }

/// Compose `Color(0xAARRGGBB)` literal parity.
private func composeColor(_ argb: UInt32) -> Color {
    Color(
        .sRGB,
        red: Double((argb >> 16) & 0xFF) / 255.0,
        green: Double((argb >> 8) & 0xFF) / 255.0,
        blue: Double(argb & 0xFF) / 255.0,
        opacity: Double((argb >> 24) & 0xFF) / 255.0
    )
}

// MARK: - Reference-range editor

/// A range-editor field's opening text: the person's override converted into the unit shown (so a
/// band saved in mmol/L edits correctly while viewing mg/dL, and saves back in that unit), else the
/// fallback (`rangeEditorFallback`: the suggestion / built-in band, which is EMPTY once the person has
/// any bound of their own), else blank. Twin: android `rangeFieldPrefill`, web EditRangeDialog `sync`.
func rangeFieldPrefill(
    _ overrideValue: Double?,
    _ overrideUnit: String?,
    _ unit: String?,
    _ builtIn: Double?,
    _ metric: String
) -> String {
    if let v = overrideValue { return metricValueOrNull(metric,v,overrideUnit,unit).map { formatDecimalInput(tidyNumber($0)) } ?? "" }
    return builtIn.map { formatDecimalInput($0) } ?? ""
}

/// The band the editor's fields open on for a component the person has not set. ONLY when the person
/// has NO bound of their own: with any bound, their blank sides stay blank ("Use suggested range" is
/// the explicit way to fill them). Then the delivered SUGGESTION (converted into the shown unit); and
/// the client's built-in default band ONLY when no summary was delivered at all (offline, older
/// server), so the editor is never empty there. A delivered summary with no suggestion (temperature,
/// resting heart rate, INR…) pre-fills nothing. Twin: android `rangeEditorFallback`, web `sync`.
struct RangeFallback: Equatable {
    var low: Double? = nil
    var high: Double? = nil
    var value2Low: Double? = nil
    var value2High: Double? = nil
}

func rangeEditorFallback(
    _ suggestion: ResolvedRangeOut?,
    _ metric: String,
    _ unit: String?,
    summaryDelivered: Bool,
    hasPersonalBounds hasBounds: Bool
) -> RangeFallback {
    if hasBounds { return RangeFallback() }
    if let shown = effectiveRange(suggestion, metric, unit) {
        let band = drawableBand(shown)
        return RangeFallback(low: band.low, high: band.high, value2Low: band.value2Low, value2High: band.value2High)
    }
    if summaryDelivered { return RangeFallback() }
    let def = metricNormalRange(metric, unit)
    let def2 = metricNormalRange2(metric, unit)
    return RangeFallback(low: def?.0, high: def?.1, value2Low: def2?.0, value2High: def2?.1)
}

/// The body "Use suggested range" PUTs: the suggestion's CANONICAL-unit values exactly as received
/// for each component the person has NOT set, every component they HAVE set kept (target included,
/// converted into the suggestion's unit when the row was saved in another). Nil when the suggestion
/// offers nothing or a kept value cannot be converted — never a body that drops a value they set.
/// Twin: android `useSuggestedUpsert`.
func useSuggestedUpsert(
    _ memberId: String,
    _ metric: String,
    _ customMetric: String?,
    _ existing: MetricRangeOut?,
    _ suggestion: ResolvedRangeOut?
) -> MetricRangeUpsert? {
    guard let suggestion else { return nil }
    let offered = drawableBand(suggestion)
    guard offered.low != nil || offered.high != nil || offered.value2Low != nil || offered.value2High != nil else { return nil }
    let unit = suggestion.unit ?? existing?.unit
    var failed = false
    func kept(_ v: Double?) -> Double? {
        guard let v else { return nil }
        guard let from = existing?.unit, let to = unit, from != to else { return v }
        guard let out = metricValueOrNull(metric, v, from, to) else { failed = true; return nil }
        return out
    }
    let body = MetricRangeUpsert(
        member_id: memberId,
        metric_type: metric,
        custom_metric: metric == "other" ? customMetric : nil,
        unit: unit,
        low: kept(existing?.low) ?? offered.low,
        high: kept(existing?.high) ?? offered.high,
        target: kept(existing?.target) ?? offered.target,
        value2_low: kept(existing?.value2_low) ?? offered.value2Low,
        value2_high: kept(existing?.value2_high) ?? offered.value2High
    )
    return failed ? nil : body
}

/// "Remove my range": a favourite keeps its star, so the row is PUT with every bound null (the
/// server leaves `favorite` alone); any other row is DELETEd — nil here. Twin: android
/// `rangeRemovalBody`.
func rangeRemovalBody(
    _ memberId: String,
    _ metric: String,
    _ customMetric: String?,
    _ existing: MetricRangeOut
) -> MetricRangeUpsert? {
    guard existing.favorite else { return nil }
    return MetricRangeUpsert(
        member_id: memberId,
        metric_type: metric,
        custom_metric: metric == "other" ? customMetric : nil,
        unit: existing.unit,
        low: nil,
        high: nil,
        target: nil,
        value2_low: nil,
        value2_high: nil
    )
}

/// The body the range editor PUTs. The PUT REPLACES the stored row, so a paired metric (blood
/// pressure — `metricNormalRange2` non-nil, the mobile form of web's `metricIsPaired`) carries its
/// diastolic band: without it, saving any BP range here wiped a band set on another client
/// (R-RANGE). An unpaired metric sends none; a blank field sends nil. The editor refuses invalid
/// non-blank drafts before constructing this body; `parseNumber` preserves comma decimals.
/// Twin: android `rangeUpsert`, web EditRangeDialog `save`.
func rangeUpsert(
    _ memberId: String,
    _ metric: String,
    _ customMetric: String?,
    _ unit: String?,
    _ low: String,
    _ high: String,
    _ target: String,
    _ v2Low: String,
    _ v2High: String
) -> MetricRangeUpsert {
    let paired = metricNormalRange2(metric, unit) != nil
    return MetricRangeUpsert(
        member_id: memberId,
        metric_type: metric,
        custom_metric: metric == "other" ? customMetric : nil,
        unit: unit,
        low: parseNumber(low),
        high: parseNumber(high),
        target: parseNumber(target),
        value2_low: paired ? parseNumber(v2Low) : nil,
        value2_high: paired ? parseNumber(v2High) : nil
    )
}

/// The one shared editor for a person's reference range on a metric — set/replace a
/// low/high band (+ optional target), accept the server's SUGGESTED range, or remove their own.
/// Used by the Measurements screen and the person-screen Measurements card (one concept, one
/// place). Presented as a `.sheet` (form dialog per PORTING.md). The caller shows it to writers only.
struct EditRangeDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let memberName: String
    let metric: String
    let customMetric: String?
    let unit: String?
    let `override`: MetricRangeOut?
    /// The delivered `suggested_range` (canonical unit, as received); nil offline / from an older server.
    let suggestion: ResolvedRangeOut?
    /// Whether a ready summary was delivered at all. Only without one do blank fields fall back to the
    /// built-in band; a delivered summary with no suggestion pre-fills nothing.
    let summaryDelivered: Bool
    /// `mayBeMinor`: the built-in band is an adult's, so it is neither pre-filled nor named.
    let minor: Bool
    /// Production always asks first. Tests pass false so the Remove button runs `removeMine()` directly
    /// (the same function the alert's confirm action calls), since the alert itself cannot be driven
    /// without private UIKit API.
    let confirmsRemoval: Bool
    let onDismiss: () -> Void
    let onSaved: () -> Void

    @State private var low: String
    @State private var high: String
    @State private var target: String
    // The diastolic band of a paired metric (blood pressure) — shown only when `paired`.
    @State private var v2Low: String
    @State private var v2High: String
    @State private var saving = false
    @State private var saveError: String?
    @State private var confirmRemove = false

    /// A paired metric (blood pressure) has a band per series — the built-in diastolic band is the
    /// mobile "paired" signal (web `metricIsPaired`). Twin: android EditRangeDialog `paired`.
    private var paired: Bool { metricNormalRange2(metric, unit) != nil }

    init(
        repo: DossierMDRepository,
        familyId: String,
        memberId: String,
        memberName: String,
        metric: String,
        customMetric: String?,
        unit: String?,
        `override`: MetricRangeOut?,
        suggestion: ResolvedRangeOut? = nil,
        summaryDelivered: Bool = false,
        minor: Bool = false,
        confirmsRemoval: Bool = true,
        onDismiss: @escaping () -> Void,
        onSaved: @escaping () -> Void
    ) {
        self.repo = repo
        self.familyId = familyId
        self.memberId = memberId
        self.memberName = memberName
        self.metric = metric
        self.customMetric = customMetric
        self.unit = unit
        self.`override` = `override`
        self.suggestion = suggestion
        self.summaryDelivered = summaryDelivered
        self.minor = minor
        self.confirmsRemoval = confirmsRemoval
        self.onDismiss = onDismiss
        self.onSaved = onSaved

        let fallback = rangeEditorFallback(
            suggestion, metric, unit, summaryDelivered: summaryDelivered || minor, hasPersonalBounds: hasPersonalBounds(`override`)
        )
        let oUnit = `override`?.unit
        // Each field opens on the person's own value (in the unit shown), else — only when they have no
        // bound at all — the delivered SUGGESTION (the built-in band only when no summary was
        // delivered); the diastolic pair too, so a band set on another client opens as itself and
        // saves back unchanged.
        self._low = State(initialValue: rangeFieldPrefill(`override`?.low, oUnit, unit, fallback.low, metric))
        self._high = State(initialValue: rangeFieldPrefill(`override`?.high, oUnit, unit, fallback.high, metric))
        self._target = State(initialValue: rangeFieldPrefill(`override`?.target, oUnit, unit, nil, metric))
        self._v2Low = State(initialValue: rangeFieldPrefill(`override`?.value2_low, oUnit, unit, fallback.value2Low, metric))
        self._v2High = State(initialValue: rangeFieldPrefill(`override`?.value2_high, oUnit, unit, fallback.value2High, metric))
    }

    /// The one write path for Save, Use suggested range and Remove my range.
    private func submit(
        failure: String = "Could not save reference range. Your changes are still here. Try again.",
        _ write: @escaping @Sendable () async throws -> Void
    ) {
        guard !saving else { return }
        saving = true
        saveError = nil
        Task {
            defer { saving = false }
            do {
                try await boundedFormWrite(write)
                onSaved()
            } catch {
                // TWIN: Android EditRangeDialog keeps the full draft after any write fails.
                saveError = failure
            }
        }
    }

    private func save() {
        guard !saving, rangeBandError(paired, low, high, v2Low, v2High, target) == nil else { return }
        let request = rangeUpsert(memberId, metric, customMetric, unit, low, high, target, v2Low, v2High)
        let api = repo.api
        let family = familyId
        submit { _ = try await api.setMetricRange(family, request) }
    }

    /// Writes the suggested bounds for the components the person has not set, canonical-unit
    /// values as received; every value they did set stays.
    private func useSuggested() {
        guard let request = useSuggestedUpsert(memberId, metric, customMetric, `override`, suggestion) else { return }
        let api = repo.api
        let family = familyId
        submit { _ = try await api.setMetricRange(family, request) }
    }

    /// Removes the person's own range: a PUT of null bounds when the row is a favourite (the star
    /// survives), else a DELETE.
    private func removeMine() {
        guard let existing = `override` else { return }
        let api = repo.api
        let family = familyId
        if let request = rangeRemovalBody(memberId, metric, customMetric, existing) {
            submit(failure: RangeCopy.REMOVE_FAILED) { _ = try await api.setMetricRange(family, request) }
        } else {
            let id = existing.id
            submit(failure: RangeCopy.REMOVE_FAILED) { try await api.deleteMetricRange(family, id) }
        }
    }

    private func rangeField(_ label: String, text: Binding<String>) -> some View {
        DecimalField(label, text: text, enabled: !saving, error: rangeFieldError(text.wrappedValue), showHint: false) { _, _ in }
    }

    var body: some View {
        let label = metric == "other" ? (customMetric ?? "Custom metric") : metricLabel(metric)
        let u = unit ?? ""
        let unitSuffix = u.isEmpty ? "" : " (\(u))"
        // Invalid drafts must not become cleared bounds in a replacing PUT. Twin: Android/web EditRangeDialog.
        let bandError: String? = rangeBandError(paired, low, high, v2Low, v2High, target)
        let suggestionNote = rangeEditorNoteText(
            suggestion, summaryDelivered: summaryDelivered || minor, hasPersonalBounds: hasPersonalBounds(`override`), metric, unit
        )
        let canUseSuggested = useSuggestedUpsert(memberId, metric, customMetric, `override`, suggestion) != nil
        // A row holding only the favourite star carries no bounds: nothing of theirs to remove.
        let ownsRange = hasPersonalBounds(`override`)

        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        if let saveError {
                            Text(saveError).foregroundStyle(Color.brandDestructive)
                        }
                        if !memberName.isEmpty { MutedText(memberName) }
                        if let suggestionNote { MutedText(suggestionNote) }
                        if canUseSuggested {
                            Button(RangeCopy.USE_SUGGESTED) { useSuggested() }
                                .disabled(saving)
                        }
                        HStack(spacing: 8) {
                            rangeField(
                                (paired ? "Systolic low" : "Low") + unitSuffix,
                                text: $low
                            )
                            rangeField(
                                (paired ? "Systolic high" : "High") + unitSuffix,
                                text: $high
                            )
                        }
                        if paired {
                            HStack(spacing: 8) {
                                rangeField("Diastolic low" + unitSuffix, text: $v2Low)
                                rangeField("Diastolic high" + unitSuffix, text: $v2High)
                            }
                        }
                        DecimalGroupHint()
                        if let bandError, bandError != DECIMAL_HINT {
                            Text(bandError)
                                .font(.footnote)
                                .foregroundStyle(Color.brandDestructive)
                        }
                        rangeField("Target (optional)", text: $target)
                            .padding(.top, 8)
                        MutedText(RangeCopy.FIELD_BLANK_NOTE)
                        if ownsRange {
                            // Last control in the ScrollView; tests reach it through the accessibility tree.
                            Button(RangeCopy.REMOVE_RANGE, role: .destructive) {
                                if confirmsRemoval { confirmRemove = true } else { removeMine() }
                            }
                                .disabled(saving)
                        }
                    }
                    .padding(16)
                    // Announced as it appears (web: role="alert"; Android: a polite live region).
                    .onChange(of: bandError) { _, error in
                        if let error { announce(error) }
                    }
                    .onChange(of: saveError) { _, error in
                        if let error { announce(error) }
                    }
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Reference range · \(label)")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: onDismiss)
                        .disabled(saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(saving ? "Saving…" : "Save") { save() }
                        .fontWeight(.semibold)
                        .disabled(saving || bandError != nil)
                }
            }
        }
        .alert(RangeCopy.REMOVE_CONFIRM_TITLE, isPresented: $confirmRemove) {
            Button(RangeCopy.REMOVE_RANGE, role: .destructive) { removeMine() }
            Button(RangeCopy.KEEP_RANGE, role: .cancel) {}
        } message: {
            Text(RangeCopy.REMOVE_CONFIRM_BODY)
        }
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(saving)
    }
}

/// The day sheet and the file importer (or why it isn't available). Writers only.
/// TWIN: Android ui/MeasurementsScreen.kt `MeasurementBackEntryLinks`.
struct MeasurementBackEntryLinks: View {
    let onEnterSeveral: () -> Void
    let importRoute: String?
    let onNavigate: (String) -> Void
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Button("Enter several readings", action: onEnterSeveral)
                .buttonStyle(.bordered).frame(maxWidth: .infinity, minHeight: 44)
            if let importRoute {
                Button("Import readings from a file") { onNavigate(importRoute) }.frame(minHeight: 44)
            } else {
                MutedText(IMPORT_UNAVAILABLE)
            }
        }
    }
}
