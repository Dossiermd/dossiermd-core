import SwiftUI

// The prompt for a very high blood pressure or very low glucose reading. The server decides that a
// person's LATEST reading is urgent (`measurement_urgency` in app/services/measurement_policy.py);
// this only decides how long it prompts and what it says. Fixed wording, never a diagnosis.
//
// TWIN: web/src/lib/urgentReading.ts ↔ Android ui/UrgentReading.kt, on
// tests/fixtures/urgent_reading_v1.json.

/// An urgent reading older than this is history, not a prompt.
let URGENT_MAX_AGE_HOURS = 48

let URGENT_CHECK_FAILED = "Couldn't check for very high or very low readings."

func urgentReadingIsFresh(_ observedAt: String, nowMs: Int64) -> Bool {
    // An unreadable date reads as 1970, so it is never fresh.
    nowMs - measuredMillis(observedAt) <= Int64(URGENT_MAX_AGE_HOURS) * 3_600_000
}

/// Nil for a trigger this version doesn't know.
func urgentReadingCopy(_ trigger: String, glucoseUnit: String) -> String? {
    switch trigger {
    case "bp_very_high":
        return "Very high reading (180/120 or above). If you feel unwell, get medical help."
    case "glucose_very_low":
        // Below 3.0 mmol/L is below 54.05 mg/dL: 54 or below in whole mg/dL.
        let limit = glucoseUnit == "mg/dL" ? "54 mg/dL or below" : "below 3.0 mmol/L"
        return "Very low reading (\(limit)). If you feel unwell, get medical help."
    default:
        return nil
    }
}

/// The chart the prompt opens.
func urgentReadingMetric(_ trigger: String) -> String {
    trigger == "glucose_very_low" ? "blood_glucose" : "blood_pressure"
}

/// The reading behind the prompt. `at` is its formatted date and time.
func urgentEvidence(_ u: MeasurementUrgencyOut, glucoseUnit: String, at: String) -> String {
    let value = u.value ?? 0
    let reading: String
    if u.trigger != "glucose_very_low" {
        reading = "\(Int(value.rounded()))\(u.value2.map { "/\(Int($0.rounded()))" } ?? "") mmHg"
    } else if glucoseUnit == "mg/dL" {
        reading = "\(Int((metricValueOrNull("blood_glucose", value, "mmol/L", "mg/dL") ?? 0).rounded())) mg/dL"
    } else {
        // Cut, not rounded: 2.997 must not read "3".
        let cut = "\(floor(value * 100 + 1e-6) / 100)"
        reading = "\(cut.hasSuffix(".0") ? String(cut.dropLast(2)) : cut) mmol/L"
    }
    return "latest \(reading) · \(at)"
}

struct UrgentPrompt: Identifiable {
    let id: String
    let memberId: String
    let urgency: MeasurementUrgencyOut
}

/// Every prompt to show, newest reading first. `eligible` are the living people on the roster.
func urgentPrompts(_ summaries: [SeriesSummaryOut], eligible: Set<String>, nowMs: Int64) -> [UrgentPrompt] {
    summaries.compactMap { s -> UrgentPrompt? in
        guard s.complete, let member = s.member_id, eligible.contains(member), let urgency = s.urgency,
              urgentReadingCopy(urgency.trigger, glucoseUnit: "mmol/L") != nil,
              urgentReadingIsFresh(urgency.observed_at, nowMs: nowMs) else { return nil }
        return UrgentPrompt(id: "urgent:\(member):\(urgency.trigger)", memberId: member, urgency: urgency)
    }.sorted {
        let a = measuredMillis($0.urgency.observed_at), b = measuredMillis($1.urgency.observed_at)
        return a == b ? $0.id < $1.id : a > b
    }
}

/// Bumped by the `measurements` realtime event, so a reading just saved is checked at once.
@MainActor final class MeasurementsRefresh: ObservableObject {
    static let shared = MeasurementsRefresh()
    @Published var version = 0
    func bump() { version += 1 }
}

/// One card per prompt, first on Me and on the family dashboard. A failed check says so: silence
/// would read as an all-clear.
struct UrgentReadings: View {
    let repo: DossierMDRepository
    let familyId: String
    let country: String?
    var now: () -> Date = Date.init
    var onOpen: (String) -> Void = { PendingNav.shared.route = $0 }

    @ObservedObject private var readings = MeasurementsRefresh.shared
    @ObservedObject private var offline = OfflineState.shared
    @State private var retry = 0
    @State private var members: [MemberDto] = []
    @State private var answers: [String: [SeriesSummaryOut]] = [:]
    @State private var failed = false
    @State private var checking = false
    @State private var checkAgain = false

    var body: some View {
        let unit = glucoseDefaultUnit(country)
        let prompts = urgentPrompts(answers.values.flatMap { $0 }, eligible: Set(members.filter { !$0.is_deceased }.map(\.id)),
                                    nowMs: Int64(now().timeIntervalSince1970 * 1000))
        VStack(alignment: .leading, spacing: 12) {
            ForEach(prompts) { prompt in card(prompt, unit) }
            if failed { SectionReadError(message: URGENT_CHECK_FAILED, onRetry: { retry += 1 }) }
        }
        // Nothing to say still needs a view to run the check; it takes back the 12 pt gap that view adds.
        .padding(.bottom, prompts.isEmpty && !failed ? -12 : 0)
        .task(id: "\(retry)|\(readings.version)|\(offline.recoveryVersion)|\(offline.offline)|\(today())") { check() }
    }

    /// One check at a time, and one more after it: a sync that keeps saving readings can't stop a
    /// check from finishing.
    @MainActor private func check() {
        guard !checking else { checkAgain = true; return }
        checking = true
        Task { @MainActor in
            repeat {
                checkAgain = false
                await read()
            } while checkAgain
            checking = false
        }
    }

    /// One read per metric, so a heavy series can't fail the other's check. A failed read keeps what
    /// the last good one said.
    @MainActor private func read() async {
        // Three days hold every reading of the last 48 hours.
        let window = measurementFetchBounds(TimeRangeSel(preset: "custom", start: minusDays(today(), 2), end: today()))
        async let people = boundedRead(OfflinePolicy.readDeadline, { [repo, familyId] () async throws -> [MemberDto] in
            try await repo.api.members(familyId)
        })
        async let pressure = summaries("blood_pressure", window)
        async let glucose = summaries("blood_glucose", window)
        var missed = false
        switch await people {
        case .loaded(let value): members = value
        case .failed, .cancelled: missed = true
        }
        for (metric, result) in [("blood_pressure", await pressure), ("blood_glucose", await glucose)] {
            switch result {
            case .loaded(let value): answers[metric] = value
            case .failed, .cancelled: missed = true
            }
        }
        failed = missed
    }

    private func summaries(_ metric: String, _ window: MeasurementWindow) async -> ReadOutcome<[SeriesSummaryOut]> {
        await boundedRead(OfflinePolicy.readDeadline, { [repo, familyId] () async throws -> [SeriesSummaryOut] in
            try await repo.familyMeasurementSummaries(familyId, metric, window)
        })
    }

    private func card(_ prompt: UrgentPrompt, _ unit: String) -> some View {
        let name = members.first { $0.id == prompt.memberId }?.display_name ?? ""
        let copy = urgentReadingCopy(prompt.urgency.trigger, glucoseUnit: unit) ?? ""
        return VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 4) {
                Text(name).font(.subheadline.weight(.semibold))
                Text(copy).font(.body)
                Text(urgentEvidence(prompt.urgency, glucoseUnit: unit, at: fmtDateTime(prompt.urgency.observed_at)))
                    .font(.footnote)
            }
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityElement(children: .combine)
            .onAppear { AccessibilityNotification.Announcement("\(name). \(copy)").post() }
            Button("See the chart") {
                onOpen("measurements/\(prompt.memberId)?metric=\(urgentReadingMetric(prompt.urgency.trigger))")
            }
            .frame(minHeight: ACCESSIBLE_TARGET_PT)
            .accessibilityLabel("See the chart for \(name)")
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 18).fill(toneTint(.CLAY)))
        .overlay(RoundedRectangle(cornerRadius: 18).stroke(Color.brandBorder, lineWidth: 1))
    }
}
