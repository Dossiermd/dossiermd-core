import SwiftUI

// Port of android ui/Screens.kt — SettingsScreen + its private helpers
// (BillingGrowthCards, formatReferralCode, monthsWord,
// referralStatusText). Kotlin names verbatim (ios/PORTING.md).
//
// App Store compliance (guideline 3.1.1, deliberate deviations from Android):
// the plan card shows plan STATUS ONLY — the Android "manage on the website" copy
// and the past_due "update your payment method on the website" pointer are omitted
// (no button, link, or copy directing to external purchase). Referral-code sharing
// and the engagement-promo checklist stay (sharing a link is not a purchase flow).
// Account deletion (5.1.1(v)): CloseAccountDialog stays reachable below.

private func capFirst(_ s: String) -> String {
    guard let first = s.first else { return s }
    return String(first).uppercased() + String(s.dropFirst())
}

struct SettingsScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    var onOpenSecurity: () -> Void = {}
    var onOpenApiKeys: () -> Void = {}
    var onOpenAiAssistants: () -> Void = {}
    var onOpenData: () -> Void = {}
    var onOpenHelp: () -> Void = {}
    var onOpenPlan: () -> Void = {}
    var onOpenSupport: (() -> Void)? = nil
    var onOpenInbox: (() -> Void)? = nil
    var onNavigate: (String) -> Void = { _ in }
    var onReplaySetup: () -> Void = {}
    var initialPanel: String? = nil

    @State private var panel: String?
    @State private var usageRefresh = 0
    @StateObject private var planRead = PlanRead()
    @ObservedObject private var offline = OfflineState.shared
    @State private var closeAccountOpen = false
    @State private var signOutAsked = false
    @State private var feedbackOpen = false
    @State private var licencesOpen = false
    @State private var toastMessage: String?
    @State private var policy: AccountPolicyOut?

    var body: some View {
        let repo = vm.repo
        let owner = planReadOwner(repo, session)
        let usage = scopedRead(planRead.usage, readScope: planRead.owner, owner: owner)
        let selected = settingsSectionForArg(panel)
        ScreenColumn(selected?.label ?? "Settings", eyebrow: selected == nil ? nil : "Settings", focusTitle: initialPanel != "email-in" || !canEdit(session)) {
            if let selected {
                Button("Back to settings") { vm.settingsDraftGuard.requestLeave { panel = nil } }
                    .buttonStyle(.bordered)
                section(selected.id, usage: usage, owner: owner)
            } else {
                ForEach(SETTINGS_SECTIONS) { section in
                    Button { panel = section.id } label: {
                        HStack { Text(section.label); Spacer(); Image(systemName: "chevron.right") }
                            .frame(maxWidth: .infinity).padding(.vertical, 8)
                    }.buttonStyle(.bordered)
                }
                LegalLinks(policy: policy)
                signOutButton
            }
        }
        .background(SettingsDraftPrompt(guardState: vm.settingsDraftGuard))
        .toast(message: $toastMessage)
        // Only a deep link opens a section: the task runs after the first frame, so resetting
        // to nil here would undo a section the person already tapped.
        .task(id: initialPanel) { if let id = settingsSectionForArg(initialPanel)?.id { panel = id } }
        .task(id: "\(owner)|\(usageRefresh)|\(offline.recoveryVersion)") { await planRead.refresh(repo, session) }
        .task(id: offline.recoveryVersion) { if let read = try? await repo.rawApi.accountPolicy() { policy = read } }
        .onDisappear { vm.settingsDraftGuard.clear() }
        .sheet(isPresented: $closeAccountOpen) {
            CloseAccountDialog(repo: repo, onDismiss: { closeAccountOpen = false }, onClosed: { vm.logout(message: ErasureCopy.closed) },
                               me: session.me)
                .id("\(session.me.id)|\(session.activeFamilyId)")
        }
        .sheet(isPresented: $feedbackOpen) {
            FeedbackDialog(repo: repo, page: "ios:settings", onDismiss: { feedbackOpen = false })
        }
        .sheet(isPresented: $licencesOpen) {
            OpenSourceLicencesScreen(onDismiss: { licencesOpen = false })
        }
    }

    @ViewBuilder private func section(_ id: String, usage: LoadState<UsageOut>, owner: String) -> some View {
        switch id {
        case "profile":
            ProfileCard(vm: vm, session: session)
            MutedText("You can't change an existing account's storage region in Settings. To use the other region, you need a separate account there and must transfer your records.")
            MutedText("Some optional features may use separately explained services in another region.")
            Button("Your data and recovery help") { vm.settingsDraftGuard.requestLeave(onOpenData) }
            Button("Email and sign-in settings") { vm.settingsDraftGuard.requestLeave(onOpenSecurity) }
        case "family":
            FamilyNameCard(vm: vm, session: session)
            FamiliesCard(vm: vm, onOpenData: { vm.settingsDraftGuard.requestLeave(onOpenData) })
            Button("Sharing & access") { vm.settingsDraftGuard.requestLeave { onNavigate(Dest.Sharing.route) } }
            if !soloUsers(usage.value) {
                Button("People with sign-in access") { vm.settingsDraftGuard.requestLeave { onNavigate(Dest.Users.route) } }
            }
        case "formats":
            UnitsCard(vm: vm, session: session, usage: usage, manageable: canManage(session), onUnitSaved: publishConfirmedUsage)
            DateTimeCard(vm: vm, session: session, toastMessage: $toastMessage)
        case "appearance": AppearanceCard(vm: vm)
        case "features":
            MenuFeaturesCard(vm: vm, session: session)
            if canEdit(session) { Button("Replay setup") { WelcomeWizard.shared.forceOpen = true; onReplaySetup() } }
        case "notifications":
            CalendarCard(vm: vm, session: session, usage: usage, manageable: canManage(session), onUnitSaved: publishConfirmedUsage)
            // Owned management and Inbox history remain available when receiving is off.
            if canEdit(session) {
                EmailInSettings(repo: vm.repo, session: session, onOpenHelp: onOpenHelp, onOpenInbox: onOpenInbox, focusOnOpen: initialPanel == "email-in")
            }
            Button("Reminders") { onNavigate(Dest.Reminders.route) }
            Button("Notifications") { onNavigate(Dest.Notifications.route) }
            Button("Notification privacy and app lock", action: onOpenSecurity)
        case "data":
            Button("Download and back up your data", action: onOpenData)
            if canEdit(session) { Button("Import data") { onNavigate(Dest.ImportData.route) } }
            Button("Integrations and connected services") { onNavigate(Dest.Integrations.route) }
            Button("Apple Health") { onNavigate("health") }
            DataBackgroundCard(vm: vm)
        case "plan":
            PlanSummaryCard(usage: usage, onRetry: { usageRefresh += 1 }, onOpenSupport: onOpenSupport, planRead: planRead)
            Button("Plan & limits", action: onOpenPlan).buttonStyle(.bordered)
            if planRead.owner == owner, showsBillingEntryPoints(usage.value), let billing = planRead.billing {
                BillingGrowthCards(repo: vm.repo, session: session, fid: session.activeFamilyId, billing: billing)
            }
        case "security":
            SectionCard("Security") {
                MutedText("Password, two-factor authentication, app lock and your encryption keys.")
                Button("Open security settings", action: onOpenSecurity).buttonStyle(.bordered)
            }
            Button("Signed-in devices", action: onOpenSecurity)
            Button("Activity log") { onNavigate(Dest.Audit.route) }
            Button("Help & support", action: onOpenHelp)
            Button("Third-party licences") { licencesOpen = true }
            // In-app feedback goes to the operators of a hosted service; without the flag there
            // is nowhere to send it. Twins: web AppShell UserMenu ↔ Android SettingsScreen.
            if session.operatorFlag("feedback") {
                SectionCard("Send feedback") {
                    MutedText("Report a bug, suggest an idea, or tell us what's working — it goes straight to the team.")
                    Button("Send feedback…") { feedbackOpen = true }.buttonStyle(.bordered)
                }
            }
            signOutButton
            SectionCard("Close account") {
                MutedText("Deactivate your account. Choose what happens to information you've shared with relatives. You won't be able to sign in again.")
                Button("Close my account…", role: .destructive) { closeAccountOpen = true }.buttonStyle(.bordered)
            }
        case "advanced":
            SectionCard("Medical code preferences") {
                MutedText("Codes identify conditions and tests consistently. Most people can leave this unchanged.")
                if let u = usage.value {
                    SettingsChips(vm: vm, label: "Medical code preferences", confirmed: u.preferred_taxonomy,
                        options: [("icd10", "ICD-10"), ("snomed", "SNOMED CT"), ("loinc", "LOINC"), ("none", "Free text only")],
                        family: true, enabled: canManage(session) && !offline.offline) { value in
                        let receipt = try await vm.saveFamilySetting(session.activeFamilyId, patch: UnitUpdate(preferred_taxonomy: value), expected: value) { $0.preferred_taxonomy }
                        publishConfirmedUsage(); return receipt
                    }
                    MutedText("Applies to new conditions and allergies you pick from the list. Records already saved keep the code they were saved with.")
                } else if usage.isLoading { ProgressView() }
                else { MutedText("Couldn't load medical code preferences."); Button("Retry medical code preferences") { usageRefresh += 1 } }
            }
            // Existing keys remain revocable when public_api is off.
            SectionCard("Developer") {
                MutedText("API keys for programmatic access to your data. Only useful if you write scripts or connect third-party tools — most people never need this.")
                Button("API keys", action: onOpenApiKeys).buttonStyle(.bordered)
            }
            // Beside the API keys, like web's AiAssistantsPointerCard; hidden while the operator flag is off.
            if session.flag("mcp_connector") {
                SectionCard(AI_ASSISTANTS_TITLE) {
                    MutedText(AI_ASSISTANTS_INTRO)
                    Button(OPEN_AI_ASSISTANTS, action: onOpenAiAssistants).buttonStyle(.bordered)
                }
            }
        default: EmptyView()
        }
    }
    private var signOutButton: some View {
        Button("Sign out") { vm.settingsDraftGuard.requestLeave { signOutAsked = true } }
            .buttonStyle(.bordered).signOutConfirm($signOutAsked) { vm.logout() }
    }
    private func publishConfirmedUsage() {
        if case .LoggedIn(let current) = vm.auth, current.activeFamilyId == session.activeFamilyId,
           let confirmed = current.usage { planRead.publishConfirmedUsage(confirmed, owner: planReadOwner(vm.repo, current)) }
    }
}

/// The end of Settings: this server's own privacy policy and terms. A document the server doesn't
/// name has no row, and with neither (or a failed read) there is no group.
/// Twins: web components/AccountAcceptanceFields.tsx `LegalLinks` ↔ Android ui/SettingsScreen.kt `LegalLinks`.
struct LegalLinks: View {
    let policy: AccountPolicyOut?
    private func safe(_ raw: String?) -> URL? { raw.flatMap(safeAuthorizeUrl).flatMap(URL.init(string:)) }
    var body: some View {
        let privacy = safe(policy?.privacy_url), terms = safe(policy?.terms_url)
        if privacy != nil || terms != nil {
            SectionCard("Legal") {
                if let privacy { Link("Privacy policy", destination: privacy) }
                if let terms { Link("Terms", destination: terms) }
            }
        }
    }
}

// --- Profile ---------------------------------------------------------------

private struct ProfileCard: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    @State private var name: String
    @State private var country: String
    @State private var baseline: [String]
    @State private var saving = false
    @State private var receipt = ""
    @State private var task: Task<Void, Never>?
    init(vm: MainViewModel, session: Session) {
        self.vm = vm; self.session = session
        _name = State(initialValue: session.me.display_name)
        _country = State(initialValue: session.me.country ?? "")
        _baseline = State(initialValue: [session.me.display_name, session.me.country ?? ""])
    }
    private var dirty: Bool { [name, country] != baseline }
    var body: some View {
        SectionCard("Profile") {
            MutedText(session.me.email)
            Field("Display name", text: $name).disabled(saving)
            SearchablePickerField(label: "Country", value: country, options: [("", "— Not set —")] + COUNTRIES,
                onPick: { country = $0 }, placeholder: "Search countries…", keywords: COUNTRY_ALIASES).disabled(saving)
            if dirty { Text("Unsaved changes") }
            SettingsRemoteChange(guardState: vm.settingsDraftGuard)
            Button(saving ? "Saving…" : "Save profile") { save() }
                .buttonStyle(.borderedProminent)
                .disabled(!dirty || name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || name.trimmingCharacters(in: .whitespacesAndNewlines).count > 200 || saving)
            if !receipt.isEmpty { Text(receipt).accessibilityAddTraits(.updatesFrequently) }
        }
        .onChange(of: dirty) { vm.settingsDraftGuard.dirty = $0; if $0 { receipt = "" } }
        .onChange(of: session.me) { me in
            guard !saving else { return }
            if dirty { vm.settingsDraftGuard.changedElsewhere = true }
            else { name = me.display_name; country = me.country ?? ""; baseline = [name, country] }
        }
        .onDisappear { task?.cancel() }
    }
    private func save() {
        guard !saving else { return }
        let expected = [name.trimmingCharacters(in: .whitespacesAndNewlines), country]
        let owner = vm.settingsOwnerKey(family: true)
        saving = true; receipt = ""
        task = Task { @MainActor in
            let error = await runFormWrite(key: "profile", failure: "Couldn't save. Try again.") { _ in
                _ = try await vm.saveSettingsProfile(ProfileUpdate(display_name: expected[0], country: expected[1]), expected: expected) {
                    [$0.display_name, $0.country ?? ""]
                }
                await vm.renameSelfAfterProfile(expected[0])
            }
            guard !Task.isCancelled, vm.settingsOwnerKey(family: true) == owner else { return }
            saving = false
            if error == nil { name = expected[0]; country = expected[1]; baseline = expected; vm.settingsDraftGuard.clear(); receipt = "Saved" }
            else { receipt = "Couldn't save. Try again." }
        }
    }
}

private struct SettingsRemoteChange: View {
    @ObservedObject var guardState: SettingsDraftGuard
    var body: some View {
        if guardState.changedElsewhere { Text("Your account changed elsewhere. Review your changes before saving.") }
    }
}

private struct FamilyNameCard: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    @State private var name: String
    @State private var baseline: String
    @State private var saving = false
    @State private var receipt = ""
    @State private var task: Task<Void, Never>?
    init(vm: MainViewModel, session: Session) {
        self.vm = vm; self.session = session
        let name = session.me.units.first { $0.id == session.activeFamilyId }?.name ?? ""
        _name = State(initialValue: name); _baseline = State(initialValue: name)
    }
    private var dirty: Bool { name != baseline }
    var body: some View {
        SectionCard("Family name") {
            Field("Family name", text: $name).disabled(!canManage(session) || saving)
            if !canManage(session) { MutedText("Only a family owner or admin can change the family name.") }
            if dirty { Text("Unsaved changes") }
            SettingsRemoteChange(guardState: vm.settingsDraftGuard)
            Button(saving ? "Saving…" : "Save family") { save() }
                .buttonStyle(.borderedProminent)
                .disabled(!canManage(session) || !dirty || saving || name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || name.trimmingCharacters(in: .whitespacesAndNewlines).count > 200)
            if !receipt.isEmpty { Text(receipt).accessibilityAddTraits(.updatesFrequently) }
        }
        .onChange(of: dirty) { vm.settingsDraftGuard.dirty = $0; if $0 { receipt = "" } }
        .onChange(of: session.me) { me in
            guard !saving else { return }
            if dirty { vm.settingsDraftGuard.changedElsewhere = true }
            else { name = me.units.first { $0.id == session.activeFamilyId }?.name ?? ""; baseline = name }
        }
        .onDisappear { task?.cancel() }
    }
    private func save() {
        guard !saving else { return }
        let expected = name.trimmingCharacters(in: .whitespacesAndNewlines)
        let owner = vm.settingsOwnerKey(family: true)
        saving = true; receipt = ""
        task = Task { @MainActor in
            let error = await runFormWrite(key: "family", failure: "Couldn't save. Try again.") { _ in
                try await vm.saveSettingsFamilyName(session.activeFamilyId, name: expected)
            }
            guard !Task.isCancelled, vm.settingsOwnerKey(family: true) == owner else { return }
            saving = false
            if error == nil { name = expected; baseline = expected; vm.settingsDraftGuard.clear(); receipt = "Saved" }
            else { receipt = "Couldn't save. Try again." }
        }
    }
}

// --- Units & measurements ----------------------------------------------------

private struct UnitsCard: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    let usage: LoadState<UsageOut>
    let manageable: Bool
    let onUnitSaved: () -> Void
    var body: some View {
        SectionCard("Units & measurements") {
            SettingsChips(vm: vm, label: "Measurement units", confirmed: session.me.unit_system ?? "metric",
                options: [("metric", "Metric"), ("imperial", "Imperial")]) { value in
                try await vm.saveSettingsProfile(ProfileUpdate(unit_system: value), expected: value) { $0.unit_system ?? "metric" }
            }
            MutedText("Default units when logging measurements — synced across your devices. You can still choose another unit for any reading.")
            SettingsChips(vm: vm, label: "Temperature unit", confirmed: session.me.temperature_unit ?? "c",
                options: [("c", "°C"), ("f", "°F")]) { value in
                try await vm.saveSettingsProfile(ProfileUpdate(temperature_unit: value), expected: value) { $0.temperature_unit ?? "c" }
            }
            MutedText("Used for basal body temperature and the default for temperature readings.")
            switch usage {
            case .loading: ProgressView().controlSize(.small)
            case .failed: MutedText("Couldn't load units.")
            case .loaded(let u):
                SettingsChips(vm: vm, label: "Food & nutrition units", confirmed: u.nutrition_units,
                    options: [("metric", "Metric (g / ml)"), ("imperial", "Imperial (oz / fl oz)")], family: true, enabled: manageable) { value in
                    let confirmed = try await vm.saveFamilySetting(session.activeFamilyId, patch: UnitUpdate(nutrition_units: value), expected: value) { $0.nutrition_units }
                    onUnitSaved(); return confirmed
                }
                MutedText("Default for food serving sizes. Calories stay kcal and macros stay grams.")
            }
        }
    }
}

private struct DateTimeCard: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    @Binding var toastMessage: String?
    var body: some View {
        let deviceZone = TimeZone.current.identifier
        let options = [("", "Device default (\(deviceZone))")] + TIMEZONES.map { ($0, $0) }
        SectionCard("Date & time") {
            SettingsSaveField(vm: vm, confirmed: session.me.timezone ?? "", label: "Timezone",
                choice: { $0.isEmpty ? "Device default (\(deviceZone))" : $0 }, write: { value in
                    try await vm.saveSettingsProfile(ProfileUpdate(timezone: value), expected: value) { $0.timezone ?? "" }
                }) { value, select in
                    SearchablePickerField(label: "Timezone", value: value, options: options, onPick: select,
                        placeholder: "Search timezones…", supportingText: "Dates & times display in this zone everywhere.")
                }
            AccountFormatControls(vm: vm, me: session.me)
        }
    }
}

private struct AppearanceCard: View {
    @ObservedObject var vm: MainViewModel
    var body: some View {
        SectionCard("Appearance") {
            MutedText("Mode")
            SettingsSaveField(vm: vm, confirmed: vm.themeMode.rawValue, device: true, label: "Mode",
                choice: { capFirst($0.lowercased()) }, write: { try vm.saveTheme($0) }) { value, select in
                ChipRow(options: ThemeMode.allCases.map { ($0.rawValue, capFirst($0.rawValue.lowercased())) }, selected: value, onSelect: select)
            }
            MutedText("Accent colour").padding(.top, 8)
            SettingsSaveField(vm: vm, confirmed: vm.accent.rawValue, device: true, label: "Accent colour",
                choice: { capFirst($0.lowercased()) }, write: { try vm.saveAccent($0) }) { value, select in
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(Accent.allCases, id: \.self) { a in
                            let selected = value == a.rawValue
                            Button { select(a.rawValue) } label: {
                                HStack(spacing: 6) {
                                    Circle().fill(accentSwatch(a)).frame(width: 16, height: 16).accessibilityHidden(true)
                                    Text(capFirst(a.rawValue.lowercased())).font(.footnote).fontWeight(.medium)
                                }
                                .padding(.horizontal, 12).padding(.vertical, 7)
                                .background(RoundedRectangle(cornerRadius: 8).fill(selected ? Color.brandAccent : Color.brandCard))
                                .overlay(RoundedRectangle(cornerRadius: 8).stroke(selected ? Color.clear : Color.brandBorder, lineWidth: 1))
                                .foregroundStyle(selected ? Color.brandAccentFg : Color.brandForeground)
                            }
                            .buttonStyle(.plain)
                            .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
                        }
                    }
                }
            }
            SettingsSaveField(vm: vm, confirmed: vm.highContrast, device: true, label: "High contrast",
                choice: { $0 ? "On" : "Off" }, write: { try vm.saveHighContrast($0) }) { value, select in
                Toggle(isOn: Binding(get: { value }, set: select)) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("High contrast").font(.body)
                        MutedText("Stronger text and outlines for low vision or colour-blindness.")
                    }
                }
            }
        }
    }
}

// --- Data & background ------------------------------------------------------------

/// "Data & background": Wi-Fi-only sync and, behind an Advanced disclosure, the automatic
/// HealthKit sync. Twin of the Android `DataBackgroundSettings` — minus its "Background
/// activity" level chips, which are **Android-only by design**: iOS has no periodic background
/// job of its own whose cadence a level could pace (see Data/BackgroundPolicy.swift). The
/// settings themselves are read at each sync, so writing one applies immediately.
private struct DataBackgroundCard: View {
    @ObservedObject var vm: MainViewModel

    var body: some View {
        SectionCard("Data & background") {
            Toggle(isOn: Binding(get: { vm.bgWifiOnly }, set: { vm.setBgWifiOnly($0) })) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Sync only on Wi-Fi").font(.body)
                    MutedText(
                        "Waits for an unmetered connection (like home Wi-Fi) for automatic health " +
                        "syncing. Reminders and glucose keep working; large uploads and downloads ask first."
                    )
                }
            }
            ExpandSection("Advanced") {
                ToggleRow(label: "Automatic health sync", checked: vm.bgJobHealth) { on in
                    vm.setBgJobHealth(on)
                }
                MutedText("Syncs Apple Health data in the background. Manual Sync now always works.")
                MutedText(
                    "Glucose (CGM) syncing has its own controls in Settings → Integrations and " +
                    "Vitals → Live glucose updates."
                )
            }
        }
    }
}

// --- Menu features --------------------------------------------------------------

private struct MenuFeaturesCard: View {
    let vm: MainViewModel
    let session: Session


    var body: some View {
        let hidden = Set(session.me.hidden_features)
        SectionCard("Menu features") {
            MutedText(
                "Hide pages you don't need from your menu. This only tidies your navigation — " +
                "your data stays, and you can switch anything back on here."
            )
            ForEach(HIDEABLE_FEATURE_GROUPS, id: \.self) { group in
                // Only offer features the operator hasn't gated off (raw flag map, not composed).
                let items = HIDEABLE_FEATURES.filter {
                    $0.group == group && session.operatorFlag($0.key)
                }
                if !items.isEmpty {
                    MutedText(group)
                    ForEach(items, id: \.key) { f in
                        SettingsToggle(vm: vm, label: f.label, confirmed: !hidden.contains(f.key), enabled: !OfflineState.shared.offline) { visible in
                            try await vm.setFeatureVisibility(f.key, visible: visible)
                        }
                    }
                }
            }
        }
    }
}

// --- Calendar ------------------------------------------------------------------

struct CalendarCard: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    let usage: LoadState<UsageOut>
    let manageable: Bool
    let onUnitSaved: () -> Void
    var body: some View {
        SectionCard("Calendar") {
            if usage.isLoading { ProgressView().controlSize(.small) }
            else {
                let u = usage.value
                let enabled = manageable && u != nil && !OfflineState.shared.offline
                SettingsToggle(vm: vm, label: "Hide past reminders", confirmed: u?.hide_past_reminders ?? true, family: true, enabled: enabled) { value in
                    let confirmed = try await vm.saveFamilySetting(session.activeFamilyId, patch: UnitUpdate(hide_past_reminders: value), expected: value) { $0.hide_past_reminders }
                    onUnitSaved(); return confirmed
                }
                MutedText("Don't show measurement, supplement, or sleep reminders on days that have already passed. Past appointments stay as history.")
                SettingsToggle(vm: vm, label: "Weekly caregiver digest", confirmed: u?.caregiver_digest_enabled ?? false, family: true, enabled: enabled) { value in
                    let confirmed = try await vm.saveFamilySetting(session.activeFamilyId, patch: UnitUpdate(caregiver_digest_enabled: value), expected: value) { $0.caregiver_digest_enabled }
                    onUnitSaved(); return confirmed
                }
                MutedText("Email me each Monday if anyone needs a check-in (overdue appointments or missed doses). Counts + a link only — no health details.")
                SettingsToggle(vm: vm, label: "Weekly summary email", confirmed: u?.digest_email_enabled ?? false, family: true, enabled: enabled) { value in
                    let confirmed = try await vm.saveFamilySetting(session.activeFamilyId, patch: UnitUpdate(digest_email_enabled: value), expected: value) { $0.digest_email_enabled }
                    onUnitSaved(); return confirmed
                }
                MutedText("A short email each week with what changed in this unit. Counts and a link only — no health details.")
            }
        }
    }
}

// --- Billing growth surfaces --------------------------------------------------

/// 8-char referral codes read as XXXX-XXXX.
private func formatReferralCode(_ code: String) -> String {
    code.count == 8 ? "\(code.prefix(4))-\(code.dropFirst(4))" : code
}

private func monthsWord(_ n: Int) -> String { n == 1 ? "month" : "months" }

private func referralStatusText(_ e: ReferralEntryOut) -> String {
    switch e.status {
    case "rewarded":
        let m = e.months ?? 0
        return m > 0 ? "Rewarded — \(m) free \(monthsWord(m))" : "Rewarded"
    case "rejected":
        return "Not eligible"
    default:
        return "Pending — rewards when they subscribe"
    }
}

/// Referral + engagement-promo cards under "Plan & usage" (billing-hosted deployments only).
/// The App Store posture is binding here: NO purchase flows, NO subscription prices, NO
/// checkout links — sharing a referral link (a share sheet, not a purchase flow) and the
/// promo checklist are the only growth surfaces on iOS. Gift cards stay web-only (recorded
/// parity exception). PlanRead owns billing errors; growth endpoint failures hide only their
/// own surface. Twin: Android ui/Screens.kt BillingGrowthCards.
private struct BillingGrowthCards: View {
    let repo: DossierMDRepository
    let session: Session
    let fid: String

    let billing: BillingStatusOut

    var body: some View {
        Group {
            if billing.referral_enabled == true {
                ReferralCard(repo: repo, session: session, fid: fid)
            }
            PromoCard(repo: repo, fid: fid, promoEnabled: billing.promo_enabled == true)
        }
    }
}

private struct ReferralCard: View {
    let repo: DossierMDRepository
    let session: Session
    let fid: String

    @State private var referralRefresh = 0
    @State private var referral: LoadState<ReferralInfoOut> = .loading
    @StateObject private var actions = ActionWrites()

    var body: some View {
        Group {
            if let r = referral.value {
                SectionCard("Refer a family") {
                    if r.code == nil {
                        MutedText(
                            "Share dossiermd with a family you know — you both get free months " +
                            "when they subscribe."
                        )
                        Button {
                            actions.run("mint", "Couldn't get your referral link. Try again.") {
                                _ = try await repo.api.mintReferralCode(fid)
                            } onDone: { referralRefresh += 1 }
                        } label: {
                            Text("Get your referral link").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(!canEdit(session) || actions.busy("mint"))
                        ActionWriteErrors(writes: actions)
                    } else {
                        Text(formatReferralCode(r.code ?? ""))
                            .font(.title3)
                            .fontWeight(.bold)
                        if let link = r.link {
                            // A share sheet, not a purchase flow — allowed on iOS.
                            ShareButton(
                                item: "Join us on dossiermd — we both get free months: \(link)"
                            ) {
                                Text("Share your link").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.bordered)
                        }
                    }
                    MutedText(
                        "You get \(r.months_referrer) free \(monthsWord(r.months_referrer)) when " +
                        "a family you refer subscribes — they get \(r.months_referee)."
                    )
                    if r.banked_months > 0 {
                        // Copy rule: banked months apply to upcoming renewals — never "starting now".
                        MutedText(
                            "\(r.banked_months) free \(monthsWord(r.banked_months)) waiting — " +
                            "they apply to your upcoming renewals."
                        )
                    }
                    if r.code != nil {
                        MutedText("Earned so far: \(r.earned_months) \(monthsWord(r.earned_months))")
                    }
                    if !r.referrals.isEmpty {
                        Divider().overlay(Color.brandBorder)
                        ForEach(Array(r.referrals.enumerated()), id: \.offset) { _, entry in
                            HStack {
                                MutedText(fmtDate(entry.created_at))
                                Spacer(minLength: 0)
                                MutedText(referralStatusText(entry))
                            }
                        }
                    }
                }
            }
        }
        .loadTask(id: "\(fid)|\(referralRefresh)", into: $referral) {
            try await repo.api.referralInfo(fid)
        }
    }
}

/// Fallback labels for the promo checklist steps. The server's checklist keys drive the
/// rows (unlike Android's fixed web/android/integration triple) so an "ios" criterion
/// renders correctly here — recorded as a deliberate deviation.
private let PROMO_STEP_LABELS: [String: String] = [
    "web": "Use the web app",
    "android": "Use the Android app",
    "ios": "Use the iOS app",
    "integration": "Connect an integration",
]

private struct PromoCard: View {
    let repo: DossierMDRepository
    let fid: String
    let promoEnabled: Bool

    @State private var promo: LoadState<PromoStatusOut> = .loading

    var body: some View {
        Group {
            if let p = promo.value, p.enrolled || promoEnabled {
                SectionCard("Your first 3 months on us") {
                    let met = Dictionary(
                        (p.checklist ?? []).map { ($0.key, $0.met) },
                        uniquingKeysWith: { a, _ in a }
                    )
                    let keys = (p.checklist ?? []).isEmpty
                        ? ["web", "android", "integration"]
                        : (p.checklist ?? []).map(\.key)
                    ForEach(keys, id: \.self) { key in
                        let done = met[key] == true
                        HStack(spacing: 8) {
                            Image(systemName: done ? "checkmark.circle.fill" : "circle")
                                .font(.system(size: 18))
                                .foregroundStyle(done ? successColor : Color.brandMutedFg)
                                .accessibilityLabel(done ? "Done" : "Not yet")
                            Text(PROMO_STEP_LABELS[key] ?? capFirst(key))
                                .frame(maxWidth: .infinity, alignment: .leading)
                            // Met state also as text so VoiceOver users don't depend on the icon alone.
                            MutedText(done ? "done" : "not yet")
                        }
                    }
                    MutedText("\(p.invoices_paid ?? 0) of \(p.invoices_required ?? 3) payments")
                    switch p.status {
                    case "granted":
                        Text(
                            p.grant_mode == "refund"
                                ? "Done — your first three payments were refunded"
                                : "Done — your first three payments were credited back"
                        )
                        .font(.subheadline)
                        .foregroundStyle(successColor)
                    case "expired":
                        MutedText("This offer has ended")
                    default:
                        if let deadline = p.deadline {
                            MutedText("Complete everything by \(fmtDate(deadline))")
                        }
                    }
                }
            }
        }
        .loadTask(id: fid, into: $promo) { try await repo.api.promoStatus(fid) }
    }
}

// Twins: web FormatCard ↔ Android AccountFormatControls; byte-identical import/receipt copy.
struct AccountFormatControls: View {
    @ObservedObject var vm: MainViewModel
    let me: Me
    var body: some View {
        let country = COUNTRIES.first { $0.0 == me.country }?.1
        let automatic = country.map { "Automatic (from your country: \($0))" } ?? "Automatic (from this device)"
        Group {
            MutedText("How dates and times appear (charts, timelines). Example: " + fmtDateTime("2026-06-22T08:05:00Z"))
            if me.date_style == nil, me.time_style == nil, let legacy = vm.legacyFormatPreferences {
                Text("Use this device's saved date and time format for your account?")
                let preview = resolveFormatContext(AccountFormatPreferences(country: me.country, date_style: legacy.dateStyle,
                    time_style: legacy.timeStyle, timezone: me.timezone), deviceDisplayRuntime())
                MutedText(fmtDateTime("2026-06-22T08:05:00Z", context: preview))
                Button("Use these settings") { vm.importFormatStyles(automatic: false) }
                Button("Use Automatic") { vm.importFormatStyles(automatic: true) }
            }
            let dateOptions = [("auto", automatic), ("dmy", "DD/MM/YYYY"), ("mdy", "MM/DD/YYYY"), ("ymd", "YYYY-MM-DD"), ("long", "D Mon YYYY")]
            let timeOptions = [("auto", automatic), ("h12", "12-hour"), ("h24", "24-hour")]
            MutedText("Date")
            ChipRow(options: dateOptions, selected: vm.selectedDateStyle) { vm.updateDateStyle($0) }
            SaveReceipt(control: vm.formatControl("date_style"), label: "Date format", choice: { value in dateOptions.first { $0.0 == value }!.1 })
            MutedText("Time")
            ChipRow(options: timeOptions, selected: vm.selectedTimeStyle) { vm.updateTimeStyle($0) }
            SaveReceipt(control: vm.formatControl("time_style"), label: "Time format", choice: { value in timeOptions.first { $0.0 == value }!.1 })
            SaveReceipt(control: vm.formatControl("import"), label: "Saved device formats", choice: { $0 == "automatic" ? "Automatic" : "Device formats" })
        }
        .task(id: me.id) { vm.loadLegacyFormatPreferences() }
    }
}
