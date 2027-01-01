import SwiftUI
import UIKit

// TWIN: ↔ Android ui/AppRoot.kt applyShellRealtimeEffect. Keep login access separate
// from the local person roster; tests exercise this same wiring used by MainShell.
@MainActor
func applyMainShellRealtimeResource(_ resource: String, notifications: () -> Void,
    reloadSession: () -> Void, measurements: () -> Void) {
    for effect in realtimeEffects(resource) {
        applyRealtimeEffect(effect,
            notifications: notifications,
            supplements: { SupplementsRefresh.shared.bump() },
            memberships: { MembershipsRefresh.shared.bump() },
            reloadSession: reloadSession,
            support: { SupportRefresh.shared.bump() },
            documents: { DocumentsRefresh.shared.bump() },
            inbox: { InboxRefresh.shared.bump() },
            exports: { ExportsRefresh.shared.bump() },
            imports: { ImportsRefresh.shared.bump() },
            measurements: { MeasurementsRefresh.shared.bump(); measurements() },
            recordExplanations: { RecordExplanationsRefresh.shared.bump() },
            sharing: { SharingRefresh.shared.bump() },
            hubs: { HubsRefresh.shared.request($0) })
    }
}
private struct RecoveryStreamKey: Equatable {
    let phase: ScenePhase
    let locked: Bool
    let version: Int
}

// Port of android ui/AppRoot.kt `MainShell` — the authenticated shell. Adaptive:
// compact width (iPhone) uses the Android chrome (top bar + bottom bar + menu
// sheet); regular width (iPad) uses a NavigationSplitView with the same grouped
// destinations as a persistent sidebar. One route registry serves both
// (App/RouteBuilder.swift).

struct MainShell: View {
    let session: Session
    @EnvironmentObject var vm: MainViewModel
    @Environment(\.horizontalSizeClass) private var sizeClass
    @Environment(\.scenePhase) private var scenePhase

    init(session: Session) { self.session = session }

    @StateObject private var shellCaptures = PendingCaptures()
    @ObservedObject private var clientUpgrade = ClientUpgradeState.shared
    @ObservedObject private var welcome = WelcomeWizard.shared
    // Device-sealed sharing (ADR-0061): the scheduled reports and emergency copies this device
    // prepares while it is in front and unlocked. One pass at a time; nothing prompts.
    @State private var outwardPass: Task<Void, Never>?
    @State private var rootRoute = Dest.Me.route
    @State private var assessmentRequestGeneration = 0
    @State private var path: [String] = []
    @State private var menuOpen = false
    @State private var quickAddOpen = false
    @State private var doseOpen = false
    /// A quick-add pick made in the ＋ or dose sheet — the page to open and the add form it opens
    /// with — issued by `issueQuickAdd` once that sheet has finished dismissing.
    @State private var pendingQuickAdd: (dest: String, key: String)? = nil
    @State private var intimacyOpen = false
    /// The dose or intimacy sheet picked in the ＋ sheet, opened by `dismissShellSheet` once the
    /// ＋ sheet has gone: a sheet presented while another is still going away is dropped.
    @State private var sheetAfterQuickAdd: String? = nil
    /// A route picked in the menu or the intimacy sheet while a Settings draft is dirty, requested
    /// once that sheet has gone: the guard's "Unsaved changes" alert, presented under a sheet that
    /// is still going away, never shows, and the navigation is then lost.
    @State private var routeAfterSheet: String? = nil
    @State private var voiceOpen = false
    @State private var voiceAutoStart = false
    @State private var notifRefresh = 0
    @State private var notifs: LoadState<[NotificationOut]> = .loading
    @State private var supportTickets: LoadState<[SupportTicketOut]> = .loading
    @State private var inboxCounts: LoadState<InboxCountsOut> = .loading
    @ObservedObject private var inboxRefresh = InboxRefresh.shared
    @State private var shellMembers: LoadState<[MemberDto]> = .loading
    /// People of the last list that are shared from another family.
    @State private var sharedIds: Set<String> = []
    @State private var realtime: RealtimeClient?
    @State private var sidebarSelection: String?
    // Focus handoff for this shell session (twin: Android MainShell's
    // ProvideFocusHandoff keyed by user/unit/session). A new login or family gets a fresh host, so
    // no pending return crosses a session boundary.
    @State private var focusHost = FocusHandoffHost()
    @StateObject private var addAnchor = FocusAnchor()
    @StateObject private var menuAnchor = FocusAnchor()
    @StateObject private var quickAddPresentation = FocusPresentation()
    @StateObject private var dosePresentation = FocusPresentation()
    @StateObject private var intimacyPresentation = FocusPresentation()
    @StateObject private var voicePresentation = FocusPresentation()
    @StateObject private var menuPresentation = FocusPresentation()

    @ObservedObject private var pendingNav = PendingNav.shared
    @ObservedObject private var activePerson = ActivePerson.shared
    @ObservedObject private var membersRefresh = MembersRefresh.shared
    @ObservedObject private var supportRefresh = SupportRefresh.shared
    @ObservedObject private var offlineState = OfflineState.shared

    @ObservedObject private var keyPrompt = VaultUnlockPrompt.shared

    private var editable: Bool { canEdit(session) }
    /// Nothing can be added to a family whose key this login doesn't hold.
    private var canAdd: Bool {
        editable && familyKeyBlock(session.activeFamilyId) == nil && !nobodyKnown(session)
            // Once the people are read, there must be somebody to add for.
            && (selectableMembers == nil || quickAddSubject != nil)
    }
    private var selfId: String? { session.selfMemberId }
    /// The people to choose from. Still loading while nobody is chosen and the login's own person
    /// isn't known (`selfPending`).
    private var selectableMembers: [MemberDto]? {
        nobodyKnown(session) ? nil : shellMembers.value
    }
    // Solo declutter (UI/Capabilities.swift): a 1-seat unit holding just one person gets
    // "My profile" instead of a People list/tree — the menu relabels the entry and the
    // People route redirects straight to that person. Twin: web AppShell + PeoplePage.
    private var soloPeople: Bool { soloMembers(session.usage) }
    /// The redirect target for the People route when solo — the roster's single member's
    /// id, or nil (not solo / roster still loading / more than one person → no redirect).
    private var soloPeopleOnlyId: String? {
        guard soloPeople, let list = shellMembers.value, list.count == 1 else { return nil }
        return list.first?.id
    }
    /// Who a quick-add reading / dose / medication is for: the header's active person when the
    /// roster has them (what every page is showing), else the signed-in user's own person. Never
    /// someone shared from another family: nothing can be added for them here.
    /// Intimacy stays self-only. Twin: web QuickActions, android AppRoot quick-add targets.
    private var quickAddSubject: String? {
        guard let members = selectableMembers else {
            // While the people load again: the person in the header, unless the last list had them as shared.
            return activePerson.memberId.flatMap { sharedIds.contains($0) ? nil : $0 } ?? session.defaultPersonId
        }
        return quickAddPerson(members, activeId: activePerson.memberId, selfId: session.defaultPersonId)?.id
    }
    /// Nil while the people aren't loaded, so `sharedIds` keeps what the last list said.
    private var loadedSharedIds: Set<String>? {
        shellMembers.value.map { Set($0.filter { $0.linked_unit_name != nil }.map(\.id)) }
    }
    private var voiceAvailable: Bool {
        canAdd && !session.me.is_demo && session.flag("voice") && quickAddSubject != nil
    }

    /// `launcher`: Add when held; nil from the toolbar mic, whose final close lands on the route heading.
    private func openVoice(autoStart: Bool, from launcher: FocusAnchor? = nil) {
        guard voiceAvailable, let personId = quickAddSubject else { return }
        activePerson.memberId = personId
        voiceAutoStart = autoStart
        focusHost.open(voicePresentation, from: launcher?.target, route: nil)
        voiceOpen = true
    }

    /// The bottom bar's Add: a root launch (no route) whose final close may cross the route its
    /// quick-add pick navigated to. Twin: Android DossierNavigation `AddAction` → `begin(target)`.
    private func openQuickAdd() {
        focusHost.begin(addAnchor.target)
        focusHost.open(quickAddPresentation, from: nil, route: nil)
        quickAddOpen = true
    }

    /// The quick-add / dose sheet has gone: its focus flow closes, then the picked page opens. A
    /// dirty Settings draft holds the navigation behind "Leave/Keep editing", so the routed handoff
    /// is withdrawn first and this dismissal is the flow's final close (back to Add). Twin: Android
    /// `openCaptureDestination` checks the guard before `handoff`; a later Leave is then a plain
    /// navigation whose page heading takes focus.
    private func dismissShellSheet(_ presentation: FocusPresentation) {
        if pendingQuickAdd != nil && vm.settingsDraftGuard.dirty {
            focusHost.withdrawHandoff(from: presentation)
        }
        focusHost.dismissed(presentation)
        issueQuickAdd()
        switch sheetAfterQuickAdd {
        case "dose": doseOpen = true
        case "intimacy": intimacyOpen = true
        default: break
        }
        sheetAfterQuickAdd = nil
    }

    /// Navigate now, or, with a dirty Settings draft, once the closing sheet has gone
    /// (`navigateAfterSheet`), so its "Unsaved changes" alert can show.
    private func navigateClosingSheet(_ route: String) {
        if vm.settingsDraftGuard.dirty { routeAfterSheet = route } else { navigate(route) }
    }

    private func navigateAfterSheet() {
        guard let route = routeAfterSheet else { return }
        routeAfterSheet = nil
        navigate(route)
    }

    /// Cancel every pending return and install a fresh host on the current route (no arrival).
    /// Work through `/outward/pending` for the active family: foreground and unlocked only, a writer
    /// only, never in the background.
    private func prepareOutwardShares() {
        guard outwardPass == nil, !vm.locked, canEdit(session) else { return }
        let familyId = session.activeFamilyId
        guard OutwardShares.sealsOnDevice(familyId) else { return }
        let api = vm.repo.api
        let owner = OutwardShares.GrantOwner(userId: session.me.id, email: session.me.email)
        outwardPass = Task { @MainActor in
            _ = try? await OutwardShares.processPending(api, familyId: familyId, owner: owner)
            outwardPass = nil
        }
    }

    private func replaceFocusHost() {
        focusHost.clear()
        let fresh = FocusHandoffHost()
        fresh.routeChanged(visibleRoute, arrival: false)
        focusHost = fresh
    }
    private var unread: Int { notifs.value?.filter { !($0.read) }.count ?? 0 }
    private var supportUnread: Int { supportTickets.value?.filter(\.unread).count ?? 0 }

    /// Waiting = ready + held + failed; availability changes hide old counts immediately.
    private var inboxWaiting: Int { editable && session.flag("email_in") ? inboxAttentionCount(inboxCounts.value) : 0 }
    private var inboxCountFailed: Bool { editable && session.flag("email_in") && inboxCounts.error != nil }
    private func menuBadge(_ dest: Dest) -> Int {
        if dest == Dest.Support { return supportUnread }
        if dest == Dest.Inbox { return inboxWaiting }
        return 0
    }

    /// Menu destinations with operator flags + user-hidden features applied.
    private var navGroupsVisible: [NavGroup] {
        primaryNavGroups(session.flag, soloPeople, soloUsers(session.usage)) +
            [NavGroup(title: "System", dests: [.Notifications, .Settings, .Help])]
    }

    private var isTop: Bool {
        path.isEmpty
    }

    private var visibleRoute: String { path.last ?? rootRoute }

    private func adoptValidatedMember(from route: String) {
        let ids = shellMembers.value?.map(\.id) ?? []
        guard let memberId = validatedMemberId(from: route, memberIds: ids),
              memberId != activePerson.memberId
        else { return }
        activePerson.memberId = memberId
    }

    // Navigate to a top-level destination, preserving push state semantics like the
    // Android drawer (popUpTo start + launchSingleTop).
    private func goTop(_ dest: String) {
        if vm.settingsDraftGuard.dirty {
            vm.settingsDraftGuard.requestLeave { goTop(dest) }
            return
        }
        path = []
        // A family history keeps its subject: a page opened from it may select someone else.
        rootRoute = dest == Dest.History.route ? routeReplacingMember(dest, with: activePerson.memberId ?? "") ?? dest : dest
        sidebarSelection = navigationOwnerRoute(dest)
        adoptValidatedMember(from: dest)
    }

    /// Route helper handed to screens: top-level routes switch the root, detail
    /// routes push.
    private func navigate(_ route: String) {
        if vm.settingsDraftGuard.dirty {
            vm.settingsDraftGuard.requestLeave { navigate(route) }
            return
        }
        // A second deliberate tap can target the same normalized root after its sheet was
        // cancelled. Give that request a fresh entry while ordinary redraws keep consumption.
        assessmentRequestGeneration = nextAssessmentRequestGeneration(for: route, current: assessmentRequestGeneration)
        adoptValidatedMember(from: route)
        // A relative opened from a family history goes back to it, so that page is pushed.
        if !isFamilyHistoryPersonRoute(route), navGroups.flatMap(\.dests).contains(where: { $0.ownsRoute(route) }) {
            goTop(route)
        } else {
            path.append(route)
        }
    }

    /// The person's Medications / Supplements page with its add dialog open (PendingAdd,
    /// consumed by SupplementsScreen) — quick add's "Medication" and the dose sheet's links.
    /// Queued for `issueQuickAdd`: both are picked inside a sheet.
    private func openAddRegimen(_ kind: String, _ memberId: String?) {
        pendingQuickAdd = (
            dest: memberScopedRoute(
                kind == "medication" ? Dest.Medications.route : Dest.Supplements.route,
                memberId: memberId
            ),
            key: kind
        )
    }

    /// Open the page picked in the ＋ or dose sheet with its add form requested — run as that
    /// sheet's `onDismiss`. An add dialog presented while the sheet is still going away is dropped,
    /// so the form never opened, and on the page already showing its `addOpen` then stayed stuck
    /// on (web: `useDoIntent` re-runs on an already-mounted page).
    private func issueQuickAdd() {
        guard let add = pendingQuickAdd else { return }
        pendingQuickAdd = nil
        PendingAdd.shared.target = add.key
        navigate(add.dest)
    }

    var body: some View {
        Group {
            if sizeClass == .regular {
                splitShell
            } else {
                compactShell
            }
        }
        .dueDoseSheet(vm, session, shellMembers.value ?? [], navigate: navigate)
        // Slim shell-owned banner while reads come from the encrypted offline vault
        // (Android renders it under the top app bar; here it tops the whole shell).
        .safeAreaInset(edge: .top, spacing: 0) {
            let writes = shellCaptures.current(vm.repo).writes
            VStack(spacing: 0) {
                // Viewing the offline copy behind "Update required": its strip replaces the
                // offline banner (never both).
                if clientUpgrade.viewingOffline {
                    UpdateRequiredOfflineBanner()
                } else {
                    OfflineBanner(onRetry: vm.retryOffline, writes: queuedWrites(writes))
                }
                FamilyKeyBanners(repo: vm.repo, session: session, onSecurity: visibleRoute == Dest.Security.route) {
                    navigate(Dest.Security.route)
                }
                PagePrivateOmittedLine(route: visibleRoute, activeId: activePerson.memberId, selfId: selfId)
                    .background(Color.brandBackground)
                // Entries that cannot be opened or read: say so, never "nothing waiting". Not behind
                // "Update required": the update may be what reads them.
                if !clientUpgrade.viewingOffline, let queue = vm.repo.offlineQueue() {
                    UnreadableQueueNotice(queue: queue, state: queue.unreadableNow())
                        .id("\(session.me.id)|\(session.activeFamilyId)")
                }
                StuckWidgetTapsNotice()
                ParkedCaptureNotice(queue: vm.repo.offlineQueue(), writes: writes, familyId: session.activeFamilyId)
                    .id("\(session.me.id)|\(session.activeFamilyId)")
                CaptureFeedback(repo: vm.repo, writes: writes, familyId: session.activeFamilyId,
                    memberId: nil, kinds: ["measurement"], includeConfirmed: true, members: shellMembers.value ?? [])
                    .id("\(session.me.id)|\(session.activeFamilyId)")
            }
        }
        .task(id: "\(session.me.id)|\(session.activeFamilyId)") { await vm.repo.showPrivateOmitted(session) }
        .task(id: "\(session.me.id)|\(session.activeFamilyId)|\(offlineState.offline)|\(vm.locked)|\(keyPrompt.needed(session.activeFamilyId) ?? 0)") {
            if !offlineState.offline, !vm.locked { await checkMissingFamilyKeys(vm.repo, session.activeFamilyId) }
        }
        .task(id: "\(session.selfLocked)|\(session.activeFamilyId)|\(keyPrompt.knows(session.activeFamilyId, epoch: 1))|\(VaultCustody.heldKeyEpoch(session.activeFamilyId) ?? 0)|\(offlineState.offline)|\(vm.locked)") {
            // Until a reload answers, the app goes on without knowing the login's own person.
            // Six tries: a refusal the held key can't answer (a wrong device clock) would never end.
            var wait = OfflinePolicy.recoveryRetryInitial
            guard session.selfLocked, !offlineState.offline, !vm.locked, !keyPrompt.knows(session.activeFamilyId, epoch: 1),
                  VaultCustody.heldKeyEpoch(session.activeFamilyId) != nil else { return }
            for _ in 0..<6 where !Task.isCancelled {
                vm.reloadSession()
                try? await Task.sleep(nanoseconds: UInt64(wait * 1_000_000_000))
                wait = min(wait * 2, OfflinePolicy.recoveryRetryMax)
            }
        }
        .onChange(of: canAdd) { _, can in if !can { quickAddOpen = false } }
        .observeCaptures(vm.repo, shellCaptures, "\(session.me.id)|\(session.activeFamilyId)")
        // "Saved offline — will sync" confirmation from the repository's quick-log path
        // (the Android application-context Toast equivalent).
        .toast(message: $offlineState.toast)
        // Focus: a pick hands the Add launch on — to the dose/intimacy sheet, or (routed)
        // to the page whose form opens next — so nothing focuses Add between presentations; the
        // final presentation's actual dismissal returns to Add, or the heading when Add is gone.
        .sheet(isPresented: $quickAddOpen, onDismiss: { dismissShellSheet(quickAddPresentation) }) {
            QuickAddSheet(
                onPick: { dest, key in
                    pendingQuickAdd = (dest: dest, key: key)
                    focusHost.handoff(from: quickAddPresentation, path: dest)
                    quickAddOpen = false
                },
                selfId: selfId,
                subjectId: quickAddSubject,
                onDose: {
                    focusHost.handoff(from: quickAddPresentation)
                    quickAddOpen = false
                    focusHost.open(dosePresentation, from: nil, route: nil)
                    sheetAfterQuickAdd = "dose"
                },
                onMedication: session.flag("medications") ? {
                    openAddRegimen("medication", quickAddSubject)
                    if let dest = pendingQuickAdd?.dest { focusHost.handoff(from: quickAddPresentation, path: dest) }
                    quickAddOpen = false
                } : nil,
                onIntimacy: session.flag("intimacy_log") ? {
                    focusHost.handoff(from: quickAddPresentation)
                    quickAddOpen = false
                    focusHost.open(intimacyPresentation, from: nil, route: nil)
                    sheetAfterQuickAdd = "intimacy"
                } : nil,
                cycleEnabled: session.flag("cycle")
            )
            .presentationDetents([.medium, .large])
            .focusPresented(quickAddPresentation)
        }
        // Quick add → "Dose": log a dose of something already tracked (not a free-text dose).
        .sheet(isPresented: $doseOpen, onDismiss: { dismissShellSheet(dosePresentation) }) {
            QuickDoseSheet(
                repo: vm.repo,
                session: session,
                defaultMemberId: quickAddSubject,
                onDismiss: { doseOpen = false },
                onAddNew: { kind, memberId in
                    openAddRegimen(kind, memberId)
                    // The add form on that page claims this flow; Add is not focused in between.
                    if let dest = pendingQuickAdd?.dest { focusHost.handoff(from: dosePresentation, path: dest) }
                    doseOpen = false
                }
            )
            .focusPresented(dosePresentation)
        }
        // Retained behind the shell, so an unresolved keyed attempt survives closing the sheet;
        // keyed on its owner only (session generation, login, unit, subject).
        .background {
            if let selfId {
                IntimacyDialog(
                    repo: vm.repo,
                    familyId: session.activeFamilyId,
                    memberId: selfId,
                    memberName: shellMembers.value?.first { $0.id == selfId }?.display_name,
                    onViewHistory: {
                        // A navigation: the history page's heading takes focus, not Add.
                        focusHost.closeForNavigation(intimacyPresentation)
                        intimacyOpen = false
                        // Twins: Android AppRoot.openCaptureDestination ↔ web SettingsDraftGuard route blocking.
                        navigateClosingSheet("intimacy/\(selfId)")
                    },
                    isPresented: $intimacyOpen
                )
                // The dialog presents itself (formPresentation); its sheet's onDismiss is this.
                .focusPresented(intimacyPresentation)
                .environment(\.formSheetOnDismiss, { focusHost.dismissed(intimacyPresentation); navigateAfterSheet() })
                .id("\(vm.repo.tokens.formEpoch())|\(session.me.id)|\(session.activeFamilyId)|\(selfId)|intimacy")
            }
        }
        .background {
            VoiceAssistant(isPresented: $voiceOpen, repo: vm.repo, session: session, autoStart: voiceAutoStart)
                // The assistant presents itself (formPresentation); its sheet's onDismiss is this.
                .focusPresented(voicePresentation)
                .environment(\.formSheetOnDismiss, { focusHost.dismissed(voicePresentation) })
                .id("\(session.me.id)|\(session.activeFamilyId)|voice")
        }
        .onChange(of: voiceOpen) { _, open in if !open { voiceAutoStart = false } }
        // One-time offer to enable biometric unlock after a fresh sign-in.
        .alert(
            "Lock with Face ID?",
            isPresented: Binding(
                // Setup replaces this shell, so the offer waits until it is known whether setup is due.
                get: { vm.offerBiometricSetup && (!welcomeSetupMayBeDue(session) || welcome.isInUse(session.me)) },
                set: { if !$0 { vm.dismissBiometricOffer() } }
            )
        ) {
            Button("Enable") {
                vm.enableBiometric()
                vm.dismissBiometricOffer()
            }
            Button("Not now", role: .cancel) { vm.dismissBiometricOffer() }
        } message: {
            Text(
                "Protect your health data — unlock DossierMD with Face ID or Touch ID. " +
                "Your session is encrypted on this device. You can change this any time in " +
                "Settings → Security."
            )
        }
        .loadTask(id: "\(session.activeFamilyId)-\(notifRefresh)", into: $notifs) {
            try await vm.repo.api.notifications(session.activeFamilyId)
        }
        // Support inbox unread → a menu badge on Support (twin of the web nav badge).
        .loadTask(id: "\(session.activeFamilyId)-\(supportRefresh.version)", into: $supportTickets) {
            if session.flag("support") {
                return (try? await vm.repo.api.supportTickets()) ?? []
            }
            return []
        }
        // Caller-scoped Inbox counts: propagate read failure, never turn it into a zero.
        .loadTask(id: "\(session.me.id)|\(session.activeFamilyId)|\(session.role)|\(session.flag("email_in"))|\(inboxRefresh.version)|\(notifRefresh)", session: session, flags: ["email_in"], currentSession: { vm.currentFeatureSession() }, into: $inboxCounts) {
            if editable && session.flag("email_in") { return try await vm.repo.api.inboxCounts(session.activeFamilyId) }
            return InboxCountsOut()
        }
        // The roster, for the top-bar person switcher. Selection is scoped to the login and
        // family before session publication; loading/failure preserves only that scope's choice.
        .loadTask(id: "\(session.activeFamilyId)-\(membersRefresh.version)", into: $shellMembers) {
            try await vm.repo.api.members(session.activeFamilyId)
        }
        .onChange(of: loadedSharedIds, initial: true) { _, ids in
            if let ids { sharedIds = ids }
        }
        .onChange(of: PersonRoster(ids: shellMembers.value?.map(\.id), selfUnknown: session.selfUnknown), initial: true) { _, roster in
            if let ids = roster.ids, let chosen = activePerson.standInId, !ids.contains(chosen) { activePerson.standInId = nil }
            activePerson.memberId = resolvedActivePerson(
                routeMemberId: explicitMemberId(in: visibleRoute),
                currentMemberId: activePerson.memberId,
                selfMemberId: session.defaultPersonId,
                validMemberIds: roster.ids,
                selectionScope: activePerson.scope,
                sessionScope: PersonSelectionScope(userId: session.me.id, familyId: session.activeFamilyId),
                selfUnknown: roster.selfUnknown
            )
        }
        // The global person switcher owns member scope. Replacing the current route keeps an
        // explicit deep link and its action query in sync with the newly selected person.
        .onChange(of: activePerson.memberId) { _, memberId in
            guard let memberId,
                  // Someone chosen offline comes from the saved copy; the shell's own read may have failed.
                  memberId == activePerson.standInId || shellMembers.value?.contains(where: { $0.id == memberId }) == true,
                  let replacement = routeReplacingMember(visibleRoute, with: memberId),
                  replacement != visibleRoute
            else { return }
            if path.isEmpty {
                rootRoute = replacement
            } else {
                path[path.count - 1] = replacement
            }
            sidebarSelection = navigationOwnerRoute(replacement)
        }
        // Consume a deep-link from a tapped system notification (e.g. "log/<eventId>",
        // "support/<ticketId>", "caregiver", "security"). Validated against the ONLY routes
        // the app emits so a bogus value can never crash the app.
        // Behind the app lock it waits for the unlock.
        .onChange(of: vm.locked ? nil : pendingNav.route, initial: true) { _, target in
            guard let target else { return }
            if let destination = pendingNavDestination(target) {
                navigate(destination)
            }
            pendingNav.route = nil
        }
        #if DEBUG
        .onChange(of: vm.locked ? nil : pendingNav.inAppRoute, initial: true) { _, target in
            guard let target else { return }
            navigate(target)
            pendingNav.inAppRoute = nil
        }
        #endif
        // Live updates over SSE while the app is foregrounded: a `notifications` event
        // pushes immediately (refreshes the bell + local notifications) instead of
        // waiting for the background poll, which stays as the fallback.
        // Behind the app lock nothing runs; the unlock counts as the return.
        .onChange(of: scenePhase == .active && !vm.locked, initial: true) { _, inFront in
            if inFront {
                notifRefresh += 1
                Reminders.pollNow()
                // Offline vault: replay any queued quick-logs + refresh the snapshot
                // (both no-op quickly when online/idle),
                // and re-mint the access token an offline unlock couldn't get.
                OfflineReplay.schedule()
                vm.repo.refreshVaultSoon(session)
                vm.refreshAccessIfMissing()
                prepareOutwardShares()
            }
        }
        // Also as soon as the login's own person becomes known: a session opened without the family's
        // key can't say whose readings they are.
        .onChange(of: scenePhase == .active && !vm.locked && session.selfMemberId != nil, initial: true) { _, ready in
            if ready { vm.autoSyncHealth(session: session) }
        }
        // Only the stream restarts after recovery. The view-model already owns guarded
        // snapshot publication/replay; do not rerun detached foreground snapshot work.
        .onChange(of: RecoveryStreamKey(phase: scenePhase, locked: vm.locked, version: offlineState.recoveryVersion), initial: true) { _, key in
            if key.phase == .active && !key.locked {
                let client = realtime ?? RealtimeClient(api: vm.repo.api)
                realtime = client
                client.connect(onResource: liveUpdate)
            } else {
                realtime?.close()
            }
        }
        // The focus host is NOT cleared here: presenting a `.fullScreenCover` (the workout editor)
        // makes the shell disappear, and its focus flow must survive until that cover's onDismiss.
        // Session boundaries are the session-key onChange below; logout drops this @State.
        // The stream does close with it — a sign-out removes the shell without a scene-phase
        // change — and reopens when the shell is back.
        .onAppear { realtime?.resume(active: scenePhase == .active && !vm.locked, onResource: liveUpdate) }
        .onDisappear { realtime?.pause() }
        // The visible route: a real navigation focuses its heading unless a presentation or a
        // final close owns focus (the first appearance is not an arrival).
        .onChange(of: visibleRoute, initial: true) { old, new in
            focusHost.routeChanged(new, arrival: old != new)
            // Back to a family history: the header names its subject again. Twin: Android MainShell.
            if parseRoute(new).base == Dest.History.route { adoptValidatedMember(from: new) }
        }
        // A new login or family: cancel every pending return and start a fresh host.
        .onChange(of: "\(session.me.id)|\(session.activeFamilyId)") { _, _ in replaceFocusHost() }
        .environment(\.focusHandoff, focusHost)
    }

    /// One live-update resource from the stream.
    private func liveUpdate(_ resource: String) {
        Task { @MainActor in
            // A changed schedule, reminder or person changes the doses the poll schedules.
            if ["supplements", "events", "members"].contains(resource) { Reminders.pollNow() }
            applyMainShellRealtimeResource(resource,
                notifications: { Reminders.pollNow(); notifRefresh += 1 },
                reloadSession: vm.reloadSession, measurements: vm.refreshGlanceSurfaces)
        }
    }

    // MARK: iPhone (compact) — Android chrome: top bar + bottom bar + menu sheet.

    private var compactShell: some View {
        NavigationStack(path: guardedPath) {
            RouteView(route: rootRoute, session: session, navigate: navigate, goTop: goTop, notifChanged: { notifRefresh += 1 }, soloPeopleOnlyId: soloPeopleOnlyId, quickAddSubject: quickAddSubject, assessmentRequestGeneration: assessmentRequestGeneration)
                .environment(\.focusRoute, rootRoute)
                .navigationDestination(for: String.self) { route in
                    RouteView(route: route, session: session, navigate: navigate, goTop: goTop, notifChanged: { notifRefresh += 1 }, soloPeopleOnlyId: soloPeopleOnlyId, quickAddSubject: quickAddSubject, assessmentRequestGeneration: assessmentRequestGeneration)
                        .environment(\.focusRoute, route)
                        .toolbar { topBarActions }
                }
                .toolbar {
                    ToolbarItem(placement: .topBarLeading) {
                        Button {
                            focusHost.open(menuPresentation, from: menuAnchor.target, route: nil)
                            menuOpen = true
                        } label: {
                            Image(systemName: "line.3.horizontal")
                                .frame(minWidth: ACCESSIBLE_TARGET_PT, minHeight: ACCESSIBLE_TARGET_PT)
                                .contentShape(Rectangle())
                        }
                        .accessibilityLabel("Menu")
                        .accessibilityIdentifier("shell-menu")
                        .focusReturnTarget(menuAnchor)
                    }
                    ToolbarItem(placement: .principal) { brandTitle }
                    topBarActions
                }
                .safeAreaInset(edge: .bottom) {
                    AppBottomBar(
                        route: path.last ?? rootRoute,
                        familyLabel: soloPeople ? "My profile" : "Family",
                        onHome: { goTop(Dest.Me.route) },
                        onFamily: { goTop(Dest.People.route) },
                        // Viewers get no quick-add — the centre "＋" is hidden entirely.
                        onAdd: canAdd ? { openQuickAdd() } : nil,
                        onSchedule: { goTop(Dest.Calendar.route) },
                        onMe: {
                            if let selfId { navigate("person/\(selfId)") } else { goTop(Dest.People.route) }
                        },
                        onAddHold: voiceAvailable ? { openVoice(autoStart: true, from: addAnchor) } : nil,
                        addAnchor: addAnchor
                    )
                }
        }
        .sheet(isPresented: $menuOpen, onDismiss: { focusHost.dismissed(menuPresentation); navigateAfterSheet() }) {
            MenuSheet(
                groups: navGroupsVisible,
                route: path.last ?? rootRoute,
                soloPeople: soloPeople,
                supportUnread: supportUnread,
                inboxWaiting: inboxWaiting,
                inboxCountFailed: inboxCountFailed,
                flagOn: { session.flag($0) },
                onNavigate: { r in
                    // A navigation: the destination's heading takes focus, not the Menu button.
                    focusHost.closeForNavigation(menuPresentation)
                    menuOpen = false
                    navigateClosingSheet(r)
                }
            )
            .focusPresented(menuPresentation)
        }
    }

    // Native Back/swipe and the regular-width sidebar use the same draft guard as tabs.
    private var guardedPath: Binding<[String]> {
        Binding(get: { path }, set: { next in vm.settingsDraftGuard.requestLeave { path = next } })
    }
    private var guardedSidebarSelection: Binding<String?> {
        Binding(get: { sidebarSelection }, set: { selected in
            guard let selected else { return }
            goTop(selected)
        })
    }

    // MARK: iPad (regular) — sidebar with the same grouped destinations.

    private var splitShell: some View {
        NavigationSplitView {
            List(selection: guardedSidebarSelection) {
                ForEach(Array(navGroupsVisible.enumerated()), id: \.offset) { _, group in
                    Section {
                        ForEach(group.dests) { dest in
                            if dest.hub.isEmpty {
                                // Solo declutter: the People entry reads "My profile" (its route
                                // lands on that person's page anyway). Twin: Android drawer.
                                Label(dest == Dest.People && soloPeople ? "My profile" : dest.label, systemImage: dest.icon)
                                    .badge(menuBadge(dest))
                                    .accessibilityLabel(dest == Dest.Inbox && inboxWaiting > 0
                                        ? "Inbox, \(waitingLabel(inboxWaiting))"
                                        : (dest == Dest.People && soloPeople ? "My profile" : dest.label))
                                    .tag(dest.route)
                                if dest == Dest.Inbox && inboxCountFailed { InboxCountError() }
                            } else {
                                DisclosureGroup {
                                    ForEach(dest.hub.filter { session.flag($0.flag) }, id: \.route) { child in
                                        Label(child.label, systemImage: child.icon)
                                            .tag(child.route)
                                    }
                                } label: {
                                    Label(dest.label, systemImage: dest.icon)
                                }
                            }
                        }
                    } header: {
                        if let title = group.title { Text(title) }
                    }
                }
            }
            .safeAreaInset(edge: .bottom) {
                Button("More features") { goTop("settings?panel=features") }
                    .padding().frame(maxWidth: .infinity)
            }
            .navigationTitle("DossierMD")
        } detail: {
            NavigationStack(path: guardedPath) {
                RouteView(route: rootRoute, session: session, navigate: navigate, goTop: goTop, notifChanged: { notifRefresh += 1 }, soloPeopleOnlyId: soloPeopleOnlyId, quickAddSubject: quickAddSubject, assessmentRequestGeneration: assessmentRequestGeneration)
                    .environment(\.focusRoute, rootRoute)
                    .navigationDestination(for: String.self) { route in
                        RouteView(route: route, session: session, navigate: navigate, goTop: goTop, notifChanged: { notifRefresh += 1 }, soloPeopleOnlyId: soloPeopleOnlyId, quickAddSubject: quickAddSubject, assessmentRequestGeneration: assessmentRequestGeneration)
                            .environment(\.focusRoute, route)
                            .toolbar { topBarActions }
                    }
                    .toolbar { topBarActions }
            }
        }
    }

    private var brandTitle: some View {
        HStack(spacing: 8) {
            HStack(spacing: 0) {
                Text("Dossier").font(.headline.weight(.bold))
                Text("MD").font(.headline.weight(.bold)).foregroundStyle(Color.brandPrimary)
            }
            if !editable { ViewOnlyBadge() }
        }
    }

    @ToolbarContentBuilder
    private var topBarActions: some ToolbarContent {
        ToolbarItemGroup(placement: .topBarTrailing) {
            // A relative opened from a family history is not the selection. Twin: Android showsShellPersonChip.
            if !isFamilyHistoryPersonRoute(visibleRoute) {
                PersonSwitcher(
                    repo: vm.repo,
                    familyId: session.activeFamilyId,
                    members: selectableMembers ?? [],
                    selectedId: activePerson.memberId,
                    onSelect: { activePerson.memberId = $0 }
                )
            }
            // Speak a quick log ("I took my vitamin D", "weight is 82 kilos"). On-device
            // speech → confirm card → apply. Editors only; hidden in demo / when off.
            if voiceAvailable {
                Button {
                    openVoice(autoStart: false)
                } label: {
                    Image(systemName: "mic")
                }
                .accessibilityLabel("Voice log")
            }
            Button {
                navigate("notifications")
            } label: {
                Image(systemName: "bell")
                    .overlay(alignment: .topTrailing) {
                        if unread > 0 {
                            Text(unread > 99 ? "99+" : "\(unread)")
                                .font(.system(size: 9, weight: .bold))
                                .foregroundStyle(Color.brandDestructiveFg)
                                .padding(.horizontal, 4)
                                .padding(.vertical, 1)
                                .background(Color.brandDestructive, in: Capsule())
                                .offset(x: 8, y: -8)
                        }
                    }
            }
            .accessibilityLabel(unread > 0 ? "Notifications, \(unread) unread" : "Notifications")
        }
    }
}

/// The menu's failed Inbox count: a missing badge would read as "nothing waiting".
private struct InboxCountError: View {
    var body: some View {
        PollReadError(message: "Couldn't load your Inbox count.", checking: false, retryLabel: "Try again",
                      onRetry: { InboxRefresh.shared.bump() })
    }
}

/// The grouped destination menu — compact-width stand-in for the Android drawer.
private struct MenuSheet: View {
    let groups: [NavGroup]
    let route: String?
    let soloPeople: Bool // relabel the People entry "My profile" (solo declutter)
    let supportUnread: Int
    let inboxWaiting: Int
    let inboxCountFailed: Bool
    let flagOn: (String) -> Bool
    let onNavigate: (String) -> Void

    var body: some View {
        NavigationStack {
            List {
                ForEach(Array(groups.enumerated()), id: \.offset) { _, group in
                    Section {
                        ForEach(group.dests) { dest in
                            if dest.hub.isEmpty {
                                menuRow(dest)
                                // Its own row: a Retry inside the Inbox button would open the Inbox.
                                if dest == Dest.Inbox && inboxCountFailed { InboxCountError() }
                            } else {
                                MenuHubGroup(dest: dest, route: route, flagOn: flagOn, onNavigate: onNavigate)
                            }
                        }
                    } header: {
                        if let title = group.title { Text(title) }
                    }
                }
            }
            .safeAreaInset(edge: .bottom) {
                Button("More features") { onNavigate("settings?panel=features") }
                    .padding().frame(maxWidth: .infinity)
            }
            .navigationTitle("DossierMD")
            .navigationBarTitleDisplayMode(.inline)
        }
    }

    private func menuRow(_ dest: Dest) -> some View {
        Button {
            onNavigate(dest.route)
        } label: {
            HStack {
                Label(dest == Dest.People && soloPeople ? "My profile" : dest.label, systemImage: dest.icon)
                    .foregroundStyle(dest.ownsRoute(route) ? Color.brandPrimary : Color.primary)
                Spacer()
                if dest == Dest.Support && supportUnread > 0 {
                    Text(supportUnread > 99 ? "99+" : "\(supportUnread)")
                        .font(.caption2.weight(.bold))
                        .foregroundStyle(Color.brandDestructiveFg)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Color.brandDestructive, in: Capsule())
                }
                if dest == Dest.Inbox && inboxWaiting > 0 {
                    Text(inboxWaiting > 99 ? "99+" : "\(inboxWaiting)")
                        .font(.caption2.weight(.bold))
                        .foregroundStyle(Color.brandDestructiveFg)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Color.brandDestructive, in: Capsule())
                        .accessibilityLabel(waitingLabel(inboxWaiting))
                }
            }
        }
    }
}

/// A collapsible hub sub-menu — one parent row that expands to its child pages and
/// auto-opens when a child route is active. Mirrors the web sidebar's HubGroup.
private struct MenuHubGroup: View {
    let dest: Dest
    let route: String?
    let flagOn: (String) -> Bool
    let onNavigate: (String) -> Void
    @State private var open = false

    private var children: [HubChild] { dest.hub.filter { flagOn($0.flag) } }
    private var childActive: Bool {
        let owner = navigationOwnerRoute(route)
        return children.contains { $0.route == owner }
    }

    var body: some View {
        DisclosureGroup(isExpanded: $open) {
            ForEach(children, id: \.route) { child in
                Button {
                    onNavigate(child.route)
                } label: {
                    Label(child.label, systemImage: child.icon)
                        .foregroundStyle(
                            navigationOwnerRoute(route) == child.route ? Color.brandPrimary : Color.primary
                        )
                }
            }
        } label: {
            Label(dest.label, systemImage: dest.icon)
                .foregroundStyle(childActive ? Color.brandPrimary : Color.primary)
        }
        .onAppear { if childActive { open = true } }
        .onChange(of: childActive) { _, active in
            // Keep the hub open when navigation lands on a child from elsewhere.
            if active { open = true }
        }
    }
}

/// Top-bar person switcher — the single place to pick the active person. Shows the
/// active member's avatar + first name; hidden when the family has only one tracked
/// person. Mirrors the web header switcher.
struct PersonSwitcher: View {
    let repo: DossierMDRepository
    let familyId: String
    let members: [MemberDto]
    let selectedId: String?
    let onSelect: (String) -> Void

    var body: some View {
        if members.count >= 2 {
            let active = members.first { $0.id == selectedId } ?? members[0]
            Menu {
                ForEach(livingFirst(members)) { m in
                    Button {
                        onSelect(m.id)
                    } label: {
                        if m.id == active.id {
                            Label(personLabel(m), systemImage: "checkmark")
                        } else {
                            Text(personLabel(m))
                        }
                    }
                }
            } label: {
                HStack(spacing: 6) {
                    MemberAvatar(
                        repo: repo, familyId: familyId, memberId: active.id,
                        name: active.display_name, hasPhoto: active.has_photo, size: 28,
                        photoScanStatus: active.photo_scan_status
                    )
                    Text(active.display_name.components(separatedBy: " ").first ?? active.display_name)
                        .font(.subheadline.weight(.semibold))
                    Image(systemName: "chevron.down")
                        .font(.caption2)
                }
            }
            .accessibilityLabel("Switch person, currently \(active.display_name)")
        }
    }
}

/// The bottom navigation bar — Home · Family · ＋ · Schedule · Me. The centre ＋ is a
/// raised, primary-coloured action: tap opens the quick-add sheet, hold opens listening voice
/// capture when available (compact-only chrome; iPad keeps its sidebar).
struct AppBottomBar: View {
    let route: String?
    let familyLabel: String // "Family", or "My profile" when solo (matches the menu entry)
    let onHome: () -> Void
    let onFamily: () -> Void
    let onAdd: (() -> Void)? // nil = hide the centre "＋" (read-only viewer)
    let onSchedule: () -> Void
    let onMe: () -> Void
    var onAddHold: (() -> Void)? = nil
    /// Add's focus anchor: a final close of the quick-add chain returns here.
    var addAnchor: FocusAnchor? = nil

    var body: some View {
        // Exactly one item is selected for a route, nested routes included; Add never is.
        let selected = bottomBarSelection(route)
        HStack(alignment: .center) {
            BottomItem(icon: "house", label: "Home", selected: selected == .home, onClick: onHome)
            BottomItem(icon: "person.2", label: familyLabel, selected: selected == .family, onClick: onFamily)
            // Prominent centre action (kept as an empty slot for viewers so the bar
            // layout holds).
            ZStack {
                if let onAdd {
                    Button(action: onAdd) {
                        Image(systemName: "plus")
                            .font(.system(size: 22, weight: .semibold))
                            .foregroundStyle(Color.brandPrimaryFg)
                            .frame(width: 48, height: 48)
                            .background(Color.brandPrimary, in: RoundedRectangle(cornerRadius: 16))
                            .contentShape(Rectangle())
                    }
                    .highPriorityGesture(
                        LongPressGesture(minimumDuration: 0.5)
                            .exclusively(before: TapGesture())
                            .onEnded { gesture in
                                switch gesture {
                                case .first:
                                    UIImpactFeedbackGenerator(style: .light).impactOccurred()
                                    (onAddHold ?? onAdd)()
                                case .second:
                                    onAdd()
                                }
                            }
                    )
                    .accessibilityLabel("Add")
                    .accessibilityIdentifier("shell-add")
                    .accessibilityAction(named: "Speak to log") {
                        UIImpactFeedbackGenerator(style: .light).impactOccurred()
                        (onAddHold ?? onAdd)()
                    }
                    .focusReturnTarget(addAnchor)
                }
            }
            .frame(maxWidth: .infinity)
            BottomItem(icon: "calendar", label: "Schedule", selected: selected == .schedule, onClick: onSchedule)
            BottomItem(icon: "person", label: "Me", selected: selected == .me, onClick: onMe)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 6)
        .background(
            Color.brandCard
                .shadow(color: .black.opacity(0.08), radius: 6, y: -2)
                .ignoresSafeArea(edges: .bottom)
        )
        .overlay(alignment: .top) {
            Rectangle().fill(Color.brandBorder).frame(height: 0.5)
        }
    }
}

private struct BottomItem: View {
    let icon: String
    let label: String
    let selected: Bool
    let onClick: () -> Void

    var body: some View {
        Button(action: onClick) {
            VStack(spacing: 2) {
                Image(systemName: icon)
                    .font(.system(size: 20))
                Text(label)
                    .font(.caption2)
            }
            .foregroundStyle(selected ? Color.brandPrimary : Color.brandMutedFg)
            // The 44 pt hit frame is inside the label, so the measured frame is the real one.
            .frame(maxWidth: .infinity, minHeight: ACCESSIBLE_TARGET_PT)
            .contentShape(Rectangle())
        }
        .accessibilityLabel(label)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

/// The "＋" quick-add sheet — log the things people track most often (food & workouts are
/// first-class here). Food and workouts preselect the signed-in user's own profile; a reading,
/// a dose and a new medication are for the header's active person ([subjectId]).
struct QuickAddSheet: View {
    let onPick: (_ route: String, _ key: String) -> Void
    let selfId: String?
    /// The member-scoped logs' subject — the header's active person (else the caller's own).
    var subjectId: String? = nil
    /// Opens the tracked-dose sheet (Screens/QuickDoseSheet.swift).
    let onDose: () -> Void
    /// Opens the add-medication flow on the Medications page; nil hides the card.
    var onMedication: (() -> Void)? = nil
    var onIntimacy: (() -> Void)? = nil
    /// Offers "Cycle day" — the SUBJECT's day editor (CycleScreen consumes "cycle"). Unlike
    /// Intimacy it follows the header's person, so another adult's day can be logged. Twin:
    /// android ui/QuickAddTargets.kt, web QuickActions "cycle".
    var cycleEnabled: Bool = false
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        let me = selfId
        let subject = subjectId ?? selfId
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                Text("Log something")
                    .font(.title3.weight(.semibold))
                    .fontDesign(.serif)
                    .padding(.top, 4)
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 220))], spacing: 12) {
                    QuickAddCard(tone: .TEAL, icon: "waveform.path.ecg", title: "Measurement", subtitle: "BP, weight…") {
                        onPick(subject.map { "measurements/\($0)" } ?? Dest.Measurements.route, "measurement")
                    }
                    QuickAddCard(tone: .SAGE, icon: "fork.knife", title: "Food", subtitle: "Log a meal") {
                        onPick(subject.map { "nutrition/\($0)" } ?? Dest.Nutrition.route, "food")
                    }
                    QuickAddCard(tone: .OCHRE, icon: "dumbbell", title: "Workout", subtitle: "Strength, cardio") {
                        onPick(subject.map { "exercise/\($0)" } ?? Dest.Exercise.route, "workout")
                    }
                    QuickAddCard(tone: .STEEL, icon: "doc.text", title: "Document", subtitle: "Upload or scan") {
                        onPick(Dest.Documents.route, "document")
                    }
                    QuickAddCard(tone: .PLUM, icon: "moon.zzz", title: "Sleep", subtitle: "Last night") {
                        onPick(subject.map { "sleep/\($0)" } ?? Dest.Sleep.route, "sleep")
                    }
                    QuickAddCard(tone: .CLAY, icon: "pills", title: "Dose", subtitle: "Med or supp.", onClick: onDose)
                    if cycleEnabled {
                        QuickAddCard(tone: .PLUM, icon: "drop", title: "Cycle day", subtitle: "Period, symptoms, intimacy") {
                            onPick(subject.map { "cycle/\($0)" } ?? Dest.Cycle.route, "cycle")
                        }
                    }
                    if let onMedication {
                        QuickAddCard(tone: .CLAY, icon: "pill", title: "Medication", subtitle: "Add a new one") {
                            onMedication()
                        }
                    }
                    if let onIntimacy, me != nil {
                        QuickAddCard(tone: .PLUM, icon: "heart", title: "Intimacy", subtitle: "Protected / not") {
                            onIntimacy()
                        }
                    }
                }
            }
            .padding(.horizontal, 20)
            .padding(.bottom, 24)
        }
        .presentationDragIndicator(.visible)
    }
}

private struct QuickAddCard: View {
    let tone: Tone
    let icon: String
    let title: String
    let subtitle: String
    let onClick: () -> Void

    var body: some View {
        Button(action: onClick) {
            HStack(spacing: 10) {
                Image(systemName: icon)
                    .font(.system(size: 16))
                    .foregroundStyle(toneColor(tone))
                    .frame(width: 36, height: 36)
                    .background(toneTint(tone), in: RoundedRectangle(cornerRadius: 10))
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 1) {
                    Text(title)
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(Color.primary)
                    Text(subtitle)
                        .font(.footnote)
                        .foregroundStyle(Color.brandMutedFg)
                        .lineLimit(1)
                }
                Spacer(minLength: 0)
            }
            .padding(14)
            .background(
                RoundedRectangle(cornerRadius: 14)
                    .fill(Color.brandCard)
                    .overlay(RoundedRectangle(cornerRadius: 14).stroke(Color.brandBorder, lineWidth: 1))
            )
        }
        .buttonStyle(.plain)
    }
}
