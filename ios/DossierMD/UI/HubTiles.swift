import SwiftUI

// DIY hubs — the canonical tile chrome and the kind → renderer dispatch. ONE frame for
// every tile (title, "Own window" badge, status line, edit menu) and ONE dispatcher; renderers are
// the new charts (UI/HubCharts.swift), the bodies in UI/HubPanels.swift and the existing shared
// views. TWINS: android ui/HubTiles.kt, web components/hubs/HubTileFrame.tsx + HubTile.tsx.

/// Title + badge + status line + (edit mode) Edit / Move up / Move down / Size / Remove. Panels that
/// draw their own titled card (`hubTileOwnsCard`) are not wrapped in a second one.
struct HubTileFrame<Content: View>: View {
    let title: String
    let tile: HubTile
    let message: String?
    let editing: Bool
    let canMoveUp: Bool
    let canMoveDown: Bool
    let onEdit: () -> Void
    let onMoveUp: () -> Void
    let onMoveDown: () -> Void
    let onResize: (String, String) -> Void
    let onRemove: () -> Void
    let content: Content

    init(
        title: String,
        tile: HubTile,
        message: String?,
        editing: Bool,
        canMoveUp: Bool,
        canMoveDown: Bool,
        onEdit: @escaping () -> Void,
        onMoveUp: @escaping () -> Void,
        onMoveDown: @escaping () -> Void,
        onResize: @escaping (String, String) -> Void,
        onRemove: @escaping () -> Void,
        @ViewBuilder content: () -> Content
    ) {
        self.title = title
        self.tile = tile
        self.message = message
        self.editing = editing
        self.canMoveUp = canMoveUp
        self.canMoveDown = canMoveDown
        self.onEdit = onEdit
        self.onMoveUp = onMoveUp
        self.onMoveDown = onMoveDown
        self.onResize = onResize
        self.onRemove = onRemove
        self.content = content()
    }

    var body: some View {
        if hubTileOwnsCard(tile.kind) && message == nil {
            VStack(alignment: .leading, spacing: 4) {
                if !(tile.title ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { SectionLabel(title) }
                if editing || tile.window != nil {
                    HStack { Spacer(minLength: 0); actions }
                }
                content
            }
            .frame(maxWidth: .infinity, minHeight: tile.height == "tall" ? 240 : 0, alignment: .topLeading)
        } else {
            SectionCard(title, action: { actions }) {
                VStack(alignment: .leading, spacing: 8) {
                    if let message { MutedText(message) } else { content }
                }
                .frame(maxWidth: .infinity, minHeight: tile.height == "tall" ? 240 : 0, alignment: .topLeading)
            }
        }
    }

    @ViewBuilder private var actions: some View {
        HStack(spacing: 4) {
            if tile.window != nil {
                Text(HubCopy.OWN_WINDOW)
                    .font(.caption2)
                    .foregroundStyle(Color.brandPrimary)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 2)
                    .background(Capsule().fill(Color.brandPrimary.opacity(0.10)))
            }
            if editing {
                let width = tile.width ?? "half"
                let height = tile.height ?? "short"
                Menu {
                    Button(HubCopy.EDIT_TILE, action: onEdit)
                    Button(HubCopy.MOVE_UP, action: onMoveUp).disabled(!canMoveUp)
                    Button(HubCopy.MOVE_DOWN, action: onMoveDown).disabled(!canMoveDown)
                    // Width and height are chosen separately; the other dimension is kept. The
                    // current choice carries a check.
                    Menu(HubCopy.SIZE) {
                        ForEach(HUB_WIDTH_OPTIONS, id: \.0) { w, label in
                            Button { onResize(w, height) } label: {
                                if w == width { Label(label, systemImage: "checkmark") } else { Text(label) }
                            }
                        }
                        Divider()
                        ForEach(HUB_HEIGHT_OPTIONS, id: \.0) { h, label in
                            Button { onResize(width, h) } label: {
                                if h == height { Label(label, systemImage: "checkmark") } else { Text(label) }
                            }
                        }
                    }
                    Button(HubCopy.REMOVE_TILE, role: .destructive, action: onRemove)
                } label: {
                    Image(systemName: "ellipsis.circle")
                }
                .accessibilityLabel("Tile options: \(title)")
            }
        }
    }
}

/// Render `value` when present; a spinner while the hub-data read is still running; the
/// unavailable copy when the result came back without the field (never an empty tile).
private struct Loaded<T, Content: View>: View {
    let result: TileResult?
    let value: T?
    let content: (T) -> Content

    init(_ result: TileResult?, _ value: T?, @ViewBuilder content: @escaping (T) -> Content) {
        self.result = result
        self.value = value
        self.content = content
    }

    var body: some View {
        if let value {
            content(value)
        } else if result == nil {
            ProgressView().controlSize(.small)
        } else {
            MutedText(tileStatusMessage("unavailable", nil, nil) ?? "")
        }
    }
}

/// The `HubTile` dispatcher (`HubTileView` on every client): kind → renderer.
struct HubTileView: View {
    let tile: HubTile
    let result: TileResult?
    let title: String
    let ctx: HubTileContext

    var body: some View {
        let description = result.map { tileDescription(tile.kind, title, $0, tile.ref) } ?? title
        switch tile.kind {
        case "stat":
            Loaded(result, result?.stat) { stat in
                VStack(alignment: .leading, spacing: 8) {
                    StatTile(stat: stat, description: description, seriesRef: tile.ref)
                    // A nutrition stat is recorded food only; its mean is never a daily verdict.
                    if tile.ref?.domain == "nutrition" {
                        FoodNutrientReference(identity: "\(ctx.memberId):\(tile.id)", meta: stat.nutrient_interpretation)
                    }
                }
            }
        case "chart":
            Loaded(result, result?.series) { SeriesChartTile(data: $0, window: result!.window, memberId: ctx.memberId, description: description, tz: ctx.tz ?? "UTC", annotations: tile.annotations != false, regimenContext: tile.regimen == true ? ctx : nil) }
        case "overlay":
            Loaded(result, result?.series) { data in
                VStack(alignment: .leading, spacing: 8) {
                    OverlayChart(data: data, window: result!.window, description: description, tz: ctx.tz ?? "UTC")
                    ForEach(data.series.filter { $0.ref.domain == "nutrition" }, id: \.ref.key) { s in
                        FoodNutrientReference(identity: "\(ctx.memberId):\(tile.id):\(s.ref.key)", meta: s.nutrient_interpretation)
                    }
                }
            }
        case "correlation":
            Loaded(result, result?.correlation) { ScatterChart(data: $0, description: description) }
        case "compare":
            Loaded(result, result?.compare) { CompareBars(data: $0, description: description, tz: ctx.tz ?? "UTC") }
        case "adherence":
            Loaded(result, result?.supplements) { HubAdherenceBody(supplements: $0, intakes: result?.intakes ?? [], window: result!.window, tz: ctx.tz ?? "UTC") }
        case "sleep":
            Loaded(result, result?.sleep_entries) { SleepSummaryTiles(window: $0) }
        case "mood":
            Loaded(result, result?.mood_points) { HubMoodBody(points: $0) }
        case "appointments":
            Loaded(result, result?.events) { HubAppointmentsBody(events: $0) }
        case "note":
            Text(tile.text ?? "").font(.body).frame(maxWidth: .infinity, alignment: .leading)
        case "lab_trend":
            // The resolver's dated, unit-normalised lab series (conversions/exclusions said below it).
            Loaded(result, result?.series) { s in
                SeriesChartTile(data: s, window: result!.window, memberId: ctx.memberId, description: description, tz: ctx.tz ?? "UTC")
                Button("Open lab results") { ctx.nav.onOpenLabs(ctx.memberId) }
            }
        case "glucose":
            HubGlucosePanel(ctx: ctx)
        case "insulin":
            DosesSection(repo: ctx.repo, fid: ctx.familyId, memberId: ctx.memberId, editable: canEdit(ctx.session))
        case "carbs":
            CarbsPanel(repo: ctx.repo, fid: ctx.familyId, memberId: ctx.memberId)
        case "triggers":
            TriggersPanel(
                repo: ctx.repo, session: ctx.session, fid: ctx.familyId, memberId: ctx.memberId,
                packKey: tile.pack ?? "", recordId: ctx.recordId, openCheckin: ctx.openCheckin
            )
        case "stand_test":
            StandTestPanel(repo: ctx.repo, session: ctx.session, fid: ctx.familyId, memberId: ctx.memberId)
        case "episodes":
            HubEpisodesBody(ctx: ctx, kinds: tile.kinds ?? [])
        case "assessment":
            HubAssessmentsBody(ctx: ctx, questionnaireKey: tile.questionnaire_key ?? "")
        case "documents":
            HubDocumentsBody(ctx: ctx)
            if ctx.recordId != nil { PrivateOmittedLine(resources: ["documents"], memberId: ctx.memberId) }
        case "screening":
            HubScreeningBody(ctx: ctx, keys: tile.keys ?? [])
            PrivateOmittedLine(resources: ["events"], memberId: ctx.memberId)
        case "medications":
            HubMedicationsBody(ctx: ctx, ids: tile.supplement_ids ?? [])
            PrivateOmittedLine(resources: ["supplements"], memberId: ctx.memberId)
        default:
            MutedText("This tile needs a newer version of the app.")
        }
    }
}

/// Number tile: value, delta vs the previous period (or why it's withheld), in-range status, the
/// statistic and its n.
struct StatTile: View {
    let stat: StatData
    let description: String
    var seriesRef: SeriesRef? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(statValueText(stat, seriesRef))
                .font(.system(.title, design: .serif))
                .fontWeight(.semibold)
            if let delta = statDeltaText(stat, seriesRef) { MutedText(delta) }
            if let r = stat.in_range {
                Text(inRangeLabel(r))
                    .font(.caption)
                    .foregroundStyle(r == "normal" ? Color.brandPrimary : Color.brandDestructive)
            }
            MutedText("\(STAT_LABELS[stat.stat] ?? stat.stat) · n = \(stat.n)")
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
        .accessibilityLabel(description)
    }
}

func compareWindowLabel(_ column: String, _ w: ResolvedWindow, _ tz: String) -> String {
    let dates = hubWindowDates(w, tz)
    return "\(column) · \(fmtDate(dates.start))–\(fmtDate(dates.end))"
}

/// Compare tile: per series, the Before and After windows as two labelled bars (HubCopy column
/// names), each with its n, and the change (withheld below SPARSE_READINGS per side); one line per
/// omitted series. The numbers are visible text; the bars are decorative.
struct CompareBars: View {
    let data: CompareData
    let description: String
    var tz: String = "UTC"

    var body: some View {
        let a = compareWindowLabel(HubCopy.BEFORE, data.window_a, tz)
        let b = compareWindowLabel(HubCopy.AFTER, data.window_b, tz)
        VStack(alignment: .leading, spacing: 10) {
            ForEach(Array(data.rows.enumerated()), id: \.offset) { _, row in
                let biggest = [row.a, row.b].compactMap { $0 }.map { Swift.abs($0) }.max() ?? 0
                let maxV = biggest > 0 ? biggest : 1.0
                VStack(alignment: .leading, spacing: 10) {
                    Text(row.label).font(.subheadline).fontWeight(.medium)
                    CompareBar(label: a, value: row.a, maxV: maxV, text: compareCellText(row.a, row.unit, data.stat, row.a_n, row.ref), color: Color.brandMutedFg)
                    CompareBar(label: b, value: row.b, maxV: maxV, text: compareCellText(row.b, row.unit, data.stat, row.b_n, row.ref), color: Color.brandPrimary)
                }
                .accessibilityElement(children: .combine)
                .accessibilityLabel(compareRowDescription(row, data.stat))
                MutedText(compareDeltaText(row, data.stat))
            }
            ForEach(Array(data.omitted.enumerated()), id: \.offset) { _, o in MutedText(omittedLine(o)) }
            // The value axis's title (every chart titles its axes).
            MutedText(compareAxisTitle(data.stat))
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(description)
    }
}

private struct CompareBar: View {
    let label: String
    let value: Double?
    let maxV: Double
    let text: String
    let color: Color

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack {
                Text(label).font(.caption2).foregroundStyle(Color.brandMutedFg)
                Spacer(minLength: 8)
                Text(text).font(.caption)
            }
            GeometryReader { g in
                ZStack(alignment: .leading) {
                    RoundedRectangle(cornerRadius: 5).fill(Color.brandMuted)
                    if let value {
                        RoundedRectangle(cornerRadius: 5)
                            .fill(color)
                            .frame(width: g.size.width * CGFloat(min(max(abs(value) / maxV, 0.02), 1)))
                    }
                }
            }
            .frame(height: 10)
            .accessibilityHidden(true)
        }
    }
}

/// Chart tile: the server's series through the shared MeasurementChart — grain, exact bucket bands,
/// the fetched window as its domain, and the TRUE reading count.
struct SeriesChartTile: View {
    let data: SeriesData
    let window: ResolvedWindow
    let memberId: String
    var description: String = ""
    var tz: String = "UTC"
    var annotations: Bool = true
    var regimenContext: HubTileContext? = nil

    @ObservedObject private var refresh = HubsRefresh.shared
    @ObservedObject private var offlineState = OfflineState.shared
    @State private var regimen: LoadState<RegimenInput> = .loading

    var body: some View {
        Group {
        if let s = data.series.first {
            let startMs = hubInstantMs(window.start)
            let endMs = hubInstantMs(window.end)
            let lanes = regimen.value.map { input in
                buildRegimenLanes(input, RegimenWindow(startMs: startMs, endMs: endMs), BuildOptions(includePrivate: regimenContext?.memberIsSelf == true, nowMs: Int64(Date().timeIntervalSince1970 * 1000)))
            } ?? []
            MeasurementChart(
                points: seriesPayloadPoints(s, memberId),
                showControls: false,
                showSummary: false,
                range: TimeRangeSel(preset: "all"),
                refLow: data.band?.low,
                refHigh: data.band?.high,
                target: data.band?.target,
                annotationsAt: annotations ? data.markers.filter { $0.kind == "annotation" }.map { hubInstantMs($0.at) } : [],
                annotationsUntil: endMs,
                cumulative: s.cumulative,
                yLabel: axisTitle(s.label, s.unit),
                grain: grainOf(s.grain),
                bands: seriesPayloadBands(s),
                regimenLanes: lanes,
                domain: ChartDomain(startMs: startMs, endMs: endMs),
                ref2Low: data.band?.low2,
                ref2High: data.band?.high2,
                readingCount: s.total_count,
                labelZone: TimeZone(identifier: tz) ?? TimeZone(secondsFromGMT: 0)!,
                formatValue: s.ref.domain == "lab" ? { formatLabValue(s.ref.key, $0, s.unit) } : nil,
                dateOnly: s.ref.domain == "lab"
            )
            .accessibilityElement(children: .contain)
            .accessibilityLabel(description)
            if regimenContext != nil && regimen.error != nil { MutedText("Medication history couldn't be loaded.") }
            if let note = unitNote(0, s.excluded, s.unit) { MutedText(note) }
            ForEach(Array(data.omitted.enumerated()), id: \.offset) { _, o in MutedText(omittedLine(o)) }
        } else {
            MutedText(tileStatusMessage("empty", nil, nil) ?? "")
            ForEach(Array(data.omitted.enumerated()), id: \.offset) { _, o in MutedText(omittedLine(o)) }
        }
        }
        .loadTask(id: "\(regimenContext?.familyId ?? "")|\(memberId)|\(window)|\(regimenContext?.tz ?? "UTC")|\(refresh.data)|\(offlineState.offline)|hub-regimen", into: $regimen) {
            guard let ctx = regimenContext else { return RegimenInput() }
            let offline = await MainActor.run { OfflineState.shared.offline }
            guard !offline else { throw URLError(.notConnectedToInternet) }
            let dates = hubWindowDates(window, ctx.tz ?? "UTC")
            return try await RegimenInput(
                supplements: ctx.repo.api.supplements(ctx.familyId, memberId: ctx.memberId, includeInactive: true),
                intakes: ctx.repo.api.supplementIntakes(ctx.familyId, memberId: ctx.memberId, start: dates.start, end: dates.end),
                doses: ctx.repo.api.doses(ctx.familyId, memberId: ctx.memberId, start: window.start, end: window.end),
                episodes: ctx.repo.api.episodeHistory(ctx.familyId, memberId: ctx.memberId, start: window.start, end: window.end).completeOrThrow()
            )
        }
    }
}
