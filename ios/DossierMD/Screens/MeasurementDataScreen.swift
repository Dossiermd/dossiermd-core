import SwiftUI

// Port of android ui/MeasurementDataScreen.kt.
//
// Raw-measurements data screen: pick a person + metric, then edit or delete any reading.
// The companion to the chart view (MeasurementsScreen). Mirrors the web Measurement-data table.

struct MeasurementDataScreen: View {
    let vm: MainViewModel
    let session: Session
    var onBack: () -> Void = {}
    var onOpenDocument: (String) -> Void = { _ in }

    // Driven by the top-bar person switcher (ActivePerson) instead of an in-body picker.
    @ObservedObject private var activePerson = ActivePerson.shared

    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var metricFilter = ""
    @State private var visible = 50
    @State private var editing: MeasurementOut? = nil
    @State private var editSubmit = CreateSubmit()
    @State private var deleting: MeasurementOut? = nil

    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var seriesReadings: LoadState<[MeasurementOut]> = .loading
    @State private var readings: LoadState<ObservedRead<[MeasurementOut]>> = .loading

    var body: some View {
        let fid = session.activeFamilyId
        let memberId = activePerson.memberId ?? session.selfMemberId ?? ""
        // The table stays viewable for read-only viewers; editing/deleting needs write access.
        let editable = canEdit(session)

        let memberList = members.value ?? []
        let mid = memberId.isEmpty
            ? (session.selfMemberId ?? memberList.first?.id ?? "")
            : memberId
        // All-time raw table, paginated SERVER-SIDE (most-recent-first) via `limit` grown by the
        // "Show more" button — the server otherwise defaults to the last 90 days. A far-past
        // `start` gets the full history; `limit` caps the rows fetched so a dense (CGM) history
        // stays bounded. Metric chips come from a downsampled all-series pull: maxPoints returns
        // points from EVERY series (even a dense CGM), so every metric is selectable — not just
        // whatever the paged raw rows loaded (a CGM user's first pages are all blood glucose,
        // hiding other metrics).
        let metrics: [String] = {
            var seen: [String] = []
            for m in seriesReadings.value ?? [] {
                let name = m.custom_metric ?? m.metric_type
                if !seen.contains(name) { seen.append(name) }
            }
            return seen.sorted()
        }()
        // The selected chip's preset type — so the raw pagination filters SERVER-SIDE and isn't
        // swamped by the CGM stream (custom "other" metrics are sparse; the client match narrows
        // them).
        let serverMetricType: String? = metricFilter.isEmpty ? nil :
            (seriesReadings.value ?? [])
                .first { ($0.custom_metric ?? $0.metric_type) == metricFilter }?
                .metric_type
        let all = readings.value?.value ?? []
        let onlyRecent = readings.value?.observation.failure != nil
        let rows = all
            .filter { metricFilter.isEmpty || ($0.custom_metric ?? $0.metric_type) == metricFilter }
            .sorted { $0.measured_at > $1.measured_at }

        ScreenColumn("Measurement data") {
            Button("← Back to Measurements", action: onBack)
                .font(.subheadline)

            if !metrics.isEmpty {
                MutedText("Metric")
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        Chip(label: "All", selected: metricFilter.isEmpty) { metricFilter = "" }
                        ForEach(metrics, id: \.self) { m in
                            Chip(label: prettyMetric(m, m), selected: metricFilter == m) {
                                metricFilter = m
                                visible = 50
                            }
                        }
                    }
                }
            }

            if readings.error != nil || seriesReadings.error != nil {
                PollReadError(message: "Could not load measurement history.", checking: false) {
                    retryRead { refresh += 1 }
                }
            } else if readings.isLoading || seriesReadings.isLoading {
                ProgressView()
            } else {
                SectionCard("\(rows.count) \(onlyRecent ? "saved " : "")reading\(rows.count == 1 ? "" : "s")") {
                    if onlyRecent { MutedText(ONLY_RECENT_READINGS) }
                    if rows.isEmpty {
                        if !onlyRecent { MutedText("No readings.") }
                    } else {
                        ReadingDocumentRows(repo: vm.repo, session: session, rows: rows) { documents in
                            ForEach(rows, id: \.id) { m in
                                if editable {
                                    RowItem(
                                        title: m.storedDisplay(),
                                        subtitle: rowSubtitle(m),
                                        trailing: {
                                            HStack {
                                                Button("Edit") { editSubmit = CreateSubmit(); editing = m }
                                                    .font(.subheadline)
                                                Button("Delete") { deleting = m }
                                                    .font(.subheadline)
                                            }
                                        }
                                    )
                                    .below { documentLink(m, documents) }
                                } else {
                                    RowItem(title: m.storedDisplay(), subtitle: rowSubtitle(m))
                                        .below { documentLink(m, documents) }
                                }
                            }
                        }
                        // A full page back means the server likely has older rows — fetch the next page.
                        if all.count >= visible {
                            Button {
                                visible += 50
                            } label: {
                                Text("Show more")
                                    .font(.subheadline)
                                    .frame(maxWidth: .infinity)
                            }
                        }
                    }
                }
            }
        }
        .actionWriteErrors(actions)
        .loadTask(id: fid, into: $members) {
            try await vm.repo.api.members(fid)
        }
        .loadTask(id: ("\(mid)|\(refresh)|series") + "|\(displayZone().identifier)", into: $seriesReadings) {
            if mid.isEmpty { return [] }
            return try await vm.repo.api.measurements(fid, memberId: mid, maxPoints: 100)
        }
        .loadTask(
            id: ("\(mid)|\(refresh)|\(visible)|\(serverMetricType ?? "all")|data") + "|\(displayZone().identifier)",
            into: $readings
        ) {
            if mid.isEmpty { return ObservedRead(value: [], observation: ReadObservation()) }
            let api = vm.repo.api
            let start = measurementFetchBounds(TimeRangeSel(preset: "all")).start
            let limit = visible
            return try await withReadObservation {
                try await api.measurements(
                    fid,
                    memberId: mid,
                    metricType: serverMetricType,
                    start: start,
                    limit: limit,
                    maxPoints: nil
                )
            }
        }
        .sheet(item: $editing) { m in
            AddMeasurementDialog(
                memberId: m.member_id,
                onDismiss: { if !editSubmit.saving { editing = nil } },
                onSave: { body in
                    guard let key = editSubmit.begin() else { return }
                    let update = MeasurementUpdate(value: body.value, value2: body.value2 == m.value2 ? nil : body.value2, unit: body.unit,
                        measured_at: body.measured_at, notes: body.notes ?? "",
                        clearValue2: m.value2 != nil && body.value2 == nil)
                    Task { @MainActor in
                        let result = await runFormWrite(key: key, failure: "Couldn't save the change.") { _ in
                            _ = try await vm.repo.api.updateMeasurement(fid, m.id, update)
                        }
                        editSubmit.end(result)
                        if result == nil {
                            editing = nil
                            refresh += 1
                        }
                    }
                },
                editing: m,
                saving: editSubmit.saving,
                error: editSubmit.error,
                country: session.me.country,
                repo: vm.repo,
                familyId: fid
            )
        }
        .alert(
            "Delete reading?",
            isPresented: Binding(
                get: { deleting != nil },
                set: { if !$0 { deleting = nil } }
            ),
            presenting: deleting
        ) { m in
            Button("Delete", role: .destructive) {
                actions.run("delete|\(m.id)", "Couldn't delete this reading.", deleting: true) {
                    try await vm.repo.api.deleteMeasurement(fid, m.id)
                } onDone: { refresh += 1 }
            }
            Button("Cancel", role: .cancel) {}
        } message: { m in
            Text("\(m.storedDisplay()) · \(fmtInstant(measuredMillis(m.measured_at)))")
        }
    }

    @ViewBuilder private func documentLink(_ m: MeasurementOut, _ documents: ReadingDocuments) -> some View {
        if let id = m.document_id {
            ReadingDocumentLink(session: session, documents: documents, documentId: id, onOpen: onOpenDocument)
        }
    }

    private func rowSubtitle(_ m: MeasurementOut) -> String {
        recentReadingLine(m) +
            (m.notes.map { " · \($0)" } ?? "") +
            (measurementForComputation(m) == nil ? " · Unit needs review — excluded from calculations" : "")
    }
}
