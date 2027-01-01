import Foundation
import Combine
import LocalAuthentication
import SwiftUI
import UIKit
import UniformTypeIdentifiers

// Port of android ui/MainViewModel.kt — the app-wide session/view model.
// Property and function names match the Kotlin verbatim (ios/PORTING.md).

// TWIN: Android ui/MainViewModel.kt TwofaSignInFailure / twofaSignInFailure
// ↔ web/src/components/TwoFactorCodeStep.tsx twoFactorRestartMessage (same restart copy).
struct TwofaSignInFailure {
    let message: String
    var restart = false
}

func twofaSignInFailure(_ error: Error) -> TwofaSignInFailure {
    if let message = authErrorMessage(error) { return TwofaSignInFailure(message: message) }
    let http = error as? ApiError
    let detail = http?.detail
    if http?.status == 401, !OfflinePolicy.isUnreachable(error),
       detail == "invalid challenge" || detail?.hasSuffix("sign in again") == true {
        return TwofaSignInFailure(message: "This sign-in attempt is no longer valid. Sign in again.", restart: true)
    }
    return TwofaSignInFailure(message: "Invalid code. Try again.")
}

/// The passkey step's failures. Its routes refuse a dead challenge with a 400, unlike
/// `/2fa/verify`'s 401. TWIN: web PasskeyFactorStep.tsx ↔ Android ui/MainViewModel.kt.
func passkeyFactorFailure(_ error: Error) -> TwofaSignInFailure {
    if error is StepUpPasskeysUnavailable { return TwofaSignInFailure(message: PASSKEY_FACTOR_UNAVAILABLE) }
    if let message = authErrorMessage(error) { return TwofaSignInFailure(message: message) }
    let http = error as? ApiError
    let detail = http?.detail
    if http?.status == 400 || http?.status == 401, !OfflinePolicy.isUnreachable(error),
       detail == "invalid challenge" || detail?.hasSuffix("sign in again") == true {
        return TwofaSignInFailure(message: "This sign-in attempt is no longer valid. Sign in again.", restart: true)
    }
    return TwofaSignInFailure(message: detail ?? "Could not verify that passkey. Try again.")
}

enum AuthState {
    case Loading
    case LoggedOut
    case LoggedIn(Session)
}

/// Result of a document/collection upload, so the dialog can drive password retry.
enum UploadOutcome {
    case Success(count: Int)
    /// The file is password-protected and no password was given — prompt for one.
    case PasswordRequired
    /// The supplied password was wrong — prompt again.
    case PasswordIncorrect
    /// [cause] is the typed failure: the keyed sheet classifies it — a lost answer is
    /// UNKNOWN with Retry, a definite refusal is correctable. TWIN: Android `UploadOutcome.Failed.cause`.
    case Failed(message: String, cause: Error? = nil)
}

/// Digits a NEW app-lock PIN must have. Twin of Android `PIN_MIN_DIGITS` in
/// `android/.../data/PinLock.kt` — read the reasoning there. SETUP only: the unlock screen stays
/// at `PIN_MIN_UNLOCK_DIGITS`, or every PIN set before this change becomes untypable.
let PIN_MIN_DIGITS = 6

/// What the UNLOCK screen accepts, kept at 4 so an existing PIN still opens the app.
let PIN_MIN_UNLOCK_DIGITS = 4

/// What one owner's Documents screen shows about its uploads. TWIN: Android `UploadUiState`.
struct UploadUiState: Equatable {
    var uploading = false
    var message: String?
}

/// Whose upload it is: the login (its token generation), family, own person and role.
/// TWIN: Android `UploadUiOwner`, whose generation covers the login.
private struct UploadUiOwner: Equatable {
    let accountId: String
    let familyId: String
    let selfMemberId: String?
    let role: String
    let editable: Bool
    let epoch: Int
}

private struct UploadPresentation {
    let owner: UploadUiOwner
    let generation: Int
    var uploading: Bool
    var message: String?
}

@MainActor
final class MainViewModel: ObservableObject {
    let repo: DossierMDRepository
    private var reportScheduleStates: [String: ReportScheduleWrites] = [:]
    private var apiKeyCreateStates: [String: ApiKeyCreateState] = [:]
    private var securityWritesScope: PersonSelectionScope?
    private func bindSecurityWritesScope(_ scope: PersonSelectionScope) {
        if securityWritesScope != scope { clearSecurityWrites() }
        securityWritesScope = scope
    }
    func reportScheduleWrites(_ session: Session) -> ReportScheduleWrites {
        bindSecurityWritesScope(PersonSelectionScope(userId: session.me.id, familyId: session.activeFamilyId))
        let key = "\(session.me.id)|\(session.activeFamilyId)"
        if let state = reportScheduleStates[key] { return state }
        let state = ReportScheduleWrites()
        reportScheduleStates[key] = state
        return state
    }
    func apiKeyCreateState(_ session: Session) -> ApiKeyCreateState {
        bindSecurityWritesScope(PersonSelectionScope(userId: session.me.id, familyId: session.activeFamilyId))
        let key = "\(session.me.id)|\(session.activeFamilyId)"
        if let state = apiKeyCreateStates[key] { return state }
        let state = ApiKeyCreateState()
        apiKeyCreateStates[key] = state
        return state
    }
    private func clearSecurityWrites() {
        reportScheduleStates.values.forEach { $0.clear() }
        reportScheduleStates.removeAll()
        apiKeyCreateStates.values.forEach { $0.retire() }
        apiKeyCreateStates.removeAll()
        securityWritesScope = nil
    }

    private let startBackgroundWork: Bool

    // Readiness-only updates carry the same profile; a failed policy read cannot refresh vault ME.
    private var publishingAvailabilityOnly = false
    /// Counts every publication of ``auth``.
    private var authRevision = 0
    @Published private(set) var auth: AuthState = .Loading {
        willSet {
            authRevision &+= 1
            // TWIN: Android session-end/sign-in cleanup. Never carry a receipt into another login.
            if case .LoggedIn(let next) = newValue {
                authRetries.changeOwner(next.me.id)
                if case .LoggedIn(let previous) = auth {
                    if previous.me.id != next.me.id { clearLeaveRecovery() }
                    if previous.me.id != next.me.id || previous.activeFamilyId != next.activeFamilyId {
                        // Twin: Android publishSession. A → B → A must not revive a queued intent.
                        featureQueue?.retire(); featureQueue = nil; featureQueueOwner = nil
                        retireProfileReceipts()
                        dropImport()
                    }
                }
                repo.applySessionPrefs(next.me)
                if !publishingAvailabilityOnly {
                    repo.persistDisplayPrefs(next.me, generation: repo.tokens.displayGeneration())
                }
                dateStyle = DateFormatPrefs.context.dateStyle; timeStyle = DateFormatPrefs.context.timeStyle
                let scope = PersonSelectionScope(userId: next.me.id, familyId: next.activeFamilyId)
                // The one place another user or family erases every retained create attempt (a
                // family switch keeps the session generation). TWIN: Android/web family-scoped stores.
                CreateSubmitStore.shared.adoptSession(userId: next.me.id, familyId: next.activeFamilyId)
                // The one userId source for every write owner and capture guard (never the vault scope).
                repo.sessionUserId = next.me.id
                bindSecurityWritesScope(scope)
                ActivePerson.shared.bindScope(scope)
            } else {
                authRetries.changeOwner(nil)
                repo.sessionUserId = nil
                ActivePerson.shared.clear(); clearLeaveRecovery()
                if case .LoggedOut = newValue {
                    clearAccountFormatState()
                    dropImport()
                }
            }
        }
        didSet { reconcileRecovery(); refreshPrivacyState() }
    }
    let authRetries = AuthRetryState()
    @Published private(set) var loginError: String?
    @Published private(set) var loggingIn = false

    struct PendingServerKeyConfirmation: Identifiable {
        let id = UUID()
        let origin: String
        let fingerprint: String
        let issuerPublicKey: Data
        let recoverySha256Hex: String?
        var reason: ServerKeyPromptReason = .firstUse
        let onConfirm: () -> Void
    }

    @Published var pendingServerKeyConfirmation: PendingServerKeyConfirmation?
    @Published private(set) var syncing = false
    /// The running health, LibreView or cycle upload, cancelled when the session ends: an upload may wait
    /// minutes, and until it returned the next login could not sync.
    private var healthSyncTask: Task<Void, Never>?
    private var cgmSyncTask: Task<Void, Never>?
    private var cycleImportTask: Task<Void, Never>?
    @Published var syncMessage: String?
    // Cycle import from HealthKit (the Cycle screen) — kept separate from the vitals sync.
    @Published private(set) var cycleImporting = false
    @Published var cycleImportMessage: String?
    @Published private(set) var importing = false
    @Published var importMessage: String?
    /// The staged dry run awaiting the user's confirmation, or nil. Nothing has been written
    /// while this is non-nil — the samples sit encrypted on a `pending` ImportRun server-side.
    @Published var importPreview: ImportPreviewOut?
    /// A picked export, held while its preview is open so another person can be chosen for it.
    private var importFile: (name: String, bytes: Data, format: String?)?
    private var importGeneration = 0
    @Published private(set) var importCommitting = false
    /// The one upload slot, tagged with whose upload it is. Screens read it through
    /// ``uploadUiState(_:)`` only, so one family never sees or waits on another family's upload.
    /// TWIN: Android ui/MainViewModel.kt `uploadPresentation`/`uploadGeneration`.
    @Published private var uploadPresentation: UploadPresentation?
    private var uploadGeneration = 0
    // TWIN: Android MainViewModel acceptedLeave / pending-leave recovery. Memory only.
    @Published var leavingFamily: LeaveFamilyDraft?
    @Published var movingOut: MoveOutDraft?
    @Published var acceptedLeave: AcceptedLeave?
    @Published private(set) var leaveSessionRefreshing = false
    @Published private(set) var leaveSessionRefreshFailed = false
    private var leaveSessionFamilyId: String?
    private var leaveSessionDestinationFamilyId: String?
    private var leaveSessionUnconfirmed = false
    private var leaveSessionJob: Task<Void, Never>?
    private var leaveSessionEpoch = 0
    var canPresentAcceptedLeave: Bool {
        guard !locked, !sessionEnding, case .LoggedIn(let session) = auth, let accepted = acceptedLeave else { return false }
        return accepted.userId == session.me.id
    }
    // On-device LibreView (CGM) connect / sync (Integrations screen).
    @Published private(set) var cgmSyncing = false
    @Published var cgmMessage: String?
    @Published private(set) var themeMode: ThemeMode = .SYSTEM
    @Published private(set) var accent: Accent = .TEAL
    @Published private(set) var highContrast = false

    // --- Biometric app-lock (see Data/AppLock.swift) ---
    /// True while the app is locked behind the biometric gate (cold start with the lock
    /// armed, or after the idle timeout). When true, AppRoot shows the lock screen.
    @Published private(set) var locked = false {
        didSet {
            if locked { LocalPHI.clearDocuments() } else { lockedOverShell = false }
            reconcileRecovery()
            lockCovers.allObjects.forEach { $0.sync() }
        }
    }
    /// The lock covers signed-in screens. False on a cold start behind the lock.
    @Published private(set) var lockedOverShell = false
    /// Whether those screens stay in memory under it: not from the moment a duress PIN or "Use
    /// password instead" starts ending the session. TWIN: Android `keepsShellBehindLock`.
    var keepsShellBehindLock: Bool { lockedOverShell && !sessionEnding }
    /// One for each window of the app (App/AppLockCover.swift).
    let lockCovers = NSHashTable<AppLockCoverAnchor>.weakObjects()
    @Published private(set) var biometricEnabled = false
    var appLockEnabled: Bool { repo.tokens.biometricEnabled() || repo.tokens.pinLockEnabled() }
    @Published private(set) var biometricCapability: AppLock.Capability = .NO_HARDWARE
    /// Idle minutes before the app re-locks on return to foreground (0 = immediately).
    @Published private(set) var lockTimeoutMinutes = 1
    @Published private(set) var lockError: String?
    @Published private(set) var unlocking = false
    /// Set when a cold start can't reach the server AND this install has no offline snapshot to
    /// open instead. Nothing has been signed out — the app shows this with a Retry.
    @Published private(set) var refreshSignInRequired = false
    private var reauthenticating = false
    private var warnedOfUnkeptWork = false

    private func showRefreshSignIn() {
        // TWIN: Android showRefreshSignIn. Retire every earlier restore/unlock before recovery.
        restoreTask?.cancel()
        unlockLifecycle.lock()
        beginReminderTeardown()
        stopRecovery()
        refreshSignInRequired = true
        warnedOfUnkeptWork = false
        restoreError = REFRESH_SUPERSEDED // twin: Android showRefreshSignIn; shared copy fixture
        auth = .Loading
        locked = false
        unlocking = false
    }

    func reauthenticate() {
        guard refreshSignInRequired, !reauthenticating else { return }
        reauthenticating = true
        let generation = repo.tokens.displayGeneration()
        Task {
            defer { reauthenticating = false }
            do {
                if try await repo.beginReauthentication(leaveUnkept: warnedOfUnkeptWork) {
                    if await finishLoggedOutState(expectedEndedGeneration: generation + 1) { loginError = "Sign in again to continue." }
                } else if repo.tokens.displayGeneration() == generation {
                    restoreError = "Couldn't keep your saved entries. Try again."
                }
            } catch is UnsentWorkNotKeptError {
                if repo.tokens.displayGeneration() == generation { restoreError = UNSENT_WORK_NOT_KEPT; warnedOfUnkeptWork = true }
            } catch {
                if repo.tokens.displayGeneration() == generation { restoreError = "Couldn't keep your saved entries. Try again." }
            }
        }
    }

    @Published private(set) var restoreError: String?
    // --- PIN app-lock with duress (see Data/PinLock.swift) ---
    // Mutually exclusive with biometric. When armed, the lock screen shows a PIN entry; a
    // duress PIN opens an empty/logged-out decoy. `pinError` is its own error channel.
    @Published private(set) var pinLockEnabled = false
    @Published private(set) var pinError: String?
    // One-time offer to set up biometric unlock after a fresh sign-in.
    @Published private(set) var offerBiometricSetup = false
    private var backgroundedAt: LockClock?
    private var unlockLifecycle = UnlockLifecycle()
    private var remindersLockArmed = false
    private var reminderLifecycleEpoch: UInt64 = 0
    private var reminderTeardown: ReminderRetirement?

    /// [locking]: the app lock, not the end of the session (see ReminderPublication.retire).
    private func beginReminderTeardown(locking: Bool = false) {
        reminderLifecycleEpoch &+= 1
        reminderTeardown = Reminders.beginTeardown(repo.tokens, keepingNeutralDoses: locking)
    }

    /// A synchronous lock/ending hook starts retirement; only this join proves it completed.
    func awaitReminderTeardown() async {
        if let retirement = repo.tokens.reminderPublication.currentRetirement ?? reminderTeardown {
            await Reminders.finishTeardown(retirement)
        }
    }

    @discardableResult
    private func adoptReminderSession(_ loaded: Session, onReadFailure: ((String) -> Void)? = nil) async -> Bool {
        var session = loaded
        // A read without the family's key doesn't say which person this login is; the open session does.
        if loaded.selfLocked, case .LoggedIn(let previous) = auth,
           previous.me.id == loaded.me.id, previous.activeFamilyId == loaded.activeFamilyId {
            session.selfMemberId = previous.selfMemberId ?? loaded.selfMemberId
            session.selfUnknown = loaded.selfUnknown && previous.selfUnknown
        }
        if repo.tokens.requiresRefreshSignIn() { showRefreshSignIn(); return false }
        let publication = repo.tokens.reminderPublication
        guard let identity = repo.tokens.reminderAdoptionIdentity() else { return false }
        let scope = ReminderScope(userId: session.me.id, familyId: session.activeFamilyId)
        if let old = publication.capture(), old.scope != scope { beginReminderTeardown() }
        // A new adoption also supersedes an older suspended adoption/logout.
        reminderLifecycleEpoch &+= 1
        let epoch = reminderLifecycleEpoch
        await awaitReminderTeardown()
        guard !Task.isCancelled, !sessionEnding, reminderLifecycleEpoch == epoch,
              repo.tokens.reminderAdoptionIdentity() == identity,
              publication.bind(scope, identity: identity) else { return false }
        reminderTeardown = nil
        // TWIN: Android adoptReminderSession. Route a failed final read to the caller's recovery
        // surface under the owner fence; warm unlock must keep its held session behind the lock.
        let adopted: Bool
        do {
            adopted = try repo.tokens.withSessionAdoption(identity.generation) {
                auth = .LoggedIn(session)
                repo.endClaim()
            }
        } catch is CancellationError { return false }
        catch {
            try? repo.tokens.withSessionGeneration(identity.generation) {
                let message = repo.tokens.credentialFailureMessage()
                if let onReadFailure { onReadFailure(message) }
                else {
                    restoreError = message
                    auth = .Loading
                }
            }
            return false
        }
        if !adopted, repo.tokens.requiresRefreshSignIn() { showRefreshSignIn() }
        return adopted
    }
    @Published private(set) var foreground = false
    /// Launcher shortcuts are labelled with condition names, so with an app lock armed they are
    /// published only while the app is unlocked and in front. DossierMDApp keys its shortcut
    /// task on it, which rebuilds them after the unlock or the return.
    /// TWIN: Android ui/MainViewModel.kt `launcherShortcutsAllowed`.
    var launcherShortcutsAllowed: Bool { !locked && (foreground || !appLockEnabled) }
    @Published private var sessionEnding = false {
        didSet {
            if sessionEnding {
                unlockLifecycle.lock()
                reminderLifecycleEpoch &+= 1
                // TWIN: Android sessionEnding setter; retire before the logout server wait.
                retireProfileReceipts()
            }
        }
    }
    /// The cold start's ``restore()`` (or a Retry's) while it runs. A sign-in round waits for it
    /// (``startSignIn(_:)``). Twin: Android `restoreJob`.
    private var restoreTask: Task<Void, Never>?
    /// True while "Try again" on the "Can't connect" screen runs (``retryRestore()``): the screen and
    /// its Sign out stay up. Twin: Android `restoreRetrying`.
    @Published private(set) var restoreRetrying = false

    /// The unlock in progress, its session read included: a sign-in ends it first (``startSignIn(_:)``).
    /// Twin: Android `unlockJob`.
    private(set) var unlockTask: Task<Void, Never>?
    private struct RecoveryOwner: Equatable {
        let userId: String
        let familyId: String
    }
    private enum RecoveryFailure: Error { case rejected, expired }
    private var recoveryEpoch = 0
    private var recoveryOwner: RecoveryOwner?
    private var recoveryJob: Task<Void, Never>?
    private var recoverySnapshotJob: Task<Void, Never>?
    private var recoveryPublication: VaultRefreshGuard?
    private var recoverySnapshotOwner: RecoveryOwner?
    private var recoveryDelay: Task<Void, Never>?
    private var recoveryRequested = false
    /// The attempt in flight has run past one round trip's budget — see ``requestRecovery()``.
    private var attemptOverdue = false
    /// ``reloadSession()`` was called since the attempt in flight began, so its answer may be too old.
    private var reloadAsked = false
    private var recoverySubscriptions = Set<AnyCancellable>()

    @Published var dateStyle = "auto"
    @Published var timeStyle = "auto"

    // --- Data & background settings (see Data/BackgroundPolicy.swift) ---
    // Mirrors of the two device-local prefs, so the Settings card can read them synchronously.
    // Defaults match TokenStore's absent-key defaults (Wi-Fi-only off, health job on).
    @Published private(set) var bgWifiOnly = false
    @Published private(set) var bgJobHealth = true

    // Set when a password login needs a 2FA code; the login screen shows the OTP step.
    @Published var twofaChallenge: String?
    // Set when a correct password on a passkey-only account still needs its passkey. Memory only.
    @Published private(set) var passkeyChallenge: String?

    /// The network bounds this view model applies, in one value so a test can shorten them. The app
    /// only ever runs these defaults, which are OfflinePolicy's (twin: Android OfflinePolicy).
    struct Deadlines {
        /// An unlock's token mint and session read, as a cold start's.
        var session = OfflinePolicy.sessionDeadline
        /// EACH round trip of a recovery attempt: the token mint, and each session read on its own.
        var recovery = OfflinePolicy.recoveryDeadline
        /// Each accepted-leave session read; there is no overall adoption deadline.
        var leaveRead = OfflinePolicy.readDeadline
        /// A sign-in round: the password or 2FA POST and the session read behind it.
        var signIn = OfflinePolicy.formWriteDeadline
        /// The session read once a sign-in's POST has answered but the round ran out — the sum of
        /// loadSession's four sequential reads at the recovery bound, not a cold start's 4 s: a cold
        /// start has the vault to open instead, and a fresh sign-in has none. "Try again" with no
        /// saved copy uses it too. It is the backstop: each read is also bounded on its own by
        /// ``recovery``. Twin of Android `SESSION_READ_BUDGET_MS`.
        var signInSessionRead = 4 * OfflinePolicy.recoveryDeadline
        /// A document or collection upload.
        var upload = OfflinePolicy.longRequestDeadline
    }
    var deadlines = Deadlines()

    /// The process's ONE repository — the iOS analogue of Android's `DossierMDApp.repository`:
    /// token store, offline vault (encrypted snapshot + write queue under
    /// Application Support, sealed by the Keychain key [VaultKey]), and the API client pair (the
    /// vault-wrapped fallback + the raw one).
    ///
    /// One per process, not one per caller. A HealthKit launch builds the
    /// repository before the view model exists (GlucoseObserver), and the view model then built a
    /// second: two token stores, whose refresh flights and session generations never met, and two
    /// OfflineVault instances with their own locks and in-memory queues over the SAME files, so a
    /// write through one could be lost to a rewrite through the other. A `static let` is created
    /// once, on first use, safely across threads.
    nonisolated static let sharedRepository: DossierMDRepository = {
        let tokens = TokenStore()
        let vault = OfflineVault(
            baseDir: FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
                .appendingPathComponent("offline_vault", isDirectory: true),
            key: { VaultKey.get() }
        )
        return DossierMDRepository(
            api: Network.create(tokens: tokens, vault: vault),
            rawApi: Network.create(tokens: tokens),
            tokens: tokens,
            health: HealthKitManager(),
            cgmCreds: CgmCredentialStore(),
            vault: vault
        )
    }()

    /// The app's repository — always ``sharedRepository``, whoever asks first.
    nonisolated static func makeDefaultRepository() -> DossierMDRepository { sharedRepository }

    init(
        repo: DossierMDRepository = Reminders.repository ?? MainViewModel.makeDefaultRepository(),
        startBackgroundWork: Bool = true
    ) {
        self.repo = repo
        self.startBackgroundWork = startBackgroundWork
        // TWIN: Android MainViewModel init. Synchronous, before TokenStore clears tokens/PHI
        // or runs repository cleanup; the later rejection notification only finishes logout.
        repo.tokens.onSessionEnding = { [weak self] in
            ActivePerson.shared.clear()
            // The restore may itself be clearing an absent session. Let it finish that
            // cleanup; epoch/credential fences retire any older live read before adoption.
            // TWIN: Android onSessionEnding; sign-in still joins the bounded restore.
            self?.sessionEnding = true
            PendingUploads.shared.clear()
            self?.uploadPresentation = nil
            // A minted AI-assistant token shown once on its screen. The screen also drops it on the
            // session boundary; this is the backstop. TWIN: Android LocalPhi.clearAll.
            McpTokenState.clearAll()
            OpenShareSheets.closeAll()
            // A wearable connect begun by this login never finishes for the next one.
            PendingOAuth.shared.clear()
            // The password this login was asked for.
            VaultUnlockPrompt.shared.clear()
            self?.stopRecovery()
            self?.healthSyncTask?.cancel()
            self?.cgmSyncTask?.cancel()
            self?.cycleImportTask?.cancel()
            self?.syncMessage = nil
            self?.cgmMessage = nil
            self?.cycleImportMessage = nil
            self?.clearLeaveRecovery()
            self?.clearAccountFormatState()
        }
        // TWIN: Android onSessionEndingAborted. Retry revalidates the preserved owner/storage.
        repo.tokens.onSessionEndingAborted = { [weak self] generation in
            guard let self, self.repo.tokens.displayGeneration() == generation else { return }
            self.sessionEnding = false
            self.auth = .Loading
            self.lockedOverShell = false // Nothing is open behind the lock any more.
            self.lockCovers.allObjects.forEach { $0.sync() }
            self.unlocking = false
            self.restoreError = "Couldn't restore your session. Try again."
            if self.locked { self.lockError = self.restoreError }
        }
        OfflineState.shared.$offline.removeDuplicates().sink { [weak self] _ in
            // Published emits before storing the new value; observe it on the next actor turn.
            Task { @MainActor [weak self] in self?.reconcileRecovery() }
        }.store(in: &recoverySubscriptions)
        NetworkStatus.shared.available.sink { [weak self] in
            Task { @MainActor [weak self] in
                if OfflineState.shared.offline { self?.requestRecovery() }
            }
        }.store(in: &recoverySubscriptions)
        NetworkStatus.shared.connected.removeDuplicates().sink { connected in
            Task { @MainActor in OfflineState.shared.hasInternet = connected }
        }.store(in: &recoverySubscriptions)
        NetworkStatus.shared.start()
        repo.tokens.onRefreshSignInRequired = { [weak self] in
            Task { @MainActor in
                guard let self, self.repo.tokens.requiresRefreshSignIn() else { return }
                self.showRefreshSignIn()
            }
        }
        repo.tokens.setSessionRejectionHandler { [weak self] refusal in
            Task { @MainActor [weak self] in
                // TokenStore already cleared the rejected session; do not clear a newer one.
                if let self, self.repo.tokens.credentialState() == .absent,
                   self.repo.tokens.isCurrentRejection() {
                    if self.restoreRetrying { self.restoreTask?.cancel() } // the next sign-in waits for it
                    guard await self.finishLoggedOutState(currentRejection: true) else { return }
                    // The repository's cleanup held this user's entries; say they are kept —
                    // unless the hold could not be recorded and wiped them.
                    if refusal.keepsOfflineData { self.loginError = self.expiredSessionCopy() }
                }
            }
        }
        // Give the notify/Reminders static API the app's shared repository (the iOS analogue of
        // Android's DossierMDApp.repository singleton) so pollNow()/scheduleHealthSync()/… resolve.
        if startBackgroundWork { Reminders.configure(repository: repo) }
        // Drain any quick-logs captured offline last session (single-flight; Android enqueues
        // the network-constrained WorkManager job here).
        if startBackgroundWork { OfflineReplay.schedule() }
        // Capture the non-personal device label ("iPhone"/"iPad") for the X-Device-Name
        // header while on the main actor (UIDevice is main-actor isolated) — before any
        // request fires. Deliberately the MODEL, never UIDevice.name (may carry the
        // owner's real name).
        DeviceIdentity.deviceName = UIDevice.current.model
        themeMode = repo.tokens.themeMode().flatMap { ThemeMode(rawValue: $0) } ?? .SYSTEM
        accent = repo.tokens.accent().flatMap { Accent(rawValue: $0) } ?? .TEAL
        highContrast = repo.tokens.highContrast()
        bgWifiOnly = repo.tokens.bgWifiOnly()
        bgJobHealth = repo.tokens.bgJobHealthEnabled()
        // An app that iOS stopped with an original open left its file behind.
        LocalPHI.clearDocuments()
        restoreTask = Task { await restore() }
    }

    func setTheme(_ mode: ThemeMode) {
        themeMode = mode
        repo.tokens.setThemeMode(mode.rawValue)
    }

    func updateHighContrast(_ on: Bool) {
        highContrast = on
        repo.tokens.setHighContrast(on)
    }

    func updateAccent(_ value: Accent) {
        accent = value
        repo.tokens.setAccent(value.rawValue)
    }

    // Twins: web FormatCard/useSettingsSave ↔ Android MainViewModel. One FIFO for import/date/time, receipts per field.
    @Published var legacyFormatPreferences: LegacyFormatPreferences?
    private var legacyFormatImport: LegacyFormatPreferences?
    private var formatOwner: String?
    private let formatSettingsQueue = SettingsSaveQueue()
    private var formatControls: [String: SettingsSaveControl<String>] = [:]
    private var formatSubscriptions: [String: AnyCancellable] = [:]
    func formatControl(_ field: String) -> SettingsSaveControl<String> {
        let owner = settingsOwnerKey()
        if formatOwner != owner {
            formatControls.values.forEach { $0.retire() }; formatControls.removeAll(); formatSubscriptions.removeAll(); formatOwner = owner
        }
        let confirmed = field == "date_style" ? dateStyle : field == "time_style" ? timeStyle : ""
        if let control = formatControls[field] { control.reconcile(confirmed); return control }
        let control = SettingsSaveControl(confirmed: confirmed, current: { [weak self] in self?.settingsOwnerKey() == owner }, queue: formatSettingsQueue) { [weak self] choice in
            guard let self else { throw SettingsQueueError.retired }
            let patch: ProfileUpdate
            if field == "date_style" { patch = ProfileUpdate(date_style: choice) }
            else if field == "time_style" { patch = ProfileUpdate(time_style: choice) }
            else {
                guard let candidate = choice == "automatic" ? LegacyFormatPreferences(dateStyle: "auto", timeStyle: "auto") : self.legacyFormatImport else { throw SettingsQueueError.unconfirmed }
                patch = ProfileUpdate(date_style: candidate.dateStyle, time_style: candidate.timeStyle)
            }
            let accepted = try await self.saveProfile(patch)
            guard self.settingsOwnerKey() == owner else { throw SettingsQueueError.retired }
            if !accepted { _ = try await self.freshSettingsProfile(owner) }
            guard (patch.date_style == nil || patch.date_style == self.dateStyle),
                  (patch.time_style == nil || patch.time_style == self.timeStyle) else { throw SettingsQueueError.unconfirmed }
            self.repo.tokens.discardLegacyFormatPreferences(); self.legacyFormatPreferences = nil
            return choice
        }
        formatControls[field] = control
        formatSubscriptions[field] = control.objectWillChange.sink { [weak self] in self?.objectWillChange.send() }
        return control
    }
    var formatSaveReceipt: String {
        let phases = formatControls.values.map { $0.phase }
        if phases.contains(.saving) { return "Saving…" }
        if phases.contains(.failed) { return "Couldn't save. Try again." }
        return phases.contains(.saved) ? "Saved" : ""
    }
    var selectedDateStyle: String { formatControl("date_style").value }
    var selectedTimeStyle: String { formatControl("time_style").value }
    private func clearAccountFormatState() {
        formatControls.values.forEach { $0.retire() }; formatControls.removeAll(); formatSubscriptions.removeAll(); formatOwner = nil
        legacyFormatImport = nil
        featureQueue?.retire(); featureQueue = nil; featureQueueOwner = nil
        DateFormatPrefs.clear(); dateStyle = "auto"; timeStyle = "auto"; legacyFormatPreferences = nil
    }
    func loadLegacyFormatPreferences() { legacyFormatPreferences = repo.tokens.readLegacyFormatPreferences() }
    func updateDateStyle(_ v: String) { formatControl("date_style").select(v) }
    func updateTimeStyle(_ v: String) { formatControl("time_style").select(v) }
    func importFormatStyles(automatic: Bool) {
        if !automatic { legacyFormatImport = legacyFormatPreferences }
        formatControl("import").select(automatic ? "automatic" : "device")
    }
    func retryFormatStyles() { formatControls.values.first { $0.phase == .failed }?.retry() }

    let settingsDraftGuard = SettingsDraftGuard()

    func saveSettingsFamilyName(_ family: String, name: String) async throws {
        let account = settingsOwnerKey()
        let owner = settingsOwnerKey(family: true)
        func current() throws {
            try Task.checkCancellation()
            guard settingsOwnerKey(family: true) == owner, !OfflineState.shared.offline,
                  case .LoggedIn(let session) = auth, session.activeFamilyId == family,
                  canManage(session) else { throw SettingsQueueError.retired }
        }
        try current()
        guard !name.isEmpty, name.count <= 200 else { throw SettingsQueueError.unconfirmed }
        let saved = try await repo.api.updateUnit(family, UnitUpdate(name: name))
        try current()
        guard saved.id == family, saved.name == name else { throw SettingsQueueError.unconfirmed }
        let me = try await freshSettingsProfile(account)
        try current()
        guard me.units.first(where: { $0.id == family })?.name == name else { throw SettingsQueueError.unconfirmed }
    }

    func settingsOwnerKey(family: Bool = false) -> String {
        guard !sessionEnding, case .LoggedIn(let session) = auth else { return "retired:\(repo.tokens.displayGeneration())" }
        return "\(session.me.id):\(repo.tokens.formEpoch()):\(family ? session.activeFamilyId : "account")"
    }
    private func freshSettingsProfile(_ owner: String, confirmFeatureFlags: Bool = false) async throws -> Me {
        for _ in 0..<2 {
            guard settingsOwnerKey(family: confirmFeatureFlags) == owner, !sessionEnding else { throw SettingsQueueError.retired }
            let accepted = try await boundedFormWrite { try await self.refreshProfile(confirmFeatureFlags: confirmFeatureFlags) }
            guard settingsOwnerKey(family: confirmFeatureFlags) == owner, !sessionEnding else { throw SettingsQueueError.retired }
            if accepted, case .LoggedIn(let session) = auth { return session.me }
            if confirmFeatureFlags { throw SettingsQueueError.retired }
        }
        throw SettingsQueueError.unconfirmed
    }
    func saveSettingsProfile<T: Equatable>(_ patch: ProfileUpdate, expected: T, field: (Me) -> T) async throws -> T {
        let owner = settingsOwnerKey()
        guard !sessionEnding else { throw SettingsQueueError.retired }
        let accepted = try await saveProfile(patch)
        guard settingsOwnerKey() == owner, case .LoggedIn(let session) = auth else { throw SettingsQueueError.retired }
        let me: Me
        if accepted { me = session.me } else { me = try await freshSettingsProfile(owner) }
        guard field(me) == expected else { throw SettingsQueueError.unconfirmed }
        return expected
    }
    /// After a Settings rename: rename the self person in each family (see UI/SelfRename.swift).
    func renameSelfAfterProfile(_ name: String) async {
        guard case .LoggedIn(let session) = auth else { return }
        let api = repo.api
        await renameSelfInFamilies(session.me.units.map(\.id), name: name,
                                   listMembers: { try await api.members($0) }) { family, member, next in
            _ = try await api.renameMember(family, member, name: next)
        }
    }
    private var familySettingsTail: Task<Void, Never>?
    func saveFamilySetting<T: Equatable & Sendable>(_ family: String, patch: UnitUpdate, expected: T,
        field: @escaping @MainActor @Sendable (UsageOut) -> T) async throws -> T {
        let owner = settingsOwnerKey(family: true)
        let previous = familySettingsTail
        let job = Task { @MainActor () async throws -> T in
            await previous?.value
            @MainActor func current() throws -> Session {
                try Task.checkCancellation()
                guard !self.sessionEnding, self.settingsOwnerKey(family: true) == owner,
                      case .LoggedIn(let session) = self.auth, session.activeFamilyId == family, canManage(session) else { throw SettingsQueueError.retired }
                return session
            }
            _ = try current()
            _ = try await self.repo.api.updateUnit(family, patch)
            _ = try current()
            let usage = try await self.repo.rawApi.usage(family)
            var session = try current()
            session.usage = usage; self.auth = .LoggedIn(session)
            guard field(usage) == expected else { throw SettingsQueueError.unconfirmed }
            return expected
        }
        familySettingsTail = Task { _ = try? await job.value }
        return try await withTaskCancellationHandler(operation: { try await job.value }, onCancel: { job.cancel() })
    }
    private var featureQueueOwner: String?
    private var featureQueue: FeatureVisibilityQueue?
    // hidden_features is account-wide: new family intents wait for already-dispatched writes.
    private let featureSettingsQueue = SettingsSaveQueue()
    func setFeatureVisibility(_ key: String, visible: Bool) async throws -> Bool {
        let owner = settingsOwnerKey(family: true)
        if featureQueueOwner != owner {
            featureQueue?.retire(); featureQueueOwner = owner
            featureQueue = FeatureVisibilityQueue(current: { [weak self] in self?.settingsOwnerKey(family: true) == owner }, allowed: { [weak self] flag, _ in
                guard let self, !OfflineState.shared.offline, case .LoggedIn(let session) = self.auth,
                      session.featureFlagsLive, !session.featureFlagsError else { return false }
                return HIDEABLE_FEATURES.contains { $0.key == flag } && session.operatorFlag(flag)
            }, queue: featureSettingsQueue, read: { [weak self] in
                guard let self else { throw SettingsQueueError.retired }
                return try await self.freshSettingsProfile(owner, confirmFeatureFlags: true).hidden_features
            }, patch: { [weak self] hidden, intent in
                guard let self else { throw SettingsQueueError.retired }
                let accepted = try await boundedFormWrite { @MainActor in
                    try intent.check()
                    return try await self.saveProfile(ProfileUpdate(hidden_features: hidden), confirmFeatureFlags: true)
                }
                guard accepted, self.settingsOwnerKey(family: true) == owner,
                      case .LoggedIn(let session) = self.auth else { throw SettingsQueueError.retired }
                return session.me.hidden_features
            })
        }
        return try await featureQueue!.set(key, visible: visible)
    }
    func saveTheme(_ mode: String) throws -> String {
        guard let value = ThemeMode(rawValue: mode) else { throw SettingsQueueError.unconfirmed }
        repo.tokens.setThemeMode(mode)
        guard repo.tokens.themeMode() == mode else { throw SettingsQueueError.unconfirmed }
        themeMode = value; return mode
    }
    func saveAccent(_ name: String) throws -> String {
        guard let value = Accent(rawValue: name) else { throw SettingsQueueError.unconfirmed }
        repo.tokens.setAccent(name)
        guard repo.tokens.accent() == name else { throw SettingsQueueError.unconfirmed }
        accent = value; return name
    }
    func saveHighContrast(_ value: Bool) throws -> Bool {
        repo.tokens.setHighContrast(value)
        guard repo.tokens.highContrast() == value else { throw SettingsQueueError.unconfirmed }
        highContrast = value; return value
    }
    // Twins: web AuthProvider/FormatCard ↔ Android MainViewModel. Every complete profile
    // receipt carries the generation/revision captured BEFORE its request, including timezone.
    private var profileRequest = 0
    private func retireProfileReceipts() {
        profileRequest += 1
        // Retire persistence already queued by an earlier accepted receipt too.
        _ = repo.tokens.reserveFormatRevision(repo.tokens.displayGeneration())
    }
    @discardableResult func saveProfile(_ patch: ProfileUpdate, confirmFeatureFlags: Bool = false) async throws -> Bool {
        try await receiveProfile(confirmFeatureFlags: confirmFeatureFlags) { try await self.repo.api.updateProfile(patch) }
    }
    @discardableResult func refreshProfile(confirmFeatureFlags: Bool = false) async throws -> Bool {
        try await receiveProfile(confirmFeatureFlags: confirmFeatureFlags) { try await self.repo.rawApi.me() }
    }
    private func receiveProfile(confirmFeatureFlags: Bool = false, _ fetch: () async throws -> Me) async throws -> Bool {
        guard !sessionEnding, case .LoggedIn(let before) = auth else { return false }
        let generation = repo.tokens.displayGeneration()
        let revision = repo.tokens.currentFormatRevision()
        profileRequest += 1
        let request = profileRequest
        let me = try await fetch()
        guard !sessionEnding, request == profileRequest, case .LoggedIn(let current) = auth,
              current.me.id == before.me.id, me.id == before.me.id,
              !confirmFeatureFlags || current.activeFamilyId == before.activeFamilyId else { return false }
        // Twin: Android receiveProfile. The feature FIFO publishes the profile and live
        // target-family policy together; generic profile receipts still invalidate policy.
        var flags: [String: Bool]?
        var policyFailure: Error?
        if confirmFeatureFlags {
            if me.units.contains(where: { $0.id == before.activeFamilyId }) {
                do { flags = try await repo.rawApi.featureFlags(before.activeFamilyId) }
                catch { policyFailure = error }
            } else { policyFailure = SettingsQueueError.retired }
        }
        guard !sessionEnding, request == profileRequest, case .LoggedIn(let session) = auth,
              session.me.id == before.me.id,
              !confirmFeatureFlags || session.activeFamilyId == before.activeFamilyId else { return false }
        let accepted = repo.tokens.withDisplayGeneration(generation, revision: revision) {
            stopRecovery(preserveSnapshot: true)
            repo.invalidateFeatureFlags()
            // Twin: Android applyProfileUpdate. Same-scope revalidation keeps drafts.
            let role = me.units.first { $0.id == session.activeFamilyId }?.role ?? "member"
            let sameScope = Set(session.me.hidden_features) == Set(me.hidden_features) &&
                me.units.contains { $0.id == session.activeFamilyId } && role == session.role
            let retain = sameScope && session.flagResolution == .resolved && (policyFailure as? ApiError)?.status != 404
            auth = .LoggedIn(Session(me: me, activeFamilyId: session.activeFamilyId, selfMemberId: session.selfMemberId,
                featureFlags: flags ?? (retain ? session.featureFlags : [:]), role: role, usage: session.usage,
                featureFlagsLive: flags != nil || (retain && session.featureFlagsLive),
                flagResolution: flags != nil || retain ? .resolved : policyFailure != nil ? .error : .pending,
                featureFlagsError: flags == nil && retain && (policyFailure != nil || session.featureFlagsError), sessionEpoch: session.sessionEpoch,
                selfLocked: session.selfLocked, selfUnknown: session.selfUnknown))
        }
        if accepted, flags == nil { requestRecovery() }
        if let policyFailure { throw policyFailure }
        return accepted
    }

    private func restore(retry: Bool = false) async {
        // "Can't reach" means there was no saved copy to open, so a retry has only the network to
        // wait for: it gets a sign-in's bounds. TWIN: Android restore.
        let patient = retry && restoreError == Self.cannotReach
        // Prime the in-memory lock-flag cache BEFORE anything reads a token (Android twin:
        // MainViewModel.kt `repo.tokens.loadFlags()`). Without it `lockMode` is false on every
        // cold start, so `refreshToken()` reads the plain Keychain slot that `enableBiometric`
        // deliberately empties — the unlock then failed and signed the user out, online or off.
        let credentials = repo.tokens.loadFlags()
        if credentials == .unavailable {
            restoreError = repo.tokens.credentialFailureMessage()
            auth = .Loading
            return
        }
        showSavedLock()
        biometricCapability = AppLock.capability()
        // Lock armed + no live session → show the lock screen; we restore the session only
        // after an unlock releases the sealed refresh token (biometric [unlock] or [unlockWithPin]).
        if case .locked = credentials {
            // A prior process may have died before replacing its rich shade. No usable lease
            // exists here, so clear through the sole retirement owner before adopting the lock.
            beginReminderTeardown(locking: true)
            let epoch = reminderLifecycleEpoch
            await awaitReminderTeardown()
            guard !Task.isCancelled, epoch == reminderLifecycleEpoch,
                  case .locked = repo.tokens.credentialState() else { return }
            repo.tokens.reminderPublication.acknowledgeLockedRestore()
            unlocking = false
            locked = true
            refreshPrivacyState()
            return
        }
        refreshPrivacyState()
        if repo.tokens.requiresRefreshSignIn() { showRefreshSignIn(); return }
        refreshSignInRequired = false
        let refreshOnly: Bool
        if case .refreshOnly = credentials { refreshOnly = true } else { refreshOnly = false }
        if refreshOnly || repo.tokens.hasPendingRefresh() {
            let outcome = await repo.refreshAccess(deadline: patient ? deadlines.recovery : OfflinePolicy.sessionDeadline)
            guard !Task.isCancelled else { return }
            switch outcome {
            case .expired, .rejected: return
            case .signInRequired: showRefreshSignIn(); return
            case .offline: await openWithoutLiveSession(); return
            default: break
            }
        }
        if credentials == .absent {
            await fallbackToLogin()
            return
        }
        if !retry { restoreError = nil }
        // Network-FIRST but on a strict budget: the app opens from the encrypted vault rather
        // than sit on sockets that aren't answering. A healthy network
        // answers far inside the deadline, so the online path is unchanged.
        let sessionOwnerGeneration = repo.tokens.displayGeneration()
        let identity = repo.tokens.reminderAdoptionIdentity()
        let epoch = reminderLifecycleEpoch
        var live: Session?
        var readError: Error?
        do {
            if patient {
                live = try await Self.withUnwoundDeadline(deadlines.signInSessionRead) { [repo, deadlines] in
                    try await repo.loadSession(callDeadline: deadlines.recovery)
                }
            } else {
                live = try await OfflinePolicy.withDeadline(OfflinePolicy.sessionDeadline) {
                    [repo] in try await repo.loadSession()
                }
            }
        } catch { readError = error }
        let currentCredentials = repo.tokens.credentialState()
        guard !Task.isCancelled, epoch == reminderLifecycleEpoch,
              sessionOwnerGeneration == repo.tokens.displayGeneration() else { return }
        if currentCredentials == .unavailable {
            restoreError = repo.tokens.credentialFailureMessage()
            auth = .Loading
            return
        }
        guard identity == repo.tokens.reminderAdoptionIdentity() else { return }
        if repo.tokens.requiresRefreshSignIn() { showRefreshSignIn(); return }
        if let session = live {
            OfflineState.shared.markOnline()
            await onSessionRestored(session)
            return
        }
        await openWithoutLiveSession(readError)
    }

    /// Where a HELD session goes when its live read did not come back: from the vault, or to "can't
    /// reach DossierMD" with a Retry. Shared by a cold start that missed its deadline and by a
    /// sign-in whose POST answered (so its tokens are saved) but whose session read then did not —
    /// the second must land exactly where a cold start with those tokens would. Twin: Android
    /// `openWithoutLiveSession`.
    private func openWithoutLiveSession(_ error: Error? = nil) async {
        showSavedLock()
        // Sign out ONLY when the token store no longer holds a session — i.e. the 401-retry in
        // ApiService asked to refresh and the SERVER rejected the refresh token. A bare 401 out
        // of /me is NOT enough: a refresh that could not reach DossierMD now surfaces as
        // URLError(.notConnectedToInternet), and a bare 401 still surfaces when the session
        // was replaced meanwhile or on an offline unlock with no access token; treating either as
        // a rejection is exactly the "signed out mid-corridor" bug, one layer up.
        // TWIN: Android openWithoutLiveSession. Unavailability cannot route to sign-out.
        switch repo.tokens.credentialState() {
        case .absent: await fallbackToLogin(); return
        case .locked:
            locked = true
            unlocking = false
            refreshPrivacyState()
            return
        case .unavailable:
            restoreError = repo.tokens.credentialFailureMessage()
            auth = .Loading
            return
        default: break
        }
        if repo.tokens.requiresRefreshSignIn() { showRefreshSignIn(); return }
        // TWIN: Android openWithoutLiveSession. Answered refusal cannot revive saved enablement.
        if (error as? ApiError)?.status == 404 {
            restoreError = Self.cannotCheckAvailability
            auth = .Loading
            return
        }
        let identity = repo.tokens.reminderAdoptionIdentity()
        let epoch = reminderLifecycleEpoch
        let offline = await repo.loadSessionOffline()
        // A sign-in the user cancelled during that read publishes nothing: its clear-up owns what
        // happens next. (A cold start's task is never cancelled.)
        guard !Task.isCancelled, epoch == reminderLifecycleEpoch,
              identity == repo.tokens.reminderAdoptionIdentity() else { return }
        if let offline {
            await onSessionRestored(offline)
            reloadSessionWhenReachable()
            return
        }
        // Unreachable and nothing snapshotted yet. Keep the session — a signed-out user with no
        // signal cannot sign back in — and let them retry.
        restoreError = Self.cannotReach
        auth = .Loading
    }

    /// Adopt a restored session (live or from the vault) and start the work that depends on one.
    /// Distinct from ``onLoggedIn(_:)``, which is the FRESH sign-in path (it also offers to set
    /// up biometric unlock — never appropriate for a restore).
    private func onSessionRestored(_ session: Session) async {
        guard await adoptReminderSession(session) else { return }
        guard case .LoggedIn(let adopted) = auth, adopted.me.id == session.me.id,
              adopted.activeFamilyId == session.activeFamilyId, !sessionEnding,
              startBackgroundWork else { return }
        // A launch with unavailable Keychain data deferred observer registration until Retry.
        GlucoseObserver.start()
        Reminders.pollNow()
        Reminders.scheduleHealthSync()
        await scheduleCgmIfConnected()
    }

    /// Current accepted owner for foreground callbacks. Loading/logout never borrow an old Session.
    /// The screens an app lock covers keep theirs, or they would close behind it.
    func currentFeatureSession() -> Session? {
        guard case .LoggedIn(let session) = auth, !sessionEnding, !locked || lockedOverShell else { return nil }
        return session
    }

    /// Retry a cold start (``restoreError``) or revalidate the warm session through recovery.
    func retryRestore() {
        if case .LoggedIn = auth { retryOffline(); return }
        guard !restoreRetrying else { return }
        restoreRetrying = true
        restoreTask = Task {
            await restore(retry: true)
            if case .Loading = auth {} else { restoreError = nil }
            restoreRetrying = false
        }
    }

    /// Re-fetch /me (+ flags) and update the live session — e.g. after a profile edit.
    func reloadSession() {
        reloadAsked = true
        if leaveSessionFamilyId != nil { refreshAfterLeave() } else { requestRecovery() }
    }

    /// Adopt the session for a family switch that changes `Session.activeFamilyId`: a
    /// whole-family erase reprovisions the caller a fresh, empty personal unit
    /// (`FamilyEraseOut.new_family_id`). ``reloadSession``/``requestRecovery`` deliberately only
    /// ever adopt a fresh read whose `activeFamilyId` still matches the session the loop started
    /// from (a same-family reconnect); that guard means it would NEVER adopt a session whose
    /// family just changed underneath it. This unconditionally installs the fresh read instead.
    /// Twin: Android `MainViewModel.adoptErasedFamilySession`.
    func adoptErasedFamilySession() async throws {
        let identity = repo.tokens.reminderAdoptionIdentity()
        let epoch = reminderLifecycleEpoch
        func current() -> Bool {
            !Task.isCancelled && !sessionEnding && epoch == reminderLifecycleEpoch
                && identity == repo.tokens.reminderAdoptionIdentity()
        }
        var attempt = 1
        while true {
            if leaveSessionFamilyId != nil {
                // A pending leave's refresh also adopts a changed family, and retries. Start it afresh, so
                // it reads after the erase; two reads at once would end each other. The caller waits one
                // read's time at most, and the refresh goes on behind it.
                pauseLeaveRecovery()
                refreshAfterLeave()
                if let refresh = leaveSessionJob {
                    _ = try await OfflinePolicy.withDeadline(deadlines.leaveRead) { await refresh.value }
                }
                return
            }
            stopRecovery()
            do {
                let fresh = try await repo.loadSession()
                guard current() else { return }
                await adoptReminderSession(fresh)
                return
            } catch let ended as CancellationError {
                // A profile answer or another session read ended this one. Recovery never adopts a
                // changed family, so read again, or the app stays on the deleted one.
                guard current(), attempt < 3 else { throw ended }
                attempt += 1
            }
        }
    }

    /// The offline banner's Retry: the user asked, so lift the exit dwell and the known-offline
    /// short-circuit (``OfflineState/retry()``) and wake recovery to read at once. Without the
    /// retry a tap only woke the loop, which then sat out the dwell (``OfflineState/markReachable()``)
    /// before the answer could end the episode. `OfflineBanner` also arms the retry itself; arming
    /// twice only re-stamps it.
    func retryOffline() {
        OfflineState.shared.retry()
        reloadSession()
    }

    /// After an OFFLINE unlock we hold only the refresh token (no access token could be
    /// minted — see repo.refreshAccess). Retry on each foreground; once the network is back
    /// this flips the app from vault reads to live data. No-op when the access token exists.
    func refreshAccessIfMissing() {
        if OfflineState.shared.offline { requestRecovery(); return }
        if case .refreshOnly = repo.tokens.credentialState() { requestRecovery() }
    }

    /// Persist an onboarding step ("done"/"skipped") — synced via PATCH /me (which MERGES,
    /// so it never wipes other steps) — then refresh the live session so it reflects
    /// immediately. Other devices update via the `profile` realtime event.
    func markOnboarding(_ key: String, _ value: String) {
        Task {
            try? await repo.markOnboarding(key: key, value: value)
            reloadSession()
        }
    }

    // --- Biometric app-lock control ---

    /// Twin: Android CANNOT_CHECK_AVAILABILITY; an answered policy refusal keeps the session.
    private static let cannotCheckAvailability = "Couldn't check which pages are available. Try again."

    /// Shown when DossierMD can't be reached and there's no offline snapshot to open instead.
    /// Deliberately a retry, not a sign-out: offline, a signed-out user can't sign back in.
    /// Twin: Android `CANNOT_REACH` in ui/MainViewModel.kt.
    static let cannotReach =
        "Can't reach DossierMD. You may be offline — check your connection and try again."

    /// Shown on the sign-in form when DossierMD ended the session only because it had expired
    /// (`refresh_expired`): this user's snapshot and unsent entries are held for their next sign-in.
    /// TWIN: Android `SESSION_EXPIRED_KEEPS_ENTRIES` in ui/MainViewModel.kt.
    static let sessionExpiredKeepsEntries =
        "For your security, please sign in again. Anything saved on this device is kept and will be sent after you sign in."

    /// The session ended and nothing is kept for the next sign-in. TWIN: Android `SESSION_EXPIRED`
    /// in ui/MainViewModel.kt — same words.
    static let sessionExpired = "Your session expired. Please sign in again."

    /// The sign-in form's copy after a `refresh_expired` sign-out: the keeps-entries promise only
    /// when the repository actually holds data for the next sign-in — a hold that could not record
    /// its marker wiped it (`OfflineVault.hold`). Twin: Android `expiredSessionCopy()` in
    /// ui/MainViewModel.kt (its `expireToLogin` and `sessionRejections` collector), over
    /// `DossierMDRepository.holdsOfflineDataForSignIn`.
    private func expiredSessionCopy() -> String {
        repo.holdsOfflineDataForSignIn() ? Self.sessionExpiredKeepsEntries : Self.sessionExpired
    }

    /// Codes `AppLock.authenticate` reports for a user-initiated dismissal — stay locked
    /// silently (the lock screen offers a password sign-in). Mirrors the Kotlin
    /// ERROR_NEGATIVE_BUTTON / USER_CANCELED / CANCELED triple.
    private static let silentAuthCodes: Set<Int> = [
        AppLock.ERROR_NEGATIVE_BUTTON,
        LAError.userCancel.rawValue,
        LAError.systemCancel.rawValue,
        LAError.appCancel.rawValue,
    ]

    /// Decrypt the sealed refresh token behind a biometric prompt, then restore the
    /// session. Used both at cold start (lock armed) and after an idle re-lock.
    func unlock() {
        if unlocking { return }
        unlocking = true
        let attempt = unlockLifecycle.epoch
        lockError = nil
        Task {
            guard unlockLifecycle.isCurrent(attempt) else { return }
            guard let proof = try? repo.tokens.beginUnlock() else {
                lockError = repo.tokens.credentialFailureMessage()
                unlocking = false
                return
            }
            let blob = proof.payload
            let cipher: AppLock.Cipher
            do {
                cipher = try AppLock.decryptCipher(iv: AppLock.ivOf(blob))
            } catch {
                if AppLock.isKeyInvalidated(error) {
                    // Re-enrolled biometrics permanently voided the key — the sealed token can
                    // never be decrypted again, so a password sign-in is the only way back.
                    lockError = "Your device biometrics changed. Please sign in again."
                } else {
                    // ANY other Keychain error may be transient. Don't burn the session and the
                    // offline vault over one bad read; let the user retry.
                    lockError = "Couldn't access the secure key. Please try again."
                }
                unlocking = false
                return
            }
            AppLock.authenticate(
                cipher: cipher,
                title: "Unlock DossierMD",
                subtitle: "Use Face ID or Touch ID to continue",
                negativeText: "Use password",
                onSuccess: { [weak self] authed in
                    self?.onUnlocked(authedCipher: authed, blob: blob, proof: proof, attempt: attempt)
                },
                onError: { [weak self] code, msg in
                    guard let self, self.unlockLifecycle.isCurrent(attempt) else { return }
                    if !Self.silentAuthCodes.contains(code) {
                        self.lockError = msg
                    }
                    self.unlocking = false
                },
                onFailed: { /* a single bad read; the system prompt retries */ }
            )
        }
    }

    /// Internal, not private, only so UnlockTests can hand over an authed cipher: a test run has
    /// no Face ID to get one from `AppLock.authenticate`.
    func onUnlocked(authedCipher: AppLock.Cipher, blob: String, proof: TokenStore.UnlockProof, attempt: UInt64? = nil) {
        let attempt = attempt ?? unlockLifecycle.epoch
        unlockTask = Task {
            guard unlockLifecycle.isCurrent(attempt) else { return }
            let refresh = (try? AppLock.open(authedCipher, blob)).map { String(decoding: $0, as: UTF8.self) }
            guard let refresh, unlockLifecycle.isCurrent(attempt) else {
                unlocking = false
                return
            }
            do {
                try await repo.tokens.unlockCredentials(refresh, proof: proof, biometricKey: AppLock.releasedKey(authedCipher))
            } catch {
                lockError = "Unlock failed, please try again."
                unlocking = false
                return
            }
            guard unlockLifecycle.isCurrent(attempt) else { return }
            await finishUnlock(attempt: attempt) { [weak self] in self?.lockError = $0 }
        }
    }

    /// The tail BOTH unlock paths share once the sealed refresh token is back in memory — mint an
    /// access token, restore the session, open the app. `setError` writes the caller's own error
    /// channel (``lockError`` for biometric, ``pinError`` for PIN).
    ///
    /// Two rules hold here, and they are the whole point of this function:
    ///  1. **It never waits on the network longer than ``OfflinePolicy/sessionDeadline``.** The
    ///     old path ran five sequential requests with no ceiling, so a hospital network that
    ///     associates but never routes froze the lock screen for minutes.
    ///  2. **Only an explicit server rejection signs anyone out.** ``fallbackToLogin()`` destroys
    ///     the offline vault and the queued offline writes, which is the last thing a user with
    ///     no signal needs — and they couldn't sign back in anyway.
    ///
    /// Twin: Android `MainViewModel.finishUnlock`. Returns the token mint's outcome. Re-sealing the
    /// minted refresh token is the token store's job (`TokenStore.saveValue` for the biometric lock,
    /// `TokenStore.resealPinRefresh` for the PIN lock), whenever the mint lands.
    /// Internal so the regression can invoke a retired tail before it attempts any refresh.
    @discardableResult
    func finishUnlock(attempt: UInt64, _ setError: @escaping (String?) -> Void) async -> DossierMDRepository.RefreshOutcome {
        guard unlockLifecycle.isCurrent(attempt) else { return .offline }
        await awaitReminderTeardown()
        guard unlockLifecycle.isCurrent(attempt) else { return .offline }
        let outcome = await repo.refreshAccess(deadline: deadlines.session)
        guard unlockLifecycle.isCurrent(attempt) else { return outcome }
        if outcome == .expired || outcome == .rejected { return outcome }
        if outcome == .signInRequired { showRefreshSignIn(); return outcome }
        // TWIN: Android finishUnlock. A nullable refresh cannot distinguish absent from unreadable.
        func credentialsUsable() async -> Bool {
            switch repo.tokens.credentialState() {
            case .absent:
                setError(Self.sessionExpired)
                await fallbackToLogin()
                unlocking = false
                return false
            case .unavailable, .locked:
                setError(repo.tokens.credentialFailureMessage())
                unlocking = false
                return false
            default: return true
            }
        }
        guard await credentialsUsable() else { return outcome }
        // A warm re-lock (idle timeout) still holds the session — nothing to fetch.
        let warm = lockedOverShell
        if case .LoggedIn = auth {} else {
            var live: Session?
            // When the token mint already failed for network reasons, skip the session fetch
            // entirely: it would only stall again, and an unauthenticated /me answers 401 —
            // which would read as a rejection and sign the user out.
            var readError: Error?
            if outcome == .ok {
                do {
                    live = try await OfflinePolicy.withDeadline(deadlines.session) {
                        [repo] in try await repo.loadSession()
                    }
                } catch { readError = error }
            }
            guard unlockLifecycle.isCurrent(attempt) else { return outcome }
            if let session = live {
                // The live session just loaded, which is authoritative: clear an offline episode
                // at once rather than leave it to the dwell (OfflineState.markReachable), which is
                // for automatic evidence. Twin: Android `finishUnlock`.
                OfflineState.shared.markOnline()
                await onSessionRestored(session)
            } else {
                guard await credentialsUsable() else { return outcome }
                // TWIN: Android finishUnlock; an answered policy refusal is not an outage.
                if (readError as? ApiError)?.status == 404 {
                    setError(Self.cannotCheckAvailability)
                    unlocking = false
                    return outcome
                }
                if let offline = await repo.loadSessionOffline() {
                    guard unlockLifecycle.isCurrent(attempt) else { return outcome }
                    await onSessionRestored(offline)
                    // Swap to live data as soon as the network answers.
                    reloadSessionWhenReachable()
                } else {
                    setError(Self.cannotReach)
                    unlocking = false
                    return outcome
                }
            }
        }
        guard unlockLifecycle.isCurrent(attempt) else { return outcome }
        if let bg = backgroundedAt, appLockDeadline(bg, timeoutMinutes: lockTimeoutMinutes).isDue(.now()) {
            lockNow()
            return outcome
        }
        // TWIN: Android finishUnlock. A final-read failure leaves the lock's own retry usable;
        // an obsolete unlock must not change a newer attempt's error or busy state.
        if case .LoggedIn(let session) = auth {
            guard await adoptReminderSession(session, onReadFailure: { [weak self] message in
                guard let self, self.unlockLifecycle.isCurrent(attempt) else { return }
                setError(message)
                self.unlocking = false
            }) else { return outcome }
        }
        guard unlockLifecycle.isCurrent(attempt) else { return outcome }
        locked = false
        setError(nil)
        unlocking = false
        refreshPrivacyState()
        // Keys are usable again: a replay that stopped on a 428 for them runs now.
        repo.onVaultUnlocked()
        // The screens that waited behind the lock read again, and show what they had meanwhile.
        if warm { OfflineState.shared.refreshAfterUnlock() }
        // A warm unlock normally needs no /me read, but an accepted leave still needs adoption.
        if leaveSessionFamilyId != nil { refreshAfterLeave() } else { refreshAccessIfMissing() }
        return outcome
    }

    /// After opening from the vault, finish the live restore in the BACKGROUND and swap the
    /// session in when it lands.
    ///
    /// The session deadline is a UI budget, not a verdict on the network: a slow-but-working
    /// connection can miss it, and without this the user would sit on snapshot data (stale role,
    /// flags, onboarding) and a "Not connected" banner until they next foregrounded the app. Runs
    /// on the longer foreground recovery budget. Twin: Android `reloadSessionWhenReachable`.
    private func reloadSessionWhenReachable() {
        requestRecovery()
    }

    private var recoveryIdentity: RecoveryOwner? {
        guard foreground, !locked, !sessionEnding, case .LoggedIn(let session) = auth else { return nil }
        return RecoveryOwner(userId: session.me.id, familyId: session.activeFamilyId)
    }

    private func stopRecovery(preserveSnapshot: Bool = false) {
        recoveryEpoch += 1
        attemptOverdue = false
        // TWIN: Android stopRecovery. Profile receipts retire reads, preserving dataset work;
        // persistDisplayPrefs separately supersedes only the snapshot's ME publication.
        if !preserveSnapshot {
            recoveryPublication?.cancel()
            recoveryPublication = nil
            recoverySnapshotOwner = nil
            recoverySnapshotJob?.cancel()
            recoverySnapshotJob = nil
        }
        recoveryJob?.cancel()
        recoveryDelay?.cancel()
        recoveryJob = nil
        recoveryDelay = nil
        recoveryOwner = nil
    }

    private func reconcileRecovery() {
        if (recoveryOwner != recoveryIdentity && recoveryJob != nil) ||
            (recoverySnapshotOwner != recoveryIdentity && recoveryPublication != nil) { stopRecovery() }
        if recoveryIdentity != nil, OfflineState.shared.offline { requestRecovery() }
    }

    /// TWIN: Android readRecoverySession. Offline unlock may hold only a refresh token:
    /// mint access before /me. Both recovery callers share the refusal/unreachable rules.
    private func readRecoverySession(callDeadline: TimeInterval, current: @MainActor () -> Bool, preferredFamilyId: String? = nil) async throws -> Session? {
        guard current() else { return nil }
        do {
            // TWIN: Android readRecoverySession. Keep the live unlock and its held sealer.
            switch repo.tokens.credentialState() {
            case .present, .refreshOnly: break
            default: return nil
            }
            if repo.tokens.requiresRefreshSignIn() { showRefreshSignIn(); return nil }
            if repo.tokens.accessToken() == nil || repo.tokens.hasPendingRefresh() {
                let outcome = await repo.refreshAccess(deadline: callDeadline)
                try Task.checkCancellation()
                guard current() else { return nil }
                switch outcome {
                case .ok: break
                case .offline: return nil
                case .expired, .rejected: return nil
                case .signInRequired: showRefreshSignIn(); return nil
                }
            }
            try Task.checkCancellation()
            guard current() else { return nil }
            let fresh = try await repo.loadSession(refreshVault: false, applyPreferences: false, callDeadline: callDeadline, preferredFamilyId: preferredFamilyId)
            try Task.checkCancellation()
            return fresh
        } catch let failure as RecoveryFailure { throw failure }
        catch is CancellationError { throw CancellationError() }
        catch {
            // A bare 401 is settled by TokenStore/SessionEnd. A portal's HTML 403
            // is unreachable, while DossierMD's own JSON 403 ends the session.
            if OfflinePolicy.isApiRejection(error), (error as? ApiError)?.status == 403 {
                throw RecoveryFailure.rejected
            }
            try Task.checkCancellation()
            // TWIN: Android readRecoverySession. Recheck failures keep drafts, while
            // a target/membership denial still retires availability.
            if current(), !OfflinePolicy.isApiRejection(error), case .LoggedIn(var session) = auth {
                session.featureFlagsError = true
                publishingAvailabilityOnly = true
                auth = .LoggedIn(session)
                publishingAvailabilityOnly = false
            }
            if current(), (error as? ApiError)?.status == 404, case .LoggedIn(var session) = auth {
                session.featureFlags = [:]
                session.featureFlagsLive = false
                session.flagResolution = .error
                session.featureFlagsError = false
                publishingAvailabilityOnly = true
                defer { publishingAvailabilityOnly = false }
                auth = .LoggedIn(session)
            }
            return nil
        }
    }

    func dismissAcceptedLeave() {
        let accepted = acceptedLeave
        // Read now, not when the answer was lost: the server may still have been working then.
        if accepted?.unconfirmed == true { refreshAfterLeave() }
        acceptedLeave = nil
        accepted?.onDismiss()
    }

    func acceptLeave(_ accepted: AcceptedLeave) {
        guard !sessionEnding, case .LoggedIn(let session) = auth, session.me.id == accepted.userId else { return }
        acceptedLeave = accepted
        // The form is done, also when it was hidden (a lock) while the answer came in.
        leavingFamily = nil
        movingOut = nil
        if !accepted.unconfirmed { refreshAfterLeave() } // Else when the notice is dismissed.
    }

    /// Read/adopt after acceptance, never POST leave again. Receipt dismissal and family-scoped
    /// view teardown do not cancel this app-owned task; only source/destination IDs survive acknowledgement.
    func refreshAfterLeave() {
        guard let familyId = acceptedLeave?.familyId ?? leaveSessionFamilyId,
              !sessionEnding, case .LoggedIn(let session) = auth else { return }
        if let accepted = acceptedLeave, accepted.userId != session.me.id { clearLeaveRecovery(); return }
        if leaveSessionRefreshing, leaveSessionFamilyId == familyId { return }
        leaveSessionFamilyId = familyId // Also records pending adoption when acceptance arrives locked.
        leaveSessionDestinationFamilyId = acceptedLeave?.result.copy_family_id ?? acceptedLeave?.result.new_family_id
            ?? leaveSessionDestinationFamilyId
        if let accepted = acceptedLeave { leaveSessionUnconfirmed = accepted.unconfirmed }
        let unconfirmed = leaveSessionUnconfirmed
        let preferredFamilyId = leaveSessionDestinationFamilyId
        guard !locked else { return }
        leaveSessionJob?.cancel()
        leaveSessionEpoch += 1
        let epoch = leaveSessionEpoch
        let userId = session.me.id
        leaveSessionFamilyId = familyId
        stopRecovery()
        leaveSessionRefreshing = true
        leaveSessionRefreshFailed = false
        leaveSessionJob = Task { [weak self] in
            guard let self else { return }
            @MainActor func current() -> Bool {
                guard !Task.isCancelled, self.leaveSessionEpoch == epoch, self.leaveSessionFamilyId == familyId,
                      !self.locked, !self.sessionEnding, case .LoggedIn(let now) = self.auth else { return false }
                return now.me.id == userId
            }
            var adopted = false
            defer {
                if self.leaveSessionEpoch == epoch {
                    self.leaveSessionRefreshing = false
                    self.leaveSessionJob = nil
                    if adopted {
                        self.leaveSessionFamilyId = nil
                        self.leaveSessionDestinationFamilyId = nil
                        self.reconcileRecovery()
                    }
                }
            }
            do {
                try Task.checkCancellation()
                guard current() else { return }
                if session.activeFamilyId == familyId, !unconfirmed { WidgetRefresh.clear() }
                try Task.checkCancellation()
                for attempt in 0..<3 {
                    if attempt > 0 {
                        let delay = min(OfflinePolicy.recoveryRetryInitial * pow(2, Double(attempt - 1)), OfflinePolicy.recoveryRetryMax)
                        try await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
                    }
                    guard current() else { return }
                    // loadSession performs the vaultFamilyStillMember compare-and-wipe
                    // and durable export-cleanup retry. Never wipe the vault here.
                    var fresh: Session?
                    do {
                        fresh = try await self.readRecoverySession(callDeadline: self.deadlines.leaveRead, current: current, preferredFamilyId: preferredFamilyId)
                    } catch is CancellationError {
                        // Another session read ended this one, as in requestRecovery: read again, so
                        // the refresh never stops without an answer or its Retry.
                    }
                    try Task.checkCancellation()
                    guard current() else { return }
                    if let fresh, fresh.me.id == userId {
                        // A lost answer: the family may still be theirs, so only now is this known.
                        if unconfirmed, session.activeFamilyId == familyId, !fresh.me.units.contains(where: { $0.id == familyId }) {
                            WidgetRefresh.clear()
                        }
                        self.repo.applySessionPrefs(fresh.me) // iOS preference application is synchronous.
                        try Task.checkCancellation()
                        guard current() else { return }
                        guard await self.adoptReminderSession(fresh) else { return }
                        guard !self.sessionEnding, case .LoggedIn(let adoptedSession) = self.auth,
                              adoptedSession.me.id == fresh.me.id, adoptedSession.activeFamilyId == fresh.activeFamilyId else { return }
                        self.repo.refreshVaultSoon(fresh)
                        _ = OfflineState.shared.markReachable()
                        adopted = true
                        return
                    }
                }
                self.leaveSessionRefreshFailed = true
            } catch is CancellationError { return }
            catch RecoveryFailure.expired {
                if current() { await self.expireToLogin() }
            } catch RecoveryFailure.rejected {
                if current() { await self.fallbackToLogin() }
            } catch {
                if current() { self.leaveSessionRefreshFailed = true }
            }
        }
    }

    private func clearLeaveRecovery() {
        clearSecurityWrites()
        leaveSessionEpoch += 1
        leaveSessionJob?.cancel()
        leaveSessionJob = nil
        leaveSessionFamilyId = nil
        leaveSessionDestinationFamilyId = nil
        leaveSessionRefreshing = false
        leaveSessionRefreshFailed = false
        leavingFamily = nil
        movingOut = nil
        acceptedLeave = nil
    }

    /// Lock pauses adoption, retaining ONLY its pending flag/family ID and the locked receipt.
    /// The shared unlock tail resumes it; epoch fencing prevents an old task clearing a new one.
    private func pauseLeaveRecovery() {
        guard leaveSessionFamilyId != nil else { return }
        leaveSessionEpoch += 1
        leaveSessionJob?.cancel()
        leaveSessionJob = nil
        leaveSessionRefreshing = false
        leaveSessionRefreshFailed = true
    }

    /// Retry, foreground, network return and the timer share ONE authenticated live attempt — until
    /// it is ``attemptOverdue``: then the next of them starts a fresh attempt in its place. Each
    /// round trip gives up at its own ``Deadlines/recovery``, but several of them end to end can
    /// still hold an attempt for well over a minute, and a wake cannot reach a loop that is still
    /// inside one, so a link that came back stayed "offline" behind it. Twin: Android
    /// `requestRecovery`.
    private func requestRecovery() {
        guard let owner = recoveryIdentity else { return }
        if leaveSessionFamilyId != nil { refreshAfterLeave(); return }
        if recoveryJob != nil, recoveryOwner == owner, !attemptOverdue {
            recoveryRequested = true
            recoveryDelay?.cancel()
            return
        }
        stopRecovery()
        let epoch = recoveryEpoch
        recoveryOwner = owner
        recoveryRequested = false
        recoveryJob = Task { [weak self] in
            guard let self else { return }
            var retryDelay = OfflinePolicy.recoveryRetryInitial
            // `@MainActor` on both: a local function does not inherit the Task's main-actor
            // isolation, and without it `current()` did not compile (Swift 5.10 and 6.1: "main
            // actor-isolated property 'recoveryEpoch' can not be referenced from a nonisolated
            // autoclosure").
            @MainActor func current() -> Bool {
                !Task.isCancelled && self.recoveryEpoch == epoch && self.recoveryIdentity == owner
            }
            // Sleep, cut short by a wake (requestRecovery cancels `recoveryDelay`) or by stopRecovery.
            @MainActor func pause(_ seconds: TimeInterval) async {
                let delay = Task<Void, Never> {
                    try? await Task.sleep(nanoseconds: UInt64(max(seconds, 0) * 1_000_000_000))
                }
                self.recoveryDelay = delay
                await withTaskCancellationHandler {
                    await delay.value
                } onCancel: {
                    delay.cancel()
                }
                self.recoveryDelay = nil
            }
            defer {
                if self.recoveryEpoch == epoch {
                    self.recoveryJob = nil
                    self.recoveryDelay = nil
                    self.recoveryOwner = nil
                }
            }
            while current() {
                // A budget per ROUND TRIP, not per attempt. One recovery deadline used to
                // cover the token mint AND loadSession's sequential reads, with the mint's own bound
                // nested inside it where it could never fire first — so on a link where every call
                // takes 5–10 s, each call answered while recovery, arithmetically, never could. A
                // read that runs out throws `URLError(.timedOut)`, so it fails the attempt like a
                // dropped one.
                let budget = self.deadlines.recovery
                // Past one round trip's budget, a tap or a network return replaces this attempt.
                let overdue = Task { [weak self] in
                    do { try await Task.sleep(nanoseconds: UInt64(budget * 1_000_000_000)) } catch { return }
                    if let self, self.recoveryEpoch == epoch { self.attemptOverdue = true }
                }
                var fresh: Session?
                var signOut = false
                var superseded = false
                self.reloadAsked = false
                do {
                    fresh = try await self.readRecoverySession(callDeadline: budget, current: current, preferredFamilyId: owner.familyId)
                } catch RecoveryFailure.rejected {
                    signOut = true
                } catch RecoveryFailure.expired {
                    // Signed out, but this user's entries are held for their next sign-in.
                    overdue.cancel()
                    Task { if current() { await self.expireToLogin() } }
                    return
                } catch is CancellationError {
                    // Another session read ended this one. Unless this attempt was retired too,
                    // the app still has no answer, so read again after the usual delay.
                    superseded = true
                } catch {
                    // A bare 401 may be ApiService's original access failure after an unreachable
                    // refresh. A direct 403 has no such retry ambiguity — but only when DossierMD
                    // sent it: a captive portal answers 403 with its own HTML sign-in page, and
                    // acting on that wiped the vault and the unsent queue over a hotel network
                    // (OfflinePolicy.isApiRejection). Twin: Android `requestRecovery`.
                    signOut = OfflinePolicy.isApiRejection(error) && (error as? ApiError)?.status == 403
                }
                overdue.cancel()
                // Never let an old request sign out a different owner.
                if signOut {
                    Task { if current() { await self.fallbackToLogin() } }
                    return
                }
                guard current() else { return }
                self.attemptOverdue = false
                if let fresh, fresh.me.id == owner.userId, fresh.activeFamilyId == owner.familyId {
                    // An automatic answer may not end an episode younger than the dwell — the
                    // flap (OfflineState.markReachable). Wait it out, then read again, so the exit
                    // rests on an answer from after the dwell. A wake re-checks the dwell rather than
                    // re-reading, so a burst of network hints costs nothing, while a wake that follows
                    // the user's own OfflineState.retry() finds the dwell lifted and reads at once.
                    if OfflineState.shared.dwellRemaining() > 0 {
                        let shown = self.authRevision
                        while current(), OfflineState.shared.dwellRemaining() > 0 {
                            await pause(OfflineState.shared.dwellRemaining())
                        }
                        self.recoveryRequested = false
                        // Something else ended the episode: no later answer is needed for the exit,
                        // and a failed one would leave the saved session up. Use this answer, unless
                        // the session changed or a newer read was asked for meanwhile.
                        if self.reloadAsked || OfflineState.shared.offline || !current() || self.authRevision != shown { continue }
                    }
                    // TWIN: Android requestRecovery. Adoption can await reminder teardown;
                    // publish the session/format before the online signal wakes its consumers.
                    guard await self.adoptReminderSession(fresh) else { return }
                    guard current() else { return }
                    guard OfflineState.shared.markReachable() else { continue }
                    if self.startBackgroundWork { OfflineReplay.schedule() }
                    // Without the family's key every read of the saved copy would be refused.
                    if fresh.selfLocked { return }
                    let publication = VaultRefreshGuard()
                    self.recoveryPublication = publication
                    self.recoverySnapshotOwner = owner
                    self.recoverySnapshotJob = Task { [repo] in
                        await repo.refreshVaultNow(fresh, publication: publication)
                    }
                    return
                }
                guard superseded || OfflineState.shared.offline else { return }
                if !self.recoveryRequested { await pause(retryDelay) }
                self.recoveryRequested = false
                retryDelay = min(retryDelay * 2, OfflinePolicy.recoveryRetryMax)
            }
        }
    }

    // TWIN: Android credentialsForLockSetup. Both setup paths distinguish unreadable from absent,
    // including a read failure after the biometric prompt or while collecting the seal payload.
    private func credentialsForLockSetup(_ onError: (String) -> Void) -> (TokenStore.RefreshOwner, String)? {
        let state = repo.tokens.credentialState()
        let owner: TokenStore.RefreshOwner
        switch state {
        case .present(let value), .refreshOnly(let value): owner = value
        default:
            onError(state == .absent ? "No active session to protect." : repo.tokens.credentialFailureMessage())
            return nil
        }
        guard let plaintext = repo.tokens.credentialsToSeal(owner) else {
            onError(repo.tokens.credentialState() == .absent ? "No active session to protect." : repo.tokens.credentialFailureMessage())
            return nil
        }
        return (owner, plaintext)
    }

    /// Turn on biometric unlock: seal the current refresh token behind the Keychain
    /// biometry-bound key.
    func enableBiometric() {
        lockError = nil
        guard AppLock.capability() == .AVAILABLE else {
            lockError = "Set up Face ID or Touch ID in your device settings first."
            return
        }
        switch repo.tokens.credentialState() {
        case .present, .refreshOnly: break
        case .absent:
            lockError = "No active session to protect."
            return
        default:
            lockError = repo.tokens.credentialFailureMessage()
            return
        }
        let cipher = AppLock.encryptCipher()
        AppLock.authenticate(
            cipher: cipher,
            title: "Enable biometric unlock",
            subtitle: "Confirm it's you to protect your session",
            negativeText: "Cancel",
            onSuccess: { [weak self] authed in
                guard let self else { return }
                // Read the FRESHEST tokens here, just before sealing — a background
                // refresh while the prompt was open may have rotated them on disk.
                guard let (owner, r) = self.credentialsForLockSetup({ self.lockError = $0 }) else { return }
                guard let blob = try? AppLock.seal(authed, Data(r.utf8)) else {
                    self.lockError = "Couldn't secure your session."
                    return
                }
                do {
                    try self.repo.tokens.enableBiometric(blob, lockKey: AppLock.releasedKey(authed),
                                                        expectedOwner: owner, expectedPlaintext: r)
                    VaultCustody.deleteHardwareBackgroundWrap()
                } catch {
                    self.lockError = "Couldn't secure your session."
                    return
                }
                self.biometricEnabled = true
                self.pinLockEnabled = false // mutually exclusive; enableBiometric cleared it
                self.reconcileLockPolicy()
                self.biometricCapability = .AVAILABLE
            },
            onError: { [weak self] code, msg in
                guard let self else { return }
                if !Self.silentAuthCodes.contains(code) {
                    self.lockError = msg
                }
            },
            onFailed: {}
        )
    }

    func disableBiometric() {
        lockError = nil
        let ok = (try? repo.tokens.disableBiometric()) ?? false
        if ok {
            biometricEnabled = false
            reconcileLockPolicy()
        } else {
            // No live tokens to restore (would strand the account) — keep the lock on.
            lockError = "Couldn't turn off app lock right now. Try again after unlocking."
        }
    }

    // --- PIN app-lock (with duress) control ---

    /// Turn on the PIN lock. `duressPin` (optional) opens a logged-out decoy; when nil a
    /// filler blob is stored so the on-disk artifacts don't reveal whether duress is armed.
    func enablePinLock(_ realPin: String, _ duressPin: String?) {
        pinError = nil
        Task {
            if realPin.count < PIN_MIN_DIGITS {
                pinError = "Choose a PIN of at least \(PIN_MIN_DIGITS) digits."
                return
            }
            if let duressPin, !duressPin.isEmpty, duressPin == realPin {
                pinError = "The duress PIN must be different from your real PIN."
                return
            }
            guard let (owner, r) = credentialsForLockSetup({ self.pinError = $0 }) else { return }
            // PBKDF2 (210k iterations) is CPU-heavy — keep it off the main thread.
            let realSealed = await Task.detached(priority: .userInitiated) {
                try? PinLock.seal(realPin, Data(r.utf8))
            }.value
            guard let realSealed else {
                pinError = "Couldn't secure your session."
                return
            }
            let duressSealed = await Task.detached(priority: .userInitiated) {
                if let duressPin, !duressPin.isEmpty {
                    return PinLock.sealDuress(duressPin)
                }
                return PinLock.sealFillerDuress()
            }.value
            do {
                try repo.tokens.enablePinLock(realSealed, duressSealed, realPin: realPin,
                                              expectedOwner: owner, expectedPlaintext: r)
                VaultCustody.deleteHardwareBackgroundWrap()
            } catch {
                pinError = "Couldn't secure your session."
                return
            }
            PinAttemptStore().reset() // a new PIN starts with free attempts
            pinLockEnabled = true
            biometricEnabled = false // mutually exclusive (enablePinLock cleared the biometric seal)
            reconcileLockPolicy()
        }
    }

    func disablePinLock() {
        pinError = nil
        let ok = (try? repo.tokens.disablePinLock()) ?? false
        if ok {
            pinLockEnabled = false
            reconcileLockPolicy()
        } else {
            pinError = "Couldn't turn off the PIN lock right now. Try again after unlocking."
        }
    }

    /// Verify a typed PIN and either restore the real session, open the empty decoy (duress),
    /// or report a wrong PIN. Classification is trial decryption in PinLock — no stored PIN hash.
    func unlockWithPin(_ pin: String) {
        if unlocking { return }
        unlocking = true
        let attempt = unlockLifecycle.epoch
        pinError = nil
        unlockTask = Task {
            guard unlockLifecycle.isCurrent(attempt) else { return }
            guard let proof = try? repo.tokens.beginUnlock(), let duressBlob = proof.duressSeal else {
                pinError = repo.tokens.credentialFailureMessage()
                unlocking = false
                return
            }
            let realBlob = proof.payload
            // TWIN: Android unlockWithPin — the wrong-PIN wait (Data/PinAttempts.swift).
            let attempts = PinAttemptStore()
            let waiting = attempts.waitSeconds(nowMs: pinNowMs())
            if waiting > 0 {
                pinError = pinWaitMessage(waiting)
                unlocking = false
                return
            }
            // PBKDF2 trial-decryption is CPU-heavy — off the main thread so the lock
            // screen doesn't freeze.
            let (result, payload) = await Task.detached(priority: .userInitiated) {
                PinLock.classify(pin, realBlob, duressBlob)
            }.value
            guard unlockLifecycle.isCurrent(attempt) else { return }
            if result != .WRONG { attempts.reset() }
            switch result {
            case .WRONG:
                let wait = attempts.recordFailure(nowMs: pinNowMs())
                pinError = wait > 0 ? pinWaitMessage(wait) : "Incorrect PIN."
                unlocking = false
            case .DURESS:
                clearLeaveRecovery()
                sessionEnding = true
                stopRecovery()
                // As at a sign-out, or they would run on under whoever signs in next. A real unlock
                // schedules them again.
                Reminders.cancelHealthSync()
                Reminders.cancelCgmSync()
                // Empty state: show the logged-out app. The real refresh stays sealed on
                // disk, so the real PIN still recovers the account (relaunch → PIN screen).
                // Nothing signals a decoy — indistinguishable by design.
                beginReminderTeardown()
                repo.tokens.clearMemory(sessionEnding: true)
                VaultCustody.lockInMemory()
                // The decoy must hold NO offline snapshot of the real account — destroy the
                // vault, the write queue and the Keychain key (it
                // re-syncs after a real unlock).
                repo.wipeOfflineVault()
                LocalPHI.clearAll()
                // …and the widget snapshot, or the home screen and the lock screen would keep
                // showing the real account's readings behind the decoy. Twin: Android
                // `clearWidgets` on duress.
                WidgetRefresh.clear()
                // Disarm background glucose too: it caches the resolved Session (which holds the
                // real account's name and email) in memory, and would keep waking the app for the
                // account the decoy is meant to hide.
                GlucoseObserver.stop()
                let epoch = reminderLifecycleEpoch
                await awaitReminderTeardown()
                guard epoch == reminderLifecycleEpoch else { return }
                // Where a notification, the add button or a connector left off belongs to the real
                // account: the decoy must not open it.
                PendingNav.shared.route = nil
                PendingAdd.shared.target = nil
                PendingDose.shared.target = nil
                PendingOAuth.shared.clear()
                auth = .LoggedOut
                locked = false
                pinError = nil
                unlocking = false
            case .REAL:
                guard let plaintext = payload.map({ String(decoding: $0, as: UTF8.self) }) else {
                    pinError = "Unlock failed, please try again."
                    unlocking = false
                    return
                }
                do {
                    // TWIN: Android REAL branch. Hold the verified PIN before the first refresh.
                    try await repo.tokens.unlockCredentials(plaintext, proof: proof, pin: pin)
                } catch {
                    pinError = "Unlock failed, please try again."
                    unlocking = false
                    return
                }
                guard unlockLifecycle.isCurrent(attempt) else { return }
                await finishUnlock(attempt: attempt) { [weak self] in self?.pinError = $0 }
            }
        }
    }

    func setLockTimeout(_ minutes: Int) {
        lockTimeoutMinutes = minutes
        repo.tokens.setLockTimeoutMinutes(minutes)
        reconcileLockPolicy()
    }

    private func reconcileLockPolicy() {
        if appLockEnabled, let bg = backgroundedAt,
           appLockDeadline(bg, timeoutMinutes: lockTimeoutMinutes).isDue(.now()) { lockNow() }
        else { refreshPrivacyState() }
    }

    private func refreshPrivacyState() {
        if appLockEnabled && !remindersLockArmed { Reminders.neutralizeExistingReminders() }
        remindersLockArmed = appLockEnabled
        let deadline = appLockEnabled ? backgroundedAt.map { appLockDeadline($0, timeoutMinutes: lockTimeoutMinutes) } : nil
        let usable = !locked && !sessionEnding && repo.hasSession()
        let lease = foreground && appLockEnabled && usable
            ? appLockDeadline(.now(), timeoutMinutes: lockTimeoutMinutes) : nil
        WidgetRefresh.setLockState(lockArmed: appLockEnabled, hasSession: usable,
                                   lockDeadline: deadline, foregroundLease: lease)
    }

    // --- Data & background settings (see Data/BackgroundPolicy.swift) ---

    /// "Sync only on Wi-Fi". Read at each background/automatic sync, so nothing to re-apply.
    func setBgWifiOnly(_ on: Bool) {
        bgWifiOnly = on
        repo.tokens.setBgWifiOnly(on)
    }

    /// The background HealthKit sync's own switch. Re-applies the BGTask straight away (the twin of
    /// Android's `applyBackgroundSettings`): turning it off must stop the already-submitted request,
    /// not wait for the next launch. CGM scheduling is deliberately untouched here — it stays keyed
    /// on `cgmConnected`, and glucose is exempt from these settings (tiny medical payloads).
    func setBgJobHealth(_ on: Bool) {
        bgJobHealth = on
        repo.tokens.setBgJobHealth(on)
        if on { Reminders.scheduleHealthSync() } else { Reminders.cancelHealthSync() }
    }

    /// Drop the in-memory session and show the lock screen (used by the idle timeout).
    private func lockNow() {
        guard repo.tokens.lockMode else { return }
        unlockLifecycle.lock()
        pauseLeaveRecovery()
        stopRecovery()
        beginReminderTeardown(locking: true)
        repo.tokens.clearMemory()
        if restoreRetrying { restoreTask?.cancel() }
        unlocking = false // start each lock from a clean state so the prompt/button work
        pinError = nil
        // An open reset link stands in front of everything, so no screens are up to come back to.
        if !locked, PendingReset.shared.link == nil, case .LoggedIn = auth { lockedOverShell = true }
        locked = true
        // Condition-named launcher shortcuts go with the lock; back only after the unlock.
        HubLauncherShortcuts.removeLabels()
        refreshPrivacyState()
    }

    func onAppBackgrounded() {
        foreground = false
        stopRecovery()
        // With a lock armed the Home Screen quick actions must not keep condition names while the
        // app is away: they are readable without passing the lock.
        if appLockEnabled { HubLauncherShortcuts.removeLabels() }
        backgroundedAt = .now()
        reconcileLockPolicy()
    }

    func onAppForegrounded() {
        if appLockEnabled, let bg = backgroundedAt,
           appLockDeadline(bg, timeoutMinutes: lockTimeoutMinutes).isDue(.now()) { lockNow() }
        backgroundedAt = nil
        foreground = true
        // Decide the lock FIRST; stale refreshes cannot replace this published policy.
        refreshPrivacyState()
        refreshGlanceSurfaces()
        refreshAccessIfMissing()
    }

    /// Patch the widgets and watch complications with the latest readings.
    ///
    /// Called on the realtime `measurements` event and on foreground. Two API calls rather than
    /// the seven a full snapshot rebuild makes, so it is cheap enough to run at CGM cadence.
    func refreshGlanceSurfaces() {
        guard case .LoggedIn(let session) = auth else { return }
        // The widget also checks its published lock state and background deadline at render time.
        if locked { return }
        refreshPrivacyState()
        Task { await WidgetRefresh.refreshMeasurements(repo: repo, session: session) }
    }

    /// From the lock screen's "Use password" — drop the armed lock and show login.
    func signInWithPassword() { leaveToLogin { [repo] in repo.clearLocalSession() } }

    /// "Sign out" on the screen for a server that can't be reached. Entries this sign-in took back
    /// from a hold were never opened, so they are held again for the same person. The rest is
    /// deleted, as at any sign-out. Twin: Android `signOutUnreachable`.
    func signOutUnreachable() { leaveToLogin { [repo] in repo.abandonSignIn() } }

    private func leaveToLogin(_ clear: @escaping () -> Void) {
        clearLeaveRecovery()
        sessionEnding = true
        stopRecovery()
        beginReminderTeardown()
        // A retry can hold the next sign-in up for its whole budget. It ends before `clear` reads what
        // the device holds: its /me may be claiming held entries.
        let retry = restoreRetrying ? restoreTask : nil
        retry?.cancel()
        let epoch = reminderLifecycleEpoch
        Task {
            await retry?.value
            // What the retry still set off on its way out may not undo the Sign out.
            guard epoch == reminderLifecycleEpoch || (retry != nil && sessionEnding) else { return }
            await fallbackToLogin(clear)
        }
    }

    private func fallbackToLogin(_ clear: (() -> Void)? = nil) async {
        clearLeaveRecovery()
        sessionEnding = true
        stopRecovery()
        beginReminderTeardown()
        if let clear { clear() } else { repo.clearLocalSession() }
        await finishLoggedOutState()
    }

    /// DossierMD refused the refresh token as `refresh_expired` at an unlock or in the recovery loop:
    /// sign out, holding this user's snapshot and unsent entries for their next sign-in, and say so
    /// on the sign-in form. Twin: Android `expireToLogin`.
    private func expireToLogin() async {
        clearLeaveRecovery()
        sessionEnding = true
        stopRecovery()
        beginReminderTeardown()
        repo.endExpiredSession()
        if await finishLoggedOutState() { loginError = expiredSessionCopy() }
    }

    @discardableResult
    private func finishLoggedOutState(currentRejection: Bool = false, expectedEndedGeneration: Int? = nil) async -> Bool {
        if let expectedEndedGeneration, repo.tokens.displayGeneration() != expectedEndedGeneration { return false }
        let epoch = reminderLifecycleEpoch
        await awaitReminderTeardown()
        guard epoch == reminderLifecycleEpoch,
              repo.tokens.accessToken() == nil, repo.tokens.refreshToken() == nil,
              !currentRejection || repo.tokens.isCurrentRejection(),
              expectedEndedGeneration == nil || repo.tokens.displayGeneration() == expectedEndedGeneration else { return false }
        refreshSignInRequired = false
        unlockLifecycle.lock()
        clearLeaveRecovery()
        sessionEnding = true
        stopRecovery()
        Reminders.cancelHealthSync()
        Reminders.cancelCgmSync()
        GlucoseObserver.stop()
        if expectedEndedGeneration == nil { WidgetRefresh.clear() }
        // TokenStore retirement already cleared the shade, including headless rejection.
        biometricEnabled = false
        pinLockEnabled = false
        auth = .LoggedOut
        locked = false
        unlocking = false
        sessionEnding = false
        return true
    }

    /// The lock switches and the auto-lock time show what the store holds: a fresh sign-in saves its
    /// tokens with no app lock, and a sign-out clears the time. TWIN: Android `showSavedLock`.
    private func showSavedLock() {
        biometricEnabled = repo.tokens.biometricMode
        pinLockEnabled = repo.tokens.pinMode
        lockTimeoutMinutes = repo.tokens.lockTimeoutMinutes()
    }

    private func onLoggedIn(_ session: Session) async {
        showSavedLock()
        authRetries.clearAll()
        clearLeaveRecovery()
        stopRecovery()
        sessionEnding = false
        guard await adoptReminderSession(session) else { return }
        guard case .LoggedIn(let adopted) = auth, adopted.me.id == session.me.id,
              adopted.activeFamilyId == session.activeFamilyId, !sessionEnding,
              repo.tokens.reminderPublication.capture() != nil else { return }
        if startBackgroundWork {
            Reminders.pollNow()
            Reminders.scheduleHealthSync()
            // Re-arm glucose background delivery: [logout] stops it, so a sign-out → sign-in within
            // one process would otherwise leave it off until the next cold start. Idempotent.
            GlucoseObserver.start()
            await scheduleCgmIfConnected()
        }
        twofaChallenge = nil
        passkeyChallenge = nil
        // After a fresh sign-in, offer biometric unlock once (if supported + not already
        // on, and not while the PIN lock is armed — the two are mutually exclusive).
        if biometricCapability == .AVAILABLE,
           !biometricEnabled,
           !pinLockEnabled,
           !repo.tokens.biometricPromptShown() {
            offerBiometricSetup = true
        }
    }

    /// The sign-in round in flight (the password POST or the 2FA step), so the sign-in screen's
    /// Cancel can stop it; [signInGeneration] tells a round whether it still owns the form.
    private var signInTask: Task<Void, Never>?
    private var signInGeneration = 0
    /// The clear-up after a round ``cancelSignIn()`` abandoned. The next round waits for it.
    private var signInCleanup: Task<Void, Never>?

    func login(_ email: String, _ password: String, proof: SigninAttemptProof? = nil, secretKey: String? = nil) {
        if loggingIn || (proof == nil && !authRetries.canRetry("signin")) { return }
        startSignIn { [weak self] heldBefore in
            guard let self else { return }
            // Before anything is sent: without a verified pin the vault could never be unlocked.
            guard await self.serverKeysVerified(retry: { [weak self] in
                self?.login(email, password, proof: proof, secretKey: secretKey)
            }) else { return }
            let outcome: LoginOutcome?
            do {
                outcome = try await Self.withUnwoundDeadline(self.deadlines.signIn) { [repo = self.repo] in
                    try await repo.login(email: email, password: password, proof: proof, secretKey: secretKey)
                }
            } catch is CancellationError {
                return
            } catch let failure as DossierMDRepository.VaultUnlockError {
                self.vaultUnlockFailed(failure)
                return
            } catch {
                self.authRetries.record("signin", error)
                // The OPAQUE check of the server's answer fails on this device for a wrong password
                // (or Secret Key): that is the same refusal as DossierMD's own 401.
                let refused = ((error as? ApiError)?.status == 401 || error is TnoCryptoError)
                    ? INVALID_SIGNIN : friendlyError(error)
                await self.signInFailed(heldBefore, error, refused: refused)
                return
            }
            guard !Task.isCancelled else { return }
            switch outcome {
            case .ok(let session)?: await self.onLoggedIn(session)
            case .totp(let challenge)?:
                self.authRetries.clear("signin")
                self.authRetries.clear("factor")
                // The server-signed owner challenge carries the protected continuation;
                // never resend the already-consumed primary grant as factor authority.
                self.twofaChallenge = challenge
            case .passkey(let challenge)?:
                self.authRetries.clear("signin")
                self.authRetries.clear("factor")
                // Sign-in-link continuation carries `owner_attempt` inside this same signed
                // challenge. The step starts the ceremony itself.
                self.passkeyChallenge = challenge
            case nil: await self.signInTimedOut(heldBefore)
            }
        }
    }

    func confirmPendingServerKeyPin() {
        guard let pending = pendingServerKeyConfirmation else { return }
        do {
            try VaultCustody.confirmServerKeyPin(
                origin: pending.origin,
                issuerPublicKey: pending.issuerPublicKey,
                recoverySha256Hex: pending.recoverySha256Hex
            )
            pendingServerKeyConfirmation = nil
            pending.onConfirm()
        } catch {
            pendingServerKeyConfirmation = nil
            loginError = error.localizedDescription
        }
    }

    func cancelPendingServerKeyPin() {
        pendingServerKeyConfirmation = nil
    }

    /// The server's signing ("issuer") key and recovery key must match a pin shipped with the app
    /// or one the person confirmed, BEFORE a sign-in round sends anything. True only when
    /// they do. An unpinned server asks for first-use confirmation (the alert in App/AppRoot.swift)
    /// and `retry` runs the round again once it is given. A mismatch against an existing pin is a
    /// hard refusal with no way round it, and a check that fails or does not answer refuses too.
    /// Without a verified pin `VaultCustody` caches no epoch and seals no grant, so a sign-in that
    /// skipped this left every family request locked.
    /// TWIN: Android ui/MainViewModel.kt (the same check on login, sign-up and the second factor).
    private func serverKeysVerified(retry: @escaping () -> Void) async -> Bool {
        let status: VaultCustody.ServerPinStatus?
        do {
            status = try await Self.withUnwoundDeadline(deadlines.signIn) { [repo] in
                try await repo.checkServerKeyPin()
            }
        } catch is CancellationError {
            return false
        } catch {
            guard !Task.isCancelled else { return false }
            loginError = authErrorMessage(error)
                ?? (error is ServerNeedsNewerAppError ? SERVER_NEEDS_NEWER_APP
                    : error is VaultCustody.DeviceClockWrongError ? DEVICE_CLOCK_WRONG
                    : OfflinePolicy.isUnreachable(error) ? Self.cannotReach : Self.serverKeysUnverified)
            return false
        }
        guard !Task.isCancelled else { return false }
        guard let status else {
            loginError = Self.cannotReach
            return false
        }
        switch status {
        case .verified:
            return true
        case .mismatch(let message):
            loginError = message
            return false
        case .needsConfirmation(let origin, let fingerprint, let issuerPublicKey, let recoverySha256Hex, let reason):
            pendingServerKeyConfirmation = PendingServerKeyConfirmation(
                origin: origin,
                fingerprint: fingerprint,
                issuerPublicKey: issuerPublicKey,
                recoverySha256Hex: recoverySha256Hex,
                reason: reason,
                onConfirm: retry
            )
            return false
        }
    }

    /// What the person checks the shown fingerprint against before trusting a server's keys.
    /// TWIN: web providers/AuthProvider.tsx `SERVER_KEY_COMPARE_COPY` (same words).
    static let serverKeyCompareCopy =
        "Ask the person who runs the server for its security key fingerprint. If you run it yourself, " +
        "its server-fingerprint command prints it. It must match the one below exactly. " +
        "If it doesn't, or you can't check it, choose Cancel."

    /// The server-key prompt's message (App/AppRoot.swift, Screens/RecoveryEscrowScreen.swift):
    /// web's dialog description for the prompt's reason (Decision D — `ServerKeyPromptCopy`,
    /// pinned to tests/fixtures/outward_sharing_v1.json), then what to compare against, then the
    /// fingerprint itself.
    static func serverKeyPromptMessage(origin: String, fingerprint: String,
                                       reason: ServerKeyPromptReason = .firstUse) -> String {
        ServerKeyPromptCopy.body(reason, origin: origin) + "\n\n" +
            serverKeyCompareCopy + "\n\n" + fingerprint
    }

    /// The pin check itself failed (a malformed answer): nothing is sent to that server.
    static let serverKeysUnverified = "Couldn't check that this is the right DossierMD server. Try again."

    /// DossierMD accepted the sign-in but this device could not unlock the account's keys.
    static let vaultUnlockFailedCopy = "Couldn't unlock your encryption keys on this device. Sign in again."

    /// The sign-in answered but the vault stayed locked (`DossierMDRepository.VaultUnlockError`).
    /// The session it saved is given up already (`DossierMDRepository.unlockVault`), and the form says
    /// why. Never silent, and nothing about the keys is logged or shown.
    private func vaultUnlockFailed(_ failure: DossierMDRepository.VaultUnlockError) {
        guard !Task.isCancelled else { return }
        VaultCustody.clearPendingTwofaMuk()
        twofaChallenge = nil
        passkeyChallenge = nil
        loginError = OfflinePolicy.isUnreachable(failure.underlying) ? Self.cannotReach : Self.vaultUnlockFailedCopy
    }

    /// Whether the signed-out screen shows the sign-up form (Screens/SignUpScreen.swift).
    /// TWIN: Android ui/MainViewModel.kt `signupOpen` / `openSignup` / `signedUp`.
    @Published var signupOpen = false

    func openSignup() {
        if loggingIn { return }
        loginError = nil
        signupOpen = true
    }

    /// A sign-up's second half saves a session, so it and a sign-in round run one at a time.
    /// TWIN: Android ui/MainViewModel.kt `finishSignup`.
    private var signupFinishing = false

    func finishSignup(_ step: DossierMDRepository.PendingSignup, emailCode: String?) async throws -> DossierMDRepository.OpaqueRegisterOutcome {
        if signupFinishing || loggingIn { throw CancellationError() }
        signupFinishing = true
        defer { signupFinishing = false }
        // As in ``startSignIn(_:)``: neither an abandoned round's clear nor a cold start may still be
        // deciding what the device holds.
        await signInCleanup?.value
        await restoreTask?.value
        unlockTask?.cancel()
        await unlockTask?.value
        return try await repo.finishSignup(step, emailCode: emailCode)
    }

    /// The same server-key check sign-in runs, before a sign-up sends anything. On a first-use
    /// prompt `retry` runs once the person confirms; a failure leaves its copy in `loginError`.
    func signUpKeysVerified(retry: @escaping () -> Void) async -> Bool {
        loginError = nil
        return await serverKeysVerified(retry: retry)
    }

    /// A sign-up finished and its recovery phrase was shown: sign in as the sign-in form does. When
    /// the session could not be read just after the sign-up, it is read again as a cold start does.
    func signedUp(_ outcome: DossierMDRepository.OpaqueRegisterOutcome) {
        signupOpen = false
        if outcome.signInRequired {
            loginError = outcome.keyProblem ?? SIGNUP_SIGN_IN_AFTER
        } else if let session = outcome.session {
            Task { await onLoggedIn(session) }
        } else {
            restoreError = nil
            restoreTask = Task { await restore() }
        }
    }

    /// The passkey check after a correct password. The two POSTs are bounded one by one; the
    /// ceremony between them is not, because it waits on a person at the system sheet. The adapter
    /// only produces an assertion: the session comes from `/auth/passkey-factor/complete`, on the
    /// same path as ``verifyTwofa(_:)``. TWIN: Android ui/MainViewModel.kt `completePasskeyFactor`.
    func completePasskeyFactor(_ passkeys: StepUpPasskeys) {
        guard let challenge = passkeyChallenge else { return }
        if loggingIn || !authRetries.canRetry("factor") { return }
        startSignIn { [weak self] heldBefore in
            guard let self else { return }
            guard await self.serverKeysVerified(retry: { [weak self] in
                self?.completePasskeyFactor(passkeys)
            }) else { return }
            let session: Session?
            do {
                let begin = try await Self.withUnwoundDeadline(self.deadlines.signIn) { [repo = self.repo] in
                    try await repo.passkeyFactorBegin(challenge: challenge)
                }
                guard let begin else { await self.signInTimedOut(heldBefore); return }
                let options = try JSONSerialization.jsonObject(with: JSONEncoder().encode(begin.options)) as? [String: Any] ?? [:]
                guard let assertion = try await passkeys.assertion(options) else {
                    if !Task.isCancelled { self.loginError = PASSKEY_FACTOR_CANCELLED }
                    return
                }
                let credential = try JSONDecoder().decode([String: JSONValue].self, from: JSONSerialization.data(withJSONObject: assertion))
                session = try await Self.withUnwoundDeadline(self.deadlines.signIn) { [repo = self.repo] in
                    try await repo.passkeyFactorComplete(challenge: challenge, handle: begin.handle, credential: credential)
                }
            } catch is CancellationError {
                return
            } catch let failure as DossierMDRepository.VaultUnlockError {
                self.vaultUnlockFailed(failure)
                return
            } catch {
                self.authRetries.record("factor", error)
                let failure = passkeyFactorFailure(error)
                await self.signInFailed(heldBefore, error, refused: failure.message, restartTwofa: failure.restart)
                return
            }
            guard !Task.isCancelled else { return }
            if let session { await self.onLoggedIn(session) } else { await self.signInTimedOut(heldBefore) }
        }
    }

    /// Complete the 2FA login step with a TOTP or recovery code.
    func verifyTwofa(_ code: String) {
        guard let challenge = twofaChallenge else { return }
        if loggingIn || !authRetries.canRetry("factor") { return }
        startSignIn { [weak self] heldBefore in
            guard let self else { return }
            guard await self.serverKeysVerified(retry: { [weak self] in
                self?.verifyTwofa(code)
            }) else { return }
            let session: Session?
            do {
                session = try await Self.withUnwoundDeadline(self.deadlines.signIn) { [repo = self.repo] in
                    try await repo.verifyTwofa(challenge: challenge, code: code)
                }
            } catch is CancellationError {
                return
            } catch let failure as DossierMDRepository.VaultUnlockError {
                self.vaultUnlockFailed(failure)
                return
            } catch {
                self.authRetries.record("factor", error)
                let failure = twofaSignInFailure(error)
                await self.signInFailed(heldBefore, error, refused: failure.message, restartTwofa: failure.restart)
                return
            }
            guard !Task.isCancelled else { return }
            if let session { await self.onLoggedIn(session) } else { await self.signInTimedOut(heldBefore) }
        }
    }

    /// Run one sign-in round under the sign-in screen's busy state.
    ///
    /// The POST and the four session reads behind it used to run with no deadline at all, behind a
    /// form whose every exit was disabled while ``loggingIn``. Each round is now bounded at
    /// ``Deadlines/signIn`` and cancellable (``cancelSignIn()``). `heldBefore` is the access token
    /// held when the round began, so a failure can tell whether THIS round's POST saved a session
    /// (``signInSaved(_:)``) rather than trusting whatever the token store happens to hold.
    /// Twin: Android `startSignIn`.
    private func startSignIn(_ round: @escaping @MainActor (_ heldBefore: String?) async -> Void) {
        // Its answer saves a session too: one at a time.
        if signupFinishing { return }
        clearLeaveRecovery()
        loggingIn = true
        loginError = nil
        signInGeneration += 1
        let generation = signInGeneration
        let cleanup = signInCleanup
        let restoring = restoreTask
        let unlock = unlockTask
        signInTask = Task { [weak self] in
            // An abandoned round's session must be gone before this one reads what it holds: a
            // clear that landed later would wipe THIS round's fresh tokens.
            await cleanup?.value
            // So must a cold start still deciding what the device holds. The rejection handler
            // puts this form up while ``restore()`` can still be on its session read, and restore
            // went on with THIS round's state: its fresh tokens (opening the claimed snapshot
            // offline over the live session) or its claim. Twin: Android `startSignIn`.
            await restoring?.value
            // An unlock left behind by "Use password" or a refused session gives way to the round.
            unlock?.cancel()
            await unlock?.value
            if !Task.isCancelled, let self { await round(self.repo.tokens.accessToken()) }
            // A cancelled round has already given the form back: never clear a newer one's flag.
            if let self, self.signInGeneration == generation {
                self.signInTask = nil
                self.loggingIn = false
            }
        }
    }

    /// `work` under a hard deadline — nil when the deadline ran out first — that, unlike
    /// ``OfflinePolicy/withDeadline(_:_:)``, WAITS for cancelled work to unwind before answering.
    ///
    /// A sign-in's POST saves the tokens the moment it answers. `withDeadline` returns at the
    /// deadline and leaves its work running, so a POST answering a moment later could still save a
    /// session behind a form that had already said "can't reach", and a Cancel's clear-up could run
    /// before a save still to come. Waiting is safe because everything a sign-in awaits gives way
    /// to cancellation (URLSession cancels its task, a refresh waiter leaves) — the semantics of
    /// Android's structured `withTimeoutOrNull`. A cancelled caller gets `CancellationError`, once
    /// the work has unwound. Work that answers as the deadline hits is used, not discarded.
    /// Internal (not private) for `SignInDeadlineTests`.
    nonisolated static func withUnwoundDeadline<T: Sendable>(
        _ seconds: TimeInterval,
        _ work: @escaping @Sendable () async throws -> T
    ) async throws -> T? {
        let attempt = Task { try await work() }
        let timer = Task<Bool, Never> {
            do { try await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000)) } catch { return false }
            attempt.cancel()
            return true
        }
        let result = await withTaskCancellationHandler {
            await attempt.result
        } onCancel: {
            attempt.cancel()
        }
        timer.cancel()
        let expired = await timer.value
        if Task.isCancelled { throw CancellationError() }
        switch result {
        case .success(let value): return value
        case .failure(let error):
            if expired { return nil }
            throw error
        }
    }

    /// True when this round's POST answered and saved a session in place of `heldBefore`.
    private func signInSaved(_ heldBefore: String?) -> Bool {
        guard let access = repo.tokens.accessToken() else { return false }
        return access != heldBefore
    }

    /// The second step was answered and its session given up: its code and key are gone, so the round
    /// starts again from the password. TWIN: Android secondStepSpent.
    private var secondStepSpent: Bool {
        (twofaChallenge ?? passkeyChallenge).map { !VaultCustody.hasPendingTwofaMuk(challenge: $0) } ?? false
    }

    /// A sign-in round failed. Before its POST answered, the sign-in failed: say why on the form —
    /// and say "can't reach" rather than the raw status when DossierMD never answered, so a captive
    /// portal's HTML 401 no longer reads as a wrong password and a dropped 2FA code is not called
    /// invalid. After the POST answered, this device holds a session and only the read behind it
    /// failed: that is a cold start's situation, not a sign-in error. Twin: Android `signInFailed`.
    private func signInFailed(_ heldBefore: String?, _ error: Error, refused: String, restartTwofa: Bool = false) async {
        // A Cancel can land while the failed round hops back to the main actor: the form is the
        // user's again, so say nothing over it.
        guard !Task.isCancelled else { return }
        if signInSaved(heldBefore) {
            // TWIN: Android signInFailed. Cancel's ending flag belongs to the abandoned login.
            sessionEnding = false
            twofaChallenge = nil
            passkeyChallenge = nil
            await openWithoutLiveSession(error)
        } else {
            if restartTwofa || secondStepSpent { twofaChallenge = nil; passkeyChallenge = nil }
            loginError = authErrorMessage(error) ?? (OfflinePolicy.isUnreachable(error) ? Self.cannotReach : refused)
        }
    }

    /// A sign-in round ran out ``Deadlines/signIn``. If its POST never answered, give the form
    /// back. If it did, the tokens are saved and only the session read behind it ran the clock
    /// out; that read gets ``Deadlines/signInSessionRead``, and if it still does not answer the app
    /// opens where a cold start holding those tokens would (``openWithoutLiveSession()``) — never
    /// back to a sign-in form for a session the device already holds. Twin: Android
    /// `signInTimedOut`.
    private func signInTimedOut(_ heldBefore: String?) async {
        guard !Task.isCancelled else { return }
        guard signInSaved(heldBefore) else {
            if secondStepSpent { twofaChallenge = nil; passkeyChallenge = nil }
            loginError = Self.cannotReach
            return
        }
        // Only this verified new sign-in may reopen adoption after an earlier Cancel.
        // TWIN: Android signInTimedOut; restore/recovery never clear the ending fence.
        sessionEnding = false
        let session: Session?
        var readError: Error?
        do {
            session = try await Self.withUnwoundDeadline(deadlines.signInSessionRead) { [repo, deadlines] in
                try await repo.loadSession(callDeadline: deadlines.recovery)
            }
        } catch is CancellationError {
            return
        } catch {
            readError = error
            session = nil
        }
        guard !Task.isCancelled else { return }
        if let session {
            await onLoggedIn(session)
        } else {
            twofaChallenge = nil
            passkeyChallenge = nil
            await openWithoutLiveSession(readError)
        }
    }

    /// The sign-in screen's Cancel (and the 2FA step's Back): stop the round in flight and give the
    /// form back at once.
    ///
    /// Synchronous — it does not wait for the round to unwind, so a round stuck somewhere that
    /// cannot be interrupted still releases the screen.
    ///
    /// A signed-out screen must hold no session. A round cancelled after its POST answered has
    /// already saved that POST's tokens — and on a slow link the session read behind it is exactly
    /// when a user taps Cancel — so they would stay on disk under the sign-in form, and the next cold
    /// start would open that account for whoever held the phone. So once the round has unwound
    /// (by then a save it had begun has landed: ``withUnwoundDeadline(_:_:)``), whatever it saved
    /// is cleared — all but offline data the round had claimed back from a hold, which is held again
    /// (``DossierMDRepository/abandonSignIn()``). No server-side logout: it would hold the next
    /// sign-in behind a POST on the link the user just gave up on, and the tokens it would revoke
    /// never left this device. Twin: Android `cancelSignIn`.
    func cancelSignIn() {
        authRetries.clear("signin")
        authRetries.clear("factor")
        let abandoned = signInTask
        signInTask = nil
        signInGeneration += 1
        loggingIn = false
        guard let abandoned else { return }
        abandoned.cancel()
        let previous = signInCleanup
        signInCleanup = Task { [weak self, repo] in
            await previous?.value
            await abandoned.value
            // Never a session the round went on to open: that is no longer a sign-in form.
            if let self, case .LoggedIn = self.auth { return }
            switch repo.tokens.credentialState() {
            case .present, .refreshOnly: repo.abandonSignIn()
            default: break
            }
        }
    }

    /// The 2FA step's Back. It also abandons a verification in flight, which would otherwise finish
    /// signing in behind the password form it returns to.
    func cancelTwofa() {
        cancelSignIn()
        VaultCustody.clearPendingTwofaMuk()
        twofaChallenge = nil
        passkeyChallenge = nil
        loginError = nil
    }

    // MARK: Server choice (sign-in screen) — TWIN: Android MainViewModel.switchEnvironment /
    // connectOwnServer / switchServer.

    /// The chosen server, and the own server's host while it is chosen (shown plainly on the
    /// sign-in screen). Changed only while signed out, by `switchServer`.
    @Published private(set) var apiEnv: ApiEnv = ApiEnvironment.current()
    @Published private(set) var ownServerHost: String? = ApiEnvironment.ownServerHost()
    /// True while "Your own server" checks a typed address; `ownServerError` says why it failed.
    @Published private(set) var ownServerChecking = false
    @Published private(set) var ownServerError: String?
    /// The check of a typed address; a test answers it from its own stub.
    var probe: (String) async -> Bool = { await probeServer($0) }

    /// Pick a hosted region (or Dev in a DEBUG build).
    func switchEnvironment(_ env: ApiEnv) {
        guard env != .custom, env != apiEnv else { return }
        switchServer(env, customBaseUrl: nil)
    }

    func clearOwnServerError() { ownServerError = nil }

    /// "Your own server": read the typed address, check it answers like a DossierMD server (public
    /// `client-policy`, no credentials), and only then switch to it. `onConnected` runs once the
    /// switch landed.
    func connectOwnServer(_ input: String, onConnected: @escaping () -> Void) {
        guard !ownServerChecking else { return }
        switch normalizeServerAddress(input) {
        case .invalid:
            ownServerError = normalizeServerAddress(input).message
        case .ok(let baseUrl, let host):
            ownServerError = nil
            ownServerChecking = true
            Task { @MainActor [weak self] in
                guard let self else { return }
                let answered = await self.probe(baseUrl)
                if answered {
                    self.switchServer(.custom, customBaseUrl: baseUrl)
                    onConnected()
                } else {
                    self.ownServerError = ServerAddressCopy.errorUnreachable(host)
                }
                self.ownServerChecking = false
            }
        }
    }

    /// Switch servers while signed out: stop anything that belongs to the previous server, clear
    /// any stale tokens (a token minted by one server is junk — or worse — on another), wipe the
    /// offline vault and queue (so neither crosses servers), then store the choice. Every request
    /// after this reads the new base URL.
    private func switchServer(_ env: ApiEnv, customBaseUrl: String?) {
        if env == apiEnv && ApiEnvironment.customBaseUrl() == customBaseUrl { return }
        clearLeaveRecovery()
        stopRecovery()
        cancelTwofa()
        repo.tokens.clear()
        repo.wipeOfflineVault()
        ApiEnvironment.store(env, customBaseUrl: customBaseUrl)
        apiEnv = ApiEnvironment.current()
        ownServerHost = ApiEnvironment.ownServerHost()
    }

    /// Dismiss the one-time "set up biometric unlock?" offer (remembers we asked).
    func dismissBiometricOffer() {
        offerBiometricSetup = false
        repo.tokens.setBiometricPromptShown()
    }

    /// What a sign-out would delete, said in the words every sign-out confirm shows
    /// (`KeyChangeCopy.SIGN_OUT`, `signOutConfirmCopy`), or nil when nothing waits: a family's new
    /// recovery phrase that nobody has saved yet, and what the queue holds. EVERY queued row counts,
    /// a refused or unreadable one included, because signing out deletes them all (the queue lives
    /// under the vault). Nonisolated, so opening and decrypting the queue file stays off the main thread.
    /// Twin: Android `rememberQueuedWriteCount`.
    nonisolated func signOutQueueLine(kept: Bool = false) async -> String? {
        let unsent = signOutConfirmCopy(await repo.offlineQueue()?.open() ?? .empty, kept: kept)
        let phrase = FamilyKeyChange.shared.pending == nil ? nil : KeyChangeCopy.SIGN_OUT
        let lines = [phrase, unsent].compactMap { $0 }
        return lines.isEmpty ? nil : lines.joined(separator: "\n\n")
    }

    /// Optional one-shot copy on the existing login-message channel (TWIN: Android logout).
    /// Account closure cannot poll after the access cut, so it reports the queued deletion here.
    func logout(message: String? = nil) {
        clearLeaveRecovery()
        sessionEnding = true
        stopRecovery()
        beginReminderTeardown()
        let epoch = reminderLifecycleEpoch
        Task {
            // Best-effort server-side sign-out: revokes this device's refresh token so the
            // session actually dies (not just locally). BEFORE clearing — the call needs
            // the access token; failure (offline, demo) changes nothing. Bounded so signing out
            // on a dead network stays snappy instead of sitting on the request timeout (Android
            // twin: `withTimeoutOrNull(5_000)` in DossierMDRepository.logout).
            _ = try? await OfflinePolicy.withDeadline(5) { [repo] in try await repo.revokeSession() }
            guard epoch == reminderLifecycleEpoch else { return }
            repo.logout()
            if await finishLoggedOutState() { loginError = message }
        }
    }

    /// Upload one frozen document attempt: the sheet read the picked file ONCE into
    /// [frozen]'s single part and froze the person, type, date and any password into its body.
    ///
    /// Returns an `UploadOutcome` so the sheet can react to a password-protected file — a 422
    /// `password_required` / `password_incorrect` is a definite refusal it corrects under the same
    /// key, mirroring the web UploadDocumentDialog. A `.Failed` carries its typed `cause`, so the
    /// sheet's keyed runner classifies it (a lost answer is UNKNOWN with Retry of the same bytes).
    ///
    /// The request is bounded at ``Deadlines/upload`` (``unconfirmedWriteMessage``), and
    /// cancelling the caller — the sheet going away — cancels the call itself. Every exit releases
    /// this family's upload claim (``claimUpload(_:)``).
    ///
    /// [idempotencyKey] is the frozen attempt's key: a retry under it replays the stored document
    /// instead of storing it again. Twin: Android `MainViewModel.uploadDocument(session, frozen,
    /// idempotencyKey)` — a shared headless adapter behind the canonical upload sheet.
    func uploadDocument(session: Session, frozen: WriteSnapshot, idempotencyKey: String) async -> UploadOutcome {
        guard let fields = try? frozen.decoded(DocumentUploadFields.self),
              let parts = frozen.upload?.parts, parts.count == 1, let part = parts.first else {
            return .Failed(message: "Choose a file to upload.", cause: LocalWriteRefusal(message: "Choose a file to upload."))
        }
        guard uploadBelongs(frozen, to: session) else { return uploadChangedOwner() }
        guard let claim = claimUpload(session) else { return uploadAlreadyInProgress() }
        var message: String?
        defer { finishUpload(claim, message) }
        let familyId = session.activeFamilyId
        let password = fields.password ?? ""
        var sent = false
        do {
            try Task.checkCancellation()
            sent = true
            guard let docs = try await OfflinePolicy.withDeadline(deadlines.upload, { [repo] in
                try await repo.uploadDocument(
                    familyId: familyId, memberId: fields.member_id, documentType: fields.document_type,
                    filename: part.filename, mime: part.contentType, bytes: part.bytes,
                    password: password.isEmpty ? nil : password, documentDate: fields.document_date,
                    idempotencyKey: idempotencyKey, displayName: fields.display_name
                )
            }) else {
                message = Self.unconfirmedWriteMessage
                return uploadTimedOut()
            }
            // Only after the server answered, and only when these ARE the stored bytes, so the
            // uploader can open the file while it is still being virus-checked. Before the message:
            // the Documents list re-reads when it changes, and must find the copy already there.
            // Never after this login ended: sign-out cleared these copies.
            if !sessionEnding, repo.tokens.formEpoch() == claim.owner.epoch,
               keepsLocalCopy(part.filename, docs, passwordSent: !password.isEmpty, contentType: part.contentType) {
                PendingUploads.shared.put(docs[0].id, bytes: part.bytes, contentType: docs[0].content_type)
            }
            // Web's toast reads "Document uploaded & encrypted — checking it now".
            message = docs.contains { $0.scan_status == "pending" }
                ? "Uploaded \(docs.count) file\(docs.count == 1 ? "" : "s") — checking it now"
                : "Uploaded \(docs.count) file\(docs.count == 1 ? "" : "s")."
            return .Success(count: docs.count)
        } catch {
            if error is CancellationError {
                message = sent ? Self.cancelledUploadMessage : nil
                return uploadCancelled(sent: sent)
            }
            switch uploadErrorCode(error) {
            case "password_required": return .PasswordRequired
            // A wrong ZIP password is a 400, a wrong file password a 422: both re-prompt.
            case "password_incorrect", "zip_password_invalid": return .PasswordIncorrect
            default:
                let failure = friendlyWriteError(error, "Upload failed.")
                message = failure
                // DossierMD refused the file before storing anything (unreadable, too large, wrong
                // type, document processing unavailable): correctable under the same key, never a
                // locked form.
                return .Failed(message: failure, cause: isDefiniteUploadRefusal(error) ? LocalWriteRefusal(message: failure) : error)
            }
        }
    }

    /// Upload one frozen folder/zip attempt as a collection ("study") — the snapshot's parts are
    /// the files read once by the sheet, its body the person/name/type/date. Keyed like
    /// ``uploadDocument(session:frozen:idempotencyKey:)``: a retry replays the stored collection.
    /// Twin: Android `MainViewModel.uploadCollection(session, frozen, idempotencyKey)`.
    func uploadCollection(session: Session, frozen: WriteSnapshot, idempotencyKey: String) async -> UploadOutcome {
        let parts = frozen.upload?.parts ?? []
        guard let fields = try? frozen.decoded(CollectionUploadFields.self), !parts.isEmpty else {
            return .Failed(message: "Choose a folder or files to upload.",
                           cause: LocalWriteRefusal(message: "Choose a folder or files to upload."))
        }
        guard uploadBelongs(frozen, to: session) else { return uploadChangedOwner() }
        guard let claim = claimUpload(session) else { return uploadAlreadyInProgress() }
        var message: String?
        defer { finishUpload(claim, message) }
        let familyId = session.activeFamilyId
        let files: [(String, String?, Data)] = parts.map { ($0.filename, $0.contentType, $0.bytes) }
        var sent = false
        do {
            try Task.checkCancellation()
            sent = true
            guard let collection = try await OfflinePolicy.withDeadline(deadlines.upload, { [repo] in
                try await repo.uploadCollection(
                    familyId: familyId, memberId: fields.member_id,
                    name: fields.name.isEmpty ? "Untitled" : fields.name, documentType: fields.document_type,
                    collectionDate: (fields.collection_date?.isEmpty ?? true) ? nil : fields.collection_date,
                    files: files, idempotencyKey: idempotencyKey
                )
            }) else {
                message = Self.unconfirmedWriteMessage
                return uploadTimedOut()
            }
            message = "Uploaded \"\(collection.name)\" — \(collection.document_count) file\(collection.document_count == 1 ? "" : "s")."
            return .Success(count: collection.document_count)
        } catch {
            if error is CancellationError {
                message = sent ? Self.cancelledUploadMessage : nil
                return uploadCancelled(sent: sent)
            }
            let failure = friendlyWriteError(error, "Upload failed.")
            message = failure
            return .Failed(message: failure, cause: isDefiniteUploadRefusal(error) ? LocalWriteRefusal(message: failure) : error)
        }
    }

    /// What a form write says when it hits its deadline. The client gave up on the request, not the
    /// server: it may still commit, so this must not read as "that failed". Every upload is keyed by
    /// its sheet's frozen attempt (documents and collections), and a retry
    /// under that key replays the stored file or study. Twin: Android `UNCONFIRMED_WRITE_MESSAGE`.
    static let unconfirmedWriteMessage = UNCONFIRMED_WRITE_MESSAGE

    /// An upload cancelled after its request went out: the server may be storing the file as the
    /// client gives up. Publishing it also makes the Documents list look again (it re-reads when
    /// the message changes), so a file that did land shows up. Twin: Android
    /// `CANCELLED_UPLOAD_MESSAGE`.
    static let cancelledUploadMessage =
        "Upload cancelled, but it may still have gone through. Check your documents before uploading it again."

    /// What `session`'s own screens show about uploads: another account's, family's or login's
    /// upload reads as none. TWIN: Android `uploadUiState`.
    func uploadUiState(_ session: Session) -> UploadUiState {
        guard let current = uploadPresentation, current.owner == uploadOwner(session) else { return UploadUiState() }
        return UploadUiState(uploading: current.uploading, message: current.message)
    }

    private func uploadOwner(_ session: Session) -> UploadUiOwner {
        UploadUiOwner(accountId: session.me.id, familyId: session.activeFamilyId, selfMemberId: session.selfMemberId,
                      role: session.role, editable: canEdit(session), epoch: repo.tokens.formEpoch())
    }

    /// Who an upload sheet belongs to, taken when it opens and frozen into its attempt.
    func uploadWriteOwner(_ session: Session, endpoint: String) -> WriteOwner {
        formWriteOwner(repo, session.activeFamilyId, "", endpoint, userId: session.me.id)
    }

    /// The file and person were chosen in one family under one login; they are never sent to another.
    private func uploadBelongs(_ frozen: WriteSnapshot, to session: Session) -> Bool {
        frozen.owner == uploadWriteOwner(session, endpoint: frozen.owner.endpoint)
    }

    private func uploadChangedOwner() -> UploadOutcome {
        let message = "You switched family or signed in again. Close this and start the upload again."
        return .Failed(message: message, cause: LocalWriteRefusal(message: message))
    }

    /// Nil only while the SAME owner's upload is running; another owner's claim replaces the slot.
    /// TWIN: Android `claimUpload`.
    private func claimUpload(_ session: Session) -> UploadPresentation? {
        let owner = uploadOwner(session)
        if let current = uploadPresentation, current.uploading, current.owner == owner { return nil }
        uploadGeneration += 1
        let claim = UploadPresentation(owner: owner, generation: uploadGeneration, uploading: true, message: nil)
        uploadPresentation = claim
        return claim
    }

    /// Publishes only into the claim's own slot: after a sign-out or another owner's upload a late
    /// answer says nothing. TWIN: Android `finishUpload`.
    private func finishUpload(_ claim: UploadPresentation, _ message: String?) {
        guard uploadPresentation?.generation == claim.generation else { return }
        uploadPresentation?.uploading = false
        uploadPresentation?.message = message
    }

    /// A second upload while one holds the claim. The sheet that asked shows the message itself and
    /// stays open; the running upload keeps the slot and its own message.
    private func uploadAlreadyInProgress() -> UploadOutcome {
        let message = "An upload is already in progress."
        return .Failed(message: message, cause: LocalWriteRefusal(message: message))
    }

    /// The upload did not finish inside ``Deadlines/upload``. URLSession's inactivity timer
    /// never fires while a slow upload is still progressing, and DNS is not covered at all: a study
    /// on one bar held the sheet and its family's upload claim for as long as the link stayed up.
    private func uploadTimedOut() -> UploadOutcome {
        .Failed(message: Self.unconfirmedWriteMessage, cause: URLError(.timedOut))
    }

    /// The caller went away. Before the request went out nothing was sent, so there is nothing to
    /// say; after, it may have landed (``cancelledUploadMessage``).
    private func uploadCancelled(sent: Bool) -> UploadOutcome {
        .Failed(message: sent ? Self.cancelledUploadMessage : "Upload cancelled.", cause: CancellationError())
    }

    /// Read a picker-provided file URL (handles security-scoped access from the
    /// document picker — the iOS analogue of resolving a content:// Uri).
    nonisolated static func readPickedFile(_ url: URL) throws -> (String, String?, Data) {
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        let bytes = try Data(contentsOf: url)
        return (url.lastPathComponent, mimeType(for: url), bytes)
    }

    /// Extract the FastAPI error `detail` (e.g. "password_required") from a 422.
    private func uploadErrorCode(_ err: Error) -> String? {
        guard let api = err as? ApiError else { return nil }
        // A 400 parser refusal is {"detail":{"code":"zip_password_invalid",…}}.
        if api.status == 400 { return (api.structuredDetail?["code"] as? String).flatMap { $0 == "zip_password_invalid" ? $0 : nil } }
        return api.status == 422 ? api.detail : nil
    }

    /// Stage a DRY RUN of a health-export file for `memberId`. Writes nothing: the server
    /// parses, dedups against that person's history (packed measurement chunks included) and
    /// holds the samples on a `pending` ImportRun until `commitImport`.
    ///
    /// The real filename is sent — `readPickedFile` has always returned it; sending the literal
    /// "import.dat" made every import-history row read the same.
    func previewImport(session: Session, memberId: String, fmt: String?, url: URL) {
        if importing { return }
        importing = true
        importMessage = nil
        importPreview = nil
        importFile = nil
        importGeneration += 1
        let generation = importGeneration
        Task {
            do {
                // Off the main actor, as uploadDocument: an export picked from a file provider can
                // take a while to read, and reading it here froze the app.
                let (name, _, bytes) = try await Task.detached(priority: .userInitiated) {
                    try Self.readPickedFile(url)
                }.value
                let preview = try await repo.previewMeasurementImport(
                    familyId: session.activeFamilyId, memberId: memberId,
                    file: bytes, filename: name, format: fmt
                )
                guard generation == importGeneration else { return }
                importFile = (name, bytes, fmt)
                importPreview = preview
            } catch {
                guard generation == importGeneration else { return }
                // "spans too much existing history" is the server's answer, in its own copy;
                // the person and file stay chosen and nothing is retried.
                importMessage = readBudgetMessage(error) ?? friendlyWriteError(error, "Couldn't read that file.")
            }
            importing = false
        }
    }

    /// Read the file under review again for another person. A staged run's person is immutable
    /// server-side and its figures were counted against that person's history, so the preview on
    /// screen stays, and stays theirs, until the new one lands. Twin: Android `changeImportPerson`.
    func changeImportPerson(session: Session, memberId: String) {
        guard let file = importFile, let staged = importPreview, staged.member_id != memberId,
              !importing, !importCommitting else { return }
        importing = true
        importMessage = nil
        importGeneration += 1
        let generation = importGeneration
        Task {
            do {
                let preview = try await repo.previewMeasurementImport(
                    familyId: session.activeFamilyId, memberId: memberId,
                    file: file.bytes, filename: file.name, format: file.format
                )
                guard generation == importGeneration else { return }
                importPreview = preview
            } catch {
                guard generation == importGeneration else { return }
                importMessage = readBudgetMessage(error) ?? friendlyWriteError(error, "Couldn't read that file.")
            }
            importing = false
        }
    }

    /// Commit the staged run the user just reviewed. The run's person is immutable server-side —
    /// changing the person re-runs the preview instead, so the figures on screen stay true.
    func commitImport(session: Session, runId: String, onDone: @escaping () -> Void = {}) {
        if importCommitting { return }
        importCommitting = true
        Task {
            do {
                let r = try await repo.commitMeasurementImport(
                    familyId: session.activeFamilyId, runId: runId
                )
                importMessage = importCommitMessage(r)
                importPreview = nil
                importFile = nil
            } catch {
                importMessage = readBudgetMessage(error) ?? friendlyWriteError(error, "Import failed.")
            }
            importCommitting = false
            onDone()
        }
    }

    /// The staged import and its file belong to one user and family: they go with either.
    /// Twin: Android `dropImport`.
    private func dropImport() {
        clearImportPreview()
        importMessage = nil
    }

    /// The picked file's size, for the mobile data question before it is sent again.
    var importFileBytes: Int64? { importFile.map { Int64($0.bytes.count) } }

    /// Dismiss a staged run without committing. There is no discard endpoint by design —
    /// abandonment IS the discard, and the server's expiry cron reaps the pending row.
    func clearImportPreview() {
        // A person change still being read must not bring the dismissed preview back.
        if importing { importGeneration += 1; importing = false }
        importPreview = nil
        importFile = nil
    }

    /// Connect this device to LibreView (on-device CGM pull). `onDone` receives nil on
    /// success, or a user-facing error to show inline. The LibreView password stays sealed
    /// on-device; only the pulled readings are sent to the server. Schedules the
    /// background pull on success.
    func connectCgm(
        session: Session,
        memberId: String,
        email: String,
        password: String,
        region: String,
        onDone: @escaping (String?) -> Void
    ) {
        if cgmSyncing { return }
        cgmSyncing = true
        cgmMessage = nil
        cgmSyncTask = Task {
            let trimmedRegion = region.trimmingCharacters(in: .whitespaces)
            let r: CgmSyncResult
            do {
                r = try await repo.connectCgm(
                    session: session, memberId: memberId,
                    email: email.trimmingCharacters(in: .whitespaces), password: password,
                    region: trimmedRegion.isEmpty ? nil : trimmedRegion
                )
            } catch {
                r = CgmSyncResult(created: 0, error: friendlyWriteError(error, "Could not connect."))
            }
            cgmSyncing = false
            if Task.isCancelled { return }
            if r.error == nil {
                Reminders.scheduleCgmSync()
                cgmMessage = "Connected — pulled \(r.created) reading(s)."
                onDone(nil)
            } else {
                onDone(r.error)
            }
        }
    }

    /// Manual "Sync now" for the on-device CGM.
    func syncCgm(session: Session, onDone: @escaping () -> Void = {}) {
        if cgmSyncing { return }
        cgmSyncing = true
        cgmMessage = nil
        cgmSyncTask = Task {
            let r = await repo.syncCgm(session)
            cgmSyncing = false
            if Task.isCancelled { return }
            cgmMessage = r.error ?? "Synced — \(r.created) new reading(s)."
            onDone()
        }
    }

    /// Disconnect the on-device CGM (wipes the sealed credentials + stops the background pull).
    func disconnectCgm(onDone: @escaping () -> Void = {}) {
        Task {
            repo.disconnectCgm()
            Reminders.cancelCgmSync()
            cgmMessage = nil
            onDone()
        }
    }

    private func scheduleCgmIfConnected() async {
        if repo.tokens.cgmConnected() {
            Reminders.scheduleCgmSync()
        }
    }

    /// Sync directly if HealthKit access is already granted; otherwise ask the caller to
    /// launch the permission request (the result handler then calls `syncHealth`).
    func startSync(session: Session, requestPermissions: @escaping () -> Void) {
        if syncing { return }
        let login = repo.tokens.loginGeneration()
        Task {
            let granted = await repo.health.hasAllPermissions()
            guard repo.tokens.loginGeneration() == login else { return }
            if granted {
                syncHealth(session: session)
            } else {
                requestPermissions()
            }
        }
    }

    func syncHealth(session: Session) {
        if syncing { return }
        syncing = true
        syncMessage = nil
        healthSyncTask = Task {
            defer { syncing = false }
            do {
                let r = try await repo.syncHealth(session)
                if Task.isCancelled { return }
                if healthSyncHasFigure(r) {
                    syncMessage = "Synced \(healthSyncFigure(r)) from Apple Health." + healthMoreNote(r) + healthRefusedNote(r)
                } else if let failure = r.failure {
                    syncMessage = friendlyWriteError(failure, "Sync failed.")
                } else if let nothingNew = healthSyncNothingNew(r) {
                    syncMessage = nothingNew + healthMoreNote(r)
                } else {
                    syncMessage = "Apple Health has no data yet for the selected types. " +
                        "In the Health app, check that your devices and apps are writing data, " +
                        "then sync here again."
                }
            } catch {
                if Task.isCancelled { return }
                syncMessage = friendlyWriteError(error, "Sync failed.")
            }
        }
    }

    /// Stop the running Apple Health sync or re-import. What it has sent stays.
    func cancelHealthSync() {
        healthSyncTask?.cancel()
        syncMessage = "Sync cancelled. Everything sent so far is saved."
    }

    /// Send the last year from HealthKit again, each reading in place of the stored one.
    func resyncHealth(session: Session) {
        if syncing { return }
        syncing = true
        syncMessage = nil
        healthSyncTask = Task {
            defer { syncing = false }
            do {
                let r = try await repo.resyncHealthFromScratch(session)
                if Task.isCancelled { return }
                syncMessage = healthReimportMessage(r)
            } catch {
                if Task.isCancelled { return }
                syncMessage = friendlyWriteError(error, "Re-import failed.")
            }
        }
    }

    /// Silent background-style sync (no UI state churn) used on app resume when
    /// HealthKit access is already granted — powers automatic syncing.
    func autoSyncHealth(session: Session) {
        // Automatic syncing is exactly what the Data & background settings govern: the health job's
        // own switch, and "Sync only on Wi-Fi" when we're on an expensive network. The manual paths
        // (startSync/syncHealth/resyncHealth) stay ungated — an explicit tap is the user choosing to
        // spend the data.
        guard repo.tokens.bgJobHealthEnabled(),
              allowBackgroundRun(
                  wifiOnly: repo.tokens.bgWifiOnly(),
                  isMetered: NetworkStatus.shared.isExpensive
              )
        else { return }
        // A read-only viewer can't post readings (the batch endpoint 403s) — skip.
        if syncing || session.selfMemberId == nil || !canEdit(session) { return }
        let login = repo.tokens.loginGeneration()
        Task {
            guard await repo.health.hasAllPermissions() else { return }
            // Another sync, or a sign-out, may have come first while the permission was read.
            if syncing || (try? repo.tokens.withLogin(login) { repo.tokens.setHealthGranted(true) }) == nil { return }
            syncing = true
            healthSyncTask = Task {
                defer { syncing = false }
                if let r = try? await repo.syncHealth(session, login: login), healthSyncHasFigure(r), !Task.isCancelled {
                    syncMessage = "Synced \(healthSyncFigure(r))." + healthMoreNote(r) + healthRefusedNote(r)
                }
            }
        }
    }

    /// Import cycle data from HealthKit if its (reproductive-health) permissions are
    /// already granted; otherwise ask the caller to launch the request (mirrors `startSync`).
    func startCycleImport(session: Session, memberId: String, requestPermissions: @escaping () -> Void) {
        if cycleImporting { return }
        let login = repo.tokens.loginGeneration()
        Task {
            let granted = await repo.health.hasCyclePermissions()
            guard repo.tokens.loginGeneration() == login else { return }
            if granted {
                importCycle(session: session, memberId: memberId)
            } else {
                requestPermissions()
            }
        }
    }

    /// Import the last `days` days of reproductive-health records into `memberId`'s cycle log.
    func importCycle(session: Session, memberId: String, days: Int = 180) {
        if cycleImporting { return }
        cycleImporting = true
        cycleImportMessage = nil
        cycleImportTask = Task {
            defer { cycleImporting = false }
            let until = Date()
            let since = until.addingTimeInterval(-Double(days) * 86_400)
            do {
                let result = try await repo.importCycleFromHealthConnect(familyId: session.activeFamilyId, memberId: memberId, since: since, until: until)
                if Task.isCancelled { return }
                // Found days are never "no data": the repository throws when none of them saved.
                // Twin: Android `importCycle`.
                if result.found == 0 {
                    cycleImportMessage = "No cycle data found in Apple Health for the last \(days) days."
                } else if result.imported == result.found {
                    cycleImportMessage = "Imported \(result.imported) day(s) from Apple Health."
                } else {
                    cycleImportMessage = "Imported \(result.imported) of \(result.found) day(s) from Apple Health. The rest could not be saved — try again."
                }
            } catch {
                if Task.isCancelled { return }
                cycleImportMessage = friendlyWriteError(error, "Import failed.")
            }
        }
    }
}

/// Best-effort MIME type from a file extension (the iOS analogue of
/// `ContentResolver.getType`).
func mimeType(for url: URL) -> String? {
    UTType(filenameExtension: url.pathExtension)?.preferredMIMEType
}

/// How a health sync reports itself: the readings the server took, and — when any did not upload —
/// the sleep sessions that did not.
///
/// Sleep uploads one night at a time and each night can fail on its own; "Synced 42 readings" over
/// an import that lost a month of nights is a false receipt, and the next sync re-sends them (the
/// cursor holds). A parenthesis, so it reads inside every sentence the figure is placed in.
/// Rows a connected cloud account supplies, rows the server already holds and rows that wait for
/// the family's keys are named in their own clauses, never as missing. Twin of Android `healthSyncFigure` (ui/HealthSyncPresentation.kt):
/// same clauses, same order, same "; ". iOS reports no submitted count or workout uploads.
func healthSyncFigure(_ result: HealthSyncResult) -> String {
    let readings = "\(result.count) \(result.count == 1 ? "reading" : "readings")"
    // A night is stored only as a sleep entry, so new nights are named beside the readings, or alone.
    let nights = "\(result.sleepImported) \(result.sleepImported == 1 ? "sleep session" : "sleep sessions")"
    let synced = result.sleepImported == 0 ? readings
        : result.count == 0 ? nights : "\(readings) and \(nights)"
    var clauses: [String] = []
    if result.sleepFailed > 0 {
        clauses.append("\(result.sleepFailed) \(result.sleepFailed == 1 ? "sleep session" : "sleep sessions") did not upload")
    }
    if result.skippedCloud > 0 {
        clauses.append("\(result.skippedCloud) skipped — a cloud connection supplies them")
    }
    if result.skippedStored > 0 { clauses.append("\(result.skippedStored) already in your record, left as they are") }
    if result.heldForKeys > 0 {
        clauses.append("\(result.heldForKeys) waiting until your encryption keys are unlocked")
    }
    return clauses.isEmpty ? synced : "\(synced) (\(clauses.joined(separator: "; ")))"
}

/// What a "Re-import" says. No later sync finishes one that missed something. Twin: Android `healthReimportMessage`.
func healthReimportMessage(_ result: HealthSyncResult) -> String {
    "Re-imported \(healthSyncFigure(result))." + (result.complete ? "" : " Re-import again to get the rest.") + healthRefusedNote(result)
}

/// Names what DossierMD refused, with its reason, or is empty. It would be refused again, so no sync waits for it.
/// Twin: Android `healthRefusedNote`.
func healthRefusedNote(_ result: HealthSyncResult) -> String {
    if result.refused.isEmpty { return "" }
    let named = result.refused.prefix(3).map { item in
        let reason = item.reason.hasSuffix(".") ? String(item.reason.dropLast()) : item.reason
        return "\(item.what) on \(fmtDate(item.day)): \(reason)"
    }.joined(separator: "; ")
    let more = result.refused.count > 3 ? "; and \(result.refused.count - 3) more" : ""
    return " Not accepted: \(named)\(more)."
}

/// Says that the import has not come to its end, or is empty. Twin: Android `healthMoreNote`.
func healthMoreNote(_ result: HealthSyncResult) -> String {
    result.moreToSend ? " Older data is still to come with the next sync." : ""
}

/// True when a sync has something for ``healthSyncFigure(_:)`` to report. Keyed on the reading
/// count alone, a sync that stored nothing but lost a night said "Up to date". Readings already
/// saved are no news: every sync reads a few days again. Twin of Android
/// `healthSyncHasFigure`.
func healthSyncHasFigure(_ result: HealthSyncResult) -> Bool {
    result.count > 0 || result.sleepImported > 0 || result.sleepFailed > 0 || result.skippedCloud > 0 ||
        result.heldForKeys > 0 || !result.refused.isEmpty
}

/// What a sync with no figure says, or nil when it found no data at all. Rows already in the record
/// are not called up to date: without keys the server cannot see that a value changed, so it leaves
/// them as they are. Twin: Android `healthSyncNothingNew`.
func healthSyncNothingNew(_ result: HealthSyncResult) -> String? {
    if result.skippedStored == 1 { return "No new readings. 1 was already in your record and was left as it is." }
    if result.skippedStored > 1 {
        return "No new readings. \(result.skippedStored) were already in your record and were left as they are."
    }
    return result.incremental || result.sleepFound ? "Up to date — no new readings since your last sync." : nil
}
