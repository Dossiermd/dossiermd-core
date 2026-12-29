import SwiftUI

// TWIN: web components/WelcomeSetup.tsx ↔ Android ui/OnboardingScreens.kt — the pages, their copy and what each saves.

/// Setup may still open by itself. The units are the first thing it saves, so an account that has them had it.
func welcomeSetupMayBeDue(_ session: Session) -> Bool {
    canEdit(session) && session.me.disclaimer_acknowledged_at != nil
        && session.onboarding["welcome"] == nil && session.me.unit_system == nil
}

/// Whether the account holds nothing yet. It asks the server only: the copy saved on the phone can be empty
/// or behind, and a read that failed is never "none".
func accountIsNew(_ api: ApiService, _ session: Session) async throws -> Bool {
    let fid = session.activeFamilyId
    guard try await api.members(fid).count <= 1, try await api.records(fid, limit: 1).isEmpty else { return false }
    if session.flag("documents"), try await !api.documents(fid, limit: 1).isEmpty { return false }
    if session.flag("medications"), try await !api.supplements(fid, includeInactive: true, kind: "medication").isEmpty { return false }
    // A private entry this phone can't open is left out of the answer, but the account holds it.
    if await PrivateOmitted.shared.has(["records", "documents", "supplements"], nil) { return false }
    return try await api.measurements(fid, limit: 1).isEmpty
}

/// Opens `WelcomeSetup` by itself, once, for an account that is new: no measurement units, never set up, and
/// nothing in it. TWIN: web `WelcomeSetupProvider` ↔ Android `OpenWelcomeSetupWhenNew`.
private struct OpensWelcomeSetup: ViewModifier {
    let repo: DossierMDRepository
    let session: Session
    @State private var isNew: LoadState<Bool> = .loading

    func body(content: Content) -> some View {
        // Which pages are switched on decides what is asked, so an unanswered policy is a wait.
        let due = welcomeSetupMayBeDue(session) && session.flagResolution == .resolved
        content
            .loadTask(id: "\(session.me.id)|\(session.activeFamilyId)|\(due)", into: $isNew) {
                guard due else { return false }
                let new = try await accountIsNew(repo.rawApi, session)
                if !new { await MainActor.run { WelcomeWizard.shared.markInUse(session.me) } }
                return new
            }
            .onChange(of: isNew.value) { _, new in if new == true { WelcomeWizard.shared.open(session.me) } }
    }
}

extension View {
    func opensWelcomeSetup(_ repo: DossierMDRepository, _ session: Session) -> some View {
        modifier(OpensWelcomeSetup(repo: repo, session: session))
    }
}

/// First-run setup: three questions on the sign-in cover, in place of the app. Only the units are required.
struct WelcomeSetup: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    @State private var page = 0
    @State private var members: LoadState<[MemberDto]> = .loading

    var body: some View {
        Group {
            switch page {
            case 0: SetupUnitsPage(vm: vm, me: session.me, onBack: back) { page = 1 }
            case 1: SetupAboutYouPage(vm: vm, session: session, member: members.value?.first { $0.is_self }, onBack: back) { page = 2 }
            default: SetupGoalsPage(vm: vm, session: session, onBack: back)
            }
        }
        .signInCover()
        .loadTask(id: "\(session.activeFamilyId)|\(page == 1)", into: $members) {
            try await vm.repo.api.members(session.activeFamilyId)
        }
    }

    private var back: (() -> Void)? {
        if page > 0 { return { page -= 1 } }
        // Setup opened again from Settings can be left; the first time the units are needed.
        return session.me.unit_system != nil ? { WelcomeWizard.shared.close() } : nil
    }
}

/// One page: how far along, a title, a line of explanation, the answers, and its button at the bottom.
private struct SetupPage<Content: View, Actions: View>: View {
    let step: Int
    let title: String
    let intro: String
    let onBack: (() -> Void)?
    let error: String?
    @ViewBuilder let content: Content
    @ViewBuilder let actions: Actions

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 0) {
                if let onBack {
                    Button(action: onBack) {
                        Image(systemName: "chevron.backward")
                            .font(.title3.weight(.semibold))
                            .foregroundStyle(Cover.paper)
                            .frame(width: 44, height: 44, alignment: .leading)
                            .contentShape(Rectangle())
                    }
                    .accessibilityLabel("Back")
                }
                HStack(spacing: 6) {
                    ForEach(0..<3, id: \.self) { index in
                        Capsule().fill(index < step ? Cover.mint : Cover.cream.opacity(0.3)).frame(height: 4)
                    }
                }
                .accessibilityElement(children: .ignore)
                .accessibilityLabel("Step \(step) of 3")
            }
            .frame(minHeight: 56)
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    Text(title)
                        .font(.system(.largeTitle, design: .serif))
                        .accessibilityAddTraits(.isHeader)
                    AuthNote(intro).padding(.bottom, 8)
                    content
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.vertical, 16)
            }
            .scrollDismissesKeyboard(.interactively)
            VStack(spacing: 8) {
                if let error { WriteErrorText(message: error).frame(maxWidth: .infinity, alignment: .leading) }
                actions
            }
            .padding(.bottom, 12)
        }
        .frame(maxWidth: 560)
        .padding(.horizontal, 24)
        .frame(maxWidth: .infinity)
        .accessibilityAction(.escape) { onBack?() }
        .onAppear { AccessibilityNotification.ScreenChanged().post() }
    }
}

/// An answer drawn as a card: one of a choice, or a tick of its own.
private struct AnswerCard: View {
    let icon: String
    let title: String
    let note: String
    let on: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 14) {
                Image(systemName: icon).font(.title3).frame(width: 28).accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).font(.headline)
                    AuthNote(note)
                }
                .multilineTextAlignment(.leading)
                Spacer(minLength: 0)
                Image(systemName: on ? "checkmark.circle.fill" : "circle")
                    .font(.title2)
                    .foregroundStyle(on ? Cover.mint : Cover.cream.opacity(0.46))
                    .accessibilityHidden(true)
            }
            .foregroundStyle(Cover.paper)
            .padding(16)
            .background(RoundedRectangle(cornerRadius: 16).fill(on ? Cover.mint.opacity(0.14) : Cover.raised.opacity(0.5)))
            .overlay(RoundedRectangle(cornerRadius: 16).stroke(on ? Cover.mint : Cover.cream.opacity(0.46), lineWidth: on ? 2 : 1))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(title), \(note)")
        .accessibilityAddTraits(on ? [.isButton, .isSelected] : .isButton)
    }
}

private struct SetupUnitsPage: View {
    let vm: MainViewModel
    let me: Me
    let onBack: (() -> Void)?
    let onDone: () -> Void
    @State private var picked: String
    @State private var saving = false
    @State private var error: String?
    @State private var signOutAsked = false

    init(vm: MainViewModel, me: Me, onBack: (() -> Void)?, onDone: @escaping () -> Void) {
        self.vm = vm
        self.me = me
        self.onBack = onBack
        self.onDone = onDone
        _picked = State(initialValue: me.unit_system ?? "")
    }

    var body: some View {
        let name = me.display_name.split(separator: " ").first.map(String.init) ?? ""
        SetupPage(step: 1, title: name.isEmpty ? "Welcome" : "Welcome, \(name)",
                  intro: "Which units do you use? You can change this later.", onBack: onBack, error: error) {
            card("metric", "Metric", "kg, cm, °C")
            card("imperial", "Imperial", "lb, in, °F")
        } actions: {
            Button(saving ? "Saving…" : "Continue", action: saveUnits)
                .buttonStyle(CoverButtonStyle())
                .disabled(picked.isEmpty || saving)
            // Until the units are saved the app cannot open, so the page offers the account's way out.
            if onBack == nil { CoverLink("Sign out") { signOutAsked = true } }
        }
        .signOutConfirm($signOutAsked) { vm.logout() }
    }

    private func card(_ id: String, _ title: String, _ note: String) -> some View {
        AnswerCard(icon: "ruler", title: title, note: note, on: picked == id) { picked = id; error = nil }
            .disabled(saving)
    }

    private func saveUnits() {
        let units = picked
        // The same units again leave a temperature unit chosen in Settings alone.
        let temperature = units == me.unit_system ? nil : (units == "imperial" ? "f" : "c")
        let patch = ProfileUpdate(
            temperature_unit: temperature, unit_system: units,
            // From here on Me offers the first steps, also to someone who leaves setup now.
            onboarding: [FIRST_STEPS_KEY: "done"])
        saving = true
        error = nil
        Task { @MainActor in
            defer { saving = false }
            do {
                _ = try await boundedFormWrite { @MainActor in
                    try await vm.saveSettingsProfile(patch, expected: units) { $0.unit_system ?? "" }
                }
                onDone()
            } catch {
                self.error = "Couldn't save your units. Try again."
            }
        }
    }
}

/// Blank is fine; otherwise a whole year from 120 years ago (the server's limit for a living person) to
/// `thisYear`. Twins: web lib/lifeDates.ts `birthYearProblem`, Android ui/OnboardingScreens.kt.
func birthYearOk(_ text: String, thisYear: Int) -> Bool {
    text.isEmpty || Int(text).map { (thisYear - 120...thisYear).contains($0) } == true
}

private struct SetupAboutYouPage: View {
    let vm: MainViewModel
    let session: Session
    let member: MemberDto?
    let onBack: (() -> Void)?
    let onDone: () -> Void
    // Nil until typed or picked: what is on record shows until then.
    @State private var typedYear: String?
    @State private var pickedSex: String?
    @State private var saving = false
    @State private var error: String?

    private var recordedYear: String { member?.birth_year.map(String.init) ?? "" }
    private var year: String { typedYear ?? recordedYear }
    private var sex: String { pickedSex ?? member?.sex ?? "" }

    var body: some View {
        let yearOk = birthYearOk(year, thisYear: Calendar(identifier: .gregorian).component(.year, from: Date()))
        SetupPage(step: 2, title: "About you", intro: "Normal ranges and reminders depend on your age and sex.",
                  onBack: onBack, error: error) {
            // A full date of birth on record already says the year.
            if member?.birth_date == nil {
                Field("Birth year", text: Binding(get: { year }, set: { typed in
                    let digits = String(typed.filter { $0.isASCII && $0.isNumber }.prefix(4))
                    if digits != year { typedYear = digits; error = nil }
                }), keyboard: .numberPad)
                    .disabled(saving)
            }
            Text("Sex").font(.subheadline.weight(.medium))
            ChipRow(options: [("female", "Female"), ("male", "Male"), ("intersex", "Intersex"), ("unknown", "Unknown")], selected: sex) {
                pickedSex = $0; error = nil
            }
            .disabled(saving)
        } actions: {
            Button(saving ? "Saving…" : "Continue", action: saveAnswers)
                .buttonStyle(CoverButtonStyle())
                .disabled(member == nil || !yearOk || saving)
            CoverLink("Skip", action: onDone).disabled(saving)
        }
    }

    private func saveAnswers() {
        guard let member else { return }
        guard year != recordedYear || sex != (member.sex ?? "") else { onDone(); return }
        let body = MemberAboutUpdate(birth_year: Int(year), sex: sex.isEmpty ? nil : sex)
        let (api, fid) = (vm.repo.api, session.activeFamilyId)
        saving = true
        error = nil
        Task { @MainActor in
            defer { saving = false }
            do {
                _ = try await boundedFormWrite { try await api.updateMemberAbout(fid, member.id, body) }
                MembersRefresh.shared.bump()
                onDone()
            } catch {
                self.error = "Couldn't save. Try again, or skip this for now."
            }
        }
    }
}

private let GOAL_ICONS: [String: String] = [
    "condition": "heart", "family": "person.2", "documents": "doc.text", "everyday": "waveform.path.ecg",
]

private struct SetupGoalsPage: View {
    let vm: MainViewModel
    let session: Session
    let onBack: (() -> Void)?
    @State private var picked: [String]
    @State private var saving = false
    @State private var error: String?

    init(vm: MainViewModel, session: Session, onBack: (() -> Void)?) {
        self.vm = vm
        self.session = session
        self.onBack = onBack
        _picked = State(initialValue: normalizeGoals(session.me.goals))
    }

    var body: some View {
        SetupPage(step: 3, title: "What brings you here?", intro: "Pick any that fit, or none.", onBack: onBack, error: error) {
            ForEach(availableGoals(soloMembers: soloMembers(session.usage)), id: \.self) { id in
                if let copy = GOAL_COPY[id] {
                    AnswerCard(icon: GOAL_ICONS[id] ?? "circle", title: copy.title, note: copy.blurb, on: picked.contains(id)) {
                        picked = GOAL_IDS.filter { $0 == id ? !picked.contains(id) : picked.contains($0) }
                        error = nil
                    }
                    .disabled(saving)
                }
            }
        } actions: {
            Button(saving ? "Saving…" : "Open DossierMD", action: saveGoals)
                .buttonStyle(CoverButtonStyle())
                .disabled(saving)
            if error != nil { CoverLink("Open without saving") { WelcomeWizard.shared.close() } }
        }
    }

    private func saveGoals() {
        let goals = picked
        saving = true
        error = nil
        Task { @MainActor in
            defer { saving = false }
            do {
                _ = try await boundedFormWrite { @MainActor in
                    try await vm.saveSettingsProfile(ProfileUpdate(onboarding: ["welcome": "done"], goals: goals), expected: goals) {
                        normalizeGoals($0.goals)
                    }
                }
                WelcomeWizard.shared.close()
            } catch {
                self.error = "Couldn't save your choices."
            }
        }
    }
}
