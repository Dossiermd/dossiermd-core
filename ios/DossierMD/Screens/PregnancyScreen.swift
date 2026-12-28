import SwiftUI

// Port of android ui/PregnancyScreen.kt — keep in lockstep (see ios/PORTING.md).

// ===========================================================================
// Pregnancy math + week-by-week reference content.
//
// TWIN: this ports web/src/lib/pregnancy.ts byte-for-byte — gestational age (from LMP),
// the EDD = LMP + 280-day countdown, trimester, the WEEKS development table, and the
// kick/contraction analytics are all derived CLIENT-SIDE (the server stores only Tier-0
// dates + an encrypted note). Change both files together so the two clients show identical
// weeks/sizes/countdowns (CLAUDE.md "shared client logic twins" rule).
// ===========================================================================

let GESTATION_DAYS = 280 // 40 weeks

private func pregAddDaysIso(_ iso: String, _ n: Int) -> String {
    LocalDate.parse(iso)?.plusDays(n).description ?? iso
}

/// pregDaysBetween(a, b) = a − b in whole days.
private func pregDaysBetween(_ aIso: String, _ bIso: String) -> Int {
    guard let a = LocalDate.parse(aIso), let b = LocalDate.parse(bIso) else { return 0 }
    return a.toEpochDay - b.toEpochDay
}

private func pregTodayIso() -> String { LocalDate.now().description }

/// The estimated due date (ISO) — explicit due_date, else LMP + 280 days, else null.
func dueDate(_ p: PregnancyOut) -> String? {
    if let due = p.due_date, !due.isEmpty { return due }
    if let lmp = p.last_period_date, !lmp.isEmpty { return pregAddDaysIso(lmp, GESTATION_DAYS) }
    return nil
}

/// The effective LMP (ISO) — explicit last_period_date, else EDD − 280, else null.
func lmpDate(_ p: PregnancyOut) -> String? {
    if let lmp = p.last_period_date, !lmp.isEmpty { return lmp }
    if let due = p.due_date, !due.isEmpty { return pregAddDaysIso(due, -GESTATION_DAYS) }
    return nil
}

struct GestAge {
    let totalDays: Int
    let weeks: Int
    let days: Int // remainder days into the current week (0–6)
    let trimester: Int // 1 | 2 | 3
    let daysUntilDue: Int?
    let progress: Double // 0–1 across the 40 weeks
}

/// Gestational age + trimester + countdown on [todayIso]. Null if no date anchor.
func gestationalAge(_ p: PregnancyOut, _ todayIso: String) -> GestAge? {
    guard let lmp = lmpDate(p) else { return nil }
    // Clamp to the end-of-tracking date if the pregnancy is over.
    let ref = (p.active != true && !(p.ended_on ?? "").isEmpty) ? p.ended_on! : todayIso
    let totalDays = max(0, pregDaysBetween(ref, lmp))
    let weeks = totalDays / 7
    let days = totalDays % 7
    let trimester = weeks < 14 ? 1 : (weeks < 28 ? 2 : 3)
    let edd = dueDate(p)
    let daysUntilDue = edd.map { pregDaysBetween($0, todayIso) }
    return GestAge(
        totalDays: totalDays,
        weeks: weeks,
        days: days,
        trimester: trimester,
        daysUntilDue: daysUntilDue,
        progress: min(1.0, max(0.0, Double(totalDays) / Double(GESTATION_DAYS)))
    )
}

struct WeekInfo {
    let week: Int
    let size: String // fruit/veg comparison
    let lengthCm: Double?
    let weightG: Int?
    let note: String
}

// Week-by-week development (approximate, crown-to-rump then crown-to-heel later; widely-used
// fruit/veg size comparisons). Reference content only — not medical advice.
let WEEKS: [WeekInfo] = [
    WeekInfo(week: 4, size: "poppy seed", lengthCm: 0.1, weightG: nil, note: "The embryo implants; the neural tube (brain & spine) begins to form."),
    WeekInfo(week: 5, size: "sesame seed", lengthCm: 0.2, weightG: nil, note: "The heart starts to beat and major organs begin developing."),
    WeekInfo(week: 6, size: "lentil", lengthCm: 0.5, weightG: nil, note: "Facial features and limb buds appear; the heartbeat may be visible on ultrasound."),
    WeekInfo(week: 7, size: "blueberry", lengthCm: 1.0, weightG: nil, note: "Hands and feet emerge as paddles; the brain grows rapidly."),
    WeekInfo(week: 8, size: "kidney bean", lengthCm: 1.6, weightG: 1, note: "Fingers and toes form; the embryo starts to move (too small to feel)."),
    WeekInfo(week: 9, size: "grape", lengthCm: 2.3, weightG: 2, note: "Essential organs are in place; the tail is gone — now a fetus."),
    WeekInfo(week: 10, size: "kumquat", lengthCm: 3.1, weightG: 4, note: "Vital organs are working; nails and hair follicles form."),
    WeekInfo(week: 11, size: "fig", lengthCm: 4.1, weightG: 7, note: "The baby can open and close fists; tooth buds appear."),
    WeekInfo(week: 12, size: "lime", lengthCm: 5.4, weightG: 14, note: "Reflexes develop; the kidneys begin producing urine. End of the first trimester."),
    WeekInfo(week: 13, size: "pea pod", lengthCm: 7.4, weightG: 23, note: "Vocal cords form; fingerprints appear on the tiny fingers."),
    WeekInfo(week: 14, size: "lemon", lengthCm: 8.7, weightG: 43, note: "The baby can squint and frown; the body grows faster than the head now."),
    WeekInfo(week: 15, size: "apple", lengthCm: 10.1, weightG: 70, note: "Bones harden; the baby senses light through closed eyelids."),
    WeekInfo(week: 16, size: "avocado", lengthCm: 11.6, weightG: 100, note: "You may soon feel the first flutters (quickening); the heart pumps lots of blood."),
    WeekInfo(week: 17, size: "turnip", lengthCm: 13.0, weightG: 140, note: "Fat stores begin; the skeleton shifts from cartilage to bone."),
    WeekInfo(week: 18, size: "bell pepper", lengthCm: 14.2, weightG: 190, note: "The ears are in position; the baby yawns and hiccups."),
    WeekInfo(week: 19, size: "mango", lengthCm: 15.3, weightG: 240, note: "A waxy coating (vernix) protects the skin; sensory development peaks."),
    WeekInfo(week: 20, size: "banana", lengthCm: 16.4, weightG: 300, note: "Halfway there. The anatomy scan is usually around now."),
    WeekInfo(week: 21, size: "carrot", lengthCm: 26.7, weightG: 360, note: "The baby swallows amniotic fluid; rapid weight gain begins (length now crown-to-heel)."),
    WeekInfo(week: 22, size: "spaghetti squash", lengthCm: 27.8, weightG: 430, note: "Senses sharpen; the baby looks like a miniature newborn."),
    WeekInfo(week: 23, size: "large mango", lengthCm: 28.9, weightG: 500, note: "Hearing improves — the baby may respond to loud sounds."),
    WeekInfo(week: 24, size: "ear of corn", lengthCm: 30.0, weightG: 600, note: "Lungs develop air sacs; the baby reaches viability with medical support."),
    WeekInfo(week: 25, size: "rutabaga", lengthCm: 34.6, weightG: 660, note: "The baby responds to your voice; hair gains colour."),
    WeekInfo(week: 26, size: "scallion bunch", lengthCm: 35.6, weightG: 760, note: "Eyes begin to open; lungs practice breathing movements."),
    WeekInfo(week: 27, size: "cauliflower", lengthCm: 36.6, weightG: 875, note: "Brain activity ramps up. End of the second trimester."),
    WeekInfo(week: 28, size: "eggplant", lengthCm: 37.6, weightG: 1005, note: "The baby can blink and dream (REM sleep); third trimester begins."),
    WeekInfo(week: 29, size: "butternut squash", lengthCm: 38.6, weightG: 1150, note: "Muscles and lungs mature; bones fully develop (still soft)."),
    WeekInfo(week: 30, size: "cabbage", lengthCm: 39.9, weightG: 1320, note: "Brain grows quickly; the baby can regulate its own temperature a little."),
    WeekInfo(week: 31, size: "coconut", lengthCm: 41.1, weightG: 1500, note: "All five senses work; the baby moves often within a tighter space."),
    WeekInfo(week: 32, size: "jicama", lengthCm: 42.4, weightG: 1700, note: "Toenails and real hair grow; the baby practises breathing."),
    WeekInfo(week: 33, size: "pineapple", lengthCm: 43.7, weightG: 1920, note: "Bones harden (the skull stays soft for birth); the immune system strengthens."),
    WeekInfo(week: 34, size: "cantaloupe", lengthCm: 45.0, weightG: 2150, note: "The central nervous system and lungs mature; the baby may settle head-down."),
    WeekInfo(week: 35, size: "honeydew melon", lengthCm: 46.2, weightG: 2380, note: "Kidneys are fully developed; the liver processes some waste."),
    WeekInfo(week: 36, size: "romaine head", lengthCm: 47.4, weightG: 2620, note: "The baby drops lower; most are head-down now, gaining ~28 g a day."),
    WeekInfo(week: 37, size: "swiss chard", lengthCm: 48.6, weightG: 2860, note: "Considered early term; the baby practises grasping and breathing."),
    WeekInfo(week: 38, size: "leek", lengthCm: 49.8, weightG: 3080, note: "Organs are ready; lanugo (fine hair) and vernix shed."),
    WeekInfo(week: 39, size: "mini watermelon", lengthCm: 50.7, weightG: 3290, note: "Full term. The baby's brain and lungs continue to mature."),
    WeekInfo(week: 40, size: "small pumpkin", lengthCm: 51.2, weightG: 3460, note: "Your due date. Most babies arrive within a week either side."),
]

func weekInfo(_ week: Int) -> WeekInfo? {
    if week < WEEKS.first!.week { return nil }
    // Clamp to the last known week (40+).
    let clamped = min(week, WEEKS.last!.week)
    return WEEKS.first { $0.week == clamped }
}

let TRIMESTER_LABEL: [Int: String] = [
    1: "First trimester",
    2: "Second trimester",
    3: "Third trimester",
]

// --- kick / contraction analytics over the logs ------------------------------

struct KickStats {
    let sessions: Int
    let lastCount: Int?
    let lastDurationMin: Int?
}

private func parseInstantMs(_ s: String?) -> Int64? {
    guard let s, !s.isEmpty else { return nil }
    return isoMillis(s)
}

/// Java `Math.round` parity (half-up) — matches the Kotlin/web twins.
private func pregMathRound(_ v: Double) -> Int { Int((v + 0.5).rounded(.down)) }

func kickStats(_ logs: [PregnancyLogOut]) -> KickStats {
    let sessions = logs.filter { $0.kind == "kick_session" }
    let last = sessions.first // logs come newest-first
    let start = parseInstantMs(last?.started_at)
    let end = parseInstantMs(last?.ended_at)
    let durMin: Int?
    if let start, let end {
        durMin = pregMathRound(Double(end - start) / 60000.0)
    } else {
        durMin = nil
    }
    return KickStats(
        sessions: sessions.count,
        lastCount: last?.count,
        lastDurationMin: durMin
    )
}

struct ContractionStats {
    let count: Int
    let avgDurationSec: Int?
    let avgIntervalMin: Double? // average time between consecutive contraction starts
}

/// Frequency/duration over the recent contractions (within the last ~2h), the numbers the
/// "5-1-1 rule" (5 min apart, 1 min long, for 1 hour) is judged against.
func contractionStats(_ logs: [PregnancyLogOut], _ windowMs: Int64 = 2 * 3_600_000) -> ContractionStats {
    let all: [(Int64, Int64?)] = logs.filter { $0.kind == "contraction" }
        .compactMap { l -> (Int64, Int64?)? in
            guard let start = parseInstantMs(l.started_at) else { return nil }
            return (start, parseInstantMs(l.ended_at))
        }
        .sorted { $0.0 < $1.0 }
    if all.isEmpty { return ContractionStats(count: 0, avgDurationSec: nil, avgIntervalMin: nil) }
    let latest = all.last!.0
    let recent = all.filter { latest - $0.0 <= windowMs }
    let durations = recent.compactMap { start, end in end.map { $0 - start } }
    var intervals: [Int64] = []
    if recent.count >= 2 {
        for i in 1..<recent.count { intervals.append(recent[i].0 - recent[i - 1].0) }
    }
    func avg(_ xs: [Int64]) -> Double? {
        xs.isEmpty ? nil : Double(xs.reduce(0, +)) / Double(xs.count)
    }
    let avgDur = avg(durations)
    let avgInt = avg(intervals)
    return ContractionStats(
        count: recent.count,
        avgDurationSec: avgDur.map { pregMathRound($0 / 1000) },
        avgIntervalMin: avgInt.map { Double(pregMathRound($0 / 60000.0 * 10)) / 10.0 }
    )
}

// ===========================================================================
// Screen
// ===========================================================================

struct PregnancyScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var preselectMemberId: String? = nil
    var onOpenMeasurements: (String) -> Void = { _ in }

    @ObservedObject private var activePerson = ActivePerson.shared
    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @StateObject private var captures = PendingCaptures()
    @State private var projection = PendingProjection<PregnancyLogOut>()
    @State private var receipt: CaptureReceipt?
    @State private var reviewSession: OfflineQueue.PendingWrite?
    // The kick counter and contraction timer each own ONE retained keyed attempt per pregnancy
    // ("<pregnancy>|kick" / "<pregnancy>|contraction"): a lost answer keeps that finished session
    // frozen and Retry resends it. A person (pregnancy) switch only hides it; an account/unit
    // switch or a session boundary erases them all.
    // TWIN: Android PregnancyScreen kickWrite / contractionWrite (rememberCreateFormMemory). Each
    // lives in the session's CreateSubmitStore (row = "<pregnancy>|<card>").
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private func slot(_ card: String, _ pregnancyId: String?) -> String { "\(pregnancyId ?? "")|\(card)" }
    private func logOwner(_ memberId: String) -> WriteOwner {
        formWriteOwner(repo, fid, memberId, "pregnancy-logs", userId: session.me.id)
    }
    private func logWrite(_ cardName: String, _ pregnancy: PregnancyOut?) -> CreateSubmit? {
        guard let pregnancy else { return nil }
        return submitStore.peek(logOwner(pregnancy.member_id), row: slot(cardName, pregnancy.id))
    }

    @State private var membersState: LoadState<[MemberDto]> = .loading
    @State private var membersRetry = 0
    @State private var pregState: LoadState<[PregnancyOut]> = .loading
    @State private var pregnancyReadScope: String?
    /// Unsaved due dates by pregnancy: a read after another change takes the settings card down.
    @State private var dueDrafts: [String: String] = [:]
    @State private var logsState: LoadState<[PregnancyLogOut]> = .loading
    @State private var logReadScope: String?

    private var fid: String { session.activeFamilyId }
    private var editable: Bool { canEdit(session) } // read-only viewers get no write affordances

    private var members: [MemberDto] { membersState.value ?? [] }

    // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
    private var memberId: String? {
        preselectMemberId
            ?? activePerson.memberId
            ?? session.selfMemberId
            ?? members.first?.id
    }

    private var personScope: String { "\(session.me.id)|\(fid)|\(memberId ?? "")" }
    private var pregnancyRead: LoadState<[PregnancyOut]> { scopedRead(pregState, readScope: pregnancyReadScope, owner: personScope) }
    private var pregnancies: [PregnancyOut] { pregnancyRead.value ?? [] }
    private var active: PregnancyOut? { pregnancies.first { $0.active == true && $0.member_id == memberId } }

    /// Forgets one card's session after a refusal; one that may have been saved is kept.
    private func discardSession(_ card: String, _ pregnancy: PregnancyOut) {
        let key = slot(card, pregnancy.id), owner = logOwner(pregnancy.member_id)
        guard let write = submitStore.peek(owner, row: key), !write.saving, !write.editsLocked else { return }
        submitStore[owner, row: key].clear()
    }

    /// One finished session from a card: its end time and count are frozen here, once.
    private func logSession(_ card: String, _ create: PregnancyLogCreate, _ pregnancy: PregnancyOut) {
        let key = slot(card, pregnancy.id), owner = logOwner(pregnancy.member_id)
        guard submitStore.peek(owner, row: key)?.editsLocked != true else { return }
        var body = create
        body.pregnancy_id = pregnancy.id
        do { sendSession(key, try formWriteSnapshot(body, owner: owner, submit: submitStore[owner, row: key])) }
        catch { submitStore[owner, row: key].end(formWriteFailureMessage(error, "Couldn't save this session.")) }
    }

    /// Begin and settle one card's keyed attempt, and its Retry (a closure, so each resends its
    /// exact frozen session). Quick logs: a session is queued when
    /// DossierMD can't be reached; a queued session is not re-read — offline that read fails.
    private var sendSession: (String, WriteSnapshot) -> Void { { card, proposal in
        var write = submitStore[proposal.owner, row: card]
        let started = formWriteCurrent(proposal, repo: repo) ? write.begin(snapshot: proposal) : nil
        submitStore[proposal.owner, row: card] = write
        guard let frozen = started else { return }
        let attempt = write.attempt
        Task { @MainActor in
            let result: FormWriteResult
            if card.hasSuffix("|kick") { result = await sendKick(frozen) } else { result = await sendContraction(frozen) }
            // A send hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, row: card, attempt: attempt, result) else { return }
            if let outcome = result.outcome {
                receipt = CaptureReceipt(key: frozen.key, outcome: outcome)
                if outcome == .SYNCED { refresh += 1 }
            }
        }
    } }

    // One keyed sender per card (TWIN: Android PregnancyContent kickWrite / contractionWrite).

    /// A finished kick-count session.
    private var sendKick: (WriteSnapshot) async -> FormWriteResult { { frozen in
        await runFormWrite(snapshot: frozen) { snapshot in
            try await repo.logPregnancyEvent(snapshot.owner.familyId, try snapshot.decoded(PregnancyLogCreate.self), idempotencyKey: snapshot.key)
        }
    } }

    /// A stopped contraction.
    private var sendContraction: (WriteSnapshot) async -> FormWriteResult { { frozen in
        await runFormWrite(snapshot: frozen) { snapshot in
            try await repo.logPregnancyEvent(snapshot.owner.familyId, try snapshot.decoded(PregnancyLogCreate.self), idempotencyKey: snapshot.key)
        }
    } }

    @ViewBuilder private func sessionRecovery(_ cardName: String) -> some View {
        let card = slot(cardName, active?.id)
        if let pregnancy = active, let write = logWrite(cardName, pregnancy) {
            FormActionMessage(error: write.error,
                onRetry: write.canReplay ? { if let snapshot = logWrite(cardName, pregnancy)?.snapshot { sendSession(card, snapshot) } } : nil,
                retryEnabled: !write.saving, failureRevision: write.failureRevision,
                onStartNewAfterReview: write.phase == .PARKED ? { submitStore[logOwner(pregnancy.member_id), row: card].startNewAfterReview() } : nil)
        }
    }

    var body: some View {
        let readPersonScope = personScope
        let readMemberId = memberId
        let readPregnancy = active
        let scope = "\(session.me.id)|\(fid)|\(readPregnancy?.id ?? "")"
        let logRead = scopedRead(logsState, readScope: logReadScope, owner: scope)
        let current = captures.current(repo)
        let writes = current.writes.filter { $0.familyId == fid && $0.kind == "pregnancy_log" &&
            (try? JSONDecoder().decode(PregnancyLogCreate.self, from: Data($0.bodyJson.utf8)))?.pregnancy_id == active?.id }
        let baseline = projection.baseline(logRead.value, !current.ready || (!OfflineState.shared.shortCircuit && writes.contains { $0.willReplay }), failed: logRead.error != nil, scope: scope)
        let projected = projection.update(writes, Set((baseline ?? []).map(\.id)), scope: scope)
        let savedIds = Set((baseline ?? []).map(\.id))
        let local: [PregnancyLogOut] = projected.compactMap { write in
            guard write.failureStatus == nil, !savedIds.contains(write.confirmedId ?? ""),
                  let body = try? JSONDecoder().decode(PregnancyLogCreate.self, from: Data(write.bodyJson.utf8)) else { return nil }
            return PregnancyLogOut(id: "pending:\(write.idempotencyKey)", member_id: active?.member_id ?? "",
                pregnancy_id: body.pregnancy_id, kind: body.kind, started_at: body.started_at,
                ended_at: body.ended_at, count: body.count, intensity: body.intensity, notes: body.notes)
        }
        let logs = ((baseline ?? []) + local).sorted { measuredMillis($0.started_at) > measuredMillis($1.started_at) }

        ScreenColumn("Pregnancy") {
            MutedText("Week-by-week tracking, kick counts and contraction timing.")

                    StartPregnancyCard(
                        past: pregnancies,
                        editable: editable,
                        repo: repo, writeOwner: formWriteOwner(repo, fid, memberId ?? "", "pregnancies"),
                        onSaved: { refresh += 1 },
                        defaultPrivate: session.usage?.default_private,
                        available: memberId != nil && !pregnancyRead.isLoading && pregnancyRead.error == nil && active == nil
                    )
            if memberId == nil {
                ListState(state: membersState, empty: "Add a person to start tracking.",
                          onRetry: { membersRetry += 1 }) { _ in CenteredLoader() }
            } else if pregnancyRead.isLoading {
                CenteredLoader()
            } else if pregnancyRead.error != nil {
                SectionCard("Could not load pregnancy tracking") {
                    SectionReadError(message: "This person's pregnancy record could not be read, so nothing here is up to date. "
                        + "Try again before starting or changing anything.") { refresh += 1 }
                }
            } else {
                if let active {
                    let ga = gestationalAge(active, pregTodayIso())
                    if let ga {
                        StatusCard(p: active, ga: ga)
                        ThisWeekCard(ga: ga)
                    }

                    // The kick counter / contraction timer are live logging tools — writes, so
                    // read-only viewers don't get them (stored logs stay visible below).
                    if editable {
                        if let text = receipt?.text(writes) { MutedText(text) }
                        ForEach(writes.filter { $0.failureStatus != nil }, id: \.idempotencyKey) { write in
                            RefusedCaptureReceipt(repo: repo, write: write, title: "Pregnancy session refused", noun: "session",
                                reviewLabel: "Review session", onReview: { reviewSession = write })
                            if let body = try? JSONDecoder().decode(PregnancyLogCreate.self, from: Data(write.bodyJson.utf8)) {
                                MutedText("Recorded duration: \(clock(((parseInstantMs(body.ended_at) ?? 0) - (parseInstantMs(body.started_at) ?? 0)) / 1000))")
                                MutedText("Started: \(fmtDateTime(body.started_at))")
                                if let ended = body.ended_at { MutedText("Ended: \(fmtDateTime(ended))") }
                                if let count = body.count { MutedText("Recorded kicks: \(count)") }
                            }
                        }
                        // Quick logs: behind `try?` an offline session was
                        // lost and a refused one looked saved, and the card had already reset. Each
                        // card now keeps its session until the keyed write is acknowledged.
                        KickCounterCard(write: logWrite("kick", active), onSave: { create in logSession("kick", create, active) }, onDiscard: { discardSession("kick", active) })
                        sessionRecovery("kick")

                        ContractionTimerCard(logs: logs, write: logWrite("contraction", active), onSave: { create in logSession("contraction", create, active) }, onDiscard: { discardSession("contraction", active) })
                        sessionRecovery("contraction")
                    }

                    WeightCard(onOpen: { if let memberId { onOpenMeasurements(memberId) } })

                    RecentLogsCard(
                        logs: logs,
                        readFailed: logRead.error != nil,
                        onRetry: { refresh += 1 },
                        // Deleting a log is a write — viewers get the read-only list.
                        onDelete: !editable ? nil : { id in
                            actions.run("log|\(id)", "Couldn't delete this log.", deleting: true) {
                                try await repo.deletePregnancyLog(fid, id)
                            } onDone: { refresh += 1 }
                        }
                    )

                    if editable {
                        ManageCard(
                            p: active,
                            due: Binding(get: { dueDrafts[active.id] ?? active.due_date ?? "" },
                                         set: { dueDrafts[active.id] = $0 }),
                            busy: actions.busy("update|\(active.id)") || actions.busy("delete|\(active.id)"),
                            onUpdate: { update in
                                actions.run("update|\(active.id)", update.active == false
                                    ? "Couldn't mark this pregnancy ended."
                                    : update.exclude_from_processing != nil
                                    ? "Couldn't change Keep private." : "Couldn't save the due date.") {
                                    _ = try await repo.updatePregnancy(fid, active.id, update)
                                } onLanded: {
                                    if update.due_date != nil { dueDrafts[active.id] = nil }
                                } onDone: { refresh += 1 }
                            },
                            onDelete: {
                                actions.run("delete|\(active.id)", "Couldn't delete this pregnancy.", deleting: true) {
                                    try await repo.deletePregnancy(fid, active.id)
                                } onDone: { refresh += 1 }
                            }
                        )
                    }
                }
            }

            MutedText(
                "Week-by-week development is general information, not medical advice. For kick-count or " +
                    "contraction concerns (e.g. reduced movements, or contractions before 37 weeks), contact " +
                    "your midwife or doctor."
            )
        }
        .actionWriteErrors(actions)
        .observeCaptures(repo, captures, "\(session.me.id)|\(fid)")
        .onChange(of: captures.confirmations) { _, _ in refresh += 1 }
        // Another person or pregnancy never sees a card's retained attempt (each is keyed by its own
        // pregnancy and only hidden — CreateSubmitStore); another account or unit, like a session
        // boundary, erases them.
        .retainsCreateSubmit(owner: logOwner(memberId ?? ""))
        .sheet(isPresented: Binding(get: { reviewSession != nil }, set: { if !$0 { reviewSession = nil } })) {
            if let refused = reviewSession {
                ReviewPregnancySession(repo: repo, fid: fid, refused: refused, onDismiss: { reviewSession = nil }, onSaved: {
                    receipt = $0; reviewSession = nil; if $0.outcome == .SYNCED { refresh += 1 }
                })
            }
        }
        .loadTask(id: "\(fid)|\(membersRetry)", into: $membersState) { try await repo.api.members(fid) }
        .loadTask(id: "preg|\(readPersonScope)|\(refresh)", into: $pregState) {
            await MainActor.run { if !Task.isCancelled { pregnancyReadScope = readPersonScope } }
            guard let memberId = readMemberId else { return [] }
            // Whole list or a failed read: "no active pregnancy" from a prefix would be false.
            return try await repo.pregnancies(fid, memberId).completeOrThrow()
        }
        .loadTask(id: "preglogs|\(scope)|\(refresh)", into: $logsState) {
            await MainActor.run { if !Task.isCancelled { logReadScope = scope } }
            guard let active = readPregnancy else { return [] }
            // Newest first: the collected window holds every recent session the cards read.
            return try await repo.pregnancyLogs(fid, active.id).items
        }
    }
}

/// A 1-second ticker (epoch millis) that re-publishes while [active] — the SwiftUI port of
/// the Kotlin `rememberTicker` LaunchedEffect loop (attach via `.modifier`).
private struct Ticker: ViewModifier {
    let active: Bool
    @Binding var now: Int64

    func body(content: Content) -> some View {
        content.task(id: active) {
            while active, !Task.isCancelled {
                now = currentTimeMillis()
                try? await Task.sleep(nanoseconds: 1_000_000_000)
            }
        }
    }
}

private func currentTimeMillis() -> Int64 {
    Int64((Date().timeIntervalSince1970 * 1000).rounded(.down))
}

private func clock(_ seconds: Int64) -> String {
    let s = max(0, seconds)
    return "\(s / 60):" + String(format: "%02d", Int(s % 60))
}

private func nowIso() -> String { isoOf(currentTimeMillis()) }

private func isoOf(_ millis: Int64) -> String {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime]
    return f.string(from: Date(timeIntervalSince1970: Double(millis) / 1000.0))
}

private let KEEP_PRIVATE_HINT =
    "Leave this pregnancy out of shared reports and summaries. It stays visible to you here."

private struct StartPregnancyCard: View {
    let past: [PregnancyOut]
    let editable: Bool
    let repo: DossierMDRepository
    let writeOwner: WriteOwner
    let onSaved: () -> Void
    let defaultPrivate: Bool?
    let available: Bool
    @ObservedObject private var offline = OfflineState.shared
    // The attempt lives in the session's CreateSubmitStore.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var submit: CreateSubmit {
        get { submitStore[writeOwner] } nonmutating set { submitStore[writeOwner] = newValue }
    }

    @State private var mode = "due" // "due" | "lmp"
    @State private var due = ""
    @State private var lmp = ""
    @State private var notes = ""
    // Nil until the person chooses: a new pregnancy then follows the family's "Private by default",
    // shown on while that is not known. An "off" nobody chose is left out of the save, so an
    // out-of-date answer can't make it shared. TWIN: web / Android StartPregnancy.
    @State private var chosenPrivacy: Bool?
    /// While a save has no confirmed answer the form shows what that save sent.
    private var keepPrivate: Bool {
        if submit.editsLocked, let sent = try? submit.snapshot?.decoded(PregnancyCreate.self) {
            return sent.exclude_from_processing ?? false
        }
        return chosenPrivacy ?? defaultPrivate ?? true
    }

    private func prepare(_ body: PregnancyCreate) {
        guard !submit.editsLocked else { return }
        do { dispatch(try formWriteSnapshot(body, owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare this pregnancy.")) }
    }
    private func dispatch(_ proposal: WriteSnapshot) {
        guard !offline.offline, formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                _ = try await repo.api.createPregnancy(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                return .SYNCED
            }
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, attempt: attempt, result) else { return }
            if result.outcome == .SYNCED { chosenPrivacy = nil; onSaved() }
        }
    }
    /// The form shows exactly what a restored attempt sent, or starts afresh without one.
    private func reseed(from restored: WriteSnapshot?) {
        let sent = try? restored?.decoded(PregnancyCreate.self)
        mode = sent?.last_period_date != nil ? "lmp" : "due"
        due = sent?.due_date ?? ""; lmp = sent?.last_period_date ?? ""; notes = sent?.notes ?? ""
        chosenPrivacy = sent?.exclude_from_processing
    }
    var body: some View {
        Group {
        if available || submit.snapshot != nil {
        if editable {
            SectionCard("Start tracking a pregnancy") {
                Group {
                ChipRow(
                    options: [("due", "I know the due date"), ("lmp", "First day of last period")],
                    selected: mode,
                    onSelect: { mode = $0 }
                )
                if mode == "due" {
                    DateField("Estimated due date", value: due) { due = $0 }
                } else {
                    // The LMP is in the past by definition, and no further back than one
                    // gestation — the API rejects an implausible date with a 422.
                    DateField(
                        "First day of last period (LMP)",
                        value: lmp,
                        min: pregAddDaysIso(pregTodayIso(), -GESTATION_DAYS),
                        max: pregTodayIso()
                    ) { lmp = $0 }
                    MutedText("We'll estimate the due date as 40 weeks (280 days) from this date.")
                }
                Field("Notes (optional)", text: $notes)
                ToggleRow(label: "Keep private", checked: keepPrivate, subtitle: KEEP_PRIVATE_HINT) { chosenPrivacy = $0 }
                    .accessibilityLabel("Keep private")
                let ready = mode == "due" ? !due.isEmpty : !lmp.isEmpty
                Button {
                    let trimmedNotes = notes.trimmingCharacters(in: .whitespacesAndNewlines)
                    prepare(
                        PregnancyCreate(
                            member_id: writeOwner.subjectId,
                            due_date: mode == "due" ? (due.isEmpty ? nil : due) : nil,
                            last_period_date: mode == "lmp" ? (lmp.isEmpty ? nil : lmp) : nil,
                            notes: trimmedNotes.isEmpty ? nil : trimmedNotes,
                            exclude_from_processing: chosenPrivacy ?? (keepPrivate ? true : nil)
                        )
                    )
                } label: {
                    Text("Start tracking")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.brandProminent)
                .disabled(!ready || offline.offline)
                }.disabled(submit.editsLocked)
                FormActionMessage(error: submit.error, blockedReason: networkFormBlockReason(offline: OfflineState.shared.offline),
                    onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                    failureRevision: submit.failureRevision,
                    onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
            }
        } else {
            // Neutral copy for read-only viewers (no start form to act on).
            MutedText("No pregnancy is being tracked right now.")
        }

        let pastEnded = past.filter { $0.active != true }
        if !pastEnded.isEmpty {
            SectionCard("Past pregnancies") {
                ForEach(pastEnded) { p in
                    HStack {
                        Text(
                            (p.started_on.isEmpty ? "—" : fmtDate(p.started_on))
                                + ((p.ended_on ?? "").isEmpty ? "" : " → \(fmtDate(p.ended_on))")
                        )
                        .font(.subheadline)
                        Spacer(minLength: 0)
                        if let edd = dueDate(p) {
                            MutedText("due \(fmtDate(edd))")
                        }
                    }
                }
            }
        }
        }
        }
        // A person switch hides the attempt; returning restores it and reseeds the form from it.
        .retainsCreateSubmit(owner: writeOwner, onShow: { reseed(from: $0) }, onAppearRestored: { reseed(from: $0) })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            mode = "due"; due = ""; lmp = ""; notes = ""; chosenPrivacy = nil
        }
    }
}

private struct StatusCard: View {
    let p: PregnancyOut
    let ga: GestAge

    var body: some View {
        let edd = dueDate(p)
        SectionCard {
            HStack(spacing: 24) {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(alignment: .bottom, spacing: 0) {
                        Text("\(ga.weeks)")
                            .font(.system(.title, design: .serif))
                            .fontWeight(.bold)
                        Text("w")
                            .font(.headline)
                            .fontWeight(.semibold)
                        Spacer().frame(width: 6)
                        Text("\(ga.days)")
                            .font(.system(.title, design: .serif))
                            .fontWeight(.bold)
                        Text("d")
                            .font(.headline)
                            .fontWeight(.semibold)
                    }
                    MutedText(TRIMESTER_LABEL[ga.trimester] ?? "")
                }
                if let d = ga.daysUntilDue {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(d > 0 ? "\(d) days to go" : (d == 0 ? "Due today" : "\(-d) days overdue"))
                            .font(.subheadline)
                            .fontWeight(.semibold)
                        if let edd {
                            MutedText("Due \(fmtDate(edd))")
                        }
                    }
                }
            }
            ProgressView(value: ga.progress)
                .frame(maxWidth: .infinity)
                .accessibilityLabel("Pregnancy progress: \(Int((ga.progress * 100).rounded()))%")
            MutedText("\(Int((ga.progress * 100).rounded()))% · week \(ga.weeks) of 40")
        }
    }
}

private struct ThisWeekCard: View {
    let ga: GestAge

    var body: some View {
        if let info = weekInfo(ga.weeks) {
            SectionCard("Week \(info.week)") {
                Text(sizeLine(info))
                    .font(.subheadline)
                MutedText(info.note)
            }
        } else {
            SectionCard("This week") {
                MutedText("Development highlights appear from week 4.")
            }
        }
    }

    private func sizeLine(_ info: WeekInfo) -> String {
        let article = info.size.first.map { "aeiouAEIOU".contains($0) } == true ? "an" : "a"
        var line = "About the size of \(article) \(info.size)"
        if let cm = info.lengthCm { line += " · ~\(tidyNumberText(cm)) cm" }
        if let w = info.weightG {
            line += w >= 1000
                ? " · ~\(String(format: "%.2f", Double(w) / 1000.0)) kg"
                : " · ~\(w) g"
        }
        line += "."
        return line
    }
}

/// Kotlin string interpolation of a Double drops a trailing ".0" ("~1.6 cm", "~30 cm" not "~30.0 cm"
/// — actually Kotlin prints 30.0; keep the raw double text minus a trailing ".0" for readability,
/// matching web's String(number)).
private func tidyNumberText(_ v: Double) -> String {
    v == v.rounded(.towardZero) && abs(v) < Double(Int64.max)
        ? String(Int64(v))
        : String(v)
}

private struct KickCounterCard: View {
    /// The screen's retained keyed attempt for this card (nil before the first save).
    let write: CreateSubmit?
    /// Starts the keyed save; the card keeps the finished session until it is acknowledged.
    let onSave: (PregnancyLogCreate) -> Void
    /// Forgets a refused session, which is saved nowhere.
    let onDiscard: () -> Void

    @State private var startedAt: Int64? = nil
    @State private var count = 0
    @State private var now: Int64 = currentTimeMillis()
    // The finished session, frozen at "Finish & save" so a retry sends the same end time and count
    // (twin of Android's pending timer save); kept while the write is unresolved or refused.
    @State private var pending: PregnancyLogCreate? = nil
    private var busy: Bool { write?.saving == true }
    private var locked: Bool { write?.editsLocked == true }

    private func save(_ body: PregnancyLogCreate) {
        pending = body
        onSave(body)
    }

    var body: some View {
        SectionCard("Kick counter") {
            if let start = startedAt {
                // A finished session shows the time it was finished at, not a running clock.
                let elapsed = ((pending.flatMap { parseInstantMs($0.ended_at) } ?? now) - start) / 1000
                HStack(alignment: .bottom, spacing: 12) {
                    Text("\(count)")
                        .font(.system(.largeTitle, design: .serif))
                        .fontWeight(.bold)
                    MutedText("kicks · \(clock(elapsed))")
                }
                HStack(spacing: 8) {
                    Button {
                        count += 1
                    } label: {
                        Text("Record a kick")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.brandProminent)
                    .disabled(pending != nil)
                    Button {
                        save(
                            pending ?? PregnancyLogCreate(
                                pregnancy_id: "", // filled by caller
                                kind: "kick_session",
                                started_at: isoOf(start),
                                ended_at: nowIso(),
                                count: count
                            )
                        )
                    } label: {
                        Text(busy ? "Saving…" : pending != nil ? "Retry save" : "Finish & save")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .disabled(locked)
                }
                Button(pending == nil ? "Cancel" : "Discard session") {
                    // A refused session from before this count is not this one, and keeps its Retry.
                    if pending != nil { onDiscard() }
                    startedAt = nil
                    count = 0
                    pending = nil
                }
                .font(.subheadline)
                // An unresolved save may already have landed, so it is never discarded silently.
                .disabled(busy || locked)
            } else {
                MutedText("Count your baby's movements — many providers suggest timing how long 10 kicks take.")
                Button {
                    startedAt = currentTimeMillis()
                    count = 1
                } label: {
                    Text("Start & count first kick")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.brandProminent)
            }
        }
        .modifier(Ticker(active: startedAt != nil && pending == nil, now: $now))
        // An acknowledged save (on the server or durably on this device) ends the session.
        .onChange(of: write?.phase) { _, phase in
            if phase == .CONFIRMED || phase == .QUEUED { startedAt = nil; count = 0; pending = nil }
        }
    }
}

private struct ContractionTimerCard: View {
    let logs: [PregnancyLogOut]
    /// The screen's retained keyed attempt for this card (nil before the first save).
    let write: CreateSubmit?
    /// Starts the keyed save; the card keeps the stopped contraction until it is acknowledged.
    let onSave: (PregnancyLogCreate) -> Void
    /// Forgets a refused session, which is saved nowhere.
    let onDiscard: () -> Void

    @State private var startedAt: Int64? = nil
    @State private var now: Int64 = currentTimeMillis()
    // The stopped contraction, frozen at "Stop" so a retry sends the same end time.
    @State private var pending: PregnancyLogCreate? = nil
    private var busy: Bool { write?.saving == true }
    private var locked: Bool { write?.editsLocked == true }

    private func save(_ body: PregnancyLogCreate) {
        pending = body
        onSave(body)
    }

    var body: some View {
        let stats = contractionStats(logs)
        SectionCard("Contraction timer") {
            if let start = startedAt {
                let elapsed = ((pending.flatMap { parseInstantMs($0.ended_at) } ?? now) - start) / 1000
                HStack(spacing: 12) {
                    Text(clock(elapsed))
                        .font(.system(.title, design: .serif))
                        .fontWeight(.bold)
                    Button(busy ? "Saving…" : pending != nil ? "Retry save" : "Stop") {
                        save(
                            pending ?? PregnancyLogCreate(
                                pregnancy_id: "", // filled by caller
                                kind: "contraction",
                                started_at: isoOf(start),
                                ended_at: nowIso()
                            )
                        )
                    }
                    .buttonStyle(.bordered)
                    .disabled(locked)
                }
                if pending != nil, write?.error != nil {
                    Button("Discard") {
                        onDiscard()
                        startedAt = nil
                        pending = nil
                    }
                    .font(.subheadline)
                    // An unresolved save may already have landed, so it is never discarded silently.
                    .disabled(busy || locked)
                }
            } else {
                Button {
                    startedAt = currentTimeMillis()
                } label: {
                    Text("Start a contraction")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.brandProminent)
            }
            if stats.count > 0 {
                VStack(alignment: .leading, spacing: 4) {
                    Text(
                        "\(stats.count) in the last 2h"
                            + (stats.avgIntervalMin.map { " · ~\(tidyNumberText($0)) min apart" } ?? "")
                            + (stats.avgDurationSec.map { " · ~\($0)s long" } ?? "")
                    )
                    .font(.subheadline)
                    MutedText(
                        "The \"5-1-1 rule\" (≈5 min apart, ≈1 min long, for 1 hour) is a common sign to call " +
                            "your provider — follow their guidance."
                    )
                }
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 8).fill(Color.brandMuted.opacity(0.4)))
            }
        }
        .modifier(Ticker(active: startedAt != nil && pending == nil, now: $now))
        // An acknowledged save (on the server or durably on this device) ends the contraction.
        .onChange(of: write?.phase) { _, phase in
            if phase == .CONFIRMED || phase == .QUEUED { startedAt = nil; pending = nil }
        }
    }
}

private struct WeightCard: View {
    let onOpen: () -> Void

    var body: some View {
        SectionCard("Weight") {
            MutedText(
                "Track pregnancy weight with the rest of your measurements — charted over time with the " +
                    "same tools."
            )
            Button {
                onOpen()
            } label: {
                Text("Open weight tracking")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
        }
    }
}

// Null onDelete = read-only (viewer): the list renders without delete actions.
private struct RecentLogsCard: View {
    let logs: [PregnancyLogOut]
    let readFailed: Bool
    let onRetry: () -> Void
    let onDelete: ((String) -> Void)?

    // Deleting a log is irreversible and the trash icon is the only affordance on each row, so
    // it asks first — the same pattern the pregnancy delete already uses. The row is held
    // separately from the presentation flag so the confirm action still sees it after dismissal.
    @State private var pendingDelete: PregnancyLogOut? = nil
    @State private var confirmDelete = false

    var body: some View {
        let ks = kickStats(logs)
        SectionCard("Recent logs") {
            if let c = ks.lastCount {
                MutedText(
                    "Last kick session: \(c) kicks"
                        + (ks.lastDurationMin.map { " in \($0) min" } ?? "")
                        + "."
                )
            }
            if logs.isEmpty {
                // A read that failed is not a pregnancy with nothing logged.
                if readFailed { SectionReadError(message: "Recent logs could not be loaded.", onRetry: onRetry) }
                else { MutedText("No logs yet.") }
            } else {
                // Sessions captured on this device still render; the line says the rest is missing.
                if readFailed {
                    SectionReadError(message: "Couldn't load earlier sessions — showing what is saved on this device.", onRetry: onRetry)
                }
                ForEach(logs.prefix(12)) { l in
                    logRow(l)
                }
            }
        }
        .confirmDialog(
            pendingDelete?.kind == "kick_session" ? "Delete this kick count?" : "Delete this contraction?",
            isPresented: $confirmDelete,
            message: "The timing and count are removed. This can't be undone.",
            confirmLabel: "Delete"
        ) {
            if let l = pendingDelete { onDelete?(l.id) }
            pendingDelete = nil
        }
    }

    @ViewBuilder private func logRow(_ l: PregnancyLogOut) -> some View {
        let start = parseInstantMs(l.started_at)
        let end = parseInstantMs(l.ended_at)
        let durSec: Int? = (start != nil && end != nil) ? Int((end! - start!) / 1000) : nil
        let trailing: String = l.kind == "kick_session"
            ? "\(l.count ?? 0) kicks" + (durSec.map { " · \(pregMathRound(Double($0) / 60.0))m" } ?? "")
            : (durSec.map { "\($0)s" } ?? "")
        HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                Text(l.kind == "kick_session" ? "🦶 Kicks" : "⏱ Contraction")
                    .font(.subheadline)
                MutedText(start.map { fmtInstant($0) } ?? fmtDate(l.started_at))
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if !trailing.isEmpty {
                MutedText(trailing)
            }
            if onDelete != nil && !l.id.hasPrefix("pending:") {
                Button {
                    pendingDelete = l
                    confirmDelete = true
                } label: {
                    Image(systemName: "trash")
                        .foregroundStyle(Color.brandMutedFg)
                }
                .accessibilityLabel("Delete log")
            }
        }
        .padding(.vertical, 2)
    }
}

private struct ManageCard: View {
    let p: PregnancyOut
    @Binding var due: String
    let busy: Bool
    let onUpdate: (PregnancyUpdate) -> Void
    let onDelete: () -> Void

    @State private var confirmDelete = false
    /// The tapped choice, shown while it is being saved.
    @State private var sentPrivacy: Bool?

    var body: some View {
        SectionCard("Manage") {
            DateField("Due date", value: due) { due = $0 }
            Button {
                sentPrivacy = nil
                onUpdate(PregnancyUpdate(due_date: due.isEmpty ? nil : due))
            } label: {
                Text("Save due date")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.brandProminent)
            .disabled(busy || due == (p.due_date ?? ""))
            ToggleRow(label: "Keep private", checked: (busy ? sentPrivacy : nil) ?? p.exclude_from_processing ?? false,
                      enabled: !busy, subtitle: KEEP_PRIVATE_HINT) { on in
                sentPrivacy = on
                onUpdate(PregnancyUpdate(exclude_from_processing: on))
            }
            .accessibilityLabel("Keep private")
            Button {
                sentPrivacy = nil
                onUpdate(PregnancyUpdate(active: false, ended_on: pregTodayIso()))
            } label: {
                Text("Mark pregnancy ended")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
            .disabled(busy)
            Button {
                confirmDelete = true
            } label: {
                Text("Delete")
                    .foregroundStyle(Color.brandDestructive)
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.plain)
            .disabled(busy)
            MutedText("Ending keeps the record in your history; deleting removes it and its logs.")
        }
        .confirmDialog(
            "Delete pregnancy?",
            isPresented: $confirmDelete,
            message: "This removes the pregnancy and all its kick/contraction logs.",
            confirmLabel: "Delete"
        ) {
            sentPrivacy = nil
            onDelete()
        }
        .id("manage|\(p.id)")
    }
}

// TWIN: Android ReviewPregnancySession. Unchanged review preserves exact timestamps and key;
// clearing either required wall clock keeps an empty draft and blocks saving on both clients.
struct ReviewPregnancySession: View {
    let repo: DossierMDRepository
    let fid: String
    let refused: OfflineQueue.PendingWrite
    let onDismiss: () -> Void
    let onSaved: (CaptureReceipt) -> Void
    @State private var start = Date()
    @State private var end = Date()
    // Only an empty override is retained; otherwise the face follows the account zone.
    @State private var startTime: String?
    @State private var endTime: String?
    @State private var count = ""
    // The reviewed replacement is a NEW intent with its own retained keyed attempt; the refused
    // original is removed only once the replacement is durably captured. TWIN: Android
    // ReviewPregnancySession replaceReviewed.
    @State private var submit = CreateSubmit()
    @State private var leaving = false
    private var busy: Bool { submit.saving }
    private var original: PregnancyLogCreate? { try? JSONDecoder().decode(PregnancyLogCreate.self, from: Data(refused.bodyJson.utf8)) }
    /// The ONE sender for Save and Retry (a closure, so both resend this exact frozen session).
    private var send: (WriteSnapshot) -> Void { { proposal in
        guard formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        let replaced = refused
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await replaceReviewed(repo, replaced) {
                    try await repo.logPregnancyEvent(snapshot.owner.familyId, try snapshot.decoded(PregnancyLogCreate.self), idempotencyKey: snapshot.key)
                }
            }
            // The shared late-answer guard (CreateSubmit.settle). This review belongs to one refused
            // capture, not a person, so it keeps its attempt in @State with the sheet.
            guard formWriteCurrent(frozen, repo: repo), submit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            if let outcome = result.outcome { onSaved(CaptureReceipt(key: frozen.key, outcome: outcome)) }
        }
    } }
    private func close() {
        guard !submit.saving else { return }
        if submit.snapshot != nil { leaving = true } else { onDismiss() }
    }
    // ISO picker values only; DateField/TimeField own their displayed labels.
    private func clock(_ date: Date) -> String {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = displayZone()
        let parts = cal.dateComponents([.hour, .minute], from: date)
        return String(format: "%02d:%02d", parts.hour ?? 0, parts.minute ?? 0)
    }
    func picked(_ date: Date, day: String? = nil, time: String? = nil) -> Date {
        if time == "" { return date }
        let currentDay = isoDate(date, in: displayZone()), currentTime = clock(date)
        if (day == nil || day == currentDay) && (time == nil || time == currentTime) { return date }
        let iso = isoAtLocal(day ?? currentDay, time ?? currentTime)
        return Date(timeIntervalSince1970: Double(measuredMillis(iso)) / 1000)
    }
    var body: some View {
        NavigationStack {
            Form {
                Group {
                DateField("Started date", value: isoDate(start, in: displayZone())) { start = picked(start, day: $0) }
                TimeField("Started time", value: startTime ?? clock(start)) { startTime = $0.isEmpty ? "" : nil; start = picked(start, time: $0) }
                DateField("Ended date", value: isoDate(end, in: displayZone())) { end = picked(end, day: $0) }
                TimeField("Ended time", value: endTime ?? clock(end)) { endTime = $0.isEmpty ? "" : nil; end = picked(end, time: $0) }
                if original?.kind == "kick_session" { TextField("Kicks", text: $count).keyboardType(.numberPad) }
                }
                .disabled(submit.editsLocked)
                if startTime == "" || endTime == "" { MutedText("Choose a start and end time.") }
                FormActionMessage(error: submit.error,
                    onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { send(snapshot) } } : nil,
                    retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
                    onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
                Button(busy ? "Saving…" : "Save session") {
                    guard !submit.editsLocked, startTime != "", endTime != "", var body = original else { return }
                    if Int64(start.timeIntervalSince1970 * 1000) != measuredMillis(body.started_at) { body.started_at = isoOf(Int64(start.timeIntervalSince1970 * 1000)) }
                    if Int64(end.timeIntervalSince1970 * 1000) != measuredMillis(body.ended_at ?? body.started_at) { body.ended_at = isoOf(Int64(end.timeIntervalSince1970 * 1000)) }
                    body.count = Int(count)
                    do { send(try formWriteSnapshot(body, owner: formWriteOwner(repo, fid, "", "pregnancy-logs"), submit: submit)) }
                    catch { submit.end(formWriteFailureMessage(error, "Could not save this session.")) }
                }.disabled(submit.editsLocked || startTime == "" || endTime == "" || end < start || (original?.kind == "kick_session" && (Int(count) ?? 0) <= 0))
            }.navigationTitle("Review session")
                .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Cancel", action: close).disabled(busy) } }
        }.interactiveDismissDisabled(busy || submit.snapshot != nil)
            .leaveFormPrompt($leaving, onLeave: onDismiss)
            .onAppear {
                guard let original else { return }
                start = Date(timeIntervalSince1970: Double(measuredMillis(original.started_at)) / 1000)
                end = Date(timeIntervalSince1970: Double(measuredMillis(original.ended_at ?? original.started_at)) / 1000)
                count = original.count.map(String.init) ?? ""
            }
    }
}
