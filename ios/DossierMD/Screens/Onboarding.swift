import SwiftUI
import UniformTypeIdentifiers

// Port of android ui/Screens.kt — the getting-started welcome wizard (GettingStartedCard +
// the inline Onboard* quick-add forms). Hosted by DashboardScreen (Screens/DashboardScreen.swift).
//
// Presentation: a full page of its own (`.fullScreenCover`), never a sheet that can be swiped away
// (app/guide/onboarding.md). Each step renders its minimal quick-add form INLINE on the page —
// never a nested sheet, never a navigate.

/// One step of the getting-started checklist.
private struct StartStep {
    let key: String
    let title: String
    let blurb: String
    let done: Bool
    let cta: String
}

/**
 * Warm, one-time stepped welcome wizard for a brand-new account — mirrors the web
 * GettingStartedWizard. It opens on the measurement units (`WelcomeUnits`), which are required:
 * until they are saved the only way out is signing out.
 * Auto-opens once while the account is essentially empty; its dismissal
 * is the SYNCED `onboarding.welcome` field (finishing → "done", skipping → "skipped"), so it
 * never re-opens on any device once dismissed. [forceOpen] (Settings → "Replay setup") re-opens
 * it regardless of that state. Read-only viewers are excluded. Each step's quick-add form is
 * rendered inline; "Skip step" skips only the current step — "Finish later" leaves the wizard.
 */
struct GettingStartedCard: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    let forceOpen: Bool
    let members: [MemberDto]?
    let records: [RecordOut]?
    let measurements: [MeasurementOut]?
    let documents: [DocumentOut]?
    /// The space's medications: nil while the read is open, empty while Medications is switched off.
    var medications: [SupplementOut]? = []
    /// Open an in-app route (the recap's Open buttons); the wizard closes first.
    var onOpen: (String) -> Void = { _ in }

    // Local guard so the page drops immediately on finish/skip; the synced write + session
    // reload then keeps it closed on every device. Reset when a replay is requested.
    @State private var closed = false
    /// Saved in this run: the page moves on without waiting for the session to be read again.
    @State private var unitsSaved = false
    private var unitsNeeded: Bool { session.me.unit_system == nil && !unitsSaved }
    // A one-time, step-by-step wizard. Finishing records `onboarding.welcome = "done"`,
    // dismissing records "skipped" — both synced across devices.
    @State private var step = 0
    @StateObject private var memberDraft = OnboardMemberDraft()
    @StateObject private var recordDraft = OnboardRecordDraft()
    @StateObject private var documentDraft = OnboardDocumentDraft()
    // The follow-up steps that save inline each hold their keyed write here, in the card (not in the
    // step), so an unconfirmed save is guarded and survives the page being left and reopened.
    // TWIN: Android `followUpWrites`.
    @StateObject private var medicationWrite = FollowUpWrite()
    /// The record step's own attempt for its Medication type (a real medication, not a record).
    @StateObject private var recordMedicationWrite = FollowUpWrite()
    @StateObject private var labWrite = FollowUpWrite()
    @StateObject private var relativesWrite = FollowUpWrite()
    @StateObject private var inviteWrite = FollowUpWrite()
    @State private var leaving = false
    // What this run saved (the recap), the current form's unsaved-input flag (forms without a
    // draft holder report it), and the leave action waiting on "Discard what you've typed?".
    @State private var recapItems: [RecapItem] = []
    @State private var formDirty = false
    @State private var pendingDiscard: (() -> Void)?
    // The goals ticked on the gate; nil = not touched yet, so the gate shows the stored ones
    // (Replay setup pre-ticks them).
    @State private var goals: [String]?
    @State private var savingGoals = false
    @State private var goalsError: String?
    @State private var begun = false
    private var followUpWrites: [FollowUpWrite] { [recordMedicationWrite, medicationWrite, labWrite, relativesWrite, inviteWrite] }
    private func followUpWrite(_ key: String) -> FollowUpWrite? {
        switch key {
        case FollowUpKey.medication: return medicationWrite
        case FollowUpKey.lab: return labWrite
        case FollowUpKey.relatives: return relativesWrite
        case FollowUpKey.invite: return inviteWrite
        default: return nil
        }
    }
    private var unresolved: Bool {
        memberDraft.submit.snapshot != nil || recordDraft.submit.snapshot != nil
            || followUpWrites.contains { $0.submit.snapshot != nil }
    }
    /// The step holding an unresolved attempt, if any. TWIN: Android `heldStep`.
    private var heldStep: String? {
        if memberDraft.submit.snapshot != nil { return "member" }
        if recordDraft.submit.snapshot != nil || recordMedicationWrite.submit.snapshot != nil { return "record" }
        return [FollowUpKey.medication, FollowUpKey.lab, FollowUpKey.relatives, FollowUpKey.invite]
            .first { followUpWrite($0)?.submit.snapshot != nil }
    }
    private var busy: Bool {
        memberDraft.submit.saving || recordDraft.submit.saving
            || followUpWrites.contains { $0.submit.saving }
    }
    /// A session boundary or family switch: no attempt may carry over to another family or login.
    private func resetFollowUpWrites() { followUpWrites.forEach { $0.submit.clear() } }

    /// Both of the record step's forms start over.
    private func resetRecordStep() { recordDraft.reset(); recordMedicationWrite.submit.clear() }

    // Fixed once the first screen is left: the document step going away later would drop a chosen
    // file and move every screen after it. TWIN: Android `documentsPage`.
    @State private var documentsPage: Bool?
    private var documentsOn: Bool { documentsPage ?? session.flag("documents") }
    private func fixDocumentsPage() {
        if step > 0 && documentsPage == nil && session.flagResolution == .resolved { documentsPage = documentsOn }
    }
    // Fixed once the goal question is left: a page switched off later must not take away a step the
    // person is typing in, or one that holds an unconfirmed save. TWIN: Android `stepCtx`.
    @State private var stepCtx: GoalContext?
    private var goalCtx: GoalContext {
        stepCtx ?? GoalContext(
            canManage: session.canManage,
            soloMembers: soloMembers(session.usage),
            soloUsers: soloUsers(session.usage),
            emailInEnabled: session.flag("email_in"),
            medicationsEnabled: session.flag("medications"),
            labsEnabled: session.flag("labs"),
            documentsEnabled: documentsOn
        )
    }
    private var effectiveGoals: [String] {
        let offered = availableGoals(goalCtx)
        return (goals ?? gateSelection(session.me.goals, goalCtx)).filter { offered.contains($0) }
    }
    private var discardOpen: Binding<Bool> {
        Binding(get: { pendingDiscard != nil }, set: { open in if !open { pendingDiscard = nil } })
    }

    /// The key of the screen on show (nil while the wizard is not eligible to show).
    private var currentKey: String? {
        guard let steps = wizard?.steps, !steps.isEmpty else { return nil }
        return steps[min(step, steps.count - 1)].key
    }
    /// Unsaved typed input on the CURRENT form. The member, record and document forms keep their
    /// fields in a draft holder; every other form reports through `formDirty`.
    private func isDirty(_ key: String?) -> Bool {
        switch key {
        case "member": return memberDraft.isDirty
        case "record": return recordDraft.isDirty
        case "document": return documentDraft.isDirty
        default: return formDirty
        }
    }
    /// ONE guard for every way out of a form: Skip/Next, and "Finish later". The unconfirmed-save
    /// prompt (`leaving`) wins over the discard prompt.
    private func guarded(_ key: String?, _ leave: @escaping () -> Void) {
        if needsDiscardConfirm(dirty: isDirty(key), unresolved: unresolved) { pendingDiscard = leave } else { leave() }
    }
    /// Reaching the recap means the run is complete, so a bare dismiss there finishes it.
    private func dismissFrom(_ key: String?) {
        if key == RECAP_KEY { finish("done") } else { finish(nil) }
    }
    private func requestDismiss() {
        // SwiftUI can report the page's dismissal after `finish` closed it: asking then would leave
        // the prompt armed, to pop up over the next replay.
        guard !busy, !closed, !unitsNeeded else { return }
        if unresolved { leaving = true; return }
        let key = currentKey
        guarded(key) { dismissFrom(key) }
    }

    private struct WizardData {
        let selfMember: MemberDto?
        let steps: [StartStep]
    }

    /// The full eligibility gate — nil means "show nothing" (the Android early returns).
    private var wizard: WizardData? {
        // Read-only viewers can't add data, so never nudge them (parity with the web canEdit
        // gate).
        if !canEdit(session) { return nil }
        let welcomeStatus = session.onboarding["welcome"] // nil = unstarted; "done" | "skipped"
        // Already finished/skipped and not explicitly replaying → nothing to show.
        if !forceOpen && welcomeStatus != nil { return nil }
        // The units are the first thing setup saves, so an account that has them was set up before.
        // TWIN: Android `GettingStartedCard`, web `OnboardingProvider`.
        if !forceOpen && !begun && session.me.unit_system != nil { return nil }
        // Don't stack on top of the "not a medical device" disclaimer — wait until it's accepted,
        // then flow straight into onboarding (the session reload on accept recomposes us). Parity
        // with the web OnboardingProvider / Android gate.
        if session.me.disclaimer_acknowledged_at == nil { return nil }

        // Wait for the underlying data before deciding anything (avoids a flash / wrong state).
        guard let members, let records, let measurements else { return nil }
        // A page switched on while the wizard is open starts a read: that must not close it.
        if !begun && (documents == nil || medications == nil) { return nil }

        let selfMember = members.first { $0.is_self }
        let profileDone = selfMember != nil
            && (selfMember!.has_photo || selfMember!.birth_year != nil || selfMember!.sex != nil)
        let membersDone = members.count > 1
        // The record step saves a medication as a real one, so a medication completes it too.
        let recordDone = !records.isEmpty || !(medications ?? []).isEmpty
        let measurementDone = !measurements.isEmpty
        let documentDone = !(documents ?? []).isEmpty

        // An account with any real health activity is clearly already in use — auto-open is for
        // *fresh* accounts only, so retire the wizard even if the checklist isn't 100%. "Replay
        // setup" (forceOpen) ignores this gate. Mirrors the web `hasRealActivity` gate.
        // Once the page has been shown (`begun`), saving data must not retire it from under the
        // user: this gate decides whether to OPEN, not whether to stay open.
        if !forceOpen && !begun && (membersDone || recordDone || measurementDone || documentDone) { return nil }

        // Order matters: each step's inline quick-add form is picked by the step's `key`
        // (see the `switch s.key` below). Solo declutter: a 1-seat unit drops the
        // add-a-family-member step (twin of web buildStarterSteps `canAddOthers`).
        var baseSteps = [
            StartStep(
                key: "profile",
                title: "Complete your profile",
                blurb: "Add a photo, birth year or sex so your record feels like yours.",
                done: profileDone, cta: "Complete profile"
            ),
        ]
        if !soloMembers(session.usage) {
            baseSteps.append(
                StartStep(
                    key: "member",
                    title: "Add a family member",
                    blurb: "Track a partner, child or parent alongside you.",
                    done: membersDone, cta: "Add a person"
                )
            )
        }
        baseSteps.append(contentsOf: [
            StartStep(
                key: "record",
                title: session.flag("medications") ? "Record a condition, medication or allergy" : "Record a condition or allergy",
                blurb: "Jot down something you'd want a doctor to know.",
                done: recordDone, cta: "Add a record"
            ),
            StartStep(
                key: "measurement",
                title: "Log a measurement",
                blurb: "Weight, blood pressure, glucose — start a trend.",
                done: measurementDone, cta: "Log a reading"
            ),
        ])
        if documentsOn {
            baseSteps.append(
                StartStep(
                    key: "document",
                    title: "Upload a document",
                    blurb: "A lab report, prescription or scan, kept encrypted.",
                    done: documentDone, cta: "Upload"
                )
            )
        }
        let doneCount = baseSteps.filter(\.done).count
        // Nothing left to do — quietly retire it (unless replaying, where the recap still shows).
        if !forceOpen && !begun && doneCount == baseSteps.count { return nil }

        // The five base steps, the goal gate, a screen per follow-up step the ticked goals produce
        // (none for zero goals), then the recap. TWIN: web GettingStartedWizard / Android
        // GettingStartedCard.
        let steps = wizardKeys(baseSteps.map(\.key), effectiveGoals, goalCtx).map { k -> StartStep in
            if let base = baseSteps.first(where: { $0.key == k }) { return base }
            switch k {
            case GOAL_GATE_KEY: return StartStep(key: k, title: GOAL_GATE_TITLE, blurb: GOAL_GATE_HINT, done: false, cta: "Next")
            case RECAP_KEY: return StartStep(key: k, title: "You're all set", blurb: "Here's what you saved just now.", done: false, cta: "Finish")
            default:
                let def = followUpDef(k)
                return StartStep(key: k, title: def.title, blurb: def.description, done: false, cta: "Skip step")
            }
        }
        return WizardData(selfMember: selfMember, steps: steps)
    }

    /// Finish with an explicit value ("done"), or nil for a bare dismiss (swipe) — which
    /// records "skipped" only if welcome is still unset, so replaying from Settings then
    /// dismissing never downgrades a prior "done" (parity with the web wizard).
    private func finish(_ value: String?) {
        guard !closed else { return }
        closed = true
        WelcomeWizard.shared.forceOpen = false
        if let value {
            vm.markOnboarding("welcome", value)
        } else if session.onboarding["welcome"] == nil {
            vm.markOnboarding("welcome", "skipped")
        }
    }

    /// After a step's inline save (or an explicit skip), move on — or finish the whole flow.
    private func advance() {
        if currentKey == GOAL_GATE_KEY { stepCtx = goalCtx }
        if let steps = wizard?.steps, step < steps.count - 1 {
            step += 1
        } else {
            finish("done")
        }
    }

    /// The gate's Next: store the ticked goals (only if they changed), then move on. Ticking nothing
    /// is fine. A failed save shows the error with "Continue without saving". TWIN: Android
    /// `saveGoalsAndAdvance`.
    private func saveGoalsAndAdvance() {
        let picked = effectiveGoals
        if !goalsChanged(session.me.goals, picked) { advance(); return }
        savingGoals = true
        goalsError = nil
        Task { @MainActor in
            do {
                try await vm.repo.saveOnboardingGoals(picked)
                goals = picked
                vm.reloadSession()
                advance()
            } catch {
                goalsError = "Couldn't save your choices. Try again, or continue without saving."
            }
            savingGoals = false
        }
    }

    var body: some View {
        // The card itself renders nothing in the dashboard column — it only hosts the page.
        Color.clear
            .frame(height: 0)
            .accessibilityHidden(true)
            .onChange(of: forceOpen) { _, force in
                // A replay starts over at the first step with no leftovers from the last run.
                // Reopened over an unresolved attempt (left with "Leave form"), it starts on that
                // attempt's own step: its locked form and Retry. TWIN: Android `heldStep`.
                if force {
                    closed = false; goals = nil; goalsError = nil; recapItems = []; formDirty = false
                    leaving = false; pendingDiscard = nil
                    if followUpWrites.allSatisfy({ $0.submit.snapshot == nil }) { stepCtx = nil }
                    if heldStep == nil { documentsPage = nil }
                    step = replayStartStep(wizard?.steps.map(\.key) ?? [], heldStep)
                }
            }
            .onChange(of: step) { _, _ in fixDocumentsPage() }
            .onChange(of: session.flagResolution) { _, _ in fixDocumentsPage() }
            .fullScreenCover(
                isPresented: Binding(
                    get: { wizard != nil && !closed },
                    // Only a dismiss the person started asks first: the page closing after
                    // `finish` reports here too, and must not leave a stale prompt for a reopen.
                    set: { presented in if !presented && !closed { requestDismiss() } }
                )
            ) {
                if let data = wizard {
                    wizardPage(data)
                        .environmentObject(vm)
                        .onAppear { begun = true }
                        .leaveFormPrompt($leaving) { finish(nil) }
                        .alert(DISCARD_TITLE, isPresented: discardOpen) {
                            Button(DISCARD_CONFIRM, role: .destructive) {
                                let leave = pendingDiscard
                                pendingDiscard = nil
                                memberDraft.discard(); recordDraft.discard(); formDirty = false
                                leave?()
                            }
                            Button(DISCARD_KEEP, role: .cancel) {}
                        }
                }
            }
            .onChange(of: session.activeFamilyId) { _, _ in memberDraft.reset(); resetRecordStep(); resetFollowUpWrites(); closed = true }
            .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: vm.repo.tokens).receive(on: DispatchQueue.main)) { _ in
                memberDraft.reset(); resetRecordStep(); resetFollowUpWrites(); closed = true; unitsSaved = false
            }
    }

    @ViewBuilder private func wizardPage(_ data: WizardData) -> some View {
        let key = currentKey
        VStack(spacing: 0) {
            HStack {
                BrandMark(height: 40, boxed: true)
                Spacer(minLength: 0)
                if unitsNeeded {
                    WelcomeSignOut(vm: vm)
                } else if key != RECAP_KEY {
                    Button("Finish later", action: requestDismiss).disabled(busy)
                }
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
            if unitsNeeded {
                ScrollView { ContentColumn { WelcomeUnits(vm: vm) { unitsSaved = true }.padding(20) } }
            } else {
                wizardSteps(data)
            }
        }
        .background(Color.brandBackground.ignoresSafeArea())
    }

    @ViewBuilder private func wizardSteps(_ data: WizardData) -> some View {
        let steps = data.steps
        // Defensive: the step list can shrink between renders (usage arriving with a
        // session reload while the page is open) — never index past the end.
        let stepIndex = min(step, steps.count - 1)
        let s = steps[stepIndex]
        let repo = vm.repo
        let fid = session.activeFamilyId
        ScrollView {
            ContentColumn {
                VStack(alignment: .leading, spacing: 12) {
                    WelcomeTitle()
                    MutedText("A few quick steps to set up your private health space. Step \(stepIndex + 1) of \(steps.count).")
                    Text(s.title)
                        .font(.headline)
                        .fontWeight(.semibold)
                        .accessibilityAddTraits(.isHeader)
                    MutedText(s.blurb)
                    // The step's quick-add form is rendered INLINE right here (no dialog, no
                    // navigation). `.id(s.key)` resets the field state between steps (Compose
                    // `key(s.key)` parity).
                    Group {
                        switch s.key {
                        case "profile":
                            if let selfMember = data.selfMember {
                                OnboardProfileForm(repo: repo, fid: fid, member: selfMember, onDirty: { formDirty = $0 }, onSaved: advance)
                            }
                        case "member":
                            if let selfMember = data.selfMember {
                                OnboardMemberForm(repo: repo, fid: fid, anchorId: selfMember.id, onRecap: { recapItems.append($0) }, onSaved: { memberDraft.reset(); advance() }, draft: memberDraft)
                            }
                        case "record":
                            if let selfMember = data.selfMember {
                                OnboardRecordForm(repo: repo, fid: fid, memberId: selfMember.id, taxonomy: session.usage?.preferred_taxonomy ?? "none",
                                    medicationsOn: session.flag("medications"),
                                    medicationScope: FollowUpScope(
                                        familyId: fid, selfId: selfMember.id, onDone: { resetRecordStep(); advance() },
                                        // The record draft reports its own unsaved input.
                                        markDirty: { _ in }, addRecap: { recapItems.append($0) },
                                        vm: vm, session: session, write: recordMedicationWrite),
                                    onRecap: { recapItems.append($0) }, onSaved: { resetRecordStep(); advance() },
                                    draft: recordDraft, medicationWrite: recordMedicationWrite)
                            }
                        case "measurement":
                            if let selfMember = data.selfMember {
                                OnboardMeasurementForm(repo: repo, fid: fid, memberId: selfMember.id, me: session.me, onDirty: { formDirty = $0 }, onRecap: { recapItems.append($0) }, onSaved: advance)
                            }
                        case "document":
                            if let selfMember = data.selfMember {
                                OnboardDocumentForm(vm: vm, session: session, memberId: selfMember.id, onRecap: { recapItems.append($0) }, onSaved: advance, draft: documentDraft)
                            }
                        case GOAL_GATE_KEY:
                            OnboardGoalGate(available: availableGoals(goalCtx), selected: effectiveGoals, enabled: !savingGoals) { id in
                                goals = toggleGoal(effectiveGoals, id, goalCtx)
                                goalsError = nil
                            }
                            if let message = goalsError {
                                Text(message)
                                    .foregroundStyle(Color.brandDestructive)
                                    .accessibilityAddTraits(.updatesFrequently)
                                Button("Continue without saving") { goalsError = nil; advance() }
                            }
                        case RECAP_KEY:
                            OnboardRecap(items: recapItems) { route in
                                finish("done")
                                onOpen(route)
                            }
                        default:
                            if let selfMember = data.selfMember {
                                followUpDef(s.key).content(FollowUpScope(
                                    familyId: fid, selfId: selfMember.id, onDone: advance,
                                    markDirty: { formDirty = $0 },
                                    addRecap: { recapItems.append($0) },
                                    vm: vm, session: session, write: followUpWrite(s.key)))
                            }
                        }
                    }
                    .id(s.key)
                    // A form's unsaved-input flag belongs to that form alone.
                    .onChange(of: s.key) { _, _ in formDirty = false }
                    HStack {
                        // "Skip step" skips only THIS step (never the whole setup); once a step
                        // is done it reads "Next". "Finish later" (above) leaves the wizard.
                        // Skipping over typed input asks first (`guarded`).
                        switch s.key {
                        case RECAP_KEY:
                            Button("Finish") { finish("done") }
                        case GOAL_GATE_KEY:
                            Button("Next") { saveGoalsAndAdvance() }.disabled(savingGoals)
                        default:
                            Button(s.done ? "Next" : "Skip step") { guarded(s.key) { step = stepIndex + 1 } }.disabled(unresolved)
                        }
                        Spacer(minLength: 0)
                    }
                }
                .padding(20)
            }
        }
    }
}

private struct WelcomeTitle: View {
    var body: some View {
        Text("Welcome to DossierMD")
            .font(.system(.largeTitle, design: .serif))
            .fontWeight(.semibold)
            .accessibilityAddTraits(.isHeader)
    }
}

/// Until the units are saved the page cannot be closed, so it offers the account's way out.
private struct WelcomeSignOut: View {
    let vm: MainViewModel
    @State private var asked = false

    var body: some View {
        Button("Sign out") { asked = true }.signOutConfirm($asked) { vm.logout() }
    }
}

/// The setup's one required choice. TWIN: web GettingStartedWizard's first screen / Android `WelcomeUnits`.
private struct WelcomeUnits: View {
    let vm: MainViewModel
    let onSaved: () -> Void
    @State private var picked = ""
    @State private var saving = false
    @State private var failed = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            WelcomeTitle()
            MutedText("Let's set up your private health space. Choose your units first. You can skip any step after that, and come back anytime.")
            Text("Measurement units").font(.headline).accessibilityAddTraits(.isHeader)
            MutedText("What weight, height and temperature are logged in. You can change this later in Settings.")
            ChipRow(options: [("metric", "Metric (kg, cm, °C)"), ("imperial", "Imperial (lb, in, °F)")], selected: picked) {
                picked = $0; failed = false
            }
            .disabled(saving)
            if failed { WriteErrorText(message: "Couldn't save your units. Try again.") }
            if picked.isEmpty { MutedText("Choose your measurement units to continue.") }
            OnboardSaveButton(enabled: !picked.isEmpty && !saving, label: saving ? "Saving…" : "Get started", onClick: saveUnits)
        }
    }

    private func saveUnits() {
        let units = picked
        saving = true
        failed = false
        Task { @MainActor in
            defer { saving = false }
            do {
                _ = try await boundedFormWrite { @MainActor in
                    try await vm.saveSettingsProfile(
                        ProfileUpdate(temperature_unit: units == "imperial" ? "f" : "c", unit_system: units), expected: units
                    ) { $0.unit_system ?? "" }
                }
                onSaved()
            } catch {
                failed = true
            }
        }
    }
}

// A tiny curated type set for onboarding (full editor offers the rest + dates/coding). "medication"
// saves a real medication.
private let ONBOARD_RECORD_TYPES: [(String, String)] = [
    ("condition", "Condition"),
    ("medication", "Medication"),
    ("allergy", "Allergy"),
    ("procedure", "Procedure"),
    ("note", "Note"),
]

// Curated metrics for the onboarding quick-log; blood_pressure is paired.
private let ONBOARD_METRICS = [
    "weight", "height", "blood_pressure", "heart_rate", "blood_glucose", "temperature",
]


/// Shared "Save" button for the inline onboarding forms (the follow-up steps reuse it).
struct OnboardSaveButton: View {
    let enabled: Bool
    var label = "Save"
    let onClick: () -> Void

    var body: some View {
        Button(action: onClick) {
            Text(label).frame(maxWidth: .infinity)
        }
        .buttonStyle(.brandProminent)
        .disabled(!enabled)
    }
}

private struct OnboardProfileForm: View {
    let repo: DossierMDRepository
    let fid: String
    let member: MemberDto
    let onDirty: (Bool) -> Void
    let onSaved: () -> Void

    @State private var birthYear: String
    @State private var sex: String
    @State private var submit = CreateSubmit()

    init(repo: DossierMDRepository, fid: String, member: MemberDto, onDirty: @escaping (Bool) -> Void, onSaved: @escaping () -> Void) {
        self.repo = repo
        self.fid = fid
        self.member = member
        self.onDirty = onDirty
        self.onSaved = onSaved
        _birthYear = State(initialValue: member.birth_year.map(String.init) ?? "")
        _sex = State(initialValue: member.sex ?? "")
    }

    var body: some View {
        FormActionMessage(error: submit.error)
        Field("Birth year", text: $birthYear, keyboard: .numberPad)
            .onChange(of: birthYear) { _, value in
                let digits = value.filter(\.isNumber)
                if digits != value { birthYear = digits }
            }
        ChipRow(
            options: [
                ("female", "Female"), ("male", "Male"), ("intersex", "Intersex"), ("unknown", "Unknown"),
            ],
            selected: sex
        ) { sex = $0 }
        // Typed input not yet saved (the stored values are the defaults, not input).
        let dirty = birthYear != (member.birth_year.map(String.init) ?? "") || sex != (member.sex ?? "")
        OnboardSaveButton(enabled: !submit.saving && (!birthYear.trimmed.isEmpty || !sex.trimmed.isEmpty),
                          label: submit.saving ? "Saving…" : "Save") {
            let update = FamilyMemberCreate(
                display_name: member.display_name,
                sex: sex.isEmpty ? nil : sex,
                birth_year: Int(birthYear)
            )
            sendEdit($submit, failure: "Couldn't save this person.", {
                _ = try await repo.api.updateMember(fid, member.id, update)
            }, onSaved: {
                MembersRefresh.shared.bump()
                onSaved()
            })
        }
        .onChange(of: dirty, initial: true) { _, isDirty in onDirty(isDirty) }
    }
}

private final class OnboardMemberDraft: ObservableObject {
    @Published var name = ""
    // Nothing is preselected; the shared relationship choices (UI/Relationships.swift).
    @Published var term = UNSELECTED_RELATIONSHIP
    @Published var submit = CreateSubmit()
    /// Typed input not yet saved. The relation chip alone is a choice, not input.
    var isDirty: Bool { !name.trimmed.isEmpty }
    /// "Discard": drop the typed name and the choice. TWIN: Android `OnboardMemberDraft.reset`.
    func discard() { name = ""; term = UNSELECTED_RELATIONSHIP }
    func reset() {
        submit.clear()
        name = ""; term = UNSELECTED_RELATIONSHIP
    }
}

private struct OnboardMemberForm: View {
    let repo: DossierMDRepository
    let fid: String
    let anchorId: String
    let onRecap: (RecapItem) -> Void
    let onSaved: () -> Void
    @ObservedObject var draft: OnboardMemberDraft

    private var write: CreateSubmit { draft.submit }
    private var ready: Bool { relationshipChoiceReady(draft.term, anchorId, [anchorId]) }
    var body: some View {
        FormActionMessage(error: write.error, onRetry: write.canRetry ? save : nil,
            retryEnabled: !write.saving, failureRevision: write.failureRevision,
            onStartNewAfterReview: write.phase == .PARKED ? { draft.submit.startNewAfterReview() } : nil)
        Group {
            Field("Their name", text: $draft.name)
            // The same twelve shared choices as the person form, plus the deliberate no-edge choice,
            // in ONE POST /members: a failure saves neither the person nor the link.
            ChipRow(options: RELATION_OPTIONS.map { ($0.label, $0.label) } + [(NO_RELATIONSHIP, NO_RELATIONSHIP_LABEL)],
                    selected: draft.term) { draft.term = $0 }
            if draft.term != UNSELECTED_RELATIONSHIP {
                MutedText(relationshipPreview(draft.name, draft.term, "", true))
            }
        }.disabled(write.editsLocked)
        OnboardSaveButton(enabled: !draft.name.trimmed.isEmpty && ready && !write.editsLocked && !write.saving) { save() }
    }

    private func save() {
        do {
            let body = FamilyMemberCreate(display_name: draft.name.trimmed, sex: relationOption(draft.term)?.sex,
                relationship: memberRelationship(draft.term, anchorId, shareParents: true, biological: true))
            let owner = formWriteOwner(repo, fid, anchorId, "members")
            let proposal = try formWriteSnapshot(body, owner: owner, submit: draft.submit)
            guard let frozen = draft.submit.begin(snapshot: proposal) else { return }
            Task { @MainActor in
                var createdId: String?
                let result = await runFormWrite(snapshot: frozen) { snapshot in
                    let created = try await repo.api.createMember(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                    guard formWriteCurrent(snapshot, repo: repo) else { throw CancellationError() }
                    createdId = created.id
                    return .SYNCED
                }
                guard draft.submit.snapshot == frozen, fid == frozen.owner.familyId, formWriteCurrent(frozen, repo: repo) else { return }
                draft.submit.end(outcome: result.outcome, error: result.error)
                if result.outcome != nil && result.error == nil, let id = createdId {
                    MembersRefresh.shared.bump()
                    onRecap(RecapItem(kind: "member", id: id, label: draft.name.trimmed, route: "person/\(id)"))
                    onSaved()
                }
            }
        } catch { draft.submit.end(formWriteFailureMessage(error, "Could not prepare the person.")) }
    }
}

private final class OnboardRecordDraft: ObservableObject {
    @Published var type = ONBOARD_RECORD_TYPES.first!.0
    @Published var title = ""
    @Published var submit = CreateSubmit()
    // The condition/allergy term picked from the catalogue (the same selection the Add-record
    // dialog keeps); only a deliberate pick supplies a code. TWIN: Android OnboardRecordDraft.
    @Published var selection = ConditionCatalogSelection()
    // The canonical record date model (UI/Records.swift): starts at "I don't know", never today.
    @Published var dates = RecordFormState()
    @Published var conditionSearch = CatalogueSearch<ConditionConceptOut>()
    /// The record the server stored for the frozen attempt, for the recap.
    var saved: RecapItem?
    /// Typed input not yet saved. The type chip alone is a default, not input.
    var isDirty: Bool { !title.trimmed.isEmpty || dates != RecordFormState() }
    /// "Discard": drop the typed title. An unresolved attempt keeps its frozen draft.
    /// TWIN: Android `OnboardRecordDraft.reset`.
    func discard() {
        if submit.snapshot == nil {
            type = ONBOARD_RECORD_TYPES.first!.0; title = ""
            selection = ConditionCatalogSelection(); dates = RecordFormState()
        }
    }
    func reset() {
        submit.clear()
        saved = nil
        type = ONBOARD_RECORD_TYPES.first!.0; title = ""
        selection = ConditionCatalogSelection(); dates = RecordFormState()
        conditionSearch = CatalogueSearch<ConditionConceptOut>()
    }
}

/// The document step's hand-off to the wizard's discard guard: a chosen file is typed input that
/// is lost on Skip until it is uploaded. TWIN: web `StarterDocumentContext` / Android
/// `OnboardDocumentDraft`.
private final class OnboardDocumentDraft: ObservableObject {
    /// A file is chosen (whatever the upload is doing).
    @Published var chosen = false
    var isDirty: Bool { chosen }
}

/// The more-documents step's door to the document form (the form itself stays file-private): one
/// upload with a draft of its own, reporting a chosen file as unsaved input. TWIN: Android
/// `MoreDocumentsStep` calling `OnboardDocumentForm`.
struct OnboardMoreDocumentForm: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    let memberId: String
    let onRecap: (RecapItem) -> Void
    let onDirty: (Bool) -> Void
    let onSaved: () -> Void
    @StateObject private var draft = OnboardDocumentDraft()

    var body: some View {
        OnboardDocumentForm(vm: vm, session: session, memberId: memberId, onRecap: onRecap, onSaved: onSaved, draft: draft)
            .onReceive(draft.$chosen) { onDirty($0) }
    }
}

private struct OnboardRecordForm: View {
    let repo: DossierMDRepository
    let fid: String
    let memberId: String
    let taxonomy: String
    let medicationsOn: Bool
    let medicationScope: FollowUpScope
    let onRecap: (RecapItem) -> Void
    let onSaved: () -> Void
    @ObservedObject var draft: OnboardRecordDraft
    @ObservedObject var medicationWrite: FollowUpWrite

    private var canCode: Bool { draft.type == "condition" || draft.type == "allergy" }
    private var isMed: Bool { draft.type == "medication" }
    private var category: String { draft.type == "allergy" ? "Allergy" : "Condition" }
    private var selectionScope: String { "\(fid)|\(memberId)|\(draft.type)|\(taxonomy)" }

    private func conceptCodes(_ concept: ConditionConceptOut) -> String {
        let codes = [
            concept.icd10.flatMap { $0.isEmpty ? nil : "ICD-10 \($0)" },
            concept.snomed.flatMap { $0.isEmpty ? nil : "SNOMED \($0)" },
            concept.loinc.flatMap { $0.isEmpty ? nil : "LOINC \($0)" },
        ].compactMap { $0 }.joined(separator: " · ")
        return codes.isEmpty ? "Free text" : codes
    }

    private var typeChips: some View {
        ChipRow(options: ONBOARD_RECORD_TYPES.filter { medicationsOn || $0.0 != "medication" || isMed }, selected: draft.type) { picked in
            guard picked != draft.type else { return }
            // A refused attempt ends with its form, and a picked term never rides onto another type.
            draft.submit.clear(); medicationWrite.submit.clear(); draft.selection.clear()
            draft.type = picked
        }
    }

    // Medications have one home: that type saves a real medication, through the medication step's own
    // form, over the name already typed. TWIN: Android OnboardRecordForm.
    @ViewBuilder var body: some View {
        if isMed {
            typeChips.disabled(medicationWrite.submit.editsLocked)
            MedicationStep(scope: medicationScope, name: $draft.title)
        } else {
            recordFields
        }
    }

    @ViewBuilder private var recordFields: some View {
        FormActionMessage(error: draft.submit.error, onRetry: draft.submit.canRetry ? { if let snapshot = draft.submit.snapshot { dispatch(snapshot) } } : nil,
            retryEnabled: !draft.submit.saving, failureRevision: draft.submit.failureRevision,
            onStartNewAfterReview: draft.submit.phase == .PARKED ? { draft.submit.startNewAfterReview() } : nil)
        Group {
            typeChips
            Field("What is it? (e.g. Asthma)", text: Binding(
                get: { draft.title },
                set: { draft.title = $0; draft.selection.retain(title: $0, scope: selectionScope) }
            ))
        }.disabled(draft.submit.editsLocked)
        // A scope change (the type chip, family, person or taxonomy) drops the picked term, so an
        // "Asthma" pick can never ride onto an Allergy. TWIN: AddRecordDialog.
        .onChange(of: selectionScope) { _, _ in draft.selection.clear() }
        // The shared catalogue typeahead (250 ms pause, 2-character floor, failed kept apart from empty).
        .catalogueSearch($draft.conditionSearch, query: canCode ? draft.title : "", scope: "\(selectionScope)|\(category)") { [repo, fid, category] q in
            try await CatalogueAnswer(items: repo.api.conditionCatalog(fid, q: q, category: category).concepts)
        }
        if canCode {
            let matchedCode = draft.selection.codeFor(taxonomy)
            if !draft.title.trimmed.isEmpty {
                MutedText(matchedCode.map { "Coded as \(taxonomy.uppercased()) \($0)" } ?? "Saved as free text")
            }
            CatalogueSearchNotice(search: $draft.conditionSearch)
            if draft.title.trimmed.count >= CATALOGUE_MIN_QUERY {
                ForEach(draft.selection.alternatives(draft.conditionSearch.items, taxonomy: taxonomy), id: \.label) { concept in
                    Button {
                        draft.selection.choose(concept, scope: selectionScope)
                        draft.title = concept.label
                    } label: {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(concept.label)
                            MutedText(conceptCodes(concept))
                        }.frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .disabled(draft.submit.editsLocked)
                }
            }
            if draft.selection.concept != nil {
                Button("Save as free text") { draft.selection.clear() }.disabled(draft.submit.editsLocked)
            }
        }
        // The same canonical date fields as the Add-record dialog (UI/Records.swift RecordDateFields).
        RecordDateFields(state: draft.dates, dateLabel: recordVocabulary(draft.type).dateLabel, enabled: !draft.submit.editsLocked) { draft.dates = $0 }
        OnboardSaveButton(enabled: !draft.title.trimmed.isEmpty && recordDateError(draft.dates) == nil && !draft.submit.saving && !draft.submit.editsLocked) {
            do {
                // A listed condition/allergy is stored coded, as the Add-record dialog does.
                let code = canCode ? draft.selection.codeFor(taxonomy) : nil
                let record = RecordCreate(member_id: memberId, record_type: draft.type, title: draft.title.trimmed,
                                          code_system: code != nil ? taxonomy : nil, code: code,
                                          code_display: code != nil ? draft.selection.concept?.label : nil).withDates(recordDates(draft.dates))
                dispatch(try formWriteSnapshot(record, owner: formWriteOwner(repo, fid, memberId, "records"), submit: draft.submit))
            } catch { draft.submit.end(formWriteFailureMessage(error, "Could not prepare the record.")) }
        }
    }
    private func dispatch(_ proposal: WriteSnapshot) {
        guard let frozen = draft.submit.begin(snapshot: proposal) else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                let created = try await repo.api.createRecord(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                await MainActor.run {
                    guard draft.submit.snapshot == snapshot else { return }
                    draft.saved = RecapItem(kind: "record", id: created.id, label: created.title, route: "medical-history")
                }
                return .SYNCED
            }
            guard draft.submit.snapshot == frozen, fid == frozen.owner.familyId,
                  formWriteCurrent(frozen, repo: repo) else { return }
            draft.submit.end(outcome: result.outcome, error: result.error)
            guard result.outcome != nil else { return }
            let failure = result.error
            if failure == nil, let saved = draft.saved { onRecap(saved) }
            if failure == nil { onSaved() }
        }
    }
}

private struct OnboardMeasurementForm: View {
    let repo: DossierMDRepository
    let fid: String
    let memberId: String
    let me: Me
    let onDirty: (Bool) -> Void
    let onRecap: (RecapItem) -> Void
    let onSaved: () -> Void

    @State private var metric = ONBOARD_METRICS.first!
    @State private var value = ""
    @State private var value2 = ""
    // ONE retained keyed attempt: a lost answer locks the reading as sent and Retry resends it.
    // TWIN: Android OnboardingScreens OnboardMeasurementForm / web GettingStartedWizard MeasurementForm.
    @State private var submit = CreateSubmit()

    /// The ONE sender for Save and Retry (a closure, so both resend this exact frozen reading).
    /// Offline-capable quick-log (queued + replayed on a transport failure). DossierMD refusing the
    /// reading keeps it in the form with the reason, as LogMeasurementScreen does, instead of
    /// advancing as if it had saved.
    private var send: (WriteSnapshot) -> Void { { proposal in
        guard formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await repo.logMeasurement(snapshot.owner.familyId, try snapshot.decoded(MeasurementCreate.self),
                    frozenBodyJson: snapshot.bodyJson, idempotencyKey: snapshot.key)
            }
            guard submit.snapshot == frozen, formWriteCurrent(frozen, repo: repo) else { return }
            submit.end(outcome: result.outcome, error: result.error)
            if result.outcome != nil {
                onRecap(RecapItem(kind: "measurement", id: "", label: "\(prettyMetric(metric, nil)) reading", route: "measurements/\(memberId)"))
                onSaved()
            }
        }
    } }

    var body: some View {
        let unit = accountDisplayUnit(metric, me) ?? "" // the units chosen on the first screen
        let paired = metric == "blood_pressure"
        FormActionMessage(error: submit.error,
            onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { send(snapshot) } } : nil,
            retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
        ChipRow(
            options: ONBOARD_METRICS.map { ($0, prettyMetric($0, nil)) },
            selected: metric
        ) { m in
            guard !submit.editsLocked else { return }
            metric = m
            value = ""
            value2 = ""
        }
        .disabled(submit.editsLocked)
        let parsed = parseNumber(value)
        let parsed2 = parseNumber(value2)
        let draftError = value.trimmed.isEmpty ? nil : measurementDraftError(metric, value, paired ? value2 : nil, unit)
        DecimalField(paired ? "Systolic (\(unit))" : ("Value" + (unit.isEmpty ? "" : " (\(unit))")),
            text: $value, error: draftError?.field == "value" ? draftError?.message : nil) { _, _ in }
            .disabled(submit.editsLocked)
        if paired {
            DecimalField("Diastolic (\(unit))", text: $value2,
                error: draftError?.field == "value2" ? draftError?.message : nil) { _, _ in }
                .disabled(submit.editsLocked)
        }
        OnboardSaveButton(enabled: parsed != nil && (!paired || parsed2 != nil) && draftError == nil && !submit.editsLocked) {
            guard !submit.editsLocked, let parsed, !paired || parsed2 != nil, draftError == nil else { return }
            // The reading's moment is frozen here, once, so a Retry never re-times it.
            let reading = MeasurementCreate(
                member_id: memberId,
                metric_type: metric,
                value: parsed,
                value2: paired ? parsed2 : nil,
                unit: unit,
                measured_at: ISO8601DateFormatter().string(from: Date())
            )
            do { send(try formWriteSnapshot(reading, owner: formWriteOwner(repo, fid, memberId, "measurements"), submit: submit)) }
            catch { submit.end(formWriteFailureMessage(error, "Couldn't save the reading. Your details are still here.")) }
        }
        .onChange(of: !value.trimmed.isEmpty || !value2.trimmed.isEmpty, initial: true) { _, dirty in onDirty(dirty) }
    }
}

private struct OnboardDocumentForm: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    let memberId: String
    let onRecap: (RecapItem) -> Void
    let onSaved: () -> Void
    @ObservedObject var draft: OnboardDocumentDraft

    @State private var type = DOCUMENT_TYPE_FILTERS.first!.0
    @State private var docName = ""
    @State private var picked: URL?
    @State private var showPicker = false
    // "Sync only on Wi-Fi" (Data & background settings) — the wizard's first upload is a
    // transfer like any other, so a large one on mobile data asks first.
    @State private var cellularConfirmOpen = false
    @State private var pendingSize: Int64?
    // One canonical keyed attempt — the picked file's bytes and the type freeze on
    // Save; a lost answer keeps them locked with Retry of the same upload and key.
    // TWIN: web GettingStartedWizard DocumentForm / Android OnboardDocumentForm.
    @State private var submit = CreateSubmit()
    // The read or send in flight, cancelled when the step goes away (as UploadDocumentDialog).
    @State private var uploadTask: Task<Void, Never>?
    @State private var reading = false
    @State private var readError: String?

    private var locked: Bool { reading || submit.editsLocked }

    var body: some View {
        FormActionMessage(error: submit.error ?? readError,
            onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
            retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
        ChipRow(options: DOCUMENT_TYPE_FILTERS, selected: type) { if !locked { type = $0 } }
            .disabled(locked)
        Button {
            showPicker = true
        } label: {
            Text(picked != nil ? "File selected" : "Choose a file").frame(maxWidth: .infinity)
        }
        .buttonStyle(.bordered)
        .disabled(locked)
        .fileImporter(isPresented: $showPicker, allowedContentTypes: [.item]) { result in
            if let url = try? result.get(), !locked { picked = url }
        }
        // TWIN: the main upload dialog's optional name (UploadDocumentDialog).
        Field("Name (optional)", text: $docName)
            .disabled(locked)
            .onChange(of: docName) { _, value in
                if value.count > 400 { docName = String(value.prefix(400)) }
            }
        MutedText("For example, Sleep test results. Leave it blank to use the file name.")
        OnboardSaveButton(enabled: picked != nil && !locked) {
            doUpload()
        }
        // A chosen file is typed input for the wizard's discard guard (Skip asks before dropping it).
        .onChange(of: picked != nil, initial: true) { _, chosen in draft.chosen = chosen }
        // The step leaving the screen hides a send still on the wire: it becomes UNKNOWN and its
        // late answer is ignored (the canonical in-flight rule).
        .onDisappear { draft.chosen = false; submit.parkForPersonSwitch(); uploadTask?.cancel() }
        // "Use mobile data?" — confirming uploads unchanged; cancelling closes the prompt and
        // nothing is queued or deferred.
        .confirmDialog(
            "Use mobile data?",
            isPresented: $cellularConfirmOpen,
            message: mobileDataConfirmMessage(sizeBytes: pendingSize, verb: "upload"),
            confirmLabel: "Upload now",
            isDestructive: false
        ) {
            doUpload(skipCellularCheck: true)
        }
    }

    /// Tap handler — the UploadDocumentDialog twin (Screens/UploadDialog.swift): ask before
    /// spending mobile data on a big upload, then read the file ONCE into the frozen attempt.
    private func doUpload(skipCellularCheck: Bool = false) {
        guard let url = picked, !locked else { return }
        if !skipCellularCheck {
            let size = pickedSizeBytes([url])
            if shouldConfirmLargeTransfer(
                sizeBytes: size,
                wifiOnly: TokenStore().bgWifiOnly(),
                isMetered: NetworkStatus.shared.isExpensive
            ) {
                pendingSize = size
                cellularConfirmOpen = true
                return
            }
        }
        reading = true
        readError = nil
        let name = docName.trimmingCharacters(in: .whitespacesAndNewlines)
        let fields = DocumentUploadFields(member_id: memberId, document_type: type, display_name: name.isEmpty ? nil : name)
        let owner = vm.uploadWriteOwner(session, endpoint: "documents")
        uploadTask = Task { @MainActor in
            let part = try? await readUploadParts([url], field: "file").first
            reading = false
            guard !Task.isCancelled else { return }
            guard let part, let proposal = try? uploadSnapshot(submit, owner: owner, fields: fields, parts: [part]) else {
                readError = "We couldn't read that file. Choose it again."
                return
            }
            dispatch(proposal)
        }
    }

    private func dispatch(_ proposal: WriteSnapshot) {
        guard let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        uploadTask = Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { [vm, session] sending in
                switch await vm.uploadDocument(session: session, frozen: sending, idempotencyKey: sending.key) {
                case .Success: return .SYNCED
                case .PasswordRequired, .PasswordIncorrect:
                    throw LocalWriteRefusal(message: "This file is password-protected. Use Documents to upload it with its password.")
                case .Failed(let message, let cause): throw cause ?? LocalWriteRefusal(message: message)
                }
            }
            // Advance only once the file is stored (twin Android OnboardDocumentForm).
            guard submit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            if result.outcome != nil && result.error == nil {
                let name = docName.trimmingCharacters(in: .whitespacesAndNewlines)
                onRecap(RecapItem(kind: "document", id: "", label: name.isEmpty ? "Document" : name, route: memberScopedRoute("documents", memberId: memberId, queryKey: "member")))
            }
            if result.outcome != nil && result.error == nil { onSaved() }
        }
    }
}
