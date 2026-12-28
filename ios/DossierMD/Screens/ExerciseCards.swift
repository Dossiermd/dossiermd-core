import SwiftUI

// Port of android ui/ExerciseScreen.kt (part 2 of 4): the analytics/summary cards shared by
// the Exercise hub sub-pages, PLUS the workout twin math + labels block (the Kotlin file's
// "workout math + labels" section — TWIN of web/src/lib/workouts.ts, keep byte-for-byte).
// The hub screen itself lives in ExerciseScreen.swift; the session editor in
// WorkoutEditor.swift; the GPS route renderers + geo math in RouteMap.swift; the body heat
// map in MuscleBodyMap.swift.
//
// Kotlin file-private helpers that the multi-file split forces across file boundaries
// (trimW/addDaysW/startOfWeekW/formatDurationW/isStrengthW/setFieldsW/ACTIVITY_OPTIONS,
// the unit-system + duration-entry helpers the editor reads, and MUSCLE_LANDMARKS/
// muscleSetStatus for the body map) are `internal` here instead of `private` — everything
// else keeps the Kotlin visibility.

// MARK: - Shared week-summary / stat rows

struct WeekSummaryCard: View {
    let window: [WorkoutSessionOut]
    let goal: WorkoutGoalOut?
    var view: String = "overview"

    var body: some View {
        let weekStart = startOfWeekW(today())
        let week = window.filter { $0.performed_on >= weekStart }
        let minutes = week.reduce(0.0) { $0 + sessionMinutes($1) }
        let volume = week.reduce(0.0) { $0 + sessionVolume($1) }
        let sets = week.reduce(0) { $0 + countedSets($1) }
        let distanceM = week.reduce(0.0) { $0 + sessionDistanceM($1) }
        let minTarget = goal?.weekly_active_minutes_target ?? 150
        let sessTarget = goal?.weekly_sessions_target ?? 3

        SectionCard("This week") {
            HStack(alignment: .center, spacing: 16) {
                MinutesRing(minutes: minutes, target: minTarget)
                VStack(alignment: .leading, spacing: 6) {
                    StatRow(label: "Active minutes", value: "\(Int(minutes.rounded())) / \(minTarget)")
                    StatRow(label: view == "classes" ? "Classes" : "Workouts", value: "\(week.count) / \(sessTarget)")
                    // Type-specific secondary stats.
                    switch view {
                    case "cardio":
                        StatRow(label: "Distance", value: distanceM > 0 ? formatDistanceW(distanceM) : "—")
                    case "classes", "sport":
                        EmptyView()
                    default:
                        StatRow(label: "Working sets", value: "\(sets)")
                        StatRow(label: "Volume", value: volume > 0 ? formatVolumeW(volume, UnitSystemPrefs.system) : "—")
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }
}

fileprivate struct StatRow: View {
    let label: String
    let value: String

    var body: some View {
        HStack {
            MutedText(label)
            Spacer(minLength: 0)
            Text(value)
                .font(.subheadline)
                .fontWeight(.semibold)
        }
    }
}

private struct MinutesRing: View {
    let minutes: Double
    let target: Int

    var body: some View {
        let pct = target > 0 ? min(max(Double(minutes) / Double(target), 0), 1) : 0
        ZStack {
            Canvas { ctx, size in
                let strokeW: CGFloat = 12
                let rect = CGRect(origin: .zero, size: size)
                    .insetBy(dx: 6 + strokeW / 2, dy: 6 + strokeW / 2)
                let center = CGPoint(x: size.width / 2, y: size.height / 2)
                let style = StrokeStyle(lineWidth: strokeW, lineCap: .round)
                ctx.stroke(Path(ellipseIn: rect), with: .color(Color.brandMuted), style: style)
                var arc = Path()
                arc.addArc(
                    center: center,
                    radius: rect.width / 2,
                    startAngle: .degrees(-90),
                    endAngle: .degrees(-90 + 360 * pct),
                    clockwise: false
                )
                ctx.stroke(arc, with: .color(Color.brandPrimary), style: style)
            }
            .frame(width: 120, height: 120)
            .accessibilityLabel("Weekly goal progress ring")
            VStack(spacing: 0) {
                Text("\(Int(minutes.rounded()))")
                    .font(.title3)
                    .fontWeight(.bold)
                MutedText("of \(target) min")
            }
        }
    }
}

// MARK: - Classes-view stats

/// Class-attendance stats over the loaded window (Classes view) — twin of web ClassStatsCard.
struct ClassStatsCard: View {
    let window: [WorkoutSessionOut]

    private func topOf(_ pick: (WorkoutSessionOut) -> String?) -> (String, Int)? {
        var counts: [String: Int] = [:]
        for s in window {
            if let v = pick(s)?.trimmingCharacters(in: .whitespaces), !v.isEmpty {
                counts[v, default: 0] += 1
            }
        }
        return counts.max { $0.value < $1.value }.map { ($0.key, $0.value) }
    }

    var body: some View {
        if !window.isEmpty {
            let weekStart = startOfWeekW(today())
            let thisWeek = window.filter { $0.performed_on >= weekStart }.count
            let monthStart = String(today().prefix(8)) + "01"
            let thisMonth = window.filter { $0.performed_on >= monthStart }.count
            let topClass = topOf { $0.class_name }
            let topStudio = topOf { $0.studio }
            let topInstructor = topOf { $0.instructor }
            SectionCard("Classes") {
                StatRow(label: "Classes logged", value: "\(window.count)")
                StatRow(label: "This week", value: "\(thisWeek)")
                StatRow(label: "This month", value: "\(thisMonth)")
                if let topClass {
                    StatRow(label: "Favourite class", value: "\(topClass.0) · \(topClass.1)×")
                }
                if let topStudio {
                    StatRow(label: "Top studio", value: "\(topStudio.0) · \(topStudio.1)×")
                }
                if let topInstructor {
                    StatRow(label: "Top instructor", value: "\(topInstructor.0) · \(topInstructor.1)×")
                }
            }
        }
    }
}

// MARK: - Day session card

struct SessionCard: View {
    let s: WorkoutSessionOut
    let repo: DossierMDRepository
    let familyId: String
    var onEdit: (() -> Void)? = nil
    var onDelete: (() -> Void)? = nil
    /// Edit is the session editor's launcher (focus return); nil registers nothing.
    var editAnchor: FocusAnchor? = nil

    var body: some View {
        let system = UnitSystemPrefs.system
        let vol = sessionVolume(s)
        // Prefer the route's Tier-0 summary (moving time / distance) for GPS sessions.
        let dist = (s.has_route && s.total_distance_m != nil) ? s.total_distance_m! : sessionDistanceM(s)
        let secs = sessionDurationSeconds(s)
        let elapsedSeconds = sessionDurationSecondsK(s.started_at, s.ended_at, nil, 0)
        let knownMoving = (s.moving_seconds.map { $0 >= 0 } ?? false) || movingTimeLabel(s.source, s.duration_min) == "Moving"
        let timingLabel = knownMoving
            ? movingTimeLabel(s.source, s.duration_min) : "Duration"
        let title = (s.title?.isEmpty == false) ? s.title! : activityLabelW(s.activity_type)
        SectionCard(title) {
            MutedText({
                var line = activityLabelW(s.activity_type)
                if secs > 0 || knownMoving { line += " · \(timingLabel): \(secs == 0 ? "0s" : formatDurationW(secs))" }
                if s.source == "strava" && elapsedSeconds > 0 { line += " · Elapsed: \(formatDurationW(elapsedSeconds))" }
                if dist > 0 { line += " · \(formatDistanceW(dist))" }
                if vol > 0 { line += " · \(formatVolumeW(vol, system)) volume" }
                return line
            }())
            // Attended-class context (studio · with instructor).
            let classLine = [
                s.studio.flatMap { $0.isEmpty ? nil : $0 },
                s.instructor.flatMap { $0.isEmpty ? nil : "with \($0)" },
            ].compactMap { $0 }.joined(separator: " · ")
            if !classLine.isEmpty { MutedText(classLine) }
            ForEach(s.exercises) { ex in
                HStack {
                    Text(ex.name).font(.subheadline)
                    Spacer(minLength: 0)
                    MutedText(summarizeExercise(ex, system))
                }
            }
            if s.has_route {
                RouteSection(repo: repo, familyId: familyId, s: s)
            }
            if let notes = s.notes, !notes.isEmpty { MutedText("“\(notes)”") }
            if let onEdit, let onDelete {
                HStack(spacing: 8) {
                    Button { onEdit() } label: {
                        Text("Edit").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .focusReturnTarget(editAnchor)
                    .accessibilityIdentifier("workout-edit")
                    Button { onDelete() } label: {
                        Text("Delete").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                }
            }
        }
    }
}

// MARK: - Recent-workouts feed

/// Feed icon per activity family. Decorative — the row text carries the meaning.
private func activityFamilyIcon(_ activityType: String) -> String {
    switch activityView(activityType) {
    case "cardio": return "figure.run"
    case "classes": return "figure.mind.and.body"
    case "sport": return "soccerball"
    default: return "dumbbell"
    }
}

/// "Recent workouts" feed: reverse-chron sessions over the fetched window, capped
/// at 10 with "Show more" (+10). Each row: activity icon, title, date · duration · volume or
/// distance, and a PR-count badge (sessionPrCounts vs the full history). Tapping a row jumps
/// the day navigator to that date.
struct RecentWorkoutsCard: View {
    let window: [WorkoutSessionOut]
    let history: [WorkoutSessionOut]
    let onPick: (String) -> Void

    @State private var shown = 10

    var body: some View {
        let feed = window.sorted { $0.performed_on > $1.performed_on }
        if !feed.isEmpty {
            // ONE pass over the history for every row's badge (see sessionPrCounts) — a
            // per-row rescan would be O(rows × history × sets) in body.
            let prCounts = sessionPrCounts(history)
            SectionCard("Recent workouts") {
                ForEach(feed.prefix(shown)) { s in
                    feedRow(s, prCount: prCounts[s.id] ?? 0)
                    Divider().overlay(Color.brandBorder)
                }
                if feed.count > shown {
                    Button { shown += 10 } label: {
                        Text("Show more (\(feed.count - shown) older)").frame(maxWidth: .infinity)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func feedRow(_ s: WorkoutSessionOut, prCount: Int) -> some View {
        let mins = sessionMinutes(s)
        let dist = (s.has_route && s.total_distance_m != nil) ? s.total_distance_m! : sessionDistanceM(s)
        let vol = sessionVolume(s)
        Button { onPick(s.performed_on) } label: {
            HStack(spacing: 10) {
                Image(systemName: activityFamilyIcon(s.activity_type))
                    .foregroundStyle(Color.brandMutedFg)
                    .accessibilityHidden(true) // decorative; the subtitle names the activity
                VStack(alignment: .leading, spacing: 2) {
                    Text((s.title?.isEmpty == false) ? s.title! : activityLabelW(s.activity_type))
                        .font(.subheadline)
                        .fontWeight(.medium)
                        .foregroundStyle(Color.primary)
                    MutedText({
                        var line = fmtDate(s.performed_on)
                        if mins > 0 { line += " · \(formatDurationW(sessionDurationSeconds(s)))" }
                        if dist > 0 { line += " · \(formatDistanceW(dist))" }
                        else if vol > 0 { line += " · \(formatVolumeW(vol, UnitSystemPrefs.system))" }
                        return line
                    }())
                }
                Spacer(minLength: 0)
                if prCount > 0 {
                    Text("\(prCount) PR\(prCount == 1 ? "" : "s")")
                        .font(.caption)
                        .fontWeight(.semibold)
                        .foregroundStyle(toneColor(.SAGE))
                        .accessibilityLabel("\(prCount) personal record\(prCount == 1 ? "" : "s") in this workout")
                }
            }
            .padding(.vertical, 6)
        }
        .buttonStyle(.plain)
    }
}

// MARK: - Trend / progression cards

struct VolumeTrendCard: View {
    let window: [WorkoutSessionOut]
    let day: String
    let trendDays: Int
    let range: TimeRangeSel
    var view: String = "overview"
    let onRangeChange: (TimeRangeSel) -> Void

    var body: some View {
        let cardio = view == "cardio"
        let system = UnitSystemPrefs.system
        // Calendar-bucketed: every day in the range is a bucket (zero days
        // included), aggregated to Mon-based weeks past 60 days so the bars stay readable.
        // Values are the display unit (volume display-converts like every weight; distance km).
        let weekly = trendDays > 60
        let buckets: [(String, Double)] = {
            var byDay: [String: Double] = [:]
            for s in window {
                let v = cardio ? sessionDistanceM(s) / 1000.0 : kgToDisplayWeight(sessionVolume(s), system)
                byDay[s.performed_on, default: 0.0] += v
            }
            let daily: [(String, Double)] = (0..<trendDays).map { i in
                let d = addDaysW(day, -Int64(trendDays - 1 - i))
                return (d, byDay[d] ?? 0.0)
            }
            if !weekly { return daily }
            var byWeek: [String: Double] = [:]
            for (d, v) in daily { byWeek[startOfWeekW(d), default: 0.0] += v }
            return byWeek.map { ($0.key, $0.value) }.sorted { $0.0 < $1.0 }
        }()
        let unit = cardio ? "km" : weightUnitW(system)
        SectionCard((cardio ? "Distance" : "Training volume") + " — last \(trendDays) days") {
            TimeRangeChips(value: range, onChange: onRangeChange)
            let values = buckets.map(\.1)
            if !values.contains(where: { $0 > 0.0 }) {
                MutedText(cardio ? "Log cardio to see your distance trend." : "Log strength workouts to see your volume trend.")
            } else {
                let maxV = (values.max().map { $0 > 0.0 ? $0 : 1.0 }) ?? 1.0
                let fmtV: (Double) -> String = { v in cardio ? String(format: "%.1f", v) : String(Int(v.rounded())) }
                let bucketWord = weekly ? "week" : "day"
                HStack(alignment: .center, spacing: 6) {
                    // Y axis: max + zero tick labels, titled with the unit below the chart.
                    VStack(alignment: .trailing) {
                        MutedText(fmtV(maxV))
                        Spacer(minLength: 0)
                        MutedText("0")
                    }
                    .frame(width: 44, height: 120)
                    Canvas { ctx, size in
                        let w = size.width
                        let h = size.height
                        let n = values.count
                        let bw = n > 0 ? w / CGFloat(n) : w
                        for (i, v) in values.enumerated() {
                            let barH = CGFloat(v / maxV) * h
                            if barH > 0 {
                                ctx.fill(
                                    Path(CGRect(x: CGFloat(i) * bw + bw * 0.15, y: h - barH, width: bw * 0.7, height: barH)),
                                    with: .color(Color.brandPrimary)
                                )
                            }
                        }
                    }
                    .frame(height: 120)
                    .frame(maxWidth: .infinity)
                    .accessibilityLabel(
                        (cardio ? "Distance chart" : "Training volume chart")
                            + ": \(buckets.count) \(bucketWord)s, peak \(fmtV(maxV)) \(unit) per \(bucketWord)"
                    )
                }
                // X axis: first/last bucket dates under the bars.
                if let first = buckets.first, let last = buckets.last {
                    HStack {
                        Spacer().frame(width: 44)
                        MutedText(first.0)
                        Spacer(minLength: 0)
                        MutedText(last.0)
                    }
                }
                MutedText(
                    (cardio ? "Distance (\(unit))" : "Volume (\(unit))")
                        + " per \(bucketWord) · Date" + (weekly ? " (week starting)" : "")
                )
            }
        }
    }
}

/// nouta-style per-exercise progression + PRs: pick an exercise, see its estimated-1RM
/// climb and your personal records. Mirrors the web ExerciseProgressCard.
struct ExerciseProgressCard: View {
    let sessions: [WorkoutSessionOut]
    @State private var selected = ""

    init(sessions: [WorkoutSessionOut]) {
        self.sessions = sessions
    }

    var body: some View {
        let names = exerciseNamesIn(sessions)
        if !names.isEmpty {
            let active = names.contains(selected) ? selected : names[0]
            let prog = exerciseProgression(sessions, active)
            let prs = exercisePRs(sessions, active)
            // PR stats display-convert into the viewer's unit system; stored kg.
            let system = UnitSystemPrefs.system
            let w: (Double) -> String = { kg in "\(trimW(kgToDisplayWeight(kg, system))) \(weightUnitW(system))" }

            SectionCard("Exercise progress") {
                ChipRow(options: names.map { ($0, $0) }, selected: active) { selected = $0 }
                if prs.hasWeight {
                    StatRow(label: "Best weight", value: prs.bestWeight > 0 ? "\(w(prs.bestWeight)) × \(prs.bestWeightReps)" : "—")
                    StatRow(label: "Best estimated 1RM", value: prs.bestE1RM > 0 ? w(prs.bestE1RM) : "—")
                    StatRow(label: "Best session volume", value: prs.bestVolume > 0 ? formatVolumeW(prs.bestVolume, system) : "—")
                    StatRow(label: "Best reps", value: prs.bestReps > 0 ? "\(prs.bestReps)\(prs.bestRepsWeight > 0 ? " @ \(w(prs.bestRepsWeight))" : "")" : "—")
                } else {
                    StatRow(label: "Best reps", value: prs.bestReps > 0 ? "\(prs.bestReps)" : "—")
                    StatRow(label: "Best session volume", value: prs.bestVolume > 0 ? formatVolumeW(prs.bestVolume, system) : "—")
                }
                if prog.count >= 2 {
                    // Trend chip: latest vs the closest point ≥ 30 days older
                    // (fallback: the earliest point), so a dense week can't fake a "trend".
                    let metricOf: (ProgPoint) -> Double = { p in prs.hasWeight ? p.e1rm : Double(p.topReps) }
                    let latest = prog.last!
                    let baseline = progressTrendBaseline(prog) ?? latest
                    let up = metricOf(latest) >= metricOf(baseline)
                    let latestLabel = prs.hasWeight
                        ? "\(trimW(kgToDisplayWeight(metricOf(latest), system))) \(weightUnitW(system))"
                        : trimW(metricOf(latest))
                    HStack {
                        MutedText(prs.hasWeight ? "Estimated 1RM over time" : "Top set reps over time")
                        Spacer(minLength: 0)
                        Text((up ? "↑ " : "↓ ") + latestLabel)
                            .font(.caption)
                            .fontWeight(.semibold)
                            .foregroundStyle(toneColor(up ? .SAGE : .CLAY))
                            .accessibilityLabel("Latest \(latestLabel), \(up ? "up" : "down") vs \(fmtDate(baseline.date))")
                    }
                    let pts = prog.enumerated().map { i, p in
                        MeasurementOut(
                            id: "prog-\(i)",
                            member_id: "",
                            metric_type: "other",
                            unit: nil,
                            measured_at: "\(p.date)T12:00:00",
                            // Chart in the display unit so the axis label reads true.
                            value: prs.hasWeight ? kgToDisplayWeight(p.e1rm, system) : Double(p.topReps),
                            value2: nil,
                            notes: nil,
                            source: "manual",
                            custom_metric: active
                        )
                    }
                    MeasurementChart(
                        points: pts,
                        refLow: nil,
                        refHigh: nil,
                        yLabel: prs.hasWeight ? "Est. 1RM (\(weightUnitW(system)))" : "Top set reps",
                        trendCaption: true
                    )
                } else {
                    MutedText("Log this exercise on another day to see a progression trend.")
                }
            }
        }
    }
}

// MARK: - Per-muscle volume / weekly sets

@ViewBuilder
private func muscleBarRow(label: String, trailing: String, fraction: Double, color: Color, height: CGFloat) -> some View {
    VStack(alignment: .leading, spacing: 3) {
        HStack {
            Text(label).font(.subheadline)
            Spacer(minLength: 0)
            MutedText(trailing)
        }
        WorkoutBar(fraction: fraction, color: color, height: height)
    }
    .padding(.vertical, 3)
}

/// Simple horizontal progress bar over a muted track (the inline Compose Box pair).
struct WorkoutBar: View {
    let fraction: Double
    var color: Color = .brandPrimary
    var height: CGFloat = 6

    var body: some View {
        GeometryReader { g in
            ZStack(alignment: .leading) {
                RoundedRectangle(cornerRadius: height / 2).fill(Color.brandMuted)
                RoundedRectangle(cornerRadius: height / 2)
                    .fill(color)
                    .frame(width: g.size.width * CGFloat(min(max(fraction, 0), 1)))
            }
        }
        .frame(height: height)
        .accessibilityHidden(true) // the numbers are already shown as adjacent text
    }
}

private func muscleLabel(_ m: String) -> String {
    let s = m.replacingOccurrences(of: "_", with: " ")
    guard let f = s.first else { return s }
    return String(f).uppercased() + s.dropFirst()
}

struct MuscleVolumeCard: View {
    let sessions: [WorkoutSessionOut]
    let catalog: [ExerciseCatalogItemOut]
    let days: Int

    var body: some View {
        let rows = volumeByMuscle(sessions, catalog)
        if !rows.isEmpty {
            let system = UnitSystemPrefs.system
            let maxV = max(rows[0].1, 1.0)
            SectionCard("Volume by muscle · \(days)d") {
                ForEach(rows, id: \.0) { m, v in
                    muscleBarRow(
                        label: muscleLabel(m),
                        trailing: formatVolumeW(v, system),
                        fraction: v / maxV,
                        color: .brandPrimary,
                        height: 6
                    )
                }
            }
        }
    }
}

/// Weekly hard sets per muscle vs volume landmarks (MEV → MRV): the body heat map
/// above a bar per muscle coloured by whether the week's sets are below maintenance,
/// productive, or past recoverable volume. Twin: web ExercisePage MuscleSetsCard.
struct MuscleSetsCard: View {
    let sessions: [WorkoutSessionOut]
    let catalog: [ExerciseCatalogItemOut]

    var body: some View {
        let weekStart = startOfWeekW(today())
        let rows = setsByMuscle(sessions.filter { $0.performed_on >= weekStart }, catalog)
        if !rows.isEmpty {
            let scaleMax = max(
                rows.map { max($0.1, Double(MUSCLE_LANDMARKS[$0.0.lowercased()]?.1 ?? 0)) }.max() ?? 0,
                12.0
            )
            SectionCard("Weekly sets by muscle") {
                // Body heat map above the bars — the bars keep the exact numbers.
                MuscleBodyMap(sets: rows)
                ForEach(rows, id: \.0) { m, sets in
                    let status = muscleSetStatus(m, sets)
                    // Tone per status matches the web MUSCLE_TONE (ochre low / sage optimal /
                    // clay over — Android fell back to Material tertiary/error).
                    let barColor: Color = {
                        switch status {
                        case "low": return toneColor(.OCHRE)
                        case "optimal": return toneColor(.SAGE)
                        case "high": return toneColor(.CLAY)
                        default: return .brandPrimary
                        }
                    }()
                    let word: String = {
                        switch status {
                        case "low": return "below MEV"
                        case "optimal": return "optimal"
                        case "high": return "over MRV"
                        default: return ""
                        }
                    }()
                    muscleBarRow(
                        label: muscleLabel(m),
                        trailing: trimW(sets) + " sets" + (word.isEmpty ? "" : " · \(word)"),
                        fraction: sets / scaleMax,
                        color: barColor,
                        height: 8
                    )
                }
                MutedText("MEV = minimum sets to grow, MRV = most you can recover from. Aim to sit between them.")
            }
        }
    }
}

// MARK: - Consistency / load / PR / breakdown cards

/// Training-consistency card (Overview) — the headline is "Weeks on target" (consecutive ISO
/// weeks meeting the weekly-sessions goal); the day streak stays as a secondary
/// stat. Twin: web ExercisePage TrainingCalendarCard (mobile omits the heatmap grid; the
/// streak stats carry the signal).
struct TrainingCalendarCard: View {
    let sessions: [WorkoutSessionOut]
    var goal: WorkoutGoalOut? = nil

    var body: some View {
        let trained = trainingDaysK(sessions).count
        if trained > 0 {
            let streak = workoutStreak(sessions, today())
            let target = goal?.weekly_sessions_target ?? 3
            let weeksOnTarget = weeklyGoalStreak(sessions, target, today())
            SectionCard("Training consistency") {
                HStack {
                    StatTileK("\(weeksOnTarget)", "weeks on target")
                    Spacer(minLength: 0)
                    StatTileK("\(streak.current)", "day streak")
                    Spacer(minLength: 0)
                    StatTileK("\(streak.longest)", "longest")
                    Spacer(minLength: 0)
                    StatTileK("\(trained)", "days trained")
                }
                MutedText("A week counts when it hits your \(target)-workout goal.")
            }
        }
    }
}

/// Training-load card (Overview/Strength): acute 7-day sRPE load, the acute:chronic
/// workload ratio as a toned pill, and one plain-language sentence. Shows "Building your
/// baseline" (no ratio) until 21 days of history exist. Twin math: `acwr`/`acwrLabel`.
struct TrainingLoadCard: View {
    let sessions: [WorkoutSessionOut]

    var body: some View {
        if !sessions.isEmpty {
            let a = acwr(sessions, today())
            if a.acuteLoad > 0 || a.chronicWeeklyLoad > 0 {
                let ratioTone: Tone = {
                    guard let r = a.ratio else { return .STEEL }
                    if r < 0.8 { return .STEEL }
                    if r <= 1.3 { return .SAGE }
                    if r <= 1.5 { return .OCHRE }
                    return .CLAY
                }()
                SectionCard("Training load") {
                    HStack {
                        StatTileK("\(Int(a.acuteLoad))", "7-day load")
                        Spacer(minLength: 0)
                        StatTileK("\(Int(a.chronicWeeklyLoad))", "weekly baseline")
                        Spacer(minLength: 0)
                        if !a.building, let ratio = a.ratio {
                            Text("\(trimW(ratio))×")
                                .font(.caption)
                                .fontWeight(.semibold)
                                .foregroundStyle(toneColor(ratioTone))
                                .padding(.horizontal, 10)
                                .padding(.vertical, 4)
                                .background(Capsule().fill(toneColor(ratioTone).opacity(0.15)))
                                .accessibilityLabel("This week's load is \(trimW(ratio)) times your 4-week average")
                        }
                    }
                    Text(a.label).font(.subheadline)
                    MutedText("Load = session minutes × effort (RPE). The ratio compares this week to your 4-week baseline.")
                }
            }
        }
    }
}

struct StatTileK: View {
    let big: String
    let small: String

    init(_ big: String, _ small: String) {
        self.big = big
        self.small = small
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(big)
                .font(.system(.title3, design: .serif))
                .fontWeight(.bold)
            MutedText(small)
        }
    }
}

/// Cardio personal-record board — twin of web CardioPRCard.
struct CardioPRCard: View {
    let sessions: [WorkoutSessionOut]

    var body: some View {
        let pr = cardioPRs(sessions)
        if !sessions.isEmpty && pr.longestDistanceM > 0 {
            SectionCard("Personal records") {
                StatRow(label: "Longest distance", value: formatDistanceW(pr.longestDistanceM))
                StatRow(label: "Fastest pace", value: pr.fastestPaceSecPerKm.map { formatPaceW(1000.0, $0) } ?? "—")
                StatRow(label: "Most climb", value: "\(Int(pr.mostElevationM.rounded())) m")
                StatRow(label: "Longest time", value: formatDurationW(pr.longestDurationSec))
                StatRow(label: "Biggest week", value: formatDistanceW(pr.biggestWeekM))
            }
        }
    }
}

/// Activity-type breakdown (Sport & other view) — twin of web SportBreakdownCard.
struct SportBreakdownCard: View {
    let sessions: [WorkoutSessionOut]

    var body: some View {
        let rows = activityBreakdown(sessions)
        if !rows.isEmpty {
            let maxMin = max(rows[0].1, 1)
            SectionCard("By activity") {
                ForEach(rows, id: \.0) { activity, minutes, count in
                    muscleBarRow(
                        label: activityLabelW(activity),
                        trailing: "\(Int(minutes.rounded())) min · \(count)×",
                        fraction: Double(minutes) / Double(maxMin),
                        color: .brandPrimary,
                        height: 6
                    )
                }
            }
        }
    }
}

// MARK: - Person-page summary card

/// Compact per-person exercise summary for the person screen.
struct PersonExerciseCard: View {
    let window: [WorkoutSessionOut]
    let goal: WorkoutGoalOut?
    let onOpen: () -> Void

    var body: some View {
        SectionCard("Exercise") {
            if window.isEmpty {
                MutedText("No workouts logged yet.")
            } else {
                let weekStart = startOfWeekW(today())
                let week = window.filter { $0.performed_on >= weekStart }
                let minutes = week.reduce(0.0) { $0 + sessionMinutes($1) }
                let minTarget = goal?.weekly_active_minutes_target ?? 150
                let sessTarget = goal?.weekly_sessions_target ?? 3
                Text("\(week.count) / \(sessTarget) workouts this week")
                    .font(.headline)
                    .fontWeight(.semibold)
                MutedText("\(Int(minutes.rounded())) / \(minTarget) active minutes")
                ForEach(window.sorted { $0.performed_on > $1.performed_on }.prefix(3)) { s in
                    let dist = sessionDistanceM(s)
                    let vol = sessionVolume(s)
                    RowItem(
                        title: (s.title?.isEmpty == false) ? s.title! : activityLabelW(s.activity_type),
                        subtitle: {
                            var line = fmtDate(s.performed_on)
                            if dist > 0 { line += " · \(formatDistanceW(dist))" }
                            if vol > 0 { line += " · \(formatVolumeW(vol, UnitSystemPrefs.system))" }
                            if dist == 0.0 && vol == 0.0 { line += " · \(formatDurationW(sessionDurationSeconds(s)))" }
                            return line
                        }()
                    )
                }
            }
            Button { onOpen() } label: {
                Text("Open Exercise").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
        }
    }
}

// MARK: - workout math + labels (port of web/src/lib/workouts.ts, via Kotlin ExerciseScreen.kt)

// TWIN: web `web/src/lib/workouts.ts` `ACTIVITY_LABELS` — keep the keys identical.
let ACTIVITY_OPTIONS: [(String, String)] = [
    ("strength_training", "Strength / resistance"),
    ("bodyweight", "Bodyweight / calisthenics"),
    ("crossfit", "CrossFit / WOD"),
    ("functional", "Functional"),
    ("hiit", "HIIT"),
    ("cardio", "Cardio / aerobic"),
    ("running", "Running"),
    ("walking", "Walking"),
    ("cycling", "Cycling"),
    ("swimming", "Swimming"),
    ("rowing", "Rowing"),
    ("yoga", "Yoga"),
    ("pilates", "Pilates"),
    ("stretching", "Stretching"),
    ("mobility", "Mobility"),
    ("mixed", "Mixed"),
    ("sport", "Sport"),
    ("other", "Other"),
]

func activityLabelW(_ t: String) -> String {
    ACTIVITY_OPTIONS.first { $0.0 == t }?.1 ?? t.replacingOccurrences(of: "_", with: " ")
}

// --- exercise "views" (the nav hub sub-pages) ------------------------------
// TWIN: web `web/src/lib/workouts.ts` `activityView`/`EXERCISE_VIEWS`/`defaultActivityForView` —
// keep the mapping identical. Every activity_type maps to exactly one view; "overview" spans all.
let EXERCISE_VIEWS: [(String, String)] = [
    ("overview", "Overview"),
    ("strength", "Strength"),
    ("cardio", "Cardio"),
    ("classes", "Classes"),
    ("sport", "Sport & other"),
]
private let CARDIO_ACTIVITIES: Set<String> = ["cardio", "running", "walking", "cycling", "swimming", "rowing", "hiit"]
private let CLASS_ACTIVITIES: Set<String> = ["yoga", "pilates", "stretching", "mobility"]
private let SPORT_ACTIVITIES: Set<String> = ["sport", "mixed", "other"]

/// Which type view a session/routine's activity_type belongs to (else "strength" catch-all).
func activityView(_ activityType: String?) -> String {
    let t = (activityType ?? "").lowercased()
    if CARDIO_ACTIVITIES.contains(t) { return "cardio" }
    if CLASS_ACTIVITIES.contains(t) { return "classes" }
    if SPORT_ACTIVITIES.contains(t) { return "sport" }
    return "strength"
}

/// Default activity_type to pre-fill the logger with for a given view.
func defaultActivityForView(_ view: String) -> String {
    switch view {
    case "cardio": return "cardio"
    case "classes": return "yoga"
    case "sport": return "sport"
    default: return "strength_training"
    }
}

func isStrengthW(_ mt: String) -> Bool {
    mt == "weight_reps" || mt == "weighted_bodyweight" || mt == "assisted_bodyweight"
}

func setFieldsW(_ mt: String) -> Set<String> {
    switch mt {
    case "weight_reps", "weighted_bodyweight", "assisted_bodyweight": return ["weight", "reps"]
    case "bodyweight_reps", "reps_only": return ["reps"]
    case "duration": return ["duration"]
    case "distance_duration": return ["distance", "duration"]
    default: return ["weight", "reps"]
    }
}

func measurementTypeLabelW(_ mt: String) -> String {
    switch mt {
    case "weight_reps": return "Weight × reps"
    case "bodyweight_reps": return "Bodyweight reps"
    case "weighted_bodyweight": return "Weighted bodyweight"
    case "assisted_bodyweight": return "Assisted bodyweight"
    case "reps_only": return "Reps"
    case "duration": return "Duration"
    case "distance_duration": return "Distance + duration"
    default: return mt.replacingOccurrences(of: "_", with: " ")
    }
}

func isCounted(_ s: WorkoutSetDto) -> Bool {
    s.completed && s.set_type != "warmup"
}

private func setVolume(_ s: WorkoutSetDto) -> Double {
    if !isCounted(s) { return 0.0 }
    let w = s.weight ?? 0.0
    let r = Double(s.reps ?? 0)
    return (w > 0 && r > 0) ? w * r : 0.0
}

func sessionVolume(_ s: WorkoutSessionOut) -> Double {
    s.exercises.reduce(0.0) { acc, ex in acc + ex.sets.reduce(0.0) { $0 + setVolume($1) } }
}

private func countedSets(_ s: WorkoutSessionOut) -> Int {
    s.exercises.reduce(0) { acc, ex in acc + ex.sets.filter { isCounted($0) }.count }
}

/// Exact seconds: route (including zero) → Strava duration (including zero) → positive
/// span → positive explicit duration → completed sets. TWIN: web workouts.ts / Android
/// ExerciseScreen.kt sessionDurationSecondsK; report_share.py duration_seconds.
/// Naive timestamps are UTC; truncate each instant to milliseconds before subtraction.
/// The minutes-to-seconds conversion is normalised to whole milliseconds.
func sessionDurationSecondsK(
    _ startedAt: String?, _ endedAt: String?, _ durationMin: Double?, _ completedSetSeconds: Int,
    _ source: String = "manual", _ movingSeconds: Int? = nil
) -> Double {
    if let movingSeconds, movingSeconds >= 0 { return Double(movingSeconds) }
    let explicit = durationMin.flatMap { $0 >= 0 ? ($0 * 60000).rounded(.toNearestOrAwayFromZero) / 1000 : nil }
    if source == "strava", let explicit, explicit.isFinite, explicit >= 0 { return explicit }
    if let startedAt, let endedAt, let start = workoutInstantMillisW(startedAt), let end = workoutInstantMillisW(endedAt) {
        let seconds = Double(end - start) / 1000.0
        if seconds.isFinite && seconds > 0 { return seconds }
    }
    if let explicit, explicit.isFinite, explicit > 0 { return explicit }
    return Double(max(0, completedSetSeconds))
}

func workoutInstantMillisW(_ value: String) -> Int64? {
    var instant = value
    if instant.range(of: "(?:Z|[+-][0-9]{2}:?[0-9]{2})$", options: [.regularExpression, .caseInsensitive]) == nil {
        instant += "Z"
    }
    // Truncate the ISO fraction before parsing, including before epoch zero. isoMillis
    // then rounds only floating-point representation error of an already whole millisecond.
    if let fraction = instant.range(of: "\\.[0-9]{4,}", options: .regularExpression) {
        instant.replaceSubrange(fraction, with: String(instant[fraction].prefix(4)))
    }
    return isoMillis(instant)
}

func sessionDurationMinutesK(
    _ startedAt: String?, _ endedAt: String?, _ durationMin: Double?, _ completedSetSeconds: Int,
    _ source: String = "manual", _ movingSeconds: Int? = nil
) -> Double {
    sessionDurationSecondsK(startedAt, endedAt, durationMin, completedSetSeconds, source, movingSeconds) / 60.0
}

// TWIN: web workouts.ts / Android ExerciseScreen.kt movingTimeLabel.
func movingTimeLabel(_ source: String, _ durationMin: Double?) -> String {
    if source == "strava", let durationMin, (durationMin * 60).isFinite, durationMin >= 0 { return "Moving" }
    return "Moving (estimated)"
}

func sessionDurationSeconds(_ s: WorkoutSessionOut) -> Double {
    let secs = s.exercises.reduce(0) { acc, ex in
        acc + ex.sets.reduce(0) { $0 + ($1.completed ? max(0, $1.duration_seconds ?? 0) : 0) }
    }
    return sessionDurationSecondsK(s.started_at, s.ended_at, s.duration_min, secs, s.source, s.moving_seconds)
}

func sessionMinutes(_ s: WorkoutSessionOut) -> Double { sessionDurationSeconds(s) / 60.0 }

// Set-level distances win; GPS-imported sessions usually carry only the Tier-0
// route summary — fall back to it (TWIN: web/Android sessionDistanceM).
func sessionDistanceM(_ s: WorkoutSessionOut) -> Double {
    let m = s.exercises.reduce(0.0) { acc, ex in
        acc + ex.sets.reduce(0.0) { $0 + ($1.completed ? ($1.distance_m ?? 0.0) : 0.0) }
    }
    if m > 0 { return m }
    return s.total_distance_m ?? 0.0
}

private func estimate1RM(_ weight: Double, _ reps: Int) -> Double {
    if weight <= 0 || reps <= 0 { return 0.0 }
    if reps == 1 { return weight }
    return weight * (1 + Double(min(reps, 12)) / 30.0)
}

// --- unit system: kg ↔ lb. Weights are STORED in kg; lb is display-only. --------
// TWIN: web `web/src/lib/workouts.ts` KG_PER_LB / plateBreakdown / warmupLadder.

let KG_PER_LB = 0.45359237

func weightUnitW(_ system: String) -> String {
    system == "imperial" ? "lb" : "kg"
}

/// Display value: imperial → lb rounded to 0.5; metric → kg rounded to 0.25.
func kgToDisplayWeight(_ kg: Double, _ system: String) -> Double {
    system == "imperial" ? (kg / KG_PER_LB * 2).rounded() / 2.0 : (kg * 4).rounded() / 4.0
}

/// TWIN: web `displayToKg` / Android `displayWeightToKg`. Keep entered kg exact; only the
/// lb conversion rounds to 3 dp so the same imperial input stores identical kg on each client.
func displayWeightToKg(_ v: Double, _ system: String) -> Double {
    system == "imperial" ? (v * KG_PER_LB * 1000).rounded() / 1000.0 : v
}

/// Volume totals display-convert whole (no plate rounding) — "8400 kg" / "18519 lb".
func formatVolumeW(_ kg: Double, _ system: String) -> String {
    system == "imperial" ? "\(Int((kg / KG_PER_LB).rounded())) lb" : "\(Int(kg.rounded())) kg"
}

/// Plate maths: metric bar 20 kg, plates/side 25/20/15/10/5/2.5/1.25; imperial
/// bar 45 lb, plates/side 45/35/25/10/5/2.5 (computed in lb). Greedy per-side breakdown +
/// the non-loadable remainder.
struct PlateBreakdownK {
    let unit: String
    let bar: Double
    let perSide: [Double]
    let remainder: Double
}

func plateBreakdown(_ targetKg: Double, _ unitSystem: String) -> PlateBreakdownK {
    let imperial = unitSystem == "imperial"
    let bar = imperial ? 45.0 : 20.0
    let plates = imperial ? [45.0, 35.0, 25.0, 10.0, 5.0, 2.5] : [25.0, 20.0, 15.0, 10.0, 5.0, 2.5, 1.25]
    // Canonical (web `plateBreakdown`/`platesPerSide` twin — keep identical): the kg target
    // is SNAPPED to the display grid (0.5 lb / 0.25 kg, the same grid kgToDisplayWeight
    // rounds to) BEFORE the greedy loop, so a stored kg that round-trips fractionally below
    // an entered lb weight (225 lb → 102.058 kg → 224.99938 lb) still loads exactly; the
    // greedy loop then re-rounds the running per-side remainder to 2 dp after each plate.
    let target = kgToDisplayWeight(targetKg, unitSystem)
    var side = max((target - bar) / 2, 0.0)
    var out: [Double] = []
    for p in plates {
        let count = Int(floor(side / p))
        if count > 0 {
            for _ in 0..<count { out.append(p) }
            side = ((side - Double(count) * p) * 100).rounded() / 100.0
        }
    }
    return PlateBreakdownK(unit: imperial ? "lb" : "kg", bar: bar, perSide: out, remainder: side)
}

/// Warm-up ladder: bar×10, 40%×8, 60%×5, 80%×3 of the working weight (incl. bar),
/// each rounded to the smallest plate step (2.5 kg / 5 lb); steps at/below the bar or
/// at/above the working weight are dropped. Weights return in canonical kg.
struct WarmupStepK {
    let weightKg: Double
    let reps: Int
}

func warmupLadder(_ workingKg: Double, _ unitSystem: String) -> [WarmupStepK] {
    if workingKg <= 0 { return [] }
    let imperial = unitSystem == "imperial"
    let bar = imperial ? 45.0 : 20.0
    let step = imperial ? 5.0 : 2.5
    let working = imperial ? workingKg / KG_PER_LB : workingKg
    // Imperial warm-up weights round to 3 dp canonical kg (web `warmupLadder` toKg twin).
    let toKg: (Double) -> Double = { v in imperial ? (v * KG_PER_LB * 1000).rounded() / 1000.0 : v }
    var out: [WarmupStepK] = []
    if bar < working { out.append(WarmupStepK(weightKg: toKg(bar), reps: 10)) }
    for (pct, reps) in [(0.4, 8), (0.6, 5), (0.8, 3)] {
        let w = (working * pct / step).rounded() * step
        if w > bar && w < working { out.append(WarmupStepK(weightKg: toKg(w), reps: reps)) }
    }
    return out
}

// --- weekly-goal streak + training load / ACWR — twin math shared
// with the feed cards; kept here so TwinLogicTests can pin parity with the web.

/// Consecutive ISO weeks with ≥ target sessions, counting back from the current week if it
/// already meets target, else from last week. A degenerate target falls back to the WHO-ish
/// default of 3 (web parity). TWIN: web `weeklyGoalStreak`.
func weeklyGoalStreak(_ sessions: [WorkoutSessionOut], _ weeklyTarget: Int, _ todayIso: String) -> Int {
    let target = weeklyTarget > 0 ? weeklyTarget : 3
    var counts: [String: Int] = [:]
    for s in sessions { counts[startOfWeekW(s.performed_on), default: 0] += 1 }
    var week = startOfWeekW(todayIso)
    if (counts[week] ?? 0) < target { week = addDaysW(week, -7) }
    var streak = 0
    while (counts[week] ?? 0) >= target {
        streak += 1
        week = addDaysW(week, -7)
    }
    return streak
}

/// Mean RPE of the completed working/failure/amrap sets; fallback 6 when none carry RPE.
func avgSessionRpe(_ s: WorkoutSessionOut) -> Double {
    let rpes = s.exercises.flatMap { $0.sets }
        .filter { $0.completed && ["working", "failure", "amrap"].contains($0.set_type) }
        .compactMap { st in st.rpe.flatMap { $0 > 0 ? $0 : nil } }
    return rpes.isEmpty ? 6.0 : rpes.reduce(0.0, +) / Double(rpes.count)
}

/// Session load = duration (min, UNROUNDED — web `sessionLoad` twin uses the float minutes,
/// so an int-rounded product would drift ACWR ratios across clients) × mean RPE.
func sessionLoad(_ s: WorkoutSessionOut) -> Double {
    let mins = sessionMinutes(s)
    return mins > 0 ? mins * avgSessionRpe(s) : 0.0
}

struct AcwrK {
    let acuteLoad: Double
    let chronicWeeklyLoad: Double
    let ratio: Double?
    let building: Bool
    let label: String
}

/// Plain-language sentence for an ACWR ratio (null ratio / still-building → the baseline
/// line). TWIN: web `acwrLabel(ratio, building)` — keep the band edges + copy identical.
func acwrLabel(_ ratio: Double?, _ building: Bool) -> String {
    if building || ratio == nil { return "Building your baseline" }
    let r = ratio!
    if r < 0.8 { return "Easy week — load well below your normal" }
    if r <= 1.3 { return "Productive zone — load matches what you're adapted to" }
    if r <= 1.5 { return "Ramping fast — watch recovery" }
    return "Spike — big jump vs your baseline"
}

/// Acute (7-day) vs chronic (28-day ÷ 4) sRPE load, anchored on `todayIso`. The ratio is
/// null only when chronic load < 1; `building` (< 21 days of history) separately drives the
/// "Building your baseline" label — the UI hides the ratio pill while building. TWIN: web
/// `acwr` (acute/chronic rounded whole, ratio to 2 dp).
func acwr(_ sessions: [WorkoutSessionOut], _ todayIso: String) -> AcwrK {
    let acuteStart = addDaysW(todayIso, -6)
    let chronicStart = addDaysW(todayIso, -27)
    var acute = 0.0
    var chronicSum = 0.0
    var earliest: String? = nil
    for s in sessions {
        let d = s.performed_on
        if earliest == nil || d < earliest! { earliest = d }
        if d > todayIso || d < chronicStart { continue }
        let load = sessionLoad(s)
        chronicSum += load
        if d >= acuteStart { acute += load }
    }
    let chronic = chronicSum / 4.0
    let building = earliest == nil || earliest! > addDaysW(todayIso, -20)
    let ratio: Double? = chronic < 1.0 ? nil : (acute / chronic * 100).rounded() / 100.0
    return AcwrK(
        acuteLoad: acute.rounded(),
        chronicWeeklyLoad: chronic.rounded(),
        ratio: ratio,
        building: building,
        label: acwrLabel(ratio, building)
    )
}

// --- double-progression suggestion -----------------------------------------------

/// Double-progression suggestion over the LAST session's completed working sets:
/// all sets at one weight and every reps ≥ 8 → +2.5 kg (or +5 lb); all at one weight →
/// add a rep; else nil. TWIN: web `progressionHint`.
struct ProgressionHintK {
    let sets: Int
    let reps: Int
    let weightKg: Double
    let suggestKg: Double? // nil → "add a rep to your last set"
}

func progressionHint(_ lastSets: [WorkoutSetDto], _ unitSystem: String) -> ProgressionHintK? {
    let working = lastSets.filter {
        $0.completed && $0.set_type == "working" && ($0.weight ?? 0.0) > 0 && ($0.reps ?? 0) > 0
    }
    if working.isEmpty { return nil }
    let w = working[0].weight!
    if working.contains(where: { abs($0.weight! - w) > 1e-9 }) { return nil }
    let minReps = working.map { $0.reps! }.min()!
    let increment = unitSystem == "imperial" ? 5 * KG_PER_LB : 2.5
    // Suggested weight rounds to 3 dp so canonical kg stays clean (web parity).
    let suggest: Double? = working.allSatisfy { $0.reps! >= 8 } ? ((w + increment) * 1000).rounded() / 1000.0 : nil
    return ProgressionHintK(sets: working.count, reps: minReps, weightKg: w, suggestKg: suggest)
}

func progressionHintText(_ hint: ProgressionHintK, _ system: String) -> String {
    let last = "Last time \(hint.sets)×\(hint.reps) @ "
        + "\(trimW(kgToDisplayWeight(hint.weightKg, system))) \(weightUnitW(system))"
    if let suggest = hint.suggestKg {
        return "\(last) — try \(trimW(kgToDisplayWeight(suggest, system))) \(weightUnitW(system))"
    }
    return "\(last) — try adding a rep to your last set"
}

// --- duration entry "mm:ss" -----------------------------------------------------

/// "27:35" (mm:ss) / "1:02:10" (h:mm:ss) / plain minutes ("27" or "27.5") → seconds.
/// CANONICAL superset semantics (Android `parseDurationToSecondsW` / web `parseMinSec`):
/// seconds may exceed 59 in the 2-part form.
func parseDurationToSecondsW(_ input: String) -> Int? {
    let t = input.trimmingCharacters(in: .whitespacesAndNewlines)
    let limit = 2_147_483_647
    if t.isEmpty { return nil }
    if t.contains(":") {
        let parts = t.split(separator: ":", omittingEmptySubsequences: false)
        if parts.count < 2 || parts.count > 3 { return nil }
        let factors = parts.count == 3 ? [3600, 60, 1] : [60, 1]
        var total = 0
        for (i, part) in parts.enumerated() {
            guard let n = Int(part.trimmingCharacters(in: .whitespaces)), n >= 0,
                  n <= (limit - total) / factors[i] else { return nil }
            total += n * factors[i]
        }
        return total
    }
    guard let mins = parseNumber(t), mins >= 0 else { return nil }
    let seconds = (mins * 60).rounded()
    guard seconds.isFinite, seconds >= 0, seconds <= Double(limit) else { return nil }
    return Int(seconds)
}

/// Seconds → "m:ss" for the duration inputs — "" when zero/negative (an input placeholder;
/// web `formatMinSec` twin — canonical, keep identical).
func formatMmSsW(_ seconds: Int) -> String {
    if seconds <= 0 { return "" }
    return "\(seconds / 60):" + String(format: "%02d", seconds % 60)
}

/// Duration drafts retain every character; the shared parser validates at the boundary.
func filterDurationInput(_ raw: String) -> String { raw }

/// Strict decimal entry twin: web parseNumber ↔ Android parseNumW.
func parseNumW(_ text: String) -> Double? { parseNumber(text) }

let METERS_PER_MILE = 1609.344

/// Pace in the viewer's unit system: "5:32 /km" (metric) or "8:54 /mi" (imperial).
func formatPaceForSystem(_ meters: Double, _ seconds: Int, _ system: String) -> String {
    formatPaceForSystem(meters, Double(seconds), system)
}

func formatPaceForSystem(_ meters: Double, _ seconds: Double, _ system: String) -> String {
    if meters <= 0 || seconds <= 0 { return "—" }
    let per = system == "imperial" ? Double(seconds) / (meters / METERS_PER_MILE) : Double(seconds) / (meters / 1000.0)
    // Round TOTAL seconds first so a 59.5 s remainder can't render ":60" (web twin).
    let total = Int(per.rounded())
    return String(format: "%d:%02d %@", total / 60, total % 60, system == "imperial" ? "/mi" : "/km")
}

// --- Per-exercise progression + PRs (twin of web lib/workouts.ts) -----------------

private func round1(_ v: Double) -> Double {
    (v * 10).rounded() / 10.0
}

// --- Heart-rate zones + RPE/RIR (TWIN with web lib/workouts.ts — keep byte-for-byte) --------
func rpeToRir(_ rpe: Double) -> Int {
    max(0, Int((10 - rpe).rounded()))
}

func rirToRpe(_ rir: Int) -> Double {
    max(0.0, 10.0 - Double(rir))
}

struct HrZoneDefK {
    let zone: Int
    let name: String
    let lo: Double
    let hi: Double
}

let HR_ZONES: [HrZoneDefK] = [
    HrZoneDefK(zone: 1, name: "Recovery", lo: 0.5, hi: 0.6),
    HrZoneDefK(zone: 2, name: "Easy", lo: 0.6, hi: 0.7),
    HrZoneDefK(zone: 3, name: "Aerobic", lo: 0.7, hi: 0.8),
    HrZoneDefK(zone: 4, name: "Threshold", lo: 0.8, hi: 0.9),
    HrZoneDefK(zone: 5, name: "Maximal", lo: 0.9, hi: 1.0),
]

/// Explicit override wins, else 220−age (needs a birth year); nil when neither is available.
func resolveMaxHr(_ override: Int?, _ birthYear: Int?, _ currentYear: Int) -> Int? {
    if let override, override > 0 { return override }
    if let birthYear, birthYear >= 1901, birthYear < currentYear { return 220 - (currentYear - birthYear) }
    return nil
}

struct HrZoneBoundK {
    let zone: Int
    let name: String
    let low: Int
    let high: Int
}

func hrZoneBounds(_ maxHr: Int, _ restingHr: Int?) -> [HrZoneBoundK] {
    let rest: Int = {
        if let restingHr, restingHr > 0, restingHr < maxHr { return restingHr }
        return 0
    }()
    let reserve = maxHr - rest
    return HR_ZONES.map {
        HrZoneBoundK(
            zone: $0.zone,
            name: $0.name,
            low: Int((Double(rest) + $0.lo * Double(reserve)).rounded()),
            high: Int((Double(rest) + $0.hi * Double(reserve)).rounded())
        )
    }
}

func zoneForBpm(_ bpm: Double, _ bounds: [HrZoneBoundK]) -> Int {
    for i in bounds.indices.reversed() where bpm >= Double(bounds[i].low) {
        return bounds[i].zone
    }
    return 0
}

func zoneDistribution(_ values: [Double], _ bounds: [HrZoneBoundK]) -> [Int] {
    var out = [Int](repeating: 0, count: 5)
    for v in values {
        let z = zoneForBpm(v, bounds)
        if (1...5).contains(z) { out[z - 1] += 1 }
    }
    return out
}

func exerciseNamesIn(_ sessions: [WorkoutSessionOut]) -> [String] {
    var seen = Set<String>()
    var out: [String] = []
    for ex in sessions.flatMap({ $0.exercises }) {
        let t = ex.name.trimmingCharacters(in: .whitespaces)
        if !t.isEmpty && seen.insert(t).inserted { out.append(t) }
    }
    return out.sorted()
}

struct ProgPoint {
    let date: String
    let e1rm: Double
    let topWeight: Double
    let volume: Double
    let topReps: Int
}

func exerciseProgression(_ sessions: [WorkoutSessionOut], _ name: String) -> [ProgPoint] {
    var out: [ProgPoint] = []
    for s in sessions.sorted(by: { $0.performed_on < $1.performed_on }) {
        var e1rm = 0.0
        var topW = 0.0
        var vol = 0.0
        var topR = 0
        var found = false
        for ex in s.exercises where ex.name == name {
            for st in ex.sets {
                if !isCounted(st) { continue }
                found = true
                vol += setVolume(st)
                let w = st.weight ?? 0.0
                let r = st.reps ?? 0
                if w > topW { topW = w }
                if r > topR { topR = r }
                if w > 0 && r > 0 { e1rm = max(e1rm, estimate1RM(w, r)) }
            }
        }
        if found { out.append(ProgPoint(date: s.performed_on, e1rm: round1(e1rm), topWeight: topW, volume: vol, topReps: topR)) }
    }
    return out
}

/// The progress-trend chip's comparison baseline: the closest point at least
/// 30 days older than the latest one, falling back to the earliest point. Nil only when
/// there's no history at all. TWIN: web/Android `progressTrendBaseline`.
func progressTrendBaseline(_ points: [ProgPoint]) -> ProgPoint? {
    guard let latest = points.last else { return nil }
    let cutoff = addDaysW(latest.date, -30)
    return points.dropLast().last { $0.date <= cutoff } ?? points.first
}

struct ExercisePRsK {
    let bestWeight: Double
    let bestWeightReps: Int
    let bestE1RM: Double
    let bestVolume: Double
    let bestReps: Int
    let bestRepsWeight: Double
    let hasWeight: Bool
}

func exercisePRs(_ sessions: [WorkoutSessionOut], _ name: String) -> ExercisePRsK {
    var bestWeight = 0.0
    var bestWeightReps = 0
    var bestE1RM = 0.0
    var bestVolume = 0.0
    var bestReps = 0
    var bestRepsWeight = 0.0
    var hasWeight = false
    for s in sessions {
        var sessionVol = 0.0
        for ex in s.exercises where ex.name == name {
            for st in ex.sets {
                if !isCounted(st) { continue }
                sessionVol += setVolume(st)
                let w = st.weight ?? 0.0
                let r = st.reps ?? 0
                if w > 0 {
                    hasWeight = true
                    if w > bestWeight {
                        bestWeight = w
                        bestWeightReps = r
                    }
                    if r > 0 { bestE1RM = max(bestE1RM, estimate1RM(w, r)) }
                }
                if r > bestReps {
                    bestReps = r
                    bestRepsWeight = w
                }
            }
        }
        if sessionVol > bestVolume { bestVolume = sessionVol }
    }
    return ExercisePRsK(
        bestWeight: bestWeight,
        bestWeightReps: bestWeightReps,
        bestE1RM: round1(bestE1RM),
        bestVolume: bestVolume,
        bestReps: bestReps,
        bestRepsWeight: bestRepsWeight,
        hasWeight: hasWeight
    )
}

/// PR badges a completed set earns vs the exercise's PRIOR bests — a quiet, factual marker
/// (never confetti). Pass `prior` = exercisePRs over sessions BEFORE this one; a dimension
/// only badges when prior data exists. Twin: web workouts.ts setPRBadges.
func setPrBadges(_ s: WorkoutSetDto, _ prior: ExercisePRsK) -> [String] {
    if !isCounted(s) { return [] }
    let w = s.weight ?? 0.0
    let r = s.reps ?? 0
    var badges: [String] = []
    if prior.hasWeight && w > 0 {
        if w > prior.bestWeight { badges.append("Weight PR") }
        if r > 0 && estimate1RM(w, r) > prior.bestE1RM { badges.append("e1RM PR") }
    }
    if prior.bestReps > 0 && r > prior.bestReps { badges.append("Rep PR") }
    return badges
}

/// Total PR badges a saved session earned vs each exercise's bests BEFORE it (strictly
/// earlier `performed_on` days, never itself) — the "Recent workouts" feed's PR-count badge.
/// TWIN: web `sessionPrCount`.
func sessionPrCount(_ session: WorkoutSessionOut, _ history: [WorkoutSessionOut]) -> Int {
    let prior = history.filter { $0.id != session.id && $0.performed_on < session.performed_on }
    var n = 0
    for ex in session.exercises {
        let bests = exercisePRs(prior, ex.name)
        for st in ex.sets { n += setPrBadges(st, bests).count }
    }
    return n
}

/// Only the dimensions [setPrBadges] reads, folded incrementally (bestE1RM snapshots round1
/// to match [exercisePRs] exactly).
private final class RunningBestsK {
    var bestWeight = 0.0
    var bestE1RM = 0.0
    var bestReps = 0
    var hasWeight = false

    func snapshot() -> ExercisePRsK {
        ExercisePRsK(
            bestWeight: bestWeight, bestWeightReps: 0, bestE1RM: round1(bestE1RM),
            bestVolume: 0.0, bestReps: bestReps, bestRepsWeight: 0.0, hasWeight: hasWeight
        )
    }

    func fold(_ st: WorkoutSetDto) {
        if !isCounted(st) { return }
        let w = st.weight ?? 0.0
        let r = st.reps ?? 0
        if w > 0 {
            hasWeight = true
            if w > bestWeight { bestWeight = w }
            if r > 0 { bestE1RM = max(bestE1RM, estimate1RM(w, r)) }
        }
        if r > bestReps { bestReps = r }
    }
}

/// Feed PR counts for EVERY session in ONE chronological pass: per-exercise running bests are
/// folded day by day, and each session is badged vs the bests over strictly earlier
/// `performed_on` days (same-day sessions never see each other). Identical results to calling
/// [sessionPrCount] per row, but O(history) total instead of O(rows × history).
func sessionPrCounts(_ history: [WorkoutSessionOut]) -> [String: Int] {
    var out: [String: Int] = [:]
    var bests: [String: RunningBestsK] = [:]
    let byDay = Dictionary(grouping: history, by: { $0.performed_on })
    for day in byDay.keys.sorted() {
        let daySessions = byDay[day]!
        // Badge every session of the day against the bests BEFORE the day…
        var snapshots: [String: ExercisePRsK] = [:]
        for s in daySessions {
            var n = 0
            for ex in s.exercises {
                let snap = snapshots[ex.name] ?? (bests[ex.name]?.snapshot() ?? RunningBestsK().snapshot())
                snapshots[ex.name] = snap
                for st in ex.sets { n += setPrBadges(st, snap).count }
            }
            out[s.id] = n
        }
        // …then fold the day's sets in.
        for s in daySessions {
            for ex in s.exercises {
                let rb = bests[ex.name] ?? RunningBestsK()
                bests[ex.name] = rb
                for st in ex.sets { rb.fold(st) }
            }
        }
    }
    return out
}

private func summarizeExercise(_ ex: WorkoutExerciseDto, _ system: String) -> String {
    if isStrengthW(ex.measurement_type) {
        let counted = ex.sets.filter { isCounted($0) }
        let top = counted
            .filter { $0.weight != nil && $0.reps != nil }
            .max { estimate1RM($0.weight!, $0.reps!) < estimate1RM($1.weight!, $1.reps!) }
        let n = counted.isEmpty ? ex.sets.count : counted.count
        if let top {
            return "\(n) set\(n == 1 ? "" : "s") · top \(trimW(kgToDisplayWeight(top.weight!, system)))\(weightUnitW(system)) × \(top.reps!)"
        }
        return "\(n) set\(n == 1 ? "" : "s")"
    }
    let dist = ex.sets.reduce(0.0) { $0 + ($1.distance_m ?? 0.0) }
    let secs = ex.sets.reduce(0) { $0 + ($1.duration_seconds ?? 0) }
    var parts: [String] = []
    if dist > 0 { parts.append(formatDistanceW(dist)) }
    if secs > 0 { parts.append(formatDurationW(secs)) }
    let joined = parts.joined(separator: " · ")
    return joined.isEmpty ? "\(ex.sets.count) set\(ex.sets.count == 1 ? "" : "s")" : joined
}

func formatDurationW(_ seconds: Int) -> String { formatDurationW(Double(seconds)) }

func formatDurationW(_ seconds: Double) -> String {
    if !seconds.isFinite || seconds <= 0 { return "—" }
    let total = Int(seconds.rounded())
    let h = total / 3600
    let m = (total % 3600) / 60
    let s = total % 60
    if h > 0 { return "\(h)h \(m)m" }
    if m > 0 { return s > 0 ? "\(m)m \(s)s" : "\(m)m" }
    return "\(s)s"
}

func formatDistanceW(_ meters: Double) -> String {
    meters >= 1000 ? "\(trimW(meters / 1000)) km" : "\(Int(meters)) m"
}

func trimW(_ d: Double) -> String {
    if d == Double(Int64(d)) { return String(Int64(d)) }
    return String((d * 100).rounded() / 100.0)
}

// --- civil-day helpers (java.time.LocalDate substitution; ISO "YYYY-MM-DD" in/out) ---

private let workoutCalendar: Calendar = {
    var c = Calendar(identifier: .gregorian)
    c.timeZone = TimeZone(identifier: "UTC")!
    return c
}()

private func workoutDay(_ iso: String) -> Date? {
    let parts = iso.split(separator: "-")
    guard parts.count == 3,
          let y = Int(parts[0]), let m = Int(parts[1]), let d = Int(parts[2])
    else { return nil }
    var comps = DateComponents()
    comps.year = y
    comps.month = m
    comps.day = d
    return workoutCalendar.date(from: comps)
}

func addDaysW(_ day: String, _ n: Int64) -> String {
    guard let d = workoutDay(day),
          let shifted = workoutCalendar.date(byAdding: .day, value: Int(n), to: d)
    else { return day }
    let c = workoutCalendar.dateComponents([.year, .month, .day], from: shifted)
    return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
}

func startOfWeekW(_ day: String) -> String {
    guard let d = workoutDay(day) else { return day }
    // Calendar weekday: Sun=1…Sat=7 → ISO Mon=1…Sun=7 (the Kotlin dayOfWeek.value).
    let weekday = workoutCalendar.component(.weekday, from: d)
    let isoValue = weekday == 1 ? 7 : weekday - 1
    return addDaysW(day, -Int64((isoValue + 6) % 7))
}

/// Epoch ms → ISO-8601 instant (java.time.Instant.toString parity) — live-session stamps.
func isoInstantW(_ ms: Int64) -> String {
    ISO8601DateFormatter().string(from: Date(timeIntervalSince1970: Double(ms) / 1000.0))
}

// --- per-muscle volume (twin of web lib/workouts.ts volumeByMuscle) --------

private func volumeByMuscle(
    _ sessions: [WorkoutSessionOut],
    _ catalog: [ExerciseCatalogItemOut]
) -> [(String, Double)] {
    let byId = Dictionary(catalog.map { ($0.id, $0) }, uniquingKeysWith: { _, new in new })
    let byName = Dictionary(catalog.map { ($0.name.lowercased(), $0) }, uniquingKeysWith: { _, new in new })
    var totals: [String: Double] = [:]
    for s in sessions {
        for ex in s.exercises {
            let vol = ex.sets.reduce(0.0) { $0 + setVolume($1) }
            if vol <= 0 { continue }
            let item = ex.catalog_item_id.flatMap { byId[$0] } ?? byName[ex.name.lowercased()]
            item?.primary_muscles.forEach { m in totals[m, default: 0.0] += vol }
        }
    }
    return totals.map { ($0.key, $0.value) }.sorted { $0.1 > $1.1 }
}

// --- weekly sets-per-muscle vs volume landmarks ------------------------------------
// Weekly hard-set landmarks per muscle: MEV (minimum effective) → MRV (max recoverable).
// Approximate coaching ranges; the evidence for the overall range is cited in the web twin.
// Twin: web `web/src/lib/workouts.ts` MUSCLE_LANDMARKS/setsByMuscle/muscleSetStatus.
// Internal (not file-private): `MuscleBodyMap.swift` reads the landmarks + status for the
// body heat map's colour rules, and TwinLogicTests pin them.
let MUSCLE_LANDMARKS: [String: (Int, Int)] = [
    "chest": (8, 22),
    "back": (10, 25),
    "lats": (10, 22),
    "shoulders": (8, 26),
    "quadriceps": (8, 20),
    "hamstrings": (6, 20),
    "glutes": (4, 16),
    "biceps": (8, 26),
    "triceps": (6, 18),
    "calves": (8, 20),
    "forearms": (2, 20),
    "traps": (4, 26),
    "abs": (0, 25),
    "core": (0, 25),
]

/// Hard sets (completed, non-warmup) credited to each muscle — primary 1.0, secondary 0.5.
private func setsByMuscle(
    _ sessions: [WorkoutSessionOut],
    _ catalog: [ExerciseCatalogItemOut]
) -> [(String, Double)] {
    let byId = Dictionary(catalog.map { ($0.id, $0) }, uniquingKeysWith: { _, new in new })
    let byName = Dictionary(catalog.map { ($0.name.lowercased(), $0) }, uniquingKeysWith: { _, new in new })
    var totals: [String: Double] = [:]
    for s in sessions {
        for ex in s.exercises {
            let hard = ex.sets.filter { isCounted($0) }.count
            if hard <= 0 { continue }
            guard let item = ex.catalog_item_id.flatMap({ byId[$0] }) ?? byName[ex.name.lowercased()] else { continue }
            item.primary_muscles.forEach { m in
                if m != "cardio" { totals[m, default: 0.0] += Double(hard) }
            }
            item.secondary_muscles.forEach { m in
                if m != "cardio" { totals[m, default: 0.0] += Double(hard) * 0.5 }
            }
        }
    }
    return totals.map { ($0.key, round1($0.value)) }.sorted { $0.1 > $1.1 }
}

/// "low" | "optimal" | "high" | "unknown" — twin of web muscleSetStatus.
func muscleSetStatus(_ muscle: String, _ sets: Double) -> String {
    guard let lm = MUSCLE_LANDMARKS[muscle.lowercased()] else { return "unknown" }
    if sets < Double(lm.0) { return "low" }
    if sets > Double(lm.1) { return "high" }
    return "optimal"
}

// --- training consistency (streaks) — twin of web trainingDays/workoutStreak.
private func trainingDaysK(_ sessions: [WorkoutSessionOut]) -> Set<String> {
    Set(sessions.map { $0.performed_on })
}

private struct StreakK {
    let current: Int
    let longest: Int
}

private func workoutStreak(_ sessions: [WorkoutSessionOut], _ todayIso: String) -> StreakK {
    let days = trainingDaysK(sessions)
    if days.isEmpty { return StreakK(current: 0, longest: 0) }
    var current = 0
    var cursor = days.contains(todayIso) ? todayIso : addDaysW(todayIso, -1)
    while days.contains(cursor) {
        current += 1
        cursor = addDaysW(cursor, -1)
    }
    let sorted = days.sorted()
    var longest = 0
    var run = 0
    var prev: String? = nil
    for d in sorted {
        run = (prev != nil && addDaysW(prev!, 1) == d) ? run + 1 : 1
        if run > longest { longest = run }
        prev = d
    }
    return StreakK(current: current, longest: longest)
}

// --- cardio personal records — twin of web cardioPRs.
struct CardioPRsK {
    let longestDistanceM: Double
    let fastestPaceSecPerKm: Double?
    let mostElevationM: Double
    let longestDurationSec: Double
    let biggestWeekM: Double
}

func cardioPRs(_ sessions: [WorkoutSessionOut]) -> CardioPRsK {
    var longestDistanceM = 0.0
    var mostElevationM = 0.0
    var longestDurationSec = 0.0
    var fastest: Double? = nil
    var weekM: [String: Double] = [:]
    for s in sessions {
        let dist = s.total_distance_m ?? sessionDistanceM(s)
        let secs = sessionDurationSeconds(s)
        let elev = s.elevation_gain_m ?? 0.0
        if dist > longestDistanceM { longestDistanceM = dist }
        if elev > mostElevationM { mostElevationM = elev }
        if secs > longestDurationSec { longestDurationSec = secs }
        if dist >= 400 && secs > 0 {
            let pace = Double(secs) / (dist / 1000.0)
            if fastest == nil || pace < fastest! { fastest = pace }
        }
        if dist > 0 {
            let wk = startOfWeekW(s.performed_on)
            weekM[wk, default: 0.0] += dist
        }
    }
    return CardioPRsK(
        longestDistanceM: longestDistanceM,
        fastestPaceSecPerKm: fastest,
        mostElevationM: mostElevationM,
        longestDurationSec: longestDurationSec,
        biggestWeekM: weekM.values.max() ?? 0.0
    )
}

// --- activity-type breakdown (Sport view) — twin of web activityBreakdown.
func activityBreakdown(_ sessions: [WorkoutSessionOut]) -> [(String, Double, Int)] {
    var m: [String: (Double, Int)] = [:] // activity -> (minutes, sessions)
    for s in sessions {
        let cur = m[s.activity_type] ?? (0.0, 0)
        m[s.activity_type] = (cur.0 + sessionMinutes(s), cur.1 + 1)
    }
    return m.map { ($0.key, $0.value.0, $0.value.1) }.sorted { $0.1 > $1.1 }
}

func formatPaceW(_ meters: Double, _ seconds: Int) -> String { formatPaceW(meters, Double(seconds)) }

func formatPaceW(_ meters: Double, _ seconds: Double) -> String {
    if meters <= 0 || seconds <= 0 { return "—" }
    // Round the TOTAL first — splitting minutes before rounding could render ":60".
    let total = Int((Double(seconds) / (meters / 1000.0)).rounded())
    return String(format: "%d:%02d /km", total / 60, total % 60)
}
