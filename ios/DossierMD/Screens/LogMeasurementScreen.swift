import SwiftUI

// Port of LogMeasurementScreen from android ui/Screens.kt.

/// Landing screen for a "log a reading" reminder tapped from a notification:
/// resolves the reminder's person + metric and opens the shared measurement dialog
/// pre-filled. Logging auto-advances the reminder server-side. Mirrors the web
/// /log/:eventId page.
struct LogMeasurementScreen: View {
    let repo: DossierMDRepository
    let session: Session
    let eventId: String
    let onDone: () -> Void

    @State private var events: LoadState<[EventOut]> = .loading
    @State private var members: LoadState<[MemberDto]> = .loading
    // The resolved reminder, presented as the shared pre-filled measurement sheet
    // (Compose overlays the AlertDialog on arrival; the auto-presented sheet is the
    // iOS equivalent — dismissing it, saved or not, pops back via onDone).
    @State private var logging: Logging?

    /// The reminder being logged, with the unit its custom series was last logged in.
    private struct Logging: Identifiable {
        let event: EventOut
        let unit: String?
        var id: String { event.id }
    }
    // A reading DossierMD refused, said under the sheet that still holds it.

    init(
        repo: DossierMDRepository,
        session: Session,
        eventId: String,
        onDone: @escaping () -> Void
    ) {
        self.repo = repo
        self.session = session
        self.eventId = eventId
        self.onDone = onDone
    }

    var body: some View {
        let fid = session.activeFamilyId
        let event = events.value?.first { $0.id == eventId }
        let metric = event?.metric_type

        ScreenColumn("Log a reading") {
            if events.isLoading {
                ProgressView().controlSize(.small)
            } else if event == nil || event?.event_type != "measurement" || metric == nil {
                MutedText("This reminder couldn't be found, or isn't a measurement reminder.")
            } else {
                MutedText("Saving records the reading and ticks this reminder off — the next one is scheduled automatically.")
            }
        }
        .loadTask(id: fid, into: $events) { try await repo.api.events(fid) }
        .loadTask(id: fid, into: $members) { try await repo.api.members(fid) }
        .onChange(of: events.value) { _, list in
            guard logging == nil, let list,
                  let e = list.first(where: { $0.id == eventId }),
                  e.event_type == "measurement", e.metric_type != nil else { return }
            Task {
                // A custom series keeps the unit it was last logged in. A failed read only leaves the unit empty.
                var unit: String?
                if e.metric_type == "other", let name = e.custom_metric, !name.isEmpty {
                    unit = (try? await repo.api.measurements(
                        fid, memberId: e.member_id, metricType: "other", customMetric: name, limit: 1))?.last?.unit
                }
                logging = Logging(event: e, unit: unit)
            }
        }
        .sheet(item: $logging, onDismiss: onDone) { item in
            let e = item.event
            AddMeasurementDialog(
                memberId: e.member_id,
                onDismiss: { logging = nil },
                onSave: { _ in },
                defaultMetric: e.metric_type ?? "weight",
                lockedMetric: e.metric_type,
                defaultCustom: e.custom_metric ?? "",
                country: session.me.country,
                // The dialog fetches the series' previous reading for its big-jump check.
                repo: repo,
                familyId: fid,
                userId: session.me.id,
                onCreated: { logging = nil },
                initialUnit: item.unit,
                memberName: members.value?.first { $0.id == e.member_id }?.display_name,
                member: members.value?.first { $0.id == e.member_id },
                me: session.me
            )

        }
    }
}
