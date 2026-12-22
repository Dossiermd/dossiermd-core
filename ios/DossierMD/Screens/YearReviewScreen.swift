import SwiftUI

// Port of android ui/YearReviewScreen.kt.

/**
 * Year in review (mirrors the web YearReviewPage) — a readable annual summary for one
 * person, composed entirely client-side from the existing decrypted lists + the shared
 * twin math (workout helpers in ExerciseScreen.swift, episode labels in EpisodesScreen.swift).
 * Nothing is precomputed or stored server-side.
 */
struct YearReviewScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var preselectMemberId: String? = nil

    @ObservedObject private var activePerson = ActivePerson.shared
    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var membersRetry = 0
    @State private var workouts: LoadState<[WorkoutSessionOut]> = .loading
    @State private var episodes: LoadState<[EpisodeOut]> = .loading
    @State private var events: LoadState<[EventOut]> = .loading
    @State private var sleep: LoadState<[SleepEntryOut]> = .loading
    @State private var assessments: LoadState<[AssessmentOut]> = .loading
    @State private var supplements: LoadState<[SupplementOut]> = .loading
    /// Threaded into all six load keys so the failure branch below has a retry that actually
    /// re-reads. TWIN: Android `yearRefresh`.
    @State private var yearRefresh = 0

    var body: some View {
        let fid = session.activeFamilyId
        // The member list only picks WHOSE year this is and names them, so it is deliberately NOT
        // part of the six-read gate below: a failed members read means we do not know the name,
        // never that this family has nobody. It is still not collapsed to an empty list — the
        // `memberId == nil` branch reports the failure through `ListState`.
        let memberList = members.value
        let memberId = preselectMemberId ?? activePerson.memberId ?? session.selfMemberId
            ?? memberList?.first?.id

        if memberId == nil {
            ScreenColumn("Year in review") {
                ListState(state: members, empty: "Add a person first.", onRetry: { membersRetry += 1 }) { (_: [MemberDto]) in
                    CenteredLoader()
                }
            }
            .loadTask(id: "\(fid)|\(membersRetry)", into: $members) { try await repo.api.members(fid) }
        } else {
            let mid = memberId!
            let person = memberList?.first { $0.id == mid }

            ScreenColumn("Year in review") {
                MutedText(
                    person.map { "The last 12 months of \($0.display_name)'s health data, summarised." }
                        ?? "The last 12 months, summarised."
                )
                if yearReadFailed {
                    // A year summarised as zero is the most demoralising thing this page can say.
                    // The old gate covered four of the six reads and `LoadState.value` is nil for
                    // `.failed` as well as `.loading`, so a failed read was typeset as 0.
                    PollReadError(
                        message: "We can't summarise this year yet — some of it didn't load. " +
                            "Nothing has been lost.",
                        checking: false, retryLabel: "Try again", onRetry: { yearRefresh += 1 }
                    )
                } else if let workoutRows = workouts.value,
                    let episodeRows = episodes.value,
                    let eventRows = events.value,
                    let sleepRows = sleep.value,
                    let assessmentRows = assessments.value,
                    let supplementRows = supplements.value {
                    // The gate and the unwrap are one `if let`, so there is no `?? []` left to
                    // turn an unanswered read into an empty year. TWIN: Android `orThrow` below
                    // `yearReviewReadState`.
                    reviewBody(
                        mid: mid,
                        workoutRows: workoutRows,
                        episodeRows: episodeRows,
                        eventRows: eventRows,
                        sleepRows: sleepRows,
                        assessmentRows: assessmentRows,
                        supplementRows: supplementRows
                    )
                } else {
                    CenteredLoader()
                }
            }
            .loadTask(id: "\(fid)|\(membersRetry)", into: $members) { try await repo.api.members(fid) }
            // "Year in review" only ever shows the last 12 months — window the workout fetch to
            // match (workout-sessions has no default window, so this would otherwise pull the
            // entire history).
            .loadTask(id: "\(mid)|\(yearRefresh)", into: $workouts) {
                // Year totals: the whole year or a failed read, never a prefix.
                try await repo.api.workoutSessionHistory(
                    fid,
                    memberId: mid,
                    start: LocalDate.now().minusDays(365).description,
                    end: LocalDate.now().description
                ).completeOrThrow()
            }
            .loadTask(id: "\(mid)|\(yearRefresh)", into: $episodes) {
                try await repo.api.episodeHistory(fid, memberId: mid).completeOrThrow()
            }
            .loadTask(id: "\(mid)|\(yearRefresh)", into: $events) {
                try await repo.api.events(fid, memberId: mid)
            }
            .loadTask(id: "\(mid)|\(yearRefresh)", into: $sleep) {
                try await repo.api.sleepEntries(fid, memberId: mid)
            }
            .loadTask(id: "\(mid)|\(yearRefresh)", into: $assessments) {
                try await repo.api.assessments(fid, memberId: mid)
            }
            .loadTask(id: "\(mid)|\(yearRefresh)", into: $supplements) {
                try await repo.api.supplements(fid, memberId: mid)
            }
        }
    }

    /// Any of the six reads FAILED. A failure OUTRANKS a pending read — the combination can never
    /// become known, so presenting it as "still loading" would promise an answer that is not
    /// coming — which is why this is checked before the `if let` unwrap in `body`.
    /// TWIN: Android `yearReviewReadState` / `allKnown`, web `unreadable`.
    private var yearReadFailed: Bool {
        [
            workouts.error, episodes.error, events.error,
            sleep.error, assessments.error, supplements.error,
        ].contains { $0 != nil }
    }

    private func localMonth(_ iso: String) -> String {
        let date = Date(timeIntervalSince1970: Double(measuredMillis(iso)) / 1000.0)
        return String(isoDate(date, in: .current).prefix(7))
    }

    @ViewBuilder
    private func reviewBody(
        mid: String,
        workoutRows: [WorkoutSessionOut],
        episodeRows: [EpisodeOut],
        eventRows: [EventOut],
        sleepRows: [SleepEntryOut],
        assessmentRows: [AssessmentOut],
        supplementRows: [SupplementOut]
    ) -> some View {
        let since = LocalDate.now().minusDays(365).description

        // --- Workouts (twin math from ExerciseScreen.swift ↔ web lib/workouts.ts) ------
        let yearWorkouts = workoutRows
            .filter { $0.performed_on >= since && $0.status != "planned" }
        let totalMinutes = yearWorkouts.reduce(0.0) { $0 + sessionMinutes($1) }
        let totalVolume = Int64(yearWorkouts.reduce(0.0) { $0 + sessionVolume($1) }.rounded())
        let totalDistance = yearWorkouts.reduce(0.0) { $0 + sessionDistanceM($1) }
        let topActivity = yearWorkouts
            .reduce(into: [String: Int]()) { counts, s in
                counts[s.activity_type.isEmpty ? "other" : s.activity_type, default: 0] += 1
            }
            .max { $0.value < $1.value }

        // --- Episodes ---------------------------------------------------------------
        let yearEpisodes = episodeRows
            .filter { String($0.started_at.prefix(10)) >= since }
        let topEpisode = yearEpisodes
            .reduce(into: [String: Int]()) { counts, e in counts[e.kind, default: 0] += 1 }
            .max { $0.value < $1.value }
        // Monthly buckets over the last 12 DEVICE-LOCAL months (TWIN: web episodesPerMonth).
        let nowMonth = YearMonth.from(LocalDate.now())
        let monthly: [Int] = (0...11).reversed().map { back in
            let ym = nowMonth.minusMonths(back)
            let key = String(format: "%04d-%02d", ym.year, ym.month) // YYYY-MM
            return yearEpisodes.filter { localMonth($0.started_at) == key }.count
        }
        let firstHalf = monthly.prefix(6).reduce(0, +)
        let secondHalf = monthly.dropFirst(6).reduce(0, +)

        // --- Appointments / sleep / supplements / assessments ------------------------
        let yearEvents = eventRows.filter { $0.scheduled_for >= since }
        let attended = yearEvents.filter { $0.status == "completed" }.count
        let missed = yearEvents.filter { $0.status == "missed" }.count
        let nightsLogged = sleepRows.filter { $0.night_of >= since }.count
        let adherences = supplementRows
            .filter { $0.active }
            .compactMap { $0.adherence_30d }
        let avgAdherence: Int? = adherences.isEmpty
            ? nil
            : Int((adherences.reduce(0.0, +) / Double(adherences.count) * 100).rounded())
        let yearAssessments = assessmentRows.filter { $0.taken_on >= since }.count

        HStack(alignment: .top, spacing: 8) {
            StatCard(label: "Workouts", value: "\(yearWorkouts.count)", icon: "dumbbell", tone: .OCHRE)
            StatCard(label: "Episodes", value: "\(yearEpisodes.count)", icon: "bolt", tone: .CLAY)
        }
        HStack(alignment: .top, spacing: 8) {
            StatCard(label: "Attended", value: "\(attended)", icon: "calendar", tone: .TEAL)
            StatCard(label: "Nights logged", value: "\(nightsLogged)", icon: "moon.zzz", tone: .PLUM)
        }
        HStack(alignment: .top, spacing: 8) {
            StatCard(
                label: "Adherence",
                value: avgAdherence.map { "\($0)%" } ?? "—",
                icon: "pills",
                tone: .SAGE
            )
            StatCard(label: "Assessments", value: "\(yearAssessments)", icon: "sparkles", tone: .STEEL)
        }

        // Highlight sentences — same shapes as the web page.
        let highlights: [String] = {
            var out: [String] = []
            if !yearWorkouts.isEmpty {
                out.append(
                    "\(yearWorkouts.count) workouts — \(Int(totalMinutes.rounded())) minutes" +
                        (topActivity.map { ", mostly \(activityLabelW($0.key).lowercased())" } ?? "") +
                        "."
                )
                if totalVolume > 0 { out.append("\(totalVolume) kg total volume lifted.") }
                if totalDistance > 0 { out.append("\(formatDistanceW(totalDistance)) covered.") }
            }
            if !yearEpisodes.isEmpty, let topEpisode {
                let trend: String
                if firstHalf > 0 && secondHalf < firstHalf {
                    trend = " — trending down in the last six months"
                } else if firstHalf > 0 && secondHalf > firstHalf {
                    trend = " — trending up in the last six months"
                } else {
                    trend = ""
                }
                out.append(
                    "\(yearEpisodes.count) episodes logged, most often " +
                        "\(episodeKindLabel(topEpisode.key).lowercased())\(trend)."
                )
            }
            if attended > 0 {
                out.append(
                    "\(attended) appointment\(attended == 1 ? "" : "s") attended" +
                        (missed > 0 ? " (\(missed) missed)" : "") + "."
                )
            }
            if let avgAdherence {
                out.append("\(avgAdherence)% average adherence across the current regimen.")
            }
            if nightsLogged > 0 { out.append("\(nightsLogged) nights of sleep tracked.") }
            if yearAssessments > 0 {
                out.append("\(yearAssessments) questionnaire\(yearAssessments == 1 ? "" : "s") taken.")
            }
            return out
        }()

        SectionCard("Highlights") {
            if highlights.isEmpty {
                MutedText(
                    "Not enough logged in the last year to summarise yet — workouts, episodes, " +
                        "appointments, sleep and supplements all feed this page."
                )
            } else {
                ForEach(highlights, id: \.self) { h in
                    Text("• \(h)").font(.subheadline)
                }
            }
        }

        Text(
            "Composed on your device from your decrypted records — nothing is precomputed " +
                "or stored."
        )
        .font(.footnote)
        .foregroundStyle(Color.brandMutedFg)
    }
}
