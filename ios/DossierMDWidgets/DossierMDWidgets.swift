import AppIntents
import SwiftUI
import WidgetKit

// DossierMD's iOS widgets — the WidgetKit half of the design's widget gallery, and the twin of
// android `app/…/widget/DossierMDWidget.kt`.
//
// **One provider per concept, sized by family.** The design lays out 2×1, 2×2, 4×2 and 4×4
// variants; on iOS those map onto `.systemSmall` / `.systemMedium` / `.systemLarge`, and each
// widget switches its layout on `@Environment(\.widgetFamily)`. The accessory families
// (`.accessoryCircular`, `.accessoryRectangular`, `.accessoryInline`) cover the LOCK SCREEN and,
// on a paired Apple Watch, the complication slots — so on iOS the design's watch section and
// lock-screen section come out of these same definitions rather than a separate module.
//
// **Nothing here fetches.** The extension reads one blob from the App Group that the app wrote
// after an authenticated refresh (`Data/WidgetRefresh.swift`). It has no token and no network.

// MARK: - Timeline

struct SnapshotEntry: TimelineEntry {
    let date: Date
    let snapshot: WidgetSnapshot
}

/// One entry now, plus one at each instant a figure it shows goes stale; reloaded on demand.
///
/// Every number here is "as of the last sync", and WidgetKit cannot know when the next reading
/// arrives, so the entries never invent data: they are the SAME snapshot, rendered again at the
/// deadlines `widgetTimelineDeadlines` names (the day's midnight, the readings' midnight, a
/// glucose's 30 minutes), where each view's freshness check withholds what has expired. With one
/// entry and `.never`, a phone that could not reach DossierMD — so never reloaded the timelines —
/// went on showing yesterday's doses as today's. The app still calls
/// `WidgetCenter.reloadAllTimelines()` whenever it has something new.
struct SnapshotProvider: TimelineProvider {
    func placeholder(in context: Context) -> SnapshotEntry {
        SnapshotEntry(date: Date(), snapshot: .preview)
    }

    func getSnapshot(in context: Context, completion: @escaping (SnapshotEntry) -> Void) {
        let snap = context.isPreview ? .preview : WidgetSnapshotStore.read()
        completion(SnapshotEntry(date: Date(), snapshot: snap))
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<SnapshotEntry>) -> Void) {
        let now = Date()
        let snap = WidgetSnapshotStore.read()
        let deadlines = widgetTimelineDeadlines(snap, nowMs: widgetEpochMs(now), zone: .current)
            .map { Date(timeIntervalSince1970: Double($0) / 1000) }
        let entries = ([now] + deadlines).map { SnapshotEntry(date: $0, snapshot: snap) }
        // `.never` after the last deadline — nothing changes by time alone from there; fresh data
        // is pushed by the app.
        completion(Timeline(entries: entries, policy: .never))
    }
}

/// What a day's figure says once its day has ended with no sync — never the figure itself.
/// Twin: Kotlin `NOT_SYNCED_TODAY` (android/…/widget/DossierMDWidget.kt).
let NOT_SYNCED_TODAY = "Not synced today."

/// One gate for every family. On the lock screen, StandBy and the watch everything hides while the
/// app lock is shut (`widgetOnLockScreen`); the home screen keeps its last values. `privacySensitive` stays
/// on both, so iOS still redacts them on a locked phone when the owner has chosen that.
private struct WidgetPrivacyGate<Content: View>: View {
    @Environment(\.widgetFamily) private var family
    @Environment(\.showsWidgetContainerBackground) private var showsBackground
    @Environment(\.widgetRenderingMode) private var renderingMode
    let snapshot: WidgetSnapshot
    let now: Date
    @ViewBuilder var content: () -> Content

    private var onLockScreen: Bool {
        let accessory: Bool
        switch family {
        case .accessoryCircular, .accessoryRectangular, .accessoryInline: accessory = true
        default: accessory = false
        }
        return widgetOnLockScreen(accessory: accessory, showsBackground: showsBackground,
                                  accented: renderingMode == .accented)
    }

    var body: some View {
        if snapshot.mode(at: widgetEpochMs(now), onLockScreen: onLockScreen) == .LOCKED {
            if family == .accessoryCircular {
                Image(systemName: "lock.fill").accessibilityLabel("DossierMD locked")
            } else {
                Text("DossierMD locked").font(.caption).widgetURL(URL(string: "dossiermd://open"))
            }
        } else {
            content().privacySensitive()
        }
    }
}

/// Which of [snapshot]'s time-bound figures still stand at [now] — the render time of the timeline
/// entry, never `Date()`: WidgetKit renders future entries ahead of time. The extension cannot read
/// the account zone; the snapshot records the zone its day was built in, and `.current` stands in
/// only for a snapshot cached before it did.
func freshness(_ snapshot: WidgetSnapshot, at now: Date) -> WidgetFreshness {
    widgetFreshness(snapshot, nowMs: widgetEpochMs(now), zone: .current)
}

extension WidgetSnapshot {
    /// Shown in the widget gallery, so it must look plausible without being anyone's data — and
    /// stamped as just synced, or every preview would read "Not synced today".
    static var preview: WidgetSnapshot {
        var s = WidgetSnapshot()
        s.lockArmed = false
        s.hasSession = true
        let now = widgetEpochMs(Date())
        s.syncedAt = now
        s.readingsSyncedAt = now
        s.latestReadingAt = now
        s.latestReadingMetric = "blood_pressure"
        s.agenda = [
            WidgetItem(title: "Metformin 500 mg", sub: "with breakfast", time: "08:00", tone: "plum", mark: "✓", done: true),
            WidgetItem(title: "Cardiology review", sub: "appointment", time: "10:30", tone: "primary", mark: "49m"),
        ]
        s.events = s.agenda
        s.eventsTotal = 2
        s.readiness = ReadinessSnap(score: 72, band: "ready", headline: "Ready — a normal day for you")
        s.doses = DosesSnap(taken: 2, target: 3)
        s.water = WaterSnap(
            loggedMl: 1200, targetMl: 2000, display: "1200 ml", unit: "2000 ml",
            quickAddMl: 200, quickAddLabel: "+200 ml"
        )
        s.meds = [
            MedSnap(id: "a", time: "08:00", name: "Metformin", taken: true),
            MedSnap(id: "b", time: "20:00", name: "Lisinopril", taken: false),
        ]
        s.vitals = [
            VitalSnap(
                key: "blood_pressure", label: "BLOOD PRESSURE", value: "122/78", unit: "mmHg",
                delta: "▼ 4", deltaTone: "sage", status: "IN RANGE", tone: "ochre",
                series: [132, 128, 126, 130, 124, 127, 122], bandLow: 110, bandHigh: 130
            ),
            VitalSnap(
                key: "resting_heart_rate", label: "RESTING HR", value: "59", unit: "bpm",
                delta: "▼ 2", deltaTone: "sage", status: "IN RANGE", tone: "primary",
                series: [62, 64, 61, 60, 63, 59, 58], bandLow: 50, bandHigh: 90
            ),
        ]
        return s
    }
}

// MARK: - Bundle

@main
struct DossierMDWidgetBundle: WidgetBundle {
    var body: some Widget {
        DayWidget()
        VitalsWidget()
        ReadinessWidget()
        WaterWidget()
        MedsWidget()
    }
}

// MARK: - Day

struct DayWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "com.dossiermd.widget.day", provider: SnapshotProvider()) { entry in
            WidgetPrivacyGate(snapshot: entry.snapshot, now: entry.date) {
                DayView(snapshot: entry.snapshot, now: entry.date)
            }
                .containerBackground(Color.brandCard, for: .widget)
        }
        .configurationDisplayName("Day ahead")
        .description("Today's appointments, tests and reminders.")
        .supportedFamilies([
            .systemSmall, .systemMedium, .systemLarge,
            .accessoryRectangular, .accessoryInline,
        ])
    }
}

struct DayView: View {
    @Environment(\.widgetFamily) private var family
    let snapshot: WidgetSnapshot
    let now: Date

    private var rows: [WidgetItem] {
        snapshot.agenda.isEmpty ? snapshot.events : snapshot.agenda
    }

    var body: some View {
        // Past the day they were built for, the rows are another day's: they sit under "Today" and
        // the agenda's carry no date, so they are withheld rather than shown under this one. Twin:
        // Kotlin AgendaWidgetBody's `!c.fresh.day` branch.
        let stale = !freshness(snapshot, at: now).day
        let leftOut = snapshot.eventsLeftOut == true
        switch family {
        case .accessoryInline:
            // One line, on the lock screen or as a watch complication.
            Text(stale ? NOT_SYNCED_TODAY : (rows.first.map { "\($0.time) \($0.title)" } ?? (leftOut ? PRIVATE_OMITTED_SHORT : "Nothing scheduled")))
        case .accessoryRectangular:
            VStack(alignment: .leading, spacing: 1) {
                Text("TODAY").font(.system(size: 10, weight: .bold)).kerning(1)
                if stale {
                    Text(NOT_SYNCED_TODAY).font(.system(size: 12))
                } else {
                    ForEach(Array(rows.prefix(2).enumerated()), id: \.offset) { _, item in
                        Text("\(item.time)  \(item.title)").font(.system(size: 12)).lineLimit(1)
                    }
                    if rows.isEmpty { Text(leftOut ? PRIVATE_OMITTED_SHORT : "Nothing scheduled").font(.system(size: 12)) }
                }
            }
        default:
            VStack(alignment: .leading, spacing: 7) {
                Caption(text: family == .systemLarge ? "Today" : "Day ahead")
                if stale {
                    Text(NOT_SYNCED_TODAY)
                        .font(.system(size: 12))
                        .foregroundStyle(Color.brandMutedFg)
                } else if rows.isEmpty {
                    Text(leftOut ? PRIVATE_OMITTED_SHORT : "Nothing scheduled.")
                        .font(.system(size: 12))
                        .foregroundStyle(Color.brandMutedFg)
                } else {
                    ForEach(Array(rows.prefix(family == .systemLarge ? 6 : 3).enumerated()), id: \.offset) { _, item in
                        AgendaRow(item: item, showTime: family != .systemSmall)
                    }
                }
                Spacer(minLength: 0)
                if family == .systemLarge, let pct = snapshot.adherencePct {
                    Divider().overlay(Color.brandBorder)
                    HStack {
                        Text("Adherence · 30 d")
                            .font(.system(size: 11))
                            .foregroundStyle(Color.brandMutedFg)
                        Spacer()
                        Text("\(pct)%").font(.system(size: 12, weight: .bold)).monospacedDigit()
                    }
                }
            }
        }
    }
}

// MARK: - Vitals

struct VitalsWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "com.dossiermd.widget.vitals", provider: SnapshotProvider()) { entry in
            WidgetPrivacyGate(snapshot: entry.snapshot, now: entry.date) {
                VitalsView(snapshot: entry.snapshot, now: entry.date)
            }
                .containerBackground(Color.brandCard, for: .widget)
        }
        .configurationDisplayName("Vitals")
        .description("Your latest readings, with their reference ranges.")
        .supportedFamilies([
            .systemSmall, .systemMedium, .systemLarge,
            .accessoryRectangular, .accessoryInline,
        ])
    }
}

struct VitalsView: View {
    @Environment(\.widgetFamily) private var family
    let snapshot: WidgetSnapshot
    let now: Date

    var body: some View {
        guard let first = snapshot.vitals.first else {
            return AnyView(EmptyBody(title: "Vitals", message: "No readings yet."))
        }
        // The accessory families are the lock screen and the watch face, where a reading shows no
        // date: past its deadline (a glucose's 30 minutes, any other reading's day) the value is not
        // shown at all — a wrong number on a wrist is worse than an empty slot. Twin: Kotlin
        // `buildWearPayload`'s latestReading rule.
        let current = latestReadingFresh(snapshot, nowMs: widgetEpochMs(now), zone: .current)
        // On the home screen the head figure is then drawn muted beside when it was taken. Twin:
        // Kotlin `VitalsBody`.
        let note = staleReadingNote(snapshot, nowMs: widgetEpochMs(now), zone: .current)
        let headInk = note == nil ? Color.brandForeground : Color.brandMutedFg
        switch family {
        case .accessoryInline:
            return AnyView(Text("\(first.label.capitalized) \(current ? first.value : "—")"))
        case .accessoryRectangular:
            return AnyView(
                VStack(alignment: .leading, spacing: 1) {
                    Text(first.label).font(.system(size: 10, weight: .bold)).kerning(1)
                    if current {
                        Text("\(first.value) \(first.unit)").font(.system(size: 16, weight: .bold))
                        Sparkline(vital: first, height: 14)
                    } else {
                        Text("—")
                            .font(.system(size: 16, weight: .bold))
                            .accessibilityLabel("No current reading")
                    }
                }
            )
        case .systemSmall:
            return AnyView(
                VStack(alignment: .leading, spacing: 4) {
                    Caption(text: first.label)
                    Spacer(minLength: 0)
                    HStack(alignment: .lastTextBaseline, spacing: 4) {
                        Figure(text: first.value, size: 30, color: headInk)
                        Text(first.unit).font(.system(size: 13)).foregroundStyle(Color.brandMutedFg)
                    }
                    if let note {
                        Text(note).font(.system(size: 11, weight: .bold)).foregroundStyle(Color.brandMutedFg)
                    } else if !first.delta.isEmpty {
                        Text("\(first.delta)  \(first.status.lowercased())")
                            .font(.system(size: 11, weight: .bold))
                            .foregroundStyle(toneColor(key: first.deltaTone))
                    }
                    Sparkline(vital: first, height: 28)
                }
            )
        case .systemLarge:
            // The design's "trend band" direction: a ruled row per metric.
            return AnyView(
                VStack(alignment: .leading, spacing: 0) {
                    Caption(text: "Vitals · trend")
                    ForEach(Array(snapshot.vitals.prefix(4).enumerated()), id: \.offset) { i, v in
                        Divider().overlay(Color.brandBorder)
                        HStack(spacing: 10) {
                            VStack(alignment: .leading, spacing: 1) {
                                Caption(text: v.label)
                                HStack(alignment: .lastTextBaseline, spacing: 3) {
                                    Figure(text: v.value, size: 20, color: i == 0 ? headInk : .brandForeground)
                                    Text(v.unit).font(.system(size: 10)).foregroundStyle(Color.brandMutedFg)
                                }
                            }
                            .frame(width: 104, alignment: .leading)
                            Sparkline(vital: v, height: 30)
                            VStack(alignment: .trailing, spacing: 1) {
                                Text(v.delta.isEmpty ? "—" : v.delta)
                                    .font(.system(size: 12, weight: .bold))
                                    .foregroundStyle(toneColor(key: v.deltaTone))
                                Text(i == 0 ? note ?? v.status : v.status)
                                    .font(.system(size: 9)).foregroundStyle(Color.brandMutedFg)
                            }
                            .frame(width: 56, alignment: .trailing)
                        }
                        .padding(.vertical, 8)
                    }
                    Spacer(minLength: 0)
                }
            )
        default:
            // The design's four-up strip.
            return AnyView(
                VStack(alignment: .leading, spacing: 8) {
                    Caption(text: "Vitals")
                    HStack(alignment: .top, spacing: 10) {
                        ForEach(Array(snapshot.vitals.prefix(4).enumerated()), id: \.offset) { i, v in
                            let stale = i == 0 ? note : nil
                            VStack(alignment: .leading, spacing: 2) {
                                Caption(text: v.label)
                                Figure(text: v.value, size: 19, color: i == 0 ? headInk : .brandForeground)
                                Text(stale ?? (v.delta.isEmpty ? "—" : v.delta))
                                    .font(.system(size: 10, weight: .bold))
                                    .foregroundStyle(stale == nil ? toneColor(key: v.deltaTone) : Color.brandMutedFg)
                                Sparkline(vital: v, height: 24)
                            }
                        }
                    }
                    Spacer(minLength: 0)
                }
            )
        }
    }
}

// MARK: - Readiness

struct ReadinessWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "com.dossiermd.widget.readiness", provider: SnapshotProvider()) { entry in
            WidgetPrivacyGate(snapshot: entry.snapshot, now: entry.date) {
                ReadinessView(snapshot: entry.snapshot, now: entry.date)
            }
                .containerBackground(Color.brandCard, for: .widget)
        }
        .configurationDisplayName("Readiness")
        .description("Today's readiness score at a glance.")
        .supportedFamilies([.systemSmall, .accessoryCircular, .accessoryInline])
    }
}

struct ReadinessView: View {
    @Environment(\.widgetFamily) private var family
    let snapshot: WidgetSnapshot
    let now: Date

    /// Band → tone, matching UI/ReadinessCard.swift so the widget and the Me screen agree.
    private func tone(_ band: String) -> String {
        switch band {
        case "ready", "primed": return "sage"
        case "steady": return "steel"
        default: return "ochre"
        }
    }

    var body: some View {
        // Past its day the score is another day's readiness. Twin: Kotlin `NotSyncedBody("Readiness")`.
        guard freshness(snapshot, at: now).day else {
            return AnyView(
                family == .accessoryCircular
                    ? AnyView(Text("—").accessibilityLabel("Readiness not synced today"))
                    : AnyView(EmptyBody(title: "Readiness", message: NOT_SYNCED_TODAY))
            )
        }
        guard let r = snapshot.readiness else {
            return AnyView(
                family == .accessoryCircular
                    ? AnyView(Text("—"))
                    : AnyView(EmptyBody(title: "Readiness", message: "Not enough signal yet."))
            )
        }
        switch family {
        case .accessoryCircular:
            return AnyView(
                Gauge(value: Double(r.score.clampedScore), in: 0...100) {
                    Text("RDY")
                } currentValueLabel: {
                    Text("\(r.score)")
                }
                .gaugeStyle(.accessoryCircular)
                .accessibilityLabel("Readiness \(r.score) out of 100, \(r.band)")
            )
        case .accessoryInline:
            return AnyView(Text("Readiness \(r.score)"))
        default:
            return AnyView(
                VStack(alignment: .leading, spacing: 6) {
                    Caption(text: "Readiness")
                    Spacer(minLength: 0)
                    HStack {
                        Spacer()
                        RingStat(
                            fraction: Double(r.score.clampedScore) / 100,
                            ink: toneColor(key: tone(r.band)),
                            diameter: 78
                        ) {
                            Figure(text: "\(r.score)", size: 26)
                        }
                        .accessibilityElement()
                        .accessibilityLabel("Readiness \(r.score) out of 100, \(r.band)")
                        Spacer()
                    }
                    Spacer(minLength: 0)
                    Text(r.headline)
                        .font(.system(size: 11))
                        .foregroundStyle(Color.brandMutedFg)
                        .lineLimit(2)
                }
            )
        }
    }
}

private extension Int {
    var clampedScore: Int { Swift.min(100, Swift.max(0, self)) }
}

// MARK: - Water

struct WaterWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "com.dossiermd.widget.water", provider: SnapshotProvider()) { entry in
            WidgetPrivacyGate(snapshot: entry.snapshot, now: entry.date) {
                WaterView(snapshot: entry.snapshot, now: entry.date)
            }
                .containerBackground(Color.brandCard, for: .widget)
        }
        .configurationDisplayName("Water")
        .description("Today's hydration, with one-tap logging.")
        .supportedFamilies([.systemSmall, .accessoryCircular, .accessoryInline])
    }
}

struct WaterView: View {
    @Environment(\.widgetFamily) private var family
    let snapshot: WidgetSnapshot
    let now: Date

    var body: some View {
        guard freshness(snapshot, at: now).water else {
            // Yesterday's total is withheld; the glass is not — a tap is stamped with its own time
            // and drained by the app. Twin: Kotlin WaterBody's `!c.fresh.water` branch.
            switch family {
            case .accessoryCircular:
                return AnyView(Text("—").accessibilityLabel("Water not synced today"))
            case .accessoryInline:
                return AnyView(Text("Water —"))
            default:
                return AnyView(
                    VStack(alignment: .leading, spacing: 6) {
                        Caption(text: "Water")
                        Text(NOT_SYNCED_TODAY)
                            .font(.system(size: 12))
                            .foregroundStyle(Color.brandMutedFg)
                        Spacer(minLength: 0)
                        if let w = snapshot.water { WaterQuickAdd(water: w, lockShut: snapshot.isLockShut(at: widgetEpochMs(now))) }
                    }
                )
            }
        }
        guard let w = snapshot.water else {
            return AnyView(EmptyBody(title: "Water", message: "Nothing logged today."))
        }
        // With no goal the ring still fills against a soft 2 L reference, but no target and no
        // percentage are shown — the app's rule that the reference is a gauge, never a goal.
        let fillRef = w.targetMl > 0 ? Double(w.targetMl) : 2000
        let fraction = ringFraction(Double(w.loggedMl), fillRef)

        switch family {
        case .accessoryCircular:
            return AnyView(
                Gauge(value: fraction, in: 0...1) {
                    Text("H₂O")
                } currentValueLabel: {
                    Text(w.display.split(separator: " ").first.map(String.init) ?? "0")
                }
                .gaugeStyle(.accessoryCircular)
                .accessibilityLabel("Hydration \(w.display) today")
            )
        case .accessoryInline:
            return AnyView(Text("Water \(w.display)"))
        default:
            return AnyView(
                VStack(spacing: 6) {
                    HStack {
                        Caption(text: "Water")
                        Spacer()
                    }
                    Spacer(minLength: 0)
                    RingStat(fraction: fraction, ink: toneColor(.STEEL), diameter: 72) {
                        VStack(spacing: 0) {
                            Figure(text: w.display.split(separator: " ").first.map(String.init) ?? "0", size: 20)
                            if !w.unit.isEmpty {
                                Text("/ \(w.unit.split(separator: " ").first.map(String.init) ?? "")")
                                    .font(.system(size: 9, weight: .bold))
                                    .foregroundStyle(Color.brandMutedFg)
                            }
                        }
                    }
                    .accessibilityElement()
                    .accessibilityLabel("Hydration \(w.display)" + (w.unit.isEmpty ? "" : " of \(w.unit)"))
                    Spacer(minLength: 0)
                    WaterQuickAdd(water: w, lockShut: snapshot.isLockShut(at: widgetEpochMs(now)))
                }
            )
        }
    }
}

/// Water's one-tap "+N ml" — the same button whether or not today's total can be shown. Twin:
/// Kotlin `WaterQuickAdd`.
struct WaterQuickAdd: View {
    let water: WaterSnap
    /// The app lock is shut: a tap opens the app, which asks for the unlock, instead of logging.
    let lockShut: Bool
    var body: some View {
        if lockShut {
            label.padding(.vertical, 7).foregroundStyle(.white)
                .background(Color.brandPrimary, in: Capsule())
        } else {
            Button(intent: LogWaterIntent(amountMl: water.quickAddMl)) { label }
                .buttonStyle(.borderedProminent)
                .tint(Color.brandPrimary)
        }
    }

    private var label: some View {
        Text(water.quickAddLabel)
            .font(.system(size: 12, weight: .bold))
            .frame(maxWidth: .infinity)
    }
}

// MARK: - Medications

struct MedsWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "com.dossiermd.widget.meds", provider: SnapshotProvider()) { entry in
            WidgetPrivacyGate(snapshot: entry.snapshot, now: entry.date) {
                MedsView(snapshot: entry.snapshot, now: entry.date)
            }
                .containerBackground(Color.brandCard, for: .widget)
        }
        .configurationDisplayName("Medications")
        .description("Today's doses — tap one to mark it taken.")
        .supportedFamilies([.systemSmall, .systemMedium, .accessoryCircular, .accessoryInline])
    }
}

/// One dose on the checklist.
private struct MedRow: View {
    let med: MedSnap

    var body: some View {
        HStack(spacing: 7) {
            Image(systemName: med.taken ? "checkmark.circle.fill" : "circle")
                .font(.system(size: 12))
                .foregroundStyle(med.taken ? toneColor(.PLUM) : Color.brandMutedFg)
            if !med.time.isEmpty {
                Text(med.time)
                    .font(.system(size: 11))
                    .monospacedDigit()
                    .foregroundStyle(Color.brandMutedFg)
            }
            Text(med.name)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(Color.brandForeground)
                .lineLimit(1)
            Spacer(minLength: 0)
        }
    }
}

struct MedsView: View {
    @Environment(\.widgetFamily) private var family
    let snapshot: WidgetSnapshot
    let now: Date

    private var lockShut: Bool { snapshot.isLockShut(at: widgetEpochMs(now)) }

    var body: some View {
        // Past its day the checklist is another day's: its ✓ rows would say a dose is taken, and its
        // ○ rows would log one against a list nobody has seen today. Twin: Kotlin `NotSyncedBody("Meds")`.
        guard freshness(snapshot, at: now).day else {
            switch family {
            case .accessoryCircular:
                return AnyView(Text("—").accessibilityLabel("Doses not synced today"))
            case .accessoryInline:
                return AnyView(Text("Doses —"))
            default:
                return AnyView(EmptyBody(title: "Meds", message: NOT_SYNCED_TODAY))
            }
        }
        // A list short of its private medications has no tally: "3/3" would call the day done.
        // Twin: Kotlin MedsBody.
        let leftOut = snapshot.medsLeftOut == true
        if leftOut {
            switch family {
            case .accessoryCircular:
                return AnyView(Text("—").accessibilityLabel(PRIVATE_OMITTED_SHORT))
            case .accessoryInline:
                return AnyView(Text("Doses —"))
            default:
                if snapshot.meds.isEmpty { return AnyView(EmptyBody(title: "Meds", message: PRIVATE_OMITTED_SHORT)) }
            }
        }
        let taken = snapshot.doses?.taken ?? snapshot.meds.filter(\.taken).count
        let target = snapshot.doses?.target ?? snapshot.meds.count
        guard target > 0 else {
            return AnyView(EmptyBody(title: "Meds", message: "No regimen today."))
        }
        switch family {
        case .accessoryCircular:
            return AnyView(
                Gauge(value: Double(taken), in: 0...Double(target)) {
                    Text("RX")
                } currentValueLabel: {
                    Text("\(taken)")
                }
                .gaugeStyle(.accessoryCircular)
                .accessibilityLabel("\(taken) of \(target) doses taken today")
            )
        case .accessoryInline:
            return AnyView(Text("Doses \(taken)/\(target)"))
        default:
            return AnyView(
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Caption(text: "Meds")
                        Spacer()
                        if !leftOut {
                            Text("\(taken)/\(target)")
                                .font(.system(size: 11, weight: .bold))
                                .monospacedDigit()
                                .foregroundStyle(toneColor(.PLUM))
                        }
                    }
                    if leftOut {
                        Text(PRIVATE_OMITTED_SHORT)
                            .font(.system(size: 11))
                            .foregroundStyle(Color.brandMutedFg)
                    }
                    if snapshot.meds.isEmpty {
                        Spacer(minLength: 0)
                        HStack {
                            Spacer()
                            RingStat(
                                fraction: ringFraction(Double(taken), Double(target)),
                                ink: toneColor(.PLUM), diameter: 72
                            ) {
                                Figure(text: "\(taken)/\(target)", size: 18)
                            }
                            Spacer()
                        }
                        Spacer(minLength: 0)
                    } else {
                        ForEach(Array(snapshot.meds.prefix(4).enumerated()), id: \.offset) { _, m in
                            // While the app lock is shut a tap opens the app instead of logging.
                            if m.taken || lockShut {
                                MedRow(med: m)
                                    .accessibilityElement(children: .ignore)
                                    .accessibilityLabel(m.taken ? "\(m.name), taken" : "\(m.name), not taken")
                            } else {
                                Button(intent: LogDoseIntent(supplementId: m.id)) { MedRow(med: m) }
                                    .buttonStyle(.plain)
                                    .accessibilityLabel("Mark \(m.name) taken")
                            }
                        }
                        Spacer(minLength: 0)
                    }
                }
            )
        }
    }
}
