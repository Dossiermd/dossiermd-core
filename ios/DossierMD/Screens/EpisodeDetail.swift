import SwiftUI

// One episode, opened and edited. Port of android ui/EpisodeDetail.kt — keep in lockstep (see
// ios/PORTING.md). TWIN: web `lib/episodes.ts` + `components/EpisodeDetailDialog.tsx`.

/// The longest episode that can be typed: 30 days. Anything longer is an ongoing one that ended.
/// TWIN: web and Android `EPISODE_MAX_HOURS`.
let EPISODE_MAX_HOURS = 720

/// Quick-pick durations, so a finished episode is one tap. TWIN: web and Android.
let EPISODE_DURATION_PRESETS: [(label: String, value: String, unit: String)] = [
    ("20 min", "20", "minutes"),
    ("30 min", "30", "minutes"),
    ("1 hour", "1", "hours"),
    ("2 hours", "2", "hours"),
]

private func typedEpisodeMinutes(_ raw: String, _ unit: String) -> Double? {
    parseNumber(raw).map { unit == "hours" ? $0 * 60 : $0 }
}

/// A typed duration in whole minutes (`unit` is "minutes" or "hours"); nil unless it is a number
/// from one minute to `EPISODE_MAX_HOURS`. TWIN: web and Android `episodeMinutes`.
func episodeMinutes(_ raw: String, _ unit: String) -> Int? {
    // The limit comes first: turning a huge number into an Int stops the app.
    guard let minutes = typedEpisodeMinutes(raw, unit), minutes <= Double(EPISODE_MAX_HOURS * 60),
          minutes.rounded() >= 1 else { return nil }
    return Int(minutes.rounded())
}

/// What is wrong with a typed duration; nil for a good one and for an empty field.
/// TWIN: web and Android `episodeDurationError`.
func episodeDurationError(_ raw: String, _ unit: String) -> String? {
    if raw.isBlank || episodeMinutes(raw, unit) != nil { return nil }
    return (typedEpisodeMinutes(raw, unit) ?? 0) > Double(EPISODE_MAX_HOURS * 60)
        ? "Enter \(EPISODE_MAX_HOURS) hours (30 days) or less."
        : "Enter a positive duration."
}

/// What the form shows and the person can change. `kind` is the stored value.
struct EpisodeDraft: Equatable {
    var kind: String
    var date: String
    var time: String
    var ongoing = false
    var duration = ""
    var unit = "minutes"
    var severity: Int?
    var notes = ""
    var aura = false
}

/// The "HH:MM" an instant shows in the account's zone.
func episodeClock(_ date: Date) -> String {
    let c = Calendar(identifier: .gregorian).dateComponents(in: displayZone(), from: date)
    return String(format: "%02d:%02d", c.hour ?? 12, c.minute ?? 0)
}

/// A stored episode as the form shows it: whole hours as hours, anything else as minutes.
/// TWIN: web and Android `episodeDraft`.
func episodeDraft(_ e: EpisodeOut) -> EpisodeDraft {
    let started = measuredMillis(e.started_at)
    let minutes = e.ended_at.map { (Double(measuredMillis($0) - started) / 60_000).rounded() }
    let hours = minutes.map { $0 != 0 && $0.truncatingRemainder(dividingBy: 60) == 0 } ?? false
    return EpisodeDraft(
        kind: e.kind,
        date: episodeDay(e),
        time: episodeClock(Date(timeIntervalSince1970: Double(started) / 1000)),
        ongoing: e.ended_at == nil,
        duration: minutes.map { formatDecimalInput(hours ? $0 / 60 : $0) } ?? "",
        unit: hours ? "hours" : "minutes",
        severity: e.severity,
        notes: e.notes ?? "",
        aura: e.fields?["aura"] == "yes"
    )
}

/// Whether the draft still holds the episode's own length: it needs no check, so a stored one that
/// is longer than can be typed doesn't block another change. TWIN: web and Android.
func keepsEpisodeLength(_ e: EpisodeOut, _ draft: EpisodeDraft) -> Bool {
    let was = episodeDraft(e)
    if draft.ongoing || was.ongoing { return false }
    if let typed = episodeMinutes(draft.duration, draft.unit) { return typed == episodeMinutes(was.duration, was.unit) }
    return draft.duration == was.duration && draft.unit == was.unit
}

/// Only what the person changed, for PATCH: an untouched start or length keeps its seconds, a moved
/// start keeps the length, and every other key in `fields` stays. A null clears a field.
/// TWIN: web and Android `episodeChanges`.
func episodeChanges(_ e: EpisodeOut, _ draft: EpisodeDraft) -> [String: JSONValue] {
    let was = episodeDraft(e)
    var changes: [String: JSONValue] = [:]
    let moved = draft.date != was.date || draft.time != was.time
    let started = moved ? (episodeWindow(date: draft.date, time: draft.time, hours: nil)?.started ?? e.started_at) : e.started_at
    if moved { changes["started_at"] = .string(started) }
    if draft.ongoing {
        if e.ended_at != nil { changes["ended_at"] = .null }
    } else {
        let kept = keepsEpisodeLength(e, draft)
        if moved || !kept {
            let length = kept
                ? measuredMillis(e.ended_at ?? e.started_at) - measuredMillis(e.started_at)
                : Int64(episodeMinutes(draft.duration, draft.unit) ?? 0) * 60_000
            changes["ended_at"] = .string(episodeInstant(measuredMillis(started) + length))
        }
    }
    if draft.kind != was.kind { changes["kind"] = .string(draft.kind) }
    if draft.severity != was.severity { changes["severity"] = draft.severity.map { .number(Double($0)) } ?? .null }
    if draft.notes != was.notes { changes["notes"] = draft.notes.isBlank ? .null : .string(draft.notes.trimmed) }
    // The switch is shown only for some kinds: a new kind without it drops the answer.
    let aura = EPISODE_AURA_KINDS.contains(draft.kind) ? draft.aura : was.aura && draft.kind == was.kind
    if aura != was.aura {
        var fields = e.fields ?? [:]
        fields["aura"] = aura ? "yes" : nil
        changes["fields"] = fields.isEmpty ? .null : .object(fields.mapValues { .string($0) })
    }
    return changes
}

/// [changes] for a form that already sent the keys in [sent] without a confirmed answer: any of them may
/// be stored, so one put back as it was is sent as it was. TWIN: Android `episodeResend`.
func episodeResend(_ e: EpisodeOut, _ sent: Set<String>, _ changes: [String: JSONValue]) -> [String: JSONValue] {
    let stored: [String: JSONValue] = [
        "started_at": .string(e.started_at),
        "ended_at": e.ended_at.map { .string($0) } ?? .null,
        "kind": .string(e.kind),
        "severity": e.severity.map { .number(Double($0)) } ?? .null,
        "notes": e.notes.map { .string($0) } ?? .null,
        "fields": e.fields.map { .object($0.mapValues { .string($0) }) } ?? .null,
    ]
    return stored.filter { sent.contains($0.key) }.merging(changes) { $1 }
}

private func episodeInstant(_ millis: Int64) -> String {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return f.string(from: Date(timeIntervalSince1970: Double(millis) / 1000))
}

/// The value stored for a typed kind: a listed one's own, else the text itself.
func episodeKindValue(_ text: String) -> String {
    let typed = text.trimmed.lowercased()
    return EPISODE_KINDS.first { $0.1.lowercased() == typed }?.0
        ?? typed.replacingOccurrences(of: "\\s+", with: "_", options: .regularExpression)
}

/// The hour before an episode to the hour after it, or to now while it is ongoing: where its
/// glucose readings are looked for. TWIN: web and Android `episodeSurroundings`.
func episodeSurroundings(_ e: EpisodeOut, now: Date = Date()) -> (start: Int64, end: Int64) {
    let hour: Int64 = 3_600_000
    return (measuredMillis(e.started_at) - hour,
            e.ended_at.map { measuredMillis($0) + hour } ?? Int64(now.timeIntervalSince1970 * 1000))
}

/// The label under a month's bar: "May", and "Jan 2027" where a year begins.
/// TWIN: web and Android `episodeMonthLabel`.
func episodeMonthLabel(_ month: String) -> String {
    fmtMonthName(Int(month.suffix(2)) ?? 0) + (month.hasSuffix("-01") ? " \(month.prefix(4))" : "")
}

/// The month counts in words, for a screen reader. TWIN: web and Android `episodeMonthsSpoken`.
func episodeMonthsSpoken(_ monthly: [(String, Int)]) -> String {
    monthly.map { month, count in
        "\(fmtMonthName(Int(month.suffix(2)) ?? 0)) \(month.prefix(4)): \(count) \(count == 1 ? "episode" : "episodes")"
    }.joined(separator: ", ")
}

/// One episode, opened: everything logged about it, and the home of its Edit and Delete.
struct EpisodeDetailSheet: View {
    let repo: DossierMDRepository
    let session: Session
    let episode: EpisodeOut
    let editable: Bool
    let onEdit: () -> Void
    /// Nil where the episode can only be edited.
    var onDelete: (() -> Void)? = nil
    let onDismiss: () -> Void

    private var facts: [(label: String, value: String)] {
        var out: [(label: String, value: String)] = [
            ("Started", fmtInstant(measuredMillis(episode.started_at))),
            ("Ended", episode.ended_at.map { fmtInstant(measuredMillis($0)) } ?? "Ongoing"),
        ]
        if episode.ended_at != nil { out.append(("Duration", episodeDuration(episode))) }
        if let s = episode.severity { out.append(("Severity", "\(s)/10 · \(episodeSeverityWord(s))")) }
        if episode.fields?["aura"] == "yes" { out.append(("Aura beforehand", "Yes")) }
        // A stored link to another entry is kept, but its id tells a person nothing.
        for (key, value) in (episode.fields ?? [:]).sorted(by: { $0.key < $1.key })
        where !value.isEmpty && key != "aura" && !key.hasSuffix("_id") {
            let words = key.replacingOccurrences(of: "_", with: " ")
            out.append((words.prefix(1).uppercased() + words.dropFirst(), value))
        }
        return out
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        ForEach(facts, id: \.label) { fact in
                            VStack(alignment: .leading, spacing: 2) {
                                MutedText(fact.label)
                                Text(fact.value).font(.body).fontWeight(.medium)
                            }
                            .accessibilityElement(children: .combine)
                        }
                        if let notes = episode.notes, !notes.isBlank { Text(notes).font(.body) }
                        if episode.kind == "hypo" { EpisodeGlucose(repo: repo, session: session, episode: episode) }
                        if editable {
                            HStack(spacing: 8) {
                                Button("Edit", action: onEdit)
                                if let onDelete {
                                    Button(action: onDelete) {
                                        Text("Delete episode").foregroundStyle(Color.brandDestructive)
                                    }
                                }
                            }
                            .padding(.top, 4)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(episodeKindLabel(episode.kind))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("Close", action: onDismiss) }
            }
        }
        .presentationDetents([.medium, .large])
    }
}

/// The person's glucose readings around a hypo, read only when asked for.
private struct EpisodeGlucose: View {
    let repo: DossierMDRepository
    let session: Session
    let episode: EpisodeOut
    // Fixed when opened: an ongoing episode's window ends then, not a little later on every redraw.
    @State private var window: (start: Int64, end: Int64)?
    @State private var retry = 0
    @State private var readings: LoadState<[MeasurementOut]> = .loading

    var body: some View {
        if let window {
            let unit = accountGlucoseUnit(session.me)
            VStack(alignment: .leading, spacing: 8) {
                Text("Glucose readings around this episode").font(.subheadline).fontWeight(.medium)
                MutedText("\(fmtInstant(window.start)) to \(fmtInstant(window.end))")
                ListState(state: readings, empty: "No glucose readings were recorded in this time.", onRetry: { retry += 1 }) { rows in
                    let shown = rows.compactMap { measurementForDisplay($0, unit) }
                    let unreadable = rows.count - shown.count
                    if !shown.isEmpty {
                        MeasurementChart(points: shown, showControls: false, yLabel: "Blood glucose (\(unit))",
                                         domain: ChartDomain(startMs: window.start, endMs: window.end))
                    }
                    if unreadable > 0 {
                        MutedText("\(unreadable) \(unreadable == 1 ? "reading isn't" : "readings aren't") shown: the unit needs review.")
                    }
                }
            }
            .loadTask(id: "episode-glucose|\(episode.id)|\(window.start)|\(window.end)|\(retry)", into: $readings) {
                // From the server only: the saved offline window is a sample.
                try await repo.rawApi.measurements(session.activeFamilyId, memberId: episode.member_id, metricType: "blood_glucose",
                    start: episodeInstant(window.start), end: episodeInstant(window.end), maxPoints: 1000)
            }
        } else {
            Button("View glucose readings around this episode") { window = episodeSurroundings(episode) }
        }
    }
}
