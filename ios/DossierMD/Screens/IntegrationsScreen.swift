import SwiftUI
import UIKit

// Port of android ui/IntegrationsScreen.kt. Kotlin names verbatim (ios/PORTING.md).
// Platform substitutions: the Android Health Connect card becomes the shared
// HealthKitSyncCard (gated on the registry's `integration_apple_health` key — the iOS
// platform connector); the SamsungHealthCard is Android-only (recorded parity exception,
// see VitalsScreen.swift) and is not ported. OAuth returns ride PendingOAuth (the
// dossiermd:// callback delivered by DossierMDApp), observed here.

/**
 * Integrations — server-pulled data sources (e.g. LibreView / FreeStyle Libre CGM).
 * Distinct from the on-device Health tab (Apple Health / CSV file import): here the
 * backend signs in to a provider with your credentials and pulls your own data IN.
 * Mirrors the web Integrations page.
 */
struct IntegrationsScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    let onOpenImportData: () -> Void

    @State private var refresh = 0
    @State private var syncMessage: String?
    // Keep the last successful connections across a failed explicit refresh.
    @State private var integrations = PolledRead<[IntegrationOut]>()
    @State private var members: LoadState<[MemberDto]> = .loading
    @ObservedObject private var pendingOAuth = PendingOAuth.shared
    // Integrations belong to a specific person — scope to the active person (header switcher).
    @ObservedObject private var activePerson = ActivePerson.shared
    @Environment(\.openURL) private var openURL

    var body: some View {
        let repo = vm.repo
        let fid = session.activeFamilyId
        // Connecting/removing/syncing a provider is family management (admin/owner — the
        // server gates sync as admin); the CSV import writes readings, so it needs edit rights.
        let manageable = canManage(session)
        let editable = canEdit(session)
        // Operator can disable/target an integration for a user cohort (admin → Integrations); off ⇒
        // hide its card. Keyed `integration_<key>` (twin: web lib/integrations.ts, backend registry).
        let libreEnabled = session.flag("integration_libreview")
        let appleHealthEnabled = session.flag("integration_apple_health")
        let enabledWearables: [(String, String)] = [
            ("withings", "Withings"),
            ("oura", "Oura"),
            ("fitbit", "Fitbit"),
            ("dexcom", "Dexcom"),
            ("strava", "Strava"),
            ("polar", "Polar"),
        ].filter { session.flag("integration_\($0.0)") }
        let activeMember = activePerson.memberId ?? session.selfMemberId

        ScreenColumn("Integrations") {
            MutedText(
                "Sync your health data automatically. The LibreView connector runs on this device, " +
                "so your password never leaves it; wearables connect through the provider's own " +
                "sign-in and then sync through this server."
            )

            // Primary LibreView path: pull on THIS device so your Libre password never reaches our
            // server. Writing readings needs edit rights.
            if editable && libreEnabled {
                CgmOnDeviceCard(vm: vm, session: session, members: members.value ?? [])
            }

            // There is deliberately NO server-side LibreView connector here any more. It stored a
            // reusable medical-account password on the server and pulled every user's LibreLinkUp
            // login from one server IP; the on-device card above does the same job without either
            // property.

            // Wearables are gated per-provider by the operator (enabledWearables); the section
            // shows only if at least one is enabled for this user.
            if manageable && !enabledWearables.isEmpty {
                SectionCard("Wearables & devices") {
                    MutedText(
                        "Connect a wearable. You'll approve in your browser and return here " +
                        "automatically. Each is available only if the operator configured it (and " +
                        "registered the dossiermd:// redirect)."
                    )
                    ForEach(enabledWearables, id: \.0) { key, label in
                        // enabledWearables holds only the providers the server offers.
                        if let note = retiredConnectNote(key, offered: true) {
                            MutedText(note)
                        } else {
                            if BETA_INTEGRATIONS.contains(key) { BetaBadge() }
                            Button {
                                startOauth(key, label: label, memberId: activeMember)
                            } label: {
                                Text(
                                    connectActionLabel(
                                        integrations.value ?? [], provider: key, name: label, memberId: activeMember
                                    )
                                )
                                .frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.bordered)
                            if !(integrations.value ?? []).contains(where: { $0.provider == key && $0.member_id == activeMember }),
                               let note = cloudPrecedenceNote(key) {
                                MutedText(note)
                            }
                            if key == "polar" && !(integrations.value ?? []).contains(where: {
                                $0.provider == key && $0.member_id == activeMember
                            }) {
                                MutedText(POLAR_HISTORY_NOTE)
                            }
                            if let note = offerBetaNote(key, label, offered: true) { MutedText(note) }
                        }
                    }
                }
            }

            if libreEnabled {
                SectionCard("Need your past weeks of data?") {
                    // Same predicate as every other file-import surface — a viewer, or an
                    // account with file import switched off, isn't sent to a page that will
                    // just tell them no on arrival.
                    let canImportFile = fileImportEnabled(session)
                    MutedText(
                        "Live sync only captures the most recent readings LibreView shares (about " +
                        "the last few hours), then keeps them flowing going forward. To load the " +
                        "full history you've already worn, download your data from libreview.com → " +
                        "account → \"Download glucose data\"" +
                        (canImportFile ? ", then import that CSV on the Import data page." : ".")
                    )
                    if canImportFile {
                        Button(action: onOpenImportData) {
                            Text("Open Import data").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                    }
                }
            }

            if let syncMessage {
                SectionCard {
                    Text(syncMessage)
                        .font(.subheadline)
                        .foregroundStyle(Color.brandPrimary)
                }
            }

            // There is no pull-to-refresh anywhere in the app, so a failure carries its own Retry
            // (this used to say "pull again later").
            if let list = integrations.value {
                if integrations.failure != nil {
                    PollReadError(
                        message: "Couldn't refresh sync status.",
                        checking: integrations.loading
                    ) {
                        if !integrations.loading { refresh += 1 }
                    }
                }
                if list.isEmpty {
                    EmptyState(icon: "tray", title: "No integrations connected yet.")
                } else {
                    let shown = activeMember == nil ? list : list.filter { $0.member_id == activeMember }
                    SectionCard("Connected") {
                        if shown.isEmpty {
                            MutedText("No integrations for this person yet.")
                        }
                        ForEach(shown) { integration in
                            IntegrationRow(
                                integration: integration,
                                onSync: !manageable || !integrationStatus(integration).canSync ? nil : {
                                    syncMessage = "Syncing \(capitalize(integration.provider))…"
                                    Task {
                                        do {
                                            let r = try await repo.api.syncIntegration(fid, integration.id)
                                            syncMessage = integrationSyncMessage(r)
                                        } catch {
                                            syncMessage = friendlyWriteError(error, "Sync failed.")
                                        }
                                        refresh += 1
                                    }
                                },
                                onRemove: !manageable ? nil : {
                                    _ = Task<Void, Never> {
                                        try? await repo.api.deleteIntegration(fid, integration.id)
                                        refresh += 1
                                    }
                                }
                            )
                        }
                    }
                }
            } else if integrations.failure != nil {
                PollReadError(
                    message: "Couldn't load your connected apps and devices. This check did not " +
                        "connect or disconnect anything.",
                    checking: integrations.loading
                ) {
                    if !integrations.loading { refresh += 1 }
                }
            } else {
                ProgressView().controlSize(.small)
            }

            // The on-device platform sync sits right here alongside the server-pulled providers,
            // with its own Sync now + status (Apple Health on iOS — the Health Connect twin).
            if appleHealthEnabled {
                HealthKitSyncCard(vm: vm, session: session)
            }
            // "Open Apple Health" is a connection affordance, not a file one — it belongs on
            // this page under the cadence split.
            if appleHealthEnabled { AppleHealthAppCard() }
        }
        .settledPoll(id: fid, refresh: refresh, into: $integrations, next: { _ in nil }) { [repo] in
            try await repo.api.integrations(fid)
        }
        .loadTask(id: fid, into: $members) {
            try await repo.api.members(fid)
        }
        // Finish an OAuth connect once the provider redirected back to dossiermd://oauth-callback
        // (delivered into PendingOAuth by the app's URL handler). Exchanges the code server-side.
        .onChange(of: pendingOAuth.code, initial: true) { _, _ in
            completePendingOauth()
        }
    }

    private func startOauth(_ provider: String, label: String, memberId: String?) {
        let fid = session.activeFamilyId
        guard let memberId else {
            syncMessage = "Pick a person first (top-right)."
            return
        }
        Task {
            do {
                let out = try await vm.repo.api.oauthAuthorize(fid, provider, memberId: memberId, native: true)
                guard let raw = safeAuthorizeUrl(out.authorize_url), let url = URL(string: raw) else {
                    syncMessage = AUTHORIZE_URL_REFUSED
                    return
                }
                pendingOAuth.begin(ownerUserId: session.me.id, familyId: fid, provider: provider, memberId: memberId)
                openURL(url)
            } catch {
                syncMessage = "\(label) isn't configured on this server."
            }
        }
    }

    private func completePendingOauth() {
        let fid = session.activeFamilyId
        if pendingOAuth.code != nil, !pendingOAuth.belongs(to: session.me.id) {
            pendingOAuth.clear()
            return
        }
        guard let code = pendingOAuth.code,
              let state = pendingOAuth.state,
              let provider = pendingOAuth.provider,
              let memberId = pendingOAuth.memberId,
              pendingOAuth.familyId == fid
        else { return }
        Task {
            do {
                let r = try await vm.repo.api.completeOauth(
                    fid, provider, OAuthComplete(member_id: memberId, code: code, state: state)
                )
                syncMessage = integrationCallbackMessage(r)
            } catch {
                syncMessage = "Could not finish connecting \(provider)."
            }
            pendingOAuth.clear()
            refresh += 1
        }
    }
}

/**
 * On-device LibreView (CGM) connector — the PRIMARY LibreView path. The pull runs on this
 * device (its own IP); the LibreView password is sealed in the device Keychain and never sent
 * to the server. Only the pulled glucose readings are POSTed (via /measurements/batch).
 */
private struct CgmOnDeviceCard: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    let members: [MemberDto]

    @State private var refresh = 0
    @State private var showConnect = false
    @State private var status: CgmStatus?

    var body: some View {
        SectionCard("LibreView on this device") {
            MutedText(
                "Pull your FreeStyle Libre glucose on this device. Your LibreView password is sealed in " +
                "this device's Keychain and never sent to this server — only the readings are. " +
                "Syncs about every 15 minutes while you're signed in."
            )
            if let connected = status {
                let name = members.first { $0.id == connected.memberId }?.display_name
                Text("Connected" + (name.map { " · \($0)" } ?? ""))
                    .font(.subheadline)
                    .fontWeight(.semibold)
                MutedText(
                    "\(connected.readingCount) readings" +
                    (connected.lastSync.map { " · synced \(fmtDate($0))" } ?? "")
                )
                if let lastError = connected.lastError {
                    Text(lastError)
                        .font(.footnote)
                        .foregroundStyle(Color.brandDestructive)
                }
                HStack(spacing: 8) {
                    Button(vm.cgmSyncing ? "Syncing…" : "Sync now") {
                        vm.syncCgm(session: session) { refresh += 1 }
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.brandPrimary)
                    .disabled(vm.cgmSyncing)
                    Button("Disconnect") {
                        vm.disconnectCgm { refresh += 1 }
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.brandDestructive)
                }
            } else {
                Button {
                    showConnect = true
                } label: {
                    Text("Connect on this device").frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
            }
            if let message = vm.cgmMessage {
                Text(message)
                    .font(.subheadline)
                    .foregroundStyle(Color.brandPrimary)
            }
        }
        .task(id: "\(session.activeFamilyId)|\(refresh)|\(vm.cgmMessage ?? "")") {
            status = vm.repo.cgmStatus()
        }
        .sheet(isPresented: $showConnect) {
            ConnectLibreViewDialog(
                title: "Connect LibreView on this device",
                subtitle: "Your LibreView email and password are sealed in this device's Keychain " +
                    "and used only here — they're never sent to this server. Only the glucose readings are.",
                members: members,
                session: session,
                onDismiss: { showConnect = false },
                onConnect: { memberId, email, password, region, onError in
                    vm.connectCgm(
                        session: session, memberId: memberId,
                        email: email, password: password, region: region
                    ) { err in
                        if err == nil {
                            showConnect = false
                            refresh += 1
                        } else if let err {
                            onError(err)
                        }
                    }
                }
            )
        }
    }
}

private struct IntegrationRow: View {
    let integration: IntegrationOut
    let onSync: (() -> Void)?
    let onRemove: (() -> Void)?

    init(
        integration: IntegrationOut,
        onSync: (() -> Void)?,
        onRemove: (() -> Void)?
    ) {
        self.integration = integration
        self.onSync = onSync
        self.onRemove = onRemove
    }

    var body: some View {
        let presentation = integrationStatus(integration)
        VStack(alignment: .leading, spacing: 4) {
            Text(
                capitalize(integration.provider) +
                (integration.member_name.map { " · \($0)" } ?? "")
            )
            .font(.subheadline)
            .fontWeight(.semibold)
            if integration.beta { BetaBadge() }
            MutedText(
                presentation.label +
                " · \(integration.reading_count) readings" +
                (integration.last_synced_at.map {
                    " · synced \(fmtDate($0))"
                } ?? "")
            )
            if let note = cloudPrecedenceNote(integration.provider, status: integration.status) { MutedText(note) }
            if let warning = cloudPrecedenceErrorNote(integration.provider, status: integration.status) {
                Text(warning).font(.caption).foregroundStyle(Color.brandDestructive)
            }
            if integration.provider == "polar" { MutedText(POLAR_HISTORY_NOTE) }
            if let lastError = integration.last_error {
                if let denied = policyDeniedMessage(lastError) {
                    MutedText(denied)
                } else if integration.status == DISCONTINUED_STATUS {
                    MutedText(lastError)
                } else {
                    Text(lastError)
                        .font(.footnote)
                        .foregroundStyle(Color.brandDestructive)
                }
            }
            HStack(spacing: 8) {
                if let onSync {
                    Button(
                        "Sync now",
                        action: onSync
                    )
                        .buttonStyle(.plain)
                        .foregroundStyle(Color.brandPrimary)
                }
                if let onRemove {
                    Button("Remove", action: onRemove)
                        .buttonStyle(.plain)
                        .foregroundStyle(Color.brandDestructive)
                }
            }
        }
        .padding(.vertical, 4)
    }
}

// Twins: web lib/integrations.ts ↔ Android ui/IntegrationsScreen.kt.
// Pinned against integration_registry.py by IntegrationStatusTests.
let BETA_INTEGRATIONS: Set<String> = [
    "withings", "dexcom", "oura", "fitbit", "strava", "polar",
]

func betaNote(_ label: String) -> String {
    "Beta — this connection hasn't been checked against a real \(label) account yet. Compare your first sync with the \(label) app."
}

// Twins: web lib/integrations.ts ↔ Android ui/IntegrationsScreen.kt (beside betaNote).
let POLAR_HISTORY_NOTE = "Polar shares only exercises uploaded to Flow in the last 30 days and after connecting here. Earlier exercise history is unavailable."

// The offer card's note. Never for a retired offer (one with a retiredConnectNote: legacy Fitbit,
// whose Web API is retired on 2026-10-30, and Strava, switched off on the server) — those are
// never validated. The Google Health migration drops Fitbit's note on all three.
func offerBetaNote(_ key: String, _ label: String, offered: Bool) -> String? {
    BETA_INTEGRATIONS.contains(key) && retiredConnectNote(key, offered: offered) == nil ? betaNote(label) : nil
}

struct IntegrationStatusPresentation {
    let label: String
    let canSync: Bool
}

/// Status the server sets when the vendor retired a connection (legacy Fitbit, 2026-10-30).
/// Twins: web `DISCONTINUED_STATUS` (lib/integrations.ts) ↔ Android `DISCONTINUED_STATUS`.
/// Shown when a connect answer's `authorize_url` is refused by ``safeAuthorizeUrl(_:)``.
let AUTHORIZE_URL_REFUSED =
    "The server sent a connection link that isn't a secure web address, so it wasn't opened."

/// The provider sign-in address from a connect answer, or nil when it must not be opened: only
/// an `https://` address with a host and no whitespace or control characters. Anything else
/// (an app scheme, `tel:`) would launch another app. TWIN: web lib/integrations.ts ↔ Android
/// ui/IntegrationsScreen.kt `safeAuthorizeUrl`.
// Also guards every other server-supplied link the app opens (break-glass report, helpline
// fallback, Email-in policy): https with a host, nothing else.
func safeAuthorizeUrl(_ raw: String) -> String? {
    guard raw.lowercased().hasPrefix("https://"),
          !raw.unicodeScalars.contains(where: { $0.value <= 0x20 || $0.value == 0x7f }) else { return nil }
    let rest = raw.dropFirst("https://".count)
    let host = rest.prefix { $0 != "/" && $0 != "?" && $0 != "#" }
    return host.isEmpty ? nil : raw
}

let DISCONTINUED_STATUS = "discontinued"

/// Shown in place of the connect action for a retired connection. Twins: web
/// `FITBIT_RETIRED_NOTE`/`retiredConnectNote` ↔ Android (ui/IntegrationsScreen.kt). Byte-identical.
let FITBIT_RETIRED_NOTE =
    "Fitbit's Web API, which this connection uses, is turned off on 30 October 2026, so new Fitbit connections aren't offered. Fitbit data can also reach DossierMD through Health Connect, Apple Health or a Fitbit export file."

/// Strava is switched off on the server (app-wide API limits). Same twins, byte-identical.
let STRAVA_RETIRED_NOTE =
    "DossierMD no longer syncs Strava, so new Strava connections aren't offered. Workouts already imported from Strava are kept, and a GPX or TCX file exported from Strava can still be imported as a workout."

/// `offered` is the server-resolved `integration_<key>` flag. Strava is retired only while the
/// server does not offer it: an operator with their own Strava app can turn it back on
/// (`DM_ENABLE_SWITCHED_OFF_CONNECTORS`). Twins: web lib/integrations.ts ↔ Android.
func retiredConnectNote(_ provider: String, offered: Bool) -> String? {
    switch provider {
    case "fitbit": return FITBIT_RETIRED_NOTE
    case "strava" where !offered: return STRAVA_RETIRED_NOTE
    default: return nil
    }
}

/// Twins: web lib/integrations.ts and Android ui/IntegrationsScreen.kt.
func integrationStatus(_ integration: IntegrationOut) -> IntegrationStatusPresentation {
    if integration.status == DISCONTINUED_STATUS {
        return IntegrationStatusPresentation(label: "Not syncing", canSync: false)
    }
    if integration.last_error == "policy_denied" { return IntegrationStatusPresentation(label: "Paused", canSync: true) }
    return IntegrationStatusPresentation(label: integration.status, canSync: true)
}

func integrationCallbackMessage(_ integration: IntegrationOut) -> String {
    "Connected \(integration.provider) — pulled \(integration.reading_count) reading(s)."
}

func integrationSyncMessage(_ integration: IntegrationOut) -> String {
    if integration.status == DISCONTINUED_STATUS {
        return integration.last_error ?? "Not syncing."
    }
    if let denied = policyDeniedMessage(integration.last_error) { return denied }
    if integration.status == "error" { return "Sync failed." }
    return "Synced — \(integration.reading_count) readings."
}

func connectActionLabel(
    _ integrations: [IntegrationOut], provider: String, name: String, memberId: String?
) -> String {
    // Oura workout upgrade: only while none of this person's Oura grants could read workouts on
    // its last complete pull (IntegrationOut.unavailable). TWIN: web integrations.ts ↔ Android IntegrationsScreen.
    let own = integrations.filter { $0.provider == provider && $0.member_id == memberId }
    if provider == "oura", memberId != nil, !own.isEmpty,
       own.allSatisfy({ ($0.unavailable ?? []).contains("workout") }) {
        return "Reconnect to add workouts"
    }
    guard let memberId else { return "Connect \(name)" }
    return integrations.contains { $0.provider == provider && $0.member_id == memberId }
        ? "Reconnect \(name)" : "Connect \(name)"
}

// MARK: - Settled reads and polls — background exports, break-glass

/// How long a poll waits after a FAILED read before it asks again. A network that just failed is
/// not asked again every 2 s — and a known-offline app fails each read at once, which would make
/// a 2-second poll a busy loop. The Retry beside the error re-checks at once. Twin of the web's
/// `refetchInterval` while a query is in error.
let POLL_FAILURE_BACKOFF: TimeInterval = 30

/// A polled read: the rows it last LOADED, kept across a failed refresh, and why the last read that
/// SETTLED failed. Twin of Android `scopedRead(retainOnRefreshFailure = true)` read through
/// `lastSettledError`.
///
/// `LoadState` cannot say this — a failure replaces the rows — so a failed poll read as "you have
/// none": the export list emptied, the veto card and the grantee section vanished, and each poll,
/// keyed on the emptied list, stopped and never came back.
// Same reducer as non-polled display reads; scheduling/backoff remains below.
struct PolledRead<T> {
    var retained = RetainedRead<T>()
    var value: T? { retained.result.value }
    // The LAST read's failure, first read included: `refreshError` is only set over a loaded
    // baseline, so a first read that failed rendered as an empty list.
    var failure: String? { retained.failure.map(readFailureMessage) }
    var readFailure: ReadFailure? { retained.failure }
    var loading: Bool {
        get { retained.loading }
        set { if newValue { retained.begin(at: Int64(Date().timeIntervalSince1970 * 1000)) } else { retained.loading = false } }
    }
    init(value: T? = nil, failure: String? = nil, loading: Bool = true) {
        // Compatibility for existing snapshot fixtures; live reads always settle typed outcomes.
        if let value { retained.result = .loaded(value); retained.current = .loaded(value) }
        if failure != nil { retained.failure = ReadFailure(kind: .unavailable); retained.current = .failed(readFailureMessage(ReadFailure(kind: .unavailable))) }
        retained.loading = loading
    }
}

/// After a read settled: nil stops polling, otherwise wait this long and read again. [wanted] is
/// decided from the RETAINED rows, so a failed poll keeps polling instead of latching off.
func settledPollDelay(wanted: Bool, failed: Bool, interval: TimeInterval) -> TimeInterval? {
    guard wanted else { return nil }
    return failed ? max(interval, POLL_FAILURE_BACKOFF) : interval
}

/// THE settled-poll loop: read, let the read SETTLE, then wait what [next] says and read again.
///
/// The next read starts only after the last one returned, so a slow read is never cancelled by
/// its own poll: a loop that bumps the read's key every interval (Android's old background-exports
/// poll) never lets a read slower than the interval answer, and here the same bump blanked the
/// export list back to "loading" on every tick. Each read is bounded by [deadline], so one that
/// never answers still settles: as a failure, with the rows it had kept. A cancelled read (a
/// refresh, a new identity, the view leaving, the app backgrounding) writes nothing — the read
/// that replaced it owns the state.
///
/// Main-actor because [get]/[set] are SwiftUI state.
@MainActor
func runSettledPoll<T: Sendable>(
    get: () -> PolledRead<T>,
    set: (PolledRead<T>) -> Void,
    deadline: TimeInterval = OfflinePolicy.readDeadline,
    next: (PolledRead<T>) -> TimeInterval?,
    read: @escaping @Sendable () async throws -> T
) async {
    while !Task.isCancelled {
        var state = get()
        state.loading = true
        set(state)
        let outcome = await boundedRead(deadline) { try await withReadObservation(read) }
        guard !Task.isCancelled else { return }
        switch outcome {
        case .cancelled: return
        case .failed(let error):
            state.retained.accept(.failed(error), at: Int64(Date().timeIntervalSince1970 * 1000))
        case .loaded(let observed):
            state.retained.accept(.loaded(observed.value), at: Int64(Date().timeIntervalSince1970 * 1000), observation: observed.observation)
        }
        set(state)
        guard let delay = next(state) else { return }
        try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
    }
}

extension View {
    /// A polled read that keeps what it loaded ([PolledRead]) and re-reads on [runSettledPoll]'s
    /// loop. [id] is the read's identity (a family, a connection): a new one starts from nothing.
    /// [refresh] re-reads IN PLACE — a Retry, a write, a realtime bump — so the rows never flash
    /// back to a spinner; so does coming back online (`recoveryVersion`).
    ///
    /// Paused in the background: a poll nobody can see is battery and data for nothing. Coming back
    /// re-reads at once, so what changed while the app was away shows without waiting out an
    /// interval (on the veto card, a request whose window was already running). Twin of Android
    /// `SettledPoll`.
    func settledPoll<T: Sendable, ID: Equatable, R: Equatable>(
        id: ID,
        refresh: R,
        into state: Binding<PolledRead<T>>,
        next: @escaping (PolledRead<T>) -> TimeInterval?,
        _ read: @escaping @Sendable () async throws -> T
    ) -> some View {
        modifier(SettledPollModifier(id: id, refresh: refresh, state: state, next: next, read: read))
    }
}

private struct SettledPollKey<ID: Equatable, R: Equatable>: Equatable {
    let id: ID
    let refresh: R
    let recoveryVersion: Int
    let foreground: Bool
}

private struct SettledPollModifier<T: Sendable, ID: Equatable, R: Equatable>: ViewModifier {
    let id: ID
    let refresh: R
    let state: Binding<PolledRead<T>>
    let next: (PolledRead<T>) -> TimeInterval?
    let read: @Sendable () async throws -> T
    @ObservedObject private var offline = OfflineState.shared
    @Environment(\.scenePhase) private var scenePhase
    @State private var readId: ID?

    func body(content: Content) -> some View {
        // `.inactive` (Control Center, the app switcher) is still on screen; only `.background` pauses.
        let foreground = scenePhase != .background
        content.task(id: SettledPollKey(
            id: id, refresh: refresh, recoveryVersion: offline.recoveryVersion, foreground: foreground
        )) {
            if readId != id {
                readId = id
                state.wrappedValue = PolledRead()
            }
            guard foreground else { return }
            await runSettledPoll(
                get: { state.wrappedValue },
                set: { state.wrappedValue = $0 },
                next: next,
                read: read
            )
        }
    }
}

/// A polled read that failed, said where its rows are — above what it last showed, or instead of
/// them — with a Retry that re-checks now. A failed check is never rendered as "nothing here".
/// Plays the part of Android's `SectionReadError` on the polled screens.
struct PollReadError: View {
    let message: String
    let checking: Bool
    var retryLabel = "Retry"
    var failure: ReadFailure? = nil
    var includeReason = false
    var succeededAt: Int64? = nil
    var onRetry: (() -> Void)?
    @State private var explicit = false
    @State private var wasChecking = false
    // Twins: web LoadError ↔ Android SectionReadError. Current copy is independent of repeat announcements.
    @State private var announced = ""

    private var text: String {
        [message, includeReason ? failure.map(readFailureMessage) : nil].compactMap { $0 }.joined(separator: " ")
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(text)
                .font(.footnote)
                .foregroundStyle(Color.brandDestructive)
                .fixedSize(horizontal: false, vertical: true)
                .onAppear { announced = text; wasChecking = checking; AccessibilityNotification.Announcement(text).post() }
            if let succeededAt {
                Text("Last loaded \(fmtInstant(succeededAt))")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if let reference = sanitizeRequestId(failure?.requestId) {
                Text("Reference: \(reference)")
                    .font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let onRetry {
                Button {
                    explicit = true; retryRead(onRetry)
                } label: {
                    Text(checking ? "Checking…" : retryLabel).frame(minWidth: 44, minHeight: 44)
                }
                .buttonStyle(.plain).foregroundStyle(Color.brandPrimary)
                .accessibilityHint(message)
                .disabled(checking)
            }
        }
        .onChange(of: [text, checking ? "checking" : "settled"]) { _, _ in
            let repeated = wasChecking && !checking && explicit
            wasChecking = checking
            if repeated { explicit = false }
            if announced != text || repeated {
                announced = text
                AccessibilityNotification.Announcement(text).post()
            }
        }
    }
}

/**
 * The one LibreView connect dialog (member + email + password + region). Its only caller is the
 * on-device card: what the user types here is sealed in this device's keychain and used for a pull
 * that runs on this device. There is no server-side counterpart any more.
 */
private struct ConnectLibreViewDialog: View {
    let title: String
    let subtitle: String
    let members: [MemberDto]
    let session: Session
    let onDismiss: () -> Void
    let onConnect: (
        _ memberId: String,
        _ email: String,
        _ password: String,
        _ region: String,
        _ onError: @escaping (String) -> Void
    ) -> Void

    @State private var memberId: String
    @State private var email = ""
    @State private var password = ""
    @State private var region = ""
    @State private var error: String?

    init(
        title: String,
        subtitle: String,
        members: [MemberDto],
        session: Session,
        onDismiss: @escaping () -> Void,
        onConnect: @escaping (
            _ memberId: String,
            _ email: String,
            _ password: String,
            _ region: String,
            _ onError: @escaping (String) -> Void
        ) -> Void
    ) {
        self.title = title
        self.subtitle = subtitle
        self.members = members
        self.session = session
        self.onDismiss = onDismiss
        self.onConnect = onConnect
        let defaultMember = ActivePerson.shared.memberId ?? session.selfMemberId ?? members.first?.id ?? ""
        self._memberId = State(initialValue: defaultMember)
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text(title).font(.headline)
                    Spacer(minLength: 0)
                    Button("Cancel", action: onDismiss)
                }
                MutedText(subtitle)
                if members.count > 1 {
                    Text("Whose data?").font(.subheadline)
                    ChipRow(
                        options: members.map { ($0.id, $0.display_name) },
                        selected: memberId
                    ) { memberId = $0 }
                }
                Field("Email", text: $email, keyboard: .emailAddress)
                VStack(alignment: .leading, spacing: 4) {
                    Text("Password")
                        .font(.caption)
                        .foregroundStyle(Color.brandMutedFg)
                    SecureField("Password", text: $password)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 10)
                        .background(RoundedRectangle(cornerRadius: 12).fill(Color.brandCard))
                        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.brandBorder, lineWidth: 1))
                }
                Field("Region (optional)", text: $region, placeholder: "eu, us — leave blank to auto-detect")
                if let error {
                    Text(error)
                        .font(.footnote)
                        .foregroundStyle(Color.brandDestructive)
                }
                Button {
                    error = nil
                    onConnect(
                        memberId,
                        email.trimmingCharacters(in: .whitespaces),
                        password,
                        region.trimmingCharacters(in: .whitespaces)
                    ) { error = $0 }
                } label: {
                    Text("Connect").frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .disabled(memberId.isEmpty || email.trimmingCharacters(in: .whitespaces).isEmpty || password.isEmpty)
            }
            .padding(16)
        }
        .presentationDetents([.medium, .large])
    }
}

private func capitalize(_ s: String) -> String {
    let spaced = s.replacingOccurrences(of: "_", with: " ")
    return spaced.prefix(1).uppercased() + String(spaced.dropFirst())
}

/// Deep-link into the Apple Health app, where the user manages which apps feed it. The iOS
/// substitution for Android's "Apps feeding Health Connect" (HealthKit exposes no
/// contributing-apps list per sync). Moved here from ImportDataScreen.
private struct AppleHealthAppCard: View {
    var body: some View {
        SectionCard("Apple Health") {
            MutedText(
                "Apple Health aggregates data from your iPhone, Apple Watch, and connected " +
                "apps (Fitbit, Oura, OMRON, Garmin and more). Connect your apps there, then " +
                "sync — readings are imported into your encrypted record."
            )
            Button {
                if let url = URL(string: "x-apple-health://") {
                    UIApplication.shared.open(url)
                }
            } label: {
                Text("Open Apple Health").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
        }
    }
}

// Cloud/device precedence copy. Twins: web lib/integrations.ts, Android ui/IntegrationsScreen.kt
// (same names). Pinned to the backend registry by tests/test_device_precedence.py.
let CLOUD_PRECEDENCE_LABELS: [String: String] = [
    "withings": "Withings",
    "dexcom": "Dexcom",
    "oura": "Oura",
    "fitbit": "Fitbit",
    "strava": "Strava",
    "polar": "Polar",
]
let CLOUD_PRECEDENCE_KINDS: [String: String] = [
    "withings": "weight, height, body composition, blood pressure, SpO₂, temperature and VO₂ max",
    "dexcom": "glucose readings",
    "oura": "heart rate, resting heart rate, HRV, SpO₂, breathing rate, temperature deviation, VO₂ max, sleep and workouts",
    "fitbit": "weight, BMI, resting heart rate, HRV, SpO₂, breathing rate and VO₂ max",
    "strava": "workouts",
    "polar": "heart rate, SpO₂, temperature, sleep and workouts",
]
/// Deliberately per platform: web "Health Connect / Apple Health", Android "Health Connect".
let PRECEDENCE_STORE = "Apple Health"

/// The card note; `status` is the connected row's (nil on an offered card). A disabled or discontinued row
/// covers nothing (the server skips it), so it gets no note.
func cloudPrecedenceNote(_ provider: String, status: String? = nil) -> String? {
    guard status != "disabled", status != DISCONTINUED_STATUS,
          let label = CLOUD_PRECEDENCE_LABELS[provider], let kinds = CLOUD_PRECEDENCE_KINDS[provider] else { return nil }
    return "While \(label) is connected here, it can supply \(kinds). In \(PRECEDENCE_STORE), while this connection covers these kinds and dates, the matching phone readings may be skipped. Everything else still syncs."
}

/// Only for a failing (`error`) row. Never says "reconnect": removing the connection is the way
/// out on every provider, while a retired legacy Fitbit cannot be reconnected.
func cloudPrecedenceErrorNote(_ provider: String, status: String? = nil) -> String? {
    guard status == "error",
          let label = CLOUD_PRECEDENCE_LABELS[provider], let kinds = CLOUD_PRECEDENCE_KINDS[provider] else { return nil }
    return "This connection is failing, so its \(kinds) may be missing for now. For the same \(label) data in \(PRECEDENCE_STORE), while this connection covers these kinds and dates, the matching phone readings may be skipped. To use \(PRECEDENCE_STORE) instead, remove this connection. Readings skipped meanwhile can be restored with Re-import."
}
