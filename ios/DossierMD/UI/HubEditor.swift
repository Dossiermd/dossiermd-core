import SwiftUI

// DIY hubs — the Add/Edit tile sheet: pick a kind (grouped by
// TILE_KIND_GROUPS, offered per feature flag) → configure (series picker from `hub-series`, with
// impossible combinations greyed) → live preview through `hub-data` with the draft tile → add.
// TWIN: android ui/HubEditor.kt, web components/hubs/HubEditor.tsx.

/// Which tile the sheet is open for: nil tile = adding a new one.
struct HubTileSheetState: Identifiable {
    let tile: HubTile?
    var id: String { tile?.id ?? "__new__" }
}

private let ALL_ACTIVE = "__all_active__"

private let TILE_KIND_HINTS: [String: String] = [
    "stat": "One figure — latest, average, lowest, highest, count or % in range",
    "chart": "One measurement over time",
    "adherence": "Doses taken on schedule, day by day",
    "lab_trend": "One lab test over time",
    "sleep": "Your nights at a glance",
    "mood": "Average mood and what goes with better or harder days",
    "appointments": "What's coming up",
    "note": "Your own words",
    "overlay": "Up to four series on one time axis",
    "correlation": "Do two series tend to move together?",
    "compare": "The same figure across two periods",
]

struct HubTileSheet: View {
    let ctx: HubTileContext
    let initial: HubTile?
    let existingIds: Set<String>
    let onDismiss: () -> Void
    let onSave: (HubTile) -> Void

    @State private var tile: HubTile?
    @State private var seriesRetry = 0
    @State private var series: LoadState<[HubSeriesOut]> = .loading
    @ObservedObject private var connection = OfflineState.shared

    init(
        ctx: HubTileContext,
        initial: HubTile?,
        existingIds: Set<String>,
        onDismiss: @escaping () -> Void,
        onSave: @escaping (HubTile) -> Void
    ) {
        self.ctx = ctx
        self.initial = initial
        self.existingIds = existingIds
        self.onDismiss = onDismiss
        self.onSave = onSave
        self._tile = State(initialValue: initial)
    }

    private func labelOf(_ ref: SeriesRef) -> String? {
        series.value?.first { sameRef($0.ref, ref) }?.label
    }

    private var canBuild: Bool { hubCanBuild(canEdit(ctx.session), ctx.session.flag("hub_builder"), "resolved") }
    private var selectedAvailable: Bool { tile.map { tileKindAvailable($0.kind, hubFlags(ctx.session)) } ?? false }
    private var needsSeries: Bool { tile.map { ["stat", "chart", "lab_trend", "overlay", "correlation", "compare"].contains($0.kind) } ?? false }

    var body: some View {
        if canBuild && (tile == nil || selectedAvailable) {
            NavigationStack {
                ScrollView {
                    ContentColumn {
                        VStack(alignment: .leading, spacing: 12) {
                            if let t = tile, selectedAvailable {
                                if needsSeries && series.isLoading { MutedText(HubCopy.LOADING_CHOICES) }
                                else if needsSeries && series.error != nil {
                                    PollReadError(message: HubCopy.CHOICES_READ_ERROR, checking: false,
                                                  retryLabel: "Try again", onRetry: { seriesRetry += 1 })
                                } else { TileConfigForm(t: t, series: series, onRetrySeries: { seriesRetry += 1 }, labelOf: labelOf, ctx: ctx) { tile = $0 } }
                                if let problem = tileConfigProblem(t) {
                                    MutedText(problem)
                                } else if !needsSeries || series.value != nil {
                                    TilePreview(t: t, ctx: ctx)
                                }
                            } else if tile == nil {
                                kindList
                            }
                        }
                        .padding(16)
                        .disabled(connection.offline)
                        if connection.offline { MutedText(HubCopy.OFFLINE).padding(.horizontal, 16) }
                    }
                }
                .background(Color.brandBackground)
                .navigationTitle(tile.map { tileKindLabel($0.kind) } ?? HubCopy.ADD_TILE)
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) { Button(HubCopy.CANCEL, action: onDismiss) }
                    ToolbarItem(placement: .confirmationAction) {
                        Button(initial == nil ? HubCopy.ADD_TILE : HubCopy.DONE) {
                            guard canBuild, selectedAvailable, !connection.offline else { return }
                            if let t = tile { onSave(finalizeTile(t, labelOf)) }
                        }
                        .fontWeight(.semibold)
                        .disabled(!selectedAvailable || (needsSeries && series.value == nil) || connection.offline || (tile.map { tileConfigProblem($0) != nil } ?? true))
                    }
                }
            }
            .presentationDetents([.large])
            .loadTask(id: "\(ctx.familyId)|\(ctx.memberId)|\(tile?.kind ?? "")|hub-series|\(seriesRetry)", into: $series) {
                guard selectedAvailable && needsSeries else { return [] }
                return try await ctx.repo.api.hubSeries(ctx.familyId, ctx.memberId)
            }
        }
    }

    @ViewBuilder private var kindList: some View {
        // hubFlags: `hub_builder` fails CLOSED, so analysis kinds need an explicit ON.
        let flags = hubFlags(ctx.session)
        ForEach(TILE_KIND_GROUPS, id: \.label) { group in
            let offered = group.kinds.filter { tileKindAvailable($0, flags) }
            if !offered.isEmpty {
                SectionLabel(group.label)
                ForEach(offered, id: \.self) { k in
                    RowItem(
                        title: tileKindLabel(k),
                        subtitle: TILE_KIND_HINTS[k] ?? "",
                        onClick: { tile = defaultTile(k, newTileId(k, Array(existingIds))) }
                    )
                }
            }
        }
    }
}

/// Live preview: the resolver run over just this draft tile, rendered by the real tile view.
private struct TilePreview: View {
    let t: HubTile
    let ctx: HubTileContext

    @State private var preview: LoadState<HubDataOut> = .loading
    @State private var access: HubAccessState? = nil
    @State private var dataEpoch: String? = nil
    private var denied: Bool { access?.denied != nil || dataEpoch != access?.epoch }

    private func previewContext(_ data: HubDataOut? = nil) -> HubTileContext {
        var readOnly = ctx.session
        readOnly.role = "viewer"
        return HubTileContext(
            repo: ctx.repo, session: readOnly, familyId: ctx.familyId, memberId: ctx.memberId,
            recordId: ctx.recordId, window: rangeSelOf(t.window ?? hubWindowOf(ctx.window)), tz: data?.tz ?? ctx.tz,
            openCheckin: false, nav: ctx.nav, memberName: ctx.memberName, memberIsSelf: ctx.memberIsSelf
        )
    }

    var body: some View {
        SectionLabel("Preview")
        Group {
            if SELF_FETCHING_KINDS.contains(t.kind) || t.kind == "note" {
                if denied { MutedText("You don't have access to this.") }
                else { HubTileView(tile: t, result: nil, title: defaultTileTitle(t, nil), ctx: previewContext()) }
            } else {
                let result = preview.value?.tiles.first
                Group {
                    if denied { MutedText("You don't have access to this.") }
                    else if let message = tileFrameMessage(t.kind, result, preview.error != nil, dataLoading: preview.isLoading) {
                        MutedText(message)
                    } else {
                        HubTileView(tile: t, result: result, title: defaultTileTitle(t, result), ctx: previewContext(preview.value))
                    }
                }
                .loadTask(id: "\(previewKey([t]).hashValue)|\(ctx.window.preset)|\(ctx.window.start ?? "")|\(ctx.window.end ?? "")", into: $preview) {
                    var request = HubDataRequest(tiles: [t])
                    request.window = hubWindowOf(ctx.window)
                    request.tz = ctx.tz
                    let read = try await ctx.repo.readHubData(ctx.familyId, ctx.memberId, request)
                    try Task.checkCancellation()
                    dataEpoch = read.epoch
                    access = ctx.repo.hubAccessState(ctx.session.me.id, ctx.familyId, ctx.memberId)
                    return read.data
                }
            }
        }
        .onAppear {
            access = ctx.repo.hubAccessState(ctx.session.me.id, ctx.familyId, ctx.memberId)
            if SELF_FETCHING_KINDS.contains(t.kind) || t.kind == "note" { dataEpoch = access?.epoch }
        }
        .onReceive(NotificationCenter.default.publisher(for: .hubAuthorizationChanged).receive(on: DispatchQueue.main)) { _ in
            access = ctx.repo.hubAccessState(ctx.session.me.id, ctx.familyId, ctx.memberId)
        }
    }
}

private struct TileConfigForm: View {
    let t: HubTile
    let series: LoadState<[HubSeriesOut]>
    let onRetrySeries: () -> Void
    let labelOf: (SeriesRef) -> String?
    let ctx: HubTileContext
    let onChange: (HubTile) -> Void

    private func with(_ change: (inout HubTile) -> Void) -> HubTile {
        var c = t
        change(&c)
        return c
    }

    var body: some View {
        Field("Title (optional)", text: Binding(
            get: { t.title ?? "" },
            set: { v in
                let s = String(v.prefix(120))
                onChange(with { $0.title = s.trimmingCharacters(in: .whitespaces).isEmpty ? nil : s })
            }
        ))
        kindFields
        ToggleRow(label: "Give this tile its own window", checked: t.window != nil) { on in
            onChange(with { $0.window = on ? HubWindow(preset: "30d") : nil })
        }
        if let w = t.window {
            TimeRangeChips(value: rangeSelOf(w)) { sel in onChange(with { $0.window = hubWindowOf(sel) }) }
        }
    }

    @ViewBuilder private var kindFields: some View {
        switch t.kind {
        case "stat":
            SeriesPicker(label: "Series", series: series, onRetrySeries: onRetrySeries, selected: t.ref, allowed: { seriesAllowed("stat", t.stat, $0) }) { r in
                onChange(with { $0.ref = r })
            }
            SectionLabel("Show")
            ChipRow(options: STAT_OPTIONS, selected: t.stat ?? "latest", wrap: true) { v in onChange(with { $0.stat = v }) }
            ToggleRow(label: "Compare with the previous period", checked: t.compare == "previous_period") { on in
                onChange(with { $0.compare = on ? "previous_period" : "none" })
            }
        case "chart":
            SeriesPicker(label: "Measurement", series: series, onRetrySeries: onRetrySeries, selected: t.ref, allowed: { seriesAllowed("chart", nil, $0) }) { r in
                onChange(with { $0.ref = r })
            }
            ToggleRow(label: "Show medication changes", checked: t.regimen == true) { on in onChange(with { $0.regimen = on }) }
            ToggleRow(label: "Show chart notes", checked: t.annotations != false) { on in onChange(with { $0.annotations = on }) }
        case "lab_trend":
            SeriesPicker(
                label: "Lab test", series: series, onRetrySeries: onRetrySeries, selected: t.analyte.map { SeriesRef(domain: "lab", key: $0) },
                allowed: { seriesAllowed("lab_trend", nil, $0) }
            ) { r in onChange(with { $0.analyte = r.key }) }
        case "appointments":
            ChipRow(
                options: [("7", "Next 7 days"), ("30", "Next 30 days"), ("90", "Next 90 days")],
                selected: String(t.days_ahead ?? 30), wrap: true
            ) { v in onChange(with { $0.days_ahead = Int(v) }) }
        case "note":
            MultilineField("Note", text: Binding(
                get: { t.text ?? "" },
                set: { v in onChange(with { $0.text = String(v.prefix(2000)) }) }
            ))
            MutedText("\((t.text ?? "").count)/2000")
        case "overlay":
            let chosen = t.series ?? []
            SeriesMultiPicker(label: "Series (up to 4)", series: series, onRetrySeries: onRetrySeries, chosen: chosen.map(\.ref), max: 4) { refs in
                onChange(with { $0.series = refs.map { r in chosen.first { sameRef($0.ref, r) } ?? OverlaySeries(ref: r, axis: "left") } })
            }
            ForEach(Array(chosen.enumerated()), id: \.offset) { i, o in
                MutedText(labelOf(o.ref) ?? o.ref.key)
                ChipRow(options: [("left", "Left axis"), ("right", "Right axis")], selected: o.axis, wrap: true) { ax in
                    onChange(with { tile in
                        var list = tile.series ?? []
                        if list.indices.contains(i) { list[i].axis = ax }
                        tile.series = list
                    })
                }
            }
            SectionLabel("Markers")
            MultiChipRow(options: OVERLAY_MARKER_OPTIONS, selected: Set(t.markers ?? []), wrap: true) { m in
                onChange(with { $0.markers = toggledIn($0.markers ?? [], m) })
            }
        case "correlation":
            SeriesPicker(label: "First series", series: series, onRetrySeries: onRetrySeries, selected: t.x, allowed: { _ in true }) { r in onChange(with { $0.x = r }) }
            SeriesPicker(label: "Second series", series: series, onRetrySeries: onRetrySeries, selected: t.y, allowed: { s in t.x.map { !sameRef(s.ref, $0) } ?? true }) { r in
                onChange(with { $0.y = r })
            }
            ChipRow(options: LAG_OPTIONS, selected: String(t.lag_days ?? 0), wrap: true) { v in onChange(with { $0.lag_days = Int(v) }) }
        case "compare":
            CompareConfig(t: t, series: series, onRetrySeries: onRetrySeries, ctx: ctx, onChange: onChange)
        case "adherence":
            SupplementChoice(ctx: ctx, kind: nil, selected: t.supplement_ids ?? []) { ids in onChange(with { $0.supplement_ids = ids }) }
        case "medications":
            SupplementChoice(ctx: ctx, kind: "medication", selected: t.supplement_ids ?? []) { ids in onChange(with { $0.supplement_ids = ids }) }
        case "triggers":
            PackChoice(ctx: ctx, selected: t.pack) { p in onChange(with { $0.pack = p }) }
        case "episodes":
            MultiChipRow(options: EPISODE_KINDS, selected: Set(t.kinds ?? []), wrap: true) { k in
                onChange(with { $0.kinds = toggledIn($0.kinds ?? [], k) })
            }
        case "assessment":
            QuestionnaireChoice(ctx: ctx, selected: t.questionnaire_key) { k in onChange(with { $0.questionnaire_key = k }) }
        case "screening":
            MultiChipRow(options: SCREENINGS.map { ($0.key, $0.label) }, selected: Set(t.keys ?? []), wrap: true) { k in
                onChange(with { $0.keys = toggledIn($0.keys ?? [], k) })
            }
        default:
            MutedText(HubCopy.PANEL_SETTINGS)
        }
    }
}

private struct SeriesPicker: View {
    let label: String
    let series: LoadState<[HubSeriesOut]>
    let onRetrySeries: () -> Void
    let selected: SeriesRef?
    let allowed: (HubSeriesOut) -> Bool
    let onPick: (SeriesRef) -> Void

    var body: some View {
        SectionLabel(label)
        ListState(state: series, empty: "", onRetry: onRetrySeries, emptyContent: { MutedText(HubCopy.NO_SELECTABLE_ITEMS) }) { list in
            if !list.contains(where: allowed) { MutedText(HubCopy.NO_SELECTABLE_ITEMS) }
            ForEach(Array(list.enumerated()), id: \.offset) { _, s in
                let ok = allowed(s)
                let on = selected.map { sameRef(s.ref, $0) } ?? false
                Button {
                    onPick(s.ref)
                } label: {
                    HStack(spacing: 10) {
                        Image(systemName: on ? "largecircle.fill.circle" : "circle")
                            .foregroundStyle(ok ? Color.brandPrimary : Color.brandMutedFg.opacity(0.4))
                            .accessibilityHidden(true)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(s.label).font(.body)
                                .foregroundStyle(ok ? Color.brandForeground : Color.brandMutedFg.opacity(0.6))
                            MutedText(seriesMeta(s))
                        }
                        Spacer(minLength: 0)
                    }
                    .padding(.vertical, 2)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(!ok)
                .accessibilityAddTraits(on ? .isSelected : [])
            }
        }
    }
}

private struct SeriesMultiPicker: View {
    let label: String
    let series: LoadState<[HubSeriesOut]>
    let onRetrySeries: () -> Void
    let chosen: [SeriesRef]
    let max: Int
    let onChange: ([SeriesRef]) -> Void

    var body: some View {
        SectionLabel(label)
        ListState(state: series, empty: "", onRetry: onRetrySeries, emptyContent: { MutedText(HubCopy.NO_SELECTABLE_ITEMS) }) { list in
            ForEach(Array(list.enumerated()), id: \.offset) { _, s in
                let on = chosen.contains { sameRef($0, s.ref) }
                let ok = on || chosen.count < max
                Button {
                    onChange(on ? chosen.filter { !sameRef($0, s.ref) } : chosen + [s.ref])
                } label: {
                    HStack(spacing: 10) {
                        Image(systemName: on ? "checkmark.square.fill" : "square")
                            .foregroundStyle(ok ? Color.brandPrimary : Color.brandMutedFg.opacity(0.4))
                            .accessibilityHidden(true)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(s.label).font(.body)
                            MutedText(seriesMeta(s))
                        }
                        Spacer(minLength: 0)
                    }
                    .padding(.vertical, 2)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(!ok)
                .accessibilityAddTraits(on ? .isSelected : [])
            }
        }
    }
}

private struct CompareConfig: View {
    let t: HubTile
    let series: LoadState<[HubSeriesOut]>
    let onRetrySeries: () -> Void
    let ctx: HubTileContext
    let onChange: (HubTile) -> Void

    @State private var supps: LoadState<[SupplementOut]> = .loading
    @State private var suppsRetry = 0

    private func with(_ change: (inout HubTile) -> Void) -> HubTile {
        var c = t
        change(&c)
        return c
    }

    var body: some View {
        SeriesMultiPicker(label: "Series (up to 4)", series: series, onRetrySeries: onRetrySeries, chosen: t.refs ?? [], max: 4) { refs in
            onChange(with { $0.refs = refs })
        }
        SectionLabel("Figure")
        ChipRow(options: COMPARE_STAT_OPTIONS, selected: t.stat ?? "mean", wrap: true) { v in onChange(with { $0.stat = v }) }
        SectionLabel("Compare")
        ChipRow(options: COMPARE_MODE_OPTIONS, selected: t.mode ?? "previous_period", wrap: true) { m in
            onChange(withCompareMode(t, m))
        }
        if t.mode == "custom" {
            DateRangeFields(label: HubCopy.BEFORE, w: t.a) { w in onChange(with { $0.a = w }) }
            DateRangeFields(label: HubCopy.AFTER, w: t.b) { w in onChange(with { $0.b = w }) }
        } else if t.mode == "regimen_change" {
            SectionLabel("Medication or supplement")
            ListState(state: supps, empty: HubCopy.NO_SELECTABLE_ITEMS, onRetry: { suppsRetry += 1 }) { list in
                ChipRow(options: list.map { ($0.id, $0.name) }, selected: t.supplement_id ?? "", wrap: true) { id in
                    onChange(with { $0.supplement_id = id })
                }
            }
            .loadTask(id: "\(ctx.familyId)|\(ctx.memberId)|\(suppsRetry)|hub-compare-supps", into: $supps) {
                try await ctx.repo.api.supplements(ctx.familyId, memberId: ctx.memberId, includeInactive: true)
            }
            ChipRow(options: [("start", "When it started"), ("stop", "When it stopped")], selected: t.edge ?? "start", wrap: true) { e in
                onChange(with { $0.edge = e })
            }
            ChipRow(
                options: [("14", "14 days each side"), ("30", "30 days each side"), ("90", "90 days each side")],
                selected: String(t.days ?? 30), wrap: true
            ) { d in onChange(with { $0.days = Int(d) }) }
        }
    }
}

private struct DateRangeFields: View {
    let label: String
    let w: HubWindow?
    let onChange: (HubWindow) -> Void

    var body: some View {
        MutedText(label)
        HStack(spacing: 8) {
            DateField("From", value: w?.start ?? "") { s in onChange(HubWindow(start: s, end: w?.end ?? s)) }
                .frame(maxWidth: .infinity)
            DateField("To", value: w?.end ?? "") { e in onChange(HubWindow(start: w?.start ?? e, end: e)) }
                .frame(maxWidth: .infinity)
        }
    }
}

private struct SupplementChoice: View {
    let ctx: HubTileContext
    let kind: String?
    let selected: [String]
    let onChange: ([String]) -> Void

    @State private var supps: LoadState<[SupplementOut]> = .loading
    @State private var suppsRetry = 0

    var body: some View {
        ListState(state: supps, empty: HubCopy.NO_SELECTABLE_ITEMS, onRetry: { suppsRetry += 1 }) { list in
            MultiChipRow(
                options: [(ALL_ACTIVE, "All active")] + list.map { ($0.id, $0.name) },
                selected: selected.isEmpty ? [ALL_ACTIVE] : Set(selected),
                wrap: true
            ) { id in onChange(id == ALL_ACTIVE ? [] : toggledIn(selected, id)) }
        }
        .loadTask(id: "\(ctx.familyId)|\(ctx.memberId)|\(kind ?? "")|\(suppsRetry)|hub-supps", into: $supps) {
            try await ctx.repo.api.supplements(ctx.familyId, memberId: ctx.memberId, includeInactive: !selected.isEmpty, kind: kind)
        }
    }
}

private struct PackChoice: View {
    let ctx: HubTileContext
    let selected: String?
    let onPick: (String) -> Void

    @State private var catalogRetry = 0
    @State private var catalog: LoadState<ConditionPackCatalog> = .loading

    var body: some View {
        SectionLabel("Condition pack")
        Group {
            if let packs = catalog.value?.packs {
                if packs.isEmpty {
                    MutedText(HubCopy.NO_SELECTABLE_ITEMS)
                } else {
                    ChipRow(options: packs.map { ($0.key, $0.label) }, selected: selected ?? "", wrap: true, onSelect: onPick)
                }
            } else if catalog.error != nil {
                MutedText(HubCopy.CHOICES_READ_ERROR)
                Button("Try again") { catalogRetry += 1 }
            } else {
                MutedText(HubCopy.LOADING_CHOICES)
            }
        }
        .loadTask(id: "\(ctx.familyId)|pack-catalog|\(catalogRetry)", into: $catalog) { try await ctx.repo.api.conditionPackCatalog(ctx.familyId) }
    }
}

private struct QuestionnaireChoice: View {
    let ctx: HubTileContext
    let selected: String?
    let onPick: (String) -> Void

    @State private var catalogRetry = 0
    @State private var catalog: LoadState<QuestionnaireCatalogOut> = .loading

    var body: some View {
        SectionLabel("Questionnaire")
        Group {
            if let list = catalog.value?.questionnaires {
                if list.isEmpty {
                    MutedText(HubCopy.NO_SELECTABLE_ITEMS)
                } else {
                    ChipRow(options: list.map { ($0.key, $0.short_name) }, selected: selected ?? "", wrap: true, onSelect: onPick)
                }
            } else if catalog.error != nil {
                MutedText(HubCopy.CHOICES_READ_ERROR)
                Button("Try again") { catalogRetry += 1 }
            } else {
                MutedText(HubCopy.LOADING_CHOICES)
            }
        }
        .loadTask(id: "\(ctx.familyId)|questionnaire-catalog|\(catalogRetry)", into: $catalog) { try await ctx.repo.api.questionnaireCatalog(ctx.familyId) }
    }
}

/// "Start from a template": the server's catalog (templates live server-side).
struct HubTemplateDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    let onDismiss: () -> Void
    let onPick: (HubTemplateOut) -> Void

    @State private var templateRetry = 0
    @State private var templates: LoadState<[HubTemplateOut]> = .loading
    @ObservedObject private var connection = OfflineState.shared

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    Group {
                        if templates.isLoading {
                            MutedText(HubCopy.LOADING_TEMPLATES)
                        } else {
                            ListState(state: templates, empty: HubCopy.NO_TEMPLATES, failed: HubCopy.TEMPLATES_READ_ERROR,
                                      onRetry: { templateRetry += 1 }) { list in
                                ForEach(list, id: \.key) { t in
                                    RowItem(title: t.label, subtitle: tileCountLabel(t.tiles.count), onClick: {
                                        guard !connection.offline else { return }
                                        onPick(t)
                                    }).disabled(connection.offline)
                                }
                            }
                        }
                    }
                    .padding(16)
                    if connection.offline { MutedText(HubCopy.OFFLINE).padding(.horizontal, 16) }
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(HubCopy.START_FROM_TEMPLATE)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button(HubCopy.CANCEL, action: onDismiss) }
            }
        }
        .presentationDetents([.medium, .large])
        .loadTask(id: "\(familyId)|hub-templates|\(templateRetry)", into: $templates) { try await repo.api.hubTemplates(familyId) }
    }
}
