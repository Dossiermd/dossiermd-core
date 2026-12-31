import SwiftUI
import PhotosUI

// Port of android ui/PersonScreen.kt — the screen, the profile-photo header, and the
// share/invite dialogs. The per-person health sections live in Screens/PersonSections.swift
// (the Kotlin file split in two to stay reviewable); the shared chart block
// (MeasurementChart + helpers) was already ported to UI/MeasurementChart.swift and is
// NOT redefined here.

/// Per-person detail — the read-only mirror of the web PersonPage: profile header
/// plus records, measurements (with a trend chart), lab results, and relationships.
/// All served by existing read endpoints; everything is decrypted server-side.
struct PersonScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    let memberId: String
    let onBack: () -> Void
    var onOpenCollection: (String) -> Void = { _ in }
    var onOpenDocument: (String) -> Void = { _ in }
    var onOpenConnections: () -> Void = {}
    var onOpenSleep: (String) -> Void = { _ in }
    var onOpenCycle: (String) -> Void = { _ in }
    var onOpenNutrition: (String) -> Void = { _ in }
    var onOpenExercise: (String) -> Void = { _ in }
    var onOpenMeasurements: (String) -> Void = { _ in }
    var onOpenLabs: (String) -> Void = { _ in }
    var onOpenHub: (String) -> Void = { _ in }
    var onOpenHubs: (String) -> Void = { _ in }
    var onOpenAllergies: (String) -> Void = { _ in }
    var onOpenGrowth: ((String) -> Void)? = nil
    var onOpenAssistant: (String) -> Void = { _ in }
    var onBackToPeople: () -> Void = {}
    /// A relative inspected from family history shows "Back to {name}'s family history"
    /// (calling `onBack`) above the profile. Twin: Android PersonScreen `contextBackLabel`.
    var historySubjectId: String? = nil

    /// The person's Growth screen, when reachable: a known child's BMI note links there.
    private var growthOpener: (() -> Void)? {
        guard let onOpenGrowth, session.flag("growth") else { return nil }
        let id = memberId
        return { onOpenGrowth(id) }
    }

    @State private var editMemberOpen = false
    @State private var addRelOpen = false
    @State private var relationshipDraftRevision = 0
    @State private var shareReportOpen = false
    @State private var loginAccessOpen = false
    @State private var claimGrantOpen = false
    @State private var claimSelfOpen = false
    @State private var intakeWizardOpen = false
    @State private var intakeDraftRevision = 0
    @State private var intakeLinkOpen = false
    // Bumped after an intake is applied (local wizard or an approved review) so the person's
    // health sections reload — a whole batch of records/meds/demographics may have landed.
    @StateObject private var actions = ActionWrites()
    @State private var intakeRefresh = 0
    @State private var deleteError: String? = nil
    @State private var deletionRequestId: String?
    // The edit sheet swaps to the password confirm before a person is deleted.
    @State private var deleteConfirm = false
    @State private var deleteRel: RelationshipOut? = nil
    @State private var parentLinksLeft = false
    @State private var memberRefresh = 0
    @State private var relRefresh = 0
    @State private var member: LoadState<MemberDto> = .loading
    /// The person DossierMD itself refused (gone, or not allowed): no saved copy may stand in until
    /// a read of them succeeds.
    @State private var refusedMemberId: String? = nil
    /// DossierMD's own answer outranks whatever is on screen or saved.
    /// TWIN: Android PersonScreen `notFound` ↔ web PersonPage `serverSaidNo`.
    private var notFound: Bool { refusedMemberId == memberId }
    @State private var observedMembers: LoadState<ObservedRead<[MemberDto]>> = .loading
    private var members: LoadState<[MemberDto]> { observedMembers.map(\.value) }
    @State private var rels: LoadState<[RelationshipOut]> = .loading
    @State private var toast: String? = nil

    private var repo: DossierMDRepository { vm.repo }
    private var fid: String { session.activeFamilyId }
    private var editable: Bool { canEdit(session) } // read-only viewers get no write affordances
    private var canMoveOut: Bool {
        guard let m = member.value, m.user_id != nil else { return false }
        return m.user_id == session.me.id && m.linked_unit_name == nil
    }

    var body: some View {
        let m = notFound ? nil : member.value
        // A "shared-in" person (linked from a connected account) only tracks how they relate
        // to you here — their real health data lives in their own account. Hide every health
        // section (records, measurements, labs, documents, supplements); keep header + rels.
        let linked = m?.linked_unit_name != nil

        ScreenColumn(notFound ? "Person" : m?.display_name ?? "Person") {
            if notFound {
                personNotFound
            } else {
                if let historySubjectId,
                   let label = familyHistoryBackLabel(historySubjectId, members: members.value) {
                    Button(label, action: onBack).buttonStyle(.borderless)
                }
                if let m {
                    HStack(alignment: .center, spacing: 12) {
                        // Photo + a camera affordance to set/replace it (hidden for a linked
                        // person — their profile, incl. photo, is managed in their own account).
                        MemberPhotoHeader(
                            repo: repo,
                            familyId: fid,
                            member: m,
                            editable: !linked && editable,
                            onUpdated: { memberRefresh += 1 },
                            onToast: { toast = $0 },
                            onScanPoll: {
                                await scanRefresh($member) { try await repo.api.member(fid, memberId) }
                            }
                        )
                        if editable {
                            Button {
                                editMemberOpen = true
                            } label: {
                                VStack(alignment: .leading, spacing: 2) {
                                    MutedText(memberSubtitle(m))
                                    MutedText("Tap to edit")
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        } else {
                            VStack(alignment: .leading, spacing: 2) {
                                MutedText(memberSubtitle(m))
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                } else if member.error != nil {
                    SectionReadError(message: "Couldn't load this person's profile.") { memberRefresh += 1 }
                }

                if linked {
                    SectionCard {
                        MutedText(
                            "Shared from \(m!.linked_unit_name!) — health details are managed in their own " +
                                "account. Here you only track how they connect to your family."
                        )
                        MutedText(
                            "To remove this person, unlink the accounts on the Connections page — they " +
                                "can't be deleted from here."
                        )
                        Button {
                            onOpenConnections()
                        } label: {
                            Text("Go to Connections").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                    }
                } else {
                    unlinkedContent(m)
                }

                relationshipsCard
            }
        }
        .actionWriteErrors(actions)
        .loadTask(id: "\(memberId)|\(memberRefresh)", into: $member) {
            do {
                let row = try await repo.api.member(fid, memberId)
                if !Task.isCancelled { refusedMemberId = nil }
                return row
            } catch {
                if !Task.isCancelled, OfflinePolicy.isPersonRefusal(error) { refusedMemberId = memberId }
                throw error
            }
        }
        // Another read can meet the refusal, or lift it: the photo-scan poll, the people list, a refresh.
        .onReceive(NotificationCenter.default.publisher(for: .refusedPeopleChanged).receive(on: RunLoop.main)) { _ in
            guard repo.isRefused(session.me.id, fid, memberId) != notFound else { return }
            memberRefresh += 1
        }
        .loadTask(id: "\(fid)|\(relRefresh)|\(memberRefresh)|members", into: $observedMembers) {
            let api = repo.api, family = fid
            return try await withReadObservation { try await api.members(family) }
        }
        .loadTask(id: "\(fid)|\(relRefresh)|rels", into: $rels) { try await repo.api.relationships(fid) }
        .sheet(isPresented: $editMemberOpen, onDismiss: {
            deleteConfirm = false
            if deletionRequestId != nil { deletionRequestId = nil; onBack() }
        }) {
            if let requestId = deletionRequestId {
                ErasureStatusDialog(requestId: requestId, pendingTitle: "This person is being deleted",
                                    completedTitle: "This person has been deleted", load: repo.api.erasureRequest,
                                    onDismiss: { _ in editMemberOpen = false })
            } else if deleteConfirm, let m = member.value {
                PersonDeleteDialog(
                    repo: repo, familyId: fid, memberName: m.display_name,
                    onCancel: { deleteConfirm = false },
                    onDelete: { body in
                        let response = try await boundedFormWrite { [repo] in try await repo.api.deleteMember(fid, memberId, body) }
                        deletionRequestId = response?.request_id
                        if response == nil { editMemberOpen = false; onBack() }
                        memberRefresh += 1
                        MembersRefresh.shared.bump() // person removed → refresh switcher/lists
                        Reminders.pollNow() // their waiting dose notices go too
                    },
                    onDeparture: { message in editMemberOpen = false; deleteError = message },
                    me: session.me
                )
            } else if let m = member.value {
                EditMemberDialog(
                    member: m,
                    onDismiss: { editMemberOpen = false },
                    onSave: { upd in
                        _ = try await repo.api.updateMemberProfile(fid, memberId, upd, previousBirthDate: m.birth_date)
                    },
                    onSaved: {
                        editMemberOpen = false
                        memberRefresh += 1
                        MembersRefresh.shared.bump() // top-bar switcher + member lists pick up the edit
                    },
                    // A linked (shared-in) person can't be deleted here — the Connections
                    // page is the only way to remove them. Hide the in-dialog delete.
                    onDelete: (m.linked_unit_name != nil || m.user_id != nil || !canManage(session)) ? nil : {
                        deleteConfirm = true
                    }
                )
            }
        }
        .background {
            AddRelationshipDialog(
                meId: memberId,
                members: members.value ?? [],
                onDismiss: { addRelOpen = false },
                onSave: { rel, createKey in
                    // A throw keeps the dialog open with its fields and error, for a retry under the
                    // same key (a lost response then replays the edge instead of adding a second).
                    _ = try await repo.api.createRelationship(fid, idempotencyKey: createKey, bodyJson: try formWriteBody(rel))
                    try formWriteCheckCurrent(repo)
                    addRelOpen = false
                    relationshipDraftRevision += 1
                    relRefresh += 1
                },
                writeOwner: formWriteOwner(repo, fid, memberId, "relationships", userId: session.me.id),
                isPresented: $addRelOpen, tokens: vm.repo.tokens)
            .id("\(session.me.id)|\(fid)|\(memberId)|relationship|\(relationshipDraftRevision)")
        }
        .sheet(isPresented: $shareReportOpen) {
            // The ONE doctor-sharing flow, this person preselected (fresh safe sections).
            DoctorSharingFlow(
                repo: repo,
                session: session,
                preset: DoctorSharingPreset(memberId: memberId, sections: nil, conditionIds: [], windowDays: nil),
                onDismiss: { shareReportOpen = false }
            )
        }
        .background {
            if let m = member.value {
                GiveLoginAccessDialog(
                    isPresented: $loginAccessOpen,
                    repo: repo,
                    familyId: fid,
                    memberId: memberId,
                    memberName: m.display_name,
                    emailConfigured: session.me.email_configured,
                    onDismiss: { loginAccessOpen = false }
                )
                .id("\(session.me.id)|\(fid)|\(memberId)|login-invite")
            }
        }
        .sheet(isPresented: $claimGrantOpen) {
            if member.value?.user_id == nil, editable, canManage(session) {
                ClaimGrantDialog(repo: repo, session: session, familyId: fid, memberId: memberId, onDismiss: { claimGrantOpen = false }).id("\(session.me.id)|\(fid)|\(memberId)")
            }
        }
        .sheet(isPresented: $claimSelfOpen) {
            if editable {
                ClaimSelfDialog(repo: repo, familyId: fid, memberId: memberId, onDismiss: { claimSelfOpen = false }, onClaimed: { memberRefresh += 1; MembersRefresh.shared.bump(); vm.reloadSession() }).id("\(session.me.id)|\(fid)|\(memberId)")
            }
        }
        .background {
            if let m = member.value {
                IntakeWizard(
                    isPresented: $intakeWizardOpen,
                    repo: repo,
                    familyId: fid,
                    memberId: memberId,
                    memberName: m.display_name,
                    onDismiss: { intakeWizardOpen = false },
                    onApplied: {
                        intakeWizardOpen = false
                        intakeDraftRevision += 1
                        intakeRefresh += 1
                        memberRefresh += 1
                        MembersRefresh.shared.bump()
                    }
                )
                .id("\(session.me.id)|\(fid)|\(memberId)|intake|\(intakeDraftRevision)")
            }
        }
        .sheet(isPresented: $intakeLinkOpen) {
            if let m = member.value {
                SendIntakeLinkDialog(
                    repo: repo,
                    familyId: fid,
                    memberId: memberId,
                    memberName: m.display_name,
                    onDismiss: { intakeLinkOpen = false }
                )
            }
        }
        .alert(
            "Can't remove this person",
            isPresented: Binding(get: { deleteError != nil }, set: { if !$0 { deleteError = nil } })
        ) {
            if deleteError?.hasPrefix("This person is shared from a connected account.") == true {
                Button("Connections") {
                    deleteError = nil
                    onOpenConnections()
                }
            }
            Button("OK", role: .cancel) {}
        } message: {
            Text(deleteError ?? "")
        }
        .alert(
            "Remove relationship?",
            isPresented: Binding(get: { deleteRel != nil && removalParentLinks.isEmpty }, set: { if !$0 { deleteRel = nil } }),
            presenting: deleteRel
        ) { rel in
            Button("Remove", role: .destructive) {
                actions.run("relationship|\(rel.id)", "Couldn't remove this relationship.", deleting: true) {
                    _ = try await repo.api.deleteRelationship(fid, rel.id)
                } onDone: { relRefresh += 1 }
            }
            Button("Cancel", role: .cancel) {}
        } message: { _ in
            Text("This removes the link, not the person.")
        }
        .sheet(isPresented: Binding(get: { deleteRel != nil && !removalParentLinks.isEmpty }, set: { if !$0 { deleteRel = nil } })) {
            if let rel = deleteRel { removeSiblingDialog(rel) }
        }
        .toast(message: $toast)
    }

    /// The action buttons + health sections shown for a person tracked in THIS family
    /// (everything a linked/shared-in person hides).
    @ViewBuilder private func unlinkedContent(_ m: MemberDto?) -> some View {
        HStack(spacing: 8) {
            if session.flag("assistant") {
                Button("Ask assistant") { onOpenAssistant(memberId) }
                    .buttonStyle(.bordered)
            }
            if editable || m?.is_self == true {
                Menu {
                    if editable {
                        Button("Edit details") { editMemberOpen = true }
                        Button(DoctorSharingCopy.ENTRY) { shareReportOpen = true }
                            .accessibilityIdentifier("doctor.entry")
                        if let m, m.user_id == nil, canManage(session), !soloUsers(session.usage) {
                            Button("Give login access") { loginAccessOpen = true }
                        }
                        if let m, m.user_id == nil, canManage(session) { Button("Allow a login to claim this person") { claimGrantOpen = true } }
                        if let m, m.user_id == nil, session.me.email_status == "verified" { Button("Link my login") { claimSelfOpen = true } }
                        if m != nil { Button("Health-history intake") { intakeWizardOpen = true } }
                        if m != nil && canManage(session) {
                            Button("Send intake questionnaire") { intakeLinkOpen = true }
                        }
                    }
                    if m?.user_id == session.me.id {
                        Button("Leave family…") {
                            vm.leavingFamily = LeaveFamilyDraft(
                                familyId: fid, familyName: session.me.units.first { $0.id == fid }?.name ?? "this family",
                                onLeft: onBack
                            )
                        }
                    }
                } label: { Label("More", systemImage: "ellipsis") }
                .buttonStyle(.bordered)
            }
        }
        if m != nil && canManage(session) {
            // Link-sourced submissions land pending — owner/admin reviews here.
            IntakePendingReviewSection(
                repo: repo,
                session: session,
                familyId: fid,
                memberId: memberId,
                externalRefresh: intakeRefresh,
                onReviewed: {
                    intakeRefresh += 1
                    memberRefresh += 1
                    MembersRefresh.shared.bump()
                }
            )
        }
        // Health sections load their own data, so a linked person never fetches it.
        // Keyed on intakeRefresh so an applied intake (a batch of records/meds/demographics)
        // reloads every section at once.
        PersonHealthSections(
            repo: repo,
            session: session, currentSession: { vm.currentFeatureSession() },
            memberId: memberId,
            memberName: m?.display_name ?? "this person",
            editable: editable,
            actions: actions,
            onOpenCollection: onOpenCollection,
            onOpenDocument: onOpenDocument,
            onOpenSleep: { onOpenSleep(memberId) },
            onOpenCycle: { onOpenCycle(memberId) },
            onOpenNutrition: { onOpenNutrition(memberId) },
            onOpenExercise: { onOpenExercise(memberId) },
            onOpenMeasurements: { onOpenMeasurements(memberId) },
            onOpenLabs: { onOpenLabs(memberId) },
            labsEnabled: session.flag("labs"),
            labExtractionEnabled: session.flag("lab_extraction"),
            imagingViewerEnabled: session.flag("imaging_viewer"),
            onOpenHub: onOpenHub,
            onOpenHubs: onOpenHubs,
            onOpenAllergies: onOpenAllergies,
            onOpenGrowth: growthOpener,
            hubsEnabled: session.flag("condition_hubs"),
            hubBuilderEnabled: hubCanBuild(editable, session.flag("hub_builder"), "resolved"), // fails closed
            geneticsEnabled: session.flag("genetics"),
            treatmentsEnabled: session.flag("treatments"),
            country: session.me.country,
            sex: m?.sex,
            birthYear: m?.birth_year,
            birthDate: m?.birth_date,
            minor: minorIfRead(m),
            emergencyProfile: EmergencyProfile(memberId: memberId, member: m,
                                               roster: observedMembers.value),
            isDeceased: m?.is_deceased == true,
            deceasedOn: m?.deceased_on,
            relRefresh: relRefresh
        )
        // Scoped to family + person: a document filter picked for one person never filters another's.
        .id("\(fid)|\(memberId)|\(intakeRefresh)")
        // Move-out is a rare, heavy account action: only for a LOGIN member (has a user
        // account) and only when the caller may manage that login, OR this is the caller
        // themselves (is_self, per-caller). Kept discreet (low-emphasis text button).
        if let m, canMoveOut {
            Button {
                vm.movingOut = MoveOutDraft(familyId: fid, memberId: memberId, memberName: m.display_name, onMovedOut: onBack)
            } label: {
                Text("Move out to own family")
                    .font(.footnote)
                    .foregroundStyle(Color.brandMutedFg)
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.plain)
        }
    }

    private var personNotFound: some View {
        VStack(spacing: 4) {
            EmptyState(icon: "person.slash", title: "Person not found",
                       description: "They may have been removed, or belong to another family.")
            Button("Back to people", action: onBackToPeople).buttonStyle(.bordered)
        }
        .frame(maxWidth: .infinity)
    }

    /// The parent links a sibling's removal offers too; empty for any other relationship.
    private var removalParentLinks: [RelationshipOut] {
        guard let rel = deleteRel, rel.relation_type == "sibling" else { return [] }
        return sharedParentLinks(rels.value ?? [], memberId, interpretRelation(rel, memberId).1)
    }

    private func removeSiblingDialog(_ rel: RelationshipOut) -> some View {
        let people = members.value ?? []
        return RemoveSiblingDialog(
            parentLinks: removalParentLinks,
            nameOf: { id in people.first { $0.id == id }?.display_name ?? "Unknown" },
            onDismiss: { deleteRel = nil },
            onRemove: { parentIds in
                let api = repo.api, family = fid
                func remove(_ id: String) async throws {
                    do { _ = try await api.deleteRelationship(family, id) }
                    catch { if !OfflinePolicy.isApiRejection(error, statusCodes: [404]) { throw error } }
                }
                try await remove(rel.id)
                parentLinksLeft = false
                for id in parentIds {
                    do { try await remove(id) } catch { try Task.checkCancellation(); parentLinksLeft = true }
                }
            },
            onRemoved: {
                deleteRel = nil
                relRefresh += 1
                if parentLinksLeft { toast = PARENT_LINKS_LEFT }
            }
        )
    }

    private var relationshipsCard: some View {
        SectionCard("Relationships") {
            if editable {
                Button {
                    addRelOpen = true
                } label: {
                    Text("Add relationship").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            if rels.error != nil || members.error != nil {
                SectionReadError(message: "Couldn't load relationships.") { relRefresh += 1 }
            } else if rels.isLoading || members.isLoading {
                ProgressView().controlSize(.small)
            } else {
                let relList = rels.value ?? []
                let mem = members.value ?? []
                let byId = Dictionary(uniqueKeysWithValues: mem.map { ($0.id, $0) })
                let mine = relList.filter { $0.from_member_id == memberId || $0.to_member_id == memberId }
                if mine.isEmpty {
                    MutedText("No relationships recorded.")
                } else {
                    if editable { MutedText("Tap a relationship to remove it.") }
                    ForEach(mine) { rel in
                        let (label, otherId) = interpretRelation(rel, memberId)
                        RowItem(
                            title: byId[otherId]?.display_name ?? "Unknown",
                            subtitle: label,
                            onClick: editable ? { deleteRel = rel } : nil
                        )
                    }
                }
            }
        }
    }
}

/// Label this edge from [meId]'s viewpoint, returning (label, otherMemberId).
private func interpretRelation(_ rel: RelationshipOut, _ meId: String) -> (String, String) {
    let other = rel.from_member_id == meId ? rel.to_member_id : rel.from_member_id
    let label: String
    switch rel.relation_type {
    // parent edge stores from=parent, to=child
    case "parent": label = rel.from_member_id == meId ? "Child" : "Parent"
    case "sibling": label = rel.half ? "Half-sibling" : "Sibling"
    case "partner": label = "Partner"
    default: label = rel.relation_type.prefix(1).uppercased() + rel.relation_type.dropFirst()
    }
    // A non-biological parent/child/sibling link (adoptive/step/social) is shown but
    // is excluded from hereditary reach + relatedness — annotate it. (Ignore for partner.)
    let annotated = (!rel.biological && rel.relation_type != "partner") ? "Adopted \(label)" : label
    return (annotated, other)
}

// --- member photo ----------------------------------------------------------

/// The person's avatar with a camera affordance to set/replace their photo. Picks an
/// image from the photo library (PhotosPicker — parity with Android's gallery picker),
/// uploads it (multipart, re-encrypted server-side), then refreshes the avatar via
/// [onUpdated]. Read-only (no button) when [editable] is false.
private struct MemberPhotoHeader: View {
    let repo: DossierMDRepository
    let familyId: String
    let member: MemberDto
    let editable: Bool
    let onUpdated: () -> Void
    // Hoisted toast sink (the Android version used a global system Toast).
    var onToast: (String) -> Void = { _ in }
    // A silent re-read of the member while the photo is being virus-checked (Android re-calls
    // onUpdated; here that re-keys the member read and would blank the header every 5 s).
    var onScanPoll: @MainActor () async -> Void = {}

    @State private var uploading = false
    // Bump to force MemberAvatar to refetch after an upload (it keys on member id).
    @State private var photoVersion = 0
    @State private var pickedItem: PhotosPickerItem? = nil

    var body: some View {
        ZStack(alignment: .bottomTrailing) {
            // photoVersion in the id forces a refetch after an upload (avatar caches by id).
            MemberAvatar(
                repo: repo,
                familyId: familyId,
                memberId: member.id,
                name: member.display_name,
                hasPhoto: member.has_photo,
                size: 56,
                photoScanStatus: member.photo_scan_status
            )
            .id(photoVersion)
            if editable {
                PhotosPicker(selection: $pickedItem, matching: .images) {
                    ZStack {
                        Circle().fill(Color.brandPrimary)
                        if uploading {
                            ProgressView()
                                .controlSize(.mini)
                                .tint(Color.brandPrimaryFg)
                        } else {
                            Image(systemName: "camera")
                                .font(.system(size: 11))
                                .foregroundStyle(Color.brandPrimaryFg)
                        }
                    }
                    .frame(width: 22, height: 22)
                }
                .disabled(uploading)
                .accessibilityLabel(member.has_photo ? "Change photo" : "Add photo")
            }
        }
        .onChange(of: pickedItem) { _, item in
            guard let item, !uploading else { return }
            uploading = true
            let generation = repo.tokens.formEpoch()
            Task {
                do {
                    guard let bytes = try await item.loadTransferable(type: Data.self) else {
                        throw CocoaError(.fileReadUnknown)
                    }
                    let mime = item.supportedContentTypes.first?.preferredMIMEType
                    let updated = try await repo.uploadMemberPhoto(
                        familyId: familyId,
                        memberId: member.id,
                        filename: "photo.jpg",
                        mime: mime,
                        bytes: bytes
                    )
                    // Only after the server answered: the uploader sees their own photo while it
                    // is still being virus-checked (the server would 409 a fetch until then).
                    // Never after this login ended: sign-out cleared these copies.
                    if updated.photo_scan_status == "pending", repo.tokens.formEpoch() == generation {
                        PendingUploads.shared.put(member.id, bytes: bytes, contentType: mime ?? "image/jpeg")
                    }
                    invalidateMemberAvatar(member.id) // drop the cached photo so the new one loads
                    // Not for a first pending answer: see bumpsPhotoVersion. The member reload below
                    // brings the pending status and the avatar then shows the local copy.
                    if bumpsPhotoVersion(updated.photo_scan_status, member.photo_scan_status) { photoVersion += 1 }
                    onUpdated()
                    onToast("Photo updated")
                } catch {
                    // Through the one mapper: a malware-scan rejection or a 409/410 reads as itself,
                    // and a lost connection as "offline", never a bare "Upload failed.".
                    onToast(friendlyWriteError(error, "Upload failed."))
                }
                uploading = false
                pickedItem = nil
            }
        }
        // While the photo is being virus-checked, re-read the member until the server settles it.
        .scanPolling(member.photo_scan_status == "pending", scope: "\(familyId)|\(member.id)") {
            await onScanPoll()
        }
    }
}

// --- give login access (claim a managed person) ----------------------------

/// Invite a managed person (no login) to claim their record + create their own login.
/// Mirrors the web GiveLoginAccessDialog: enter their email → POST an invitation tied to
/// this member → show the accept link/token to copy or share (the backend also emails it).
private struct GiveLoginAccessDialog: View {
    var isPresented: Binding<Bool>? = nil
    @State private var leaving = false
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let memberName: String
    let emailConfigured: Bool
    let onDismiss: () -> Void

    @State private var email = ""
    @State private var invite: InvitationOut? = nil
    // This dialog's Idempotency-Key (only `submit.key` is used; busy/error stay above so an edit can
    // clear the error): a retry after a lost response replays the invite rather than mailing it twice.
    // It lives in the session's CreateSubmitStore.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    @StateObject private var sharing = RecentAuthState(purpose: "sharing")
    private var inviteOwner: WriteOwner { formWriteOwner(repo, familyId, memberId, "invitations") }
    private var submit: CreateSubmit {
        get { submitStore[inviteOwner] } nonmutating set { submitStore[inviteOwner] = newValue }
    }

    private func create() {
        guard !submit.editsLocked else { return }
        let invitation = InvitationCreate(email: email.trimmingCharacters(in: .whitespaces), role: "member", member_id: memberId)
        do { dispatch(try formWriteSnapshot(invitation, owner: formWriteOwner(repo, familyId, memberId, "invitations"), submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare the invite.")) }
    }
    private func dispatch(_ proposed: WriteSnapshot) {
        guard let frozen = submit.begin(snapshot: proposed) else { return }
        let attempt = submit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen, deadline: SHARING_WRITE_DEADLINE) { snapshot in
                let out = try await sharing.runSharing(repo) { stepUp in
                    try await repo.api.inviteMember(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson, stepUpToken: stepUp)
                }
                guard formWriteCurrent(snapshot, repo: repo) else { throw CancellationError() }
                await MainActor.run { if submit.snapshot == snapshot && submit.attempt == attempt { invite = out } }
                return .SYNCED
            }
            guard familyId == frozen.owner.familyId, formWriteCurrent(frozen, repo: repo),
                  submitStore.settle(frozen, attempt: attempt, result) else { return }
        }
    }

    private func close() {
        if submit.snapshot == nil { email = ""; invite = nil }
        onDismiss()
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        if invite == nil {
                            MutedText(giveLoginIntro(memberName, emailConfigured: emailConfigured))
                            MutedText(familyAccessNote(memberName))
                            Field("Their email", text: Binding(
                                get: { email },
                                set: { email = $0 }
                            ), keyboard: .emailAddress).disabled(submit.editsLocked)
                            FormActionMessage(error: submit.error,
                                onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                                retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
                    onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
                        } else {
                            if let invite { InviteLinkResult(invite: invite, name: memberName) }
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(invite == nil ? "Give \(memberName) login access" : "Invite created")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                if invite == nil {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Cancel") { if submit.unconfirmed { leaving = true } else { close() } }
                            .disabled(submit.saving)
                    }
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Create invite", action: create)
                            .disabled(submit.saving || submit.editsLocked || email.trimmingCharacters(in: .whitespaces).isEmpty)
                    }
                } else {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Done", action: close)
                            .fontWeight(.semibold)
                    }
                }
            }
        }
        .sharingAuthHost(sharing, repo: repo, familyId: familyId)
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(submit.saving || submit.unconfirmed)
        .leaveFormPrompt($leaving, onLeave: close)
        .formPresentation(isPresented)
        // A navigation push hides this retained launcher without retiring its attempt.
        // A person switch hides the attempt (CreateSubmitStore); that person's own retained attempt,
        // if any, reseeds the email.
        .retainsCreateSubmit(owner: inviteOwner, onShow: { restored in
            email = (try? restored?.decoded(InvitationCreate.self))?.email ?? ""
            invite = nil; isPresented?.wrappedValue = false
        })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            email = ""; invite = nil; isPresented?.wrappedValue = false
        }
    }
}

// --- physician report share links ------------------------------------------

// Section keys/labels come from the ONE canonical REPORT_SECTIONS in UI/ReportSections.swift
// (twin of web/src/lib/report.ts), shared with the builder and the break-glass panel.

// The share picker, review and delivery live in the ONE DoctorSharingFlow (UI/DoctorSharingFlow.swift).

/// The show-once URL + password of a just-minted report link — copy (tap) or OS-share. Rendered by
/// the canonical DoctorSharingFlow for person and document shares (one concept, one component). This
/// device built both and the server never holds them, so this is the only time either is shown.
/// TWIN: android `CreatedReportLink`.
struct CreatedReportLink: View {
    let link: OutwardShares.SealedLink
    let onCopied: (String) -> Void

    @MainActor
    private func copy(_ value: String, _ toast: String) {
        copyShareText(value, sensitive: true)
        onCopied(toast)
    }

    var body: some View {
        Divider().overlay(Color.brandBorder)
        MutedText(
            "New link — copy or share it now. For security it's shown only once; " +
                "if lost, revoke it and create a new one."
        )
        RowItem(title: link.url, subtitle: "Tap to copy link", onClick: { copyShareLink(link.url); onCopied("Link copied") })
        ShareSecretButton(value: link.url)
            .font(.subheadline)
        if let pw = link.password {
            RowItem(title: pw, subtitle: "Password · shown only once · tap to copy", onClick: { copy(pw, "Password copied") })
        }
    }
}

// --- log a reading (write) -------------------------------------------------
// Metric + unit metadata is canonical in UI/Metrics.swift (METRIC_OPTIONS / unit options /
// remembered defaults), shared with the Vitals screen and the reminder logging form.
// (parseNumber / measuredAtIso already live in UI/MeasurementChart.swift.)

/// The log dialog's soft confirmation, or nil — a SOFT prompt, never a rejection: the first Save
/// surfaces it, the second commits. An unusual value first, then a reversed blood pressure
/// (diastolic ≥ systolic), then a big jump from `prev`, the series' own previous reading
/// (`bigJumpNote` — "Did you mean 181 lb?"). A reversed normal pair such as 72/118 is called
/// swapped before its low systolic is called unusual.
/// A blank `unit` means canonical. Twin: android `measurementSoftPrompt`, web
/// AddMeasurementDialog `softPrompt`.
func measurementSoftPrompt(
    _ metric: String,
    _ v: Double?,
    _ v2: Double?,
    _ unit: String,
    _ prev: MeasurementOut?,
    _ atMs: Int64,
    _ enteredText: String? = nil
) -> String? {
    if let v, measurementEntryRefusal(metric, v, v2, unit) != nil { return nil }
    let swapped = metric == "blood_pressure" && (v.flatMap { v in v2.map { looksSwapped(v, $0) } } ?? false)
    if swapped, let v, let v2, v2 > v, unusualNote(metric, v2, unit) == nil { return swapPromptText }
    if let v, let unusual = unusualNote(metric, v, unit, enteredText) { return unusual }
    if swapped { return swapPromptText }
    guard let v, let prev, let checked=measurementForComputation(prev) else { return nil }
    let u = unit.trimmingCharacters(in: .whitespaces)
    return bigJumpNote(
        metric, v, u.isEmpty ? nil : u, checked.value, checked.unit, measuredMillis(prev.measured_at), atMs
    )
}

/// The reversed-pair soft prompt, shared by the log and edit dialogs. Twin: android
/// `SWAP_PROMPT`, web AddMeasurementDialog/EditMeasurementDialog `swapPrompt`.
let swapPromptText = "Diastolic is higher than systolic — did you swap them?"

/// The Save button of a dialog with a soft prompt. The prompt is on screen as the user types, so the
/// first tap reads "Save" and only acknowledges it; the button then reads "Save anyway" and the next
/// tap commits. (It used to read "Save anyway" on the tap that did NOT save.) Any edit resets the
/// acknowledgement. Twin: android `softSaveLabel`, web Add/EditMeasurementDialog.
func softSaveLabel(_ prompt: String?, _ confirmed: Bool) -> String {
    prompt != nil && confirmed ? "Save anyway" : "Save"
}

/// The newest of `rows` in `metric`'s series — the reading a new one is compared against. Filtered
/// because rows fetched for a just-switched metric can still be the OLD series' (a first height was
/// compared against the last weight on web). Keep the original newest, including exclusions;
/// measurementSoftPrompt projects it exactly once. Twin: android `previousReading`.
func previousReading(_ rows: [MeasurementOut], _ metric: String) -> MeasurementOut? {
    rows.filter { $0.metric_type == metric }
        .max { measuredMillis($0.measured_at) < measuredMillis($1.measured_at) }
}

/// The editor submits its captured wall clock, never a new timestamp at Save.
/// TWIN: Android ui/AddMeasurementDialog.kt readingTimestamp.
func readingTimestamp(_ date: String, _ time: String, zone: TimeZone = displayZone()) -> String? {
    let formatter = DateFormatter()
    formatter.locale = Locale(identifier: "en_US_POSIX")
    formatter.calendar = Calendar(identifier: .gregorian)
    formatter.timeZone = zone
    formatter.dateFormat = "yyyy-MM-dd'T'HH:mm"
    formatter.isLenient = false
    let text = "\(date)T\(time)"
    guard let instant = formatter.date(from: text), formatter.string(from: instant) == text else { return nil }
    return ISO8601DateFormatter().string(from: instant)
}

private func readingClock(_ capturedAt: Date) -> String {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = displayZone()
    let clock = calendar.dateComponents([.hour, .minute], from: capturedAt)
    return String(format: "%02d:%02d", clock.hour ?? 0, clock.minute ?? 0)
}

// TWIN: web/src/components/AddMeasurementDialog.tsx ↔ Android ui/AddMeasurementDialog.kt.
struct AddMeasurementDialog: View {
    let memberId: String
    let onDismiss: () -> Void
    let onSave: (MeasurementCreate) -> Void
    var editing: MeasurementOut? = nil
    var saving: Bool = false
    var error: String? = nil
    var defaultMetric: String = METRIC_OPTIONS.first!.0
    // When set (e.g. opened from a "log <metric>" reminder), the metric is fixed:
    // the picker is hidden so you can only log the metric the reminder asked for.
    var lockedMetric: String? = nil
    // Pre-filled custom-series name (metric "other") — e.g. from a reminder deep-link.
    var defaultCustom: String = ""
    // Account country — drives the blood-glucose default unit (mg/dL vs mmol/L).
    var country: String? = nil
    // Where the dialog fetches the series' previous reading for the big-jump check.
    // Nil (a preview, a caller without a session) = no jump check; the swap check still runs.
    var repo: DossierMDRepository? = nil
    var familyId: String? = nil
    // The person's existing custom series names (`customMetricNames`), offered as chips under
    // "Other" so a reading joins its series instead of starting a near-duplicate.
    var customSuggestions: [String] = []
    var userId: String? = nil
    var onCreated: (() -> Void)? = nil
    /// One reading or the bounded day sheet, and the launching chart's unit ("" =
    /// unitless; nil = the remembered/account default, applied only to a fresh form).
    var initialMode: MeasurementEntryMode = .single
    var initialUnit: String? = nil
    /// A notification after EACH acknowledged reading, kept-open ones included — never a close.
    var onReadingSaved: (() -> Void)? = nil
    /// The file importer for this person and series when usable here; nil explains why not.
    var importRoute: String? = nil
    var onImport: ((String) -> Void)? = nil
    /// The person's display name, named by the capture line's range editor ("" when the caller has
    /// none). TWIN: Android AddMeasurementDialog `memberName`.
    var memberName: String? = nil
    /// Whose reading this is, when the roster is at hand.
    var member: MemberDto? = nil
    /// The account, for the units of the last readings shown in the measurement list.
    var me: Me? = nil
    // TWIN: Android AddMeasurementDialog saves the attempt beside its fields on recreation. The
    // attempt lives in the session's CreateSubmitStore: a person switch
    // hides an unresolved reading, returning restores it and reseeds the form.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var submit: CreateSubmit {
        get { submitStore[writeOwner, row: editing?.id ?? ""] }
        nonmutating set { submitStore[writeOwner, row: editing?.id ?? ""] = newValue }
    }
    @State private var leaving = false
    @State private var reviewed = false
    private var creates: Bool { editing == nil && onCreated != nil && repo != nil && familyId != nil }
    private var isSaving: Bool { saving || (creates && submit.saving) }
    private var editsLocked: Bool { isSaving || (creates && submit.editsLocked) }
    /// Built by the one owner helper (its userId is the signed-in session's, never the vault scope);
    /// only a repository-less preview falls back to the caller's userId.
    private var writeOwner: WriteOwner {
        if let repo { return formWriteOwner(repo, familyId ?? "", memberId, "measurements", userId: userId) }
        return WriteOwner(epoch: nil, userId: userId ?? "", familyId: familyId ?? "", subjectId: memberId, endpoint: "measurements")
    }
    private var writeClock: RetryClock { repo?.offlineQueue()?.retryClock ?? .system }


    @State private var metric: String
    @State private var customName: String
    // The tile or list row chosen: a series key, where plain "other" is a new series still being named.
    @State private var openedSeries: String
    @State private var pickedSeries: String
    @State private var unit: String
    @State private var value = ""
    @State private var value2 = ""
    @State private var notes = ""
    // TWIN: Android saveable capture/date/time state. SwiftUI @State survives rotation/re-render.
    @State private var capturedAt: Date
    @State private var date: String
    @State private var time: String
    // A time the person picked is never changed; one that is this phone's clock may be put right.
    @State private var typedTime = false
    // Nor one whose clock was changed while the form was open: how long that was is then not known.
    @State private var clockAtOpen: Int64
    @State private var nowMs: Int64
    @State private var confirmedSoft = false
    @State private var mode: MeasurementEntryMode
    // "Save & add another": frozen with the attempt (set only when none is unresolved).
    // "Save & add another": frozen with the attempt beside its CreateSubmitStore entry (not view
    // state), so a hidden-then-restored attempt still keeps it. TWIN: Android rememberSaveable.
    @ObservedObject private var entryMemory = MeasurementEntryMemory.shared
    private var dispositionSlot: String { CreateSubmitStore.slot(writeOwner, row: editing?.id ?? "") }
    private var disposition: MeasurementSaveDisposition {
        get { entryMemory.dispositions[dispositionSlot] ?? .close }
        nonmutating set { entryMemory.dispositions[dispositionSlot] = newValue }
    }
    @State private var savedNote: String? = nil
    // A kept-open save's next reading instant, while the shown date/time still say it.
    @State private var generatedAt: Int64? = nil
    @State private var offsetAt: Int64? = nil
    // The logged series' own newest reading (limit 1) — the big-jump baseline.
    @State private var reference: LoadState<MeasurementReferenceOut?> = .loading
    @State private var prevRows: LoadState<[MeasurementOut]> = .loading
    // What the person measured lately names the shortcut tiles. A failed read leaves the usual three.
    @State private var recentReadings: LoadState<[MeasurementOut]> = .loading
    @FocusState private var valueFocused: Bool

    init(
        memberId: String,
        onDismiss: @escaping () -> Void,
        onSave: @escaping (MeasurementCreate) -> Void,
        editing: MeasurementOut? = nil,
        saving: Bool = false,
        error: String? = nil,
        defaultMetric: String = METRIC_OPTIONS.first!.0,
        lockedMetric: String? = nil,
        defaultCustom: String = "",
        country: String? = nil,
        repo: DossierMDRepository? = nil,
        familyId: String? = nil,
        customSuggestions: [String] = [],
        initialCapturedAt: Date = Date(),
        userId: String? = nil,
        onCreated: (() -> Void)? = nil,
        initialMode: MeasurementEntryMode = .single,
        initialUnit: String? = nil,
        onReadingSaved: (() -> Void)? = nil,
        importRoute: String? = nil,
        onImport: ((String) -> Void)? = nil,
        memberName: String? = nil,
        member: MemberDto? = nil,
        me: Me? = nil
    ) {
        self.memberId = memberId
        self.onDismiss = onDismiss
        self.onSave = onSave
        self.editing = editing
        self.saving = saving
        self.error = error
        self.defaultMetric = defaultMetric
        self.lockedMetric = lockedMetric
        self.defaultCustom = defaultCustom
        self.country = country
        // Omitting these compiles but leaves the jump check unreachable from every call site.
        self.repo = repo
        self.familyId = familyId
        self.customSuggestions = customSuggestions
        self.userId = userId
        self.onCreated = onCreated
        self.initialMode = initialMode
        self.initialUnit = initialUnit
        self.onReadingSaved = onReadingSaved
        self.importRoute = importRoute
        self.onImport = onImport
        self.memberName = memberName
        self.member = member
        self.me = me
        self._mode = State(initialValue: editing == nil ? initialMode : .single)
        let m = editing?.metric_type ?? lockedMetric ?? defaultMetric
        self._metric = State(initialValue: m)
        self._customName = State(initialValue: editing?.custom_metric ?? defaultCustom)
        let series = pickedSeriesKey(m, editing?.custom_metric ?? defaultCustom)
        self._openedSeries = State(initialValue: series)
        self._pickedSeries = State(initialValue: series)
        self._unit = State(initialValue: editing.map { $0.unit ?? "" } ?? initialUnit ?? rememberedUnit(m, country))
        self._value = State(initialValue: editing.map { formatDecimalInput($0.value) } ?? "")
        self._value2 = State(initialValue: editing.flatMap { $0.value2 }.map { formatDecimalInput($0) } ?? "")
        self._notes = State(initialValue: editing?.notes ?? "")
        let captured = editing.map { Date(timeIntervalSince1970: Double(measuredMillis($0.measured_at)) / 1000) } ?? initialCapturedAt
        self._capturedAt = State(initialValue: captured)
        self._date = State(initialValue: isoDate(captured, in: displayZone()))
        self._time = State(initialValue: readingClock(captured))
        let clock = repo?.offlineQueue()?.retryClock ?? .system
        self._nowMs = State(initialValue: clock.wallMs())
        self._clockAtOpen = State(initialValue: clock.wallMs() - clock.monotonicMs())
    }

    private var isBp: Bool { metric == "blood_pressure" || editing?.value2 != nil }
    // "Other" = a free custom series (e.g. "Ketones") named by the user.
    private var isOther: Bool { metric == "other" }
    private var draftError: MeasurementEntryError? {
        value.isEmpty && value2.isEmpty ? nil : measurementDraftError(metric, value, isBp ? value2 : nil, unit)
    }
    private var v: Double? { parseNumber(value) }
    private var v2: Double? { parseNumber(value2) }
    // A create reads its wall time strictly: a DST-gap time is refused, a repeated hour
    // asks which offset. An edit keeps its existing timestamp rules.
    private var timeOptions: [MeasurementEntryTime] { editing == nil ? measurementTimeOptions(date: date, time: time, zone: displayZone()) : [] }
    private var generated: MeasurementEntryTime? {
        generatedAt.map { nextMeasurementTime(savedAtMs: $0, nowMs: $0, zone: displayZone()) }.flatMap { $0.date == date && $0.time == time ? $0 : nil }
    }
    private var createInstant: Int64? {
        if let generated { return generated.instantMs }
        let options = timeOptions
        if options.count == 1 { return options[0].instantMs }
        return options.count == 2 ? options.first { $0.instantMs == offsetAt }?.instantMs : nil
    }
    private var timeError: String? {
        guard editing == nil, generated == nil else { return nil }
        if timeOptions.isEmpty { return MEASUREMENT_TIME_GAP }
        return createInstant == nil ? MEASUREMENT_OFFSET_REQUIRED : nil
    }
    private var timestamp: String? {
        if let editing, date == isoDate(capturedAt, in: displayZone()), time == readingClock(capturedAt) { return editing.measured_at }
        if editing != nil { return readingTimestamp(date, time) }
        return createInstant.map { ISO8601DateFormatter().string(from: Date(timeIntervalSince1970: Double($0) / 1000)) }
    }
    // The server refuses a reading taken in the future. An edit that leaves the stored time alone is
    // not a new claim about when it was taken. TWIN: Android AddMeasurementDialog `futureError`.
    private var takenMs: Int64? { timestamp.flatMap { $0 == editing?.measured_at ? nil : measuredMillis($0) } }
    private var futureError: String? { takenMs.map { $0 > max(nowMs, writeClock.wallMs()) } == true ? MEASUREMENT_FUTURE_TIME : nil }
    private var takenNow: Bool {
        !typedTime && abs(writeClock.wallMs() - writeClock.monotonicMs() - clockAtOpen) <= OfflineQueue.CLOCK_AGREEMENT_MS
    }
    private var valid: Bool {
        v != nil && futureError == nil &&
            (!isBp || (editing != nil && value2.isEmpty) || v2 != nil) && timestamp != nil &&
            (!isOther || !customName.trimmingCharacters(in: .whitespaces).isEmpty)
    }
    // A swapped blood pressure or a big jump / unit slip against the series' own previous
    // reading: a SOFT confirmation, shown as the user types — the first Save acknowledges it,
    // then "Save anyway" commits (`softSaveLabel`). Mirrors web/Android. `previousReading`
    // re-checks the series, belt-and-braces over the loadTask reset.
    private var softPrompt: String? {
        draftError == nil ? measurementSoftPrompt(
            metric, v, isBp ? v2 : nil, unit, editing == nil ? previousReading(prevRows.value ?? [], metric) : nil,
            timestamp.map(measuredMillis) ?? Int64(capturedAt.timeIntervalSince1970 * 1000), value
        ) : nil
    }
    // The draft's own values against the delivered policy of this person, series and
    // proposed date (CaptureRangeContext). Informational only — Save never waits for it.
    private var captureDraft: CaptureDraft? {
        let name = customName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let v, !(isOther && name.isEmpty) else { return nil }
        let trimmedUnit = unit.trimmingCharacters(in: .whitespacesAndNewlines)
        return CaptureDraft(memberId: memberId, metric: metric, customMetric: isOther ? name : nil,
                            unit: trimmedUnit.isEmpty ? nil : trimmedUnit,
                            measuredAt: timestamp ?? ISO8601DateFormatter().string(from: capturedAt),
                            value: v, value2: isBp ? v2 : nil)
    }
    // Any edit that could change the answer asks again (the confirm used to be set once and never
    // cleared, so a still-swapped pair saved on the first tap after any edit).
    private var softKey: String { "\(metric)|\(customName)|\(value)|\(value2)|\(unit)|\(date)|\(time)" }

    private func save() { save(.close) }

    private func save(_ chosen: MeasurementSaveDisposition) {
        guard !editsLocked, valid else { return }
        switch measurementSubmitDecision(draftError, softPrompt, confirmedSoft) {
        case .refused: valueFocused = true; return
        case .confirm: confirmedSoft = true; return
        case .save: break
        }
        let trimmedUnit = unit.trimmingCharacters(in: .whitespacesAndNewlines)
        if metric != "other", !trimmedUnit.isEmpty { rememberUnit(metric, unit) }
        let body = MeasurementCreate(
            member_id: memberId, metric_type: metric, value: v!, value2: isBp ? v2 : nil,
            unit: trimmedUnit.isEmpty ? nil : trimmedUnit, measured_at: timestamp, source: "manual",
            custom_metric: isOther ? customName.trimmingCharacters(in: .whitespacesAndNewlines) : nil,
            notes: notes.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : notes
        )
        guard creates else { onSave(body); return }
        if submit.snapshot == nil { disposition = chosen }
        savedNote = nil
        do {
            let frozen = WriteSnapshot(owner: writeOwner, bodyJson: try captureBodyJson(body),
                key: submit.snapshot?.key ?? submit.key, capturedAtEpochMs: submit.snapshot?.capturedAtEpochMs ?? writeClock.wallMs(), takenNow: takenNow)
            dispatch(frozen)
        } catch { submit.end(error.localizedDescription) }
    }

    // TWIN: Android AddMeasurementDialog. begin is synchronous; Retry never reads edited fields.
    /// The ONE sender for Save and its Retry (a closure, so both resend this exact frozen attempt
    /// through the keyed runner, with the runner's key passed explicitly to the adapter).
    private var dispatch: (WriteSnapshot) -> Void { { proposed in
        guard let repo, let frozen = submit.begin(snapshot: proposed, clock: writeClock) else { return }
        let attempt = submit.attempt, row = editing?.id ?? ""
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { sending in
                try await submitMeasurement(repo, sending, idempotencyKey: sending.key)
            }
            // Same session generation and signed-in user (the one userId source): a vault scope that
            // appears mid-send changes neither, so it never erases the attempt.
            guard !Task.isCancelled, formWriteCurrent(frozen, repo: repo) else {
                submitStore.clear(frozen.owner, row: row); return
            }
            // A send hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard submitStore.settle(frozen, row: row, attempt: attempt, result) else { return }
            if let outcome = result.outcome, result.error == nil { acknowledged(outcome, frozen) }
        }
    } }

    /// CLOSE hands back to the host; ANOTHER keeps person, series and unit, clears the reading and
    /// advances its instant one minute (never past now). A durable capture advances the same way but
    /// says it is waiting to sync. TWIN: Android AddMeasurementDialog `acknowledged`.
    private func acknowledged(_ outcome: QuickLogOutcome, _ frozen: WriteSnapshot) {
        guard disposition == .another else { onReadingSaved?(); onCreated?(); return }
        let savedAt = (try? frozen.decoded(MeasurementCreate.self)).flatMap { $0.measured_at.map(measuredMillis) } ?? writeClock.wallMs()
        let next = nextMeasurementTime(savedAtMs: savedAt, nowMs: writeClock.wallMs(), zone: displayZone())
        disposition = .close
        value = ""; value2 = ""; notes = ""
        date = next.date; time = next.time; generatedAt = next.instantMs
        let note = outcome == .SYNCED ? READING_SAVED_NEXT : READING_SAVED_ON_DEVICE
        savedNote = note
        announce(note)
        valueFocused = true
        onReadingSaved?()
    }

    private func dismiss() {
        guard !isSaving else { return }
        if creates && submit.unconfirmed { leaving = true } else {
            if creates { submit.clear() }
            onDismiss()
        }
    }

    /// A retained reading (its person shown again, or the form reopened) shows exactly what was sent.
    private func reseed(from snapshot: WriteSnapshot) -> Bool {
        guard let sent = try? snapshot.decoded(MeasurementCreate.self) else { return false }
        capturedAt = captureInstant(sent.measured_at) ?? capturedAt
        date = isoDate(capturedAt, in: displayZone())
        time = readingClock(capturedAt)
        metric = sent.metric_type
        customName = sent.custom_metric ?? defaultCustom
        pickedSeries = pickedSeriesKey(metric, customName)
        unit = sent.unit ?? ""
        value = formatDecimalInput(sent.value)
        value2 = sent.value2.map { formatDecimalInput($0) } ?? ""
        notes = sent.notes ?? ""
        typedTime = !snapshot.takenNow
        return true
    }

    private func selectSeries(_ series: String, name: String? = nil) {
        guard !editsLocked, series != pickedSeries || (name != nil && name != customName) else { return }
        let name = name ?? readingSeriesCustom(series)
        pickedSeries = series
        metric = readingSeriesMetric(series)
        customName = name
        // A custom series keeps the unit it was last logged in.
        unit = metric != "other" ? rememberedUnit(metric, country) : (recentReadings.value ?? []).filter { seriesKeyOf($0) == series }
            .max { measuredMillis($0.measured_at) < measuredMillis($1.measured_at) }?.unit ?? ""
        value = ""
        value2 = ""
    }

    var body: some View {
        if creates && mode == .day, let repo, let familyId {
            MeasurementDaySheet(repo: repo, familyId: familyId, owner: writeOwner, clock: writeClock,
                memberId: memberId, metric: metric, customMetric: isOther ? customName : nil, unit: unit,
                initialDate: date, prev: nil, importRoute: importRoute,
                onImport: { route in onImport?(route) }, onDismiss: onDismiss, onDone: { onCreated?() },
                onReadingSaved: { onReadingSaved?() }, onSingle: { mode = .single })
        } else {
            singleBody
        }
    }

    private var saveAnother: some View {
        Button(softPrompt != nil && confirmedSoft ? "Save anyway & add another" : "Save & add another") { save(.another) }
            .frame(minHeight: 44)
            .disabled(!valid || editsLocked || draftError != nil)
            .accessibilityIdentifier("measurement-entry-save-another")
    }

    private var enterSeveral: some View {
        Button("Enter several readings") { mode = .day }
            .frame(minHeight: 44).disabled(submit.snapshot != nil || isSaving)
    }

    private var singleBody: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        DeceasedNotice(person: member)
                        if lockedMetric == nil && editing == nil {
                            MeasurementPicker(
                                opened: openedSeries, picked: pickedSeries,
                                readings: recentReadings.isLoading ? nil : recentReadings.value ?? [],
                                me: me, today: today(),
                                onPick: { selectSeries($0) },
                                onCreate: { selectSeries("other", name: $0) })
                        }
                        if pickedSeries == "other" && lockedMetric == nil && editing == nil {
                            Field("Measurement name", text: $customName, placeholder: "e.g. Ketones, Cravings, Mood (AM)")
                            if !customSuggestions.isEmpty {
                                ChipRow(
                                    options: customSuggestions.map { ($0, customMetricLabel($0)) },
                                    selected: customSuggestions.first { sameMetricName($0, customName) } ?? ""
                                ) { customName = $0 }
                            }
                            MutedText("Reuse the same name to build a series.")
                        }
                        DecimalField(isBp ? "Systolic" : "Value", text: Binding(get: { value }, set: {
                            if measurementValueAllowed(metric, $0) { value = $0 }
                        }), placeholder: "Tap to enter", enabled: !editsLocked, showHint: false) { _, _ in }
                            .focused($valueFocused)
                            .accessibilityIdentifier("measurement-entry-value")
                            .accessibilityHint(draftError?.field == "value" ? draftError!.message : (submit.error ?? error ?? DECIMAL_HINT))
                        if isBp {
                            DecimalField("Diastolic", text: Binding(get: { value2 }, set: {
                                if measurementValueAllowed(metric, $0) { value2 = $0 }
                            }), placeholder: "Tap to enter", enabled: !editsLocked, showHint: false) { _, _ in }
                                .accessibilityHint(draftError?.field == "value2" ? draftError!.message : (submit.error ?? error ?? DECIMAL_HINT))
                        }
                        if (draftError?.message ?? error) != DECIMAL_HINT {
                            Text(DECIMAL_HINT).font(.caption).foregroundStyle(Color.brandMutedFg).accessibilityHidden(true)
                        }
                        // Single-entry CREATE only (never an edit, never the day sheet);
                        // locked with the rest of the form while the reading's save is pending.
                        CaptureRangeContext(repo: repo, familyId: familyId, draft: captureDraft,
                            offerRange: creates ? CaptureRangeOffer(memberId: memberId, memberName: memberName ?? "", enabled: !editsLocked) : nil)
                        // Above the Unit block, so "Did you mean … lb?" sits right above the unit
                        // chips it refers to.
                        if let note = softPrompt {
                            Text(note)
                                .font(.footnote)
                                .foregroundStyle(toneColor(Tone.OCHRE))
                        }
                        if let message = draftError?.message ?? error { WriteErrorText(message: message) }
                        MeasurementUnitField(metric: metric, unit: $unit, enabled: !editsLocked,
                            registry: selectMeasurementRegistry(reference.value ?? nil).registry)
                            .accessibilityIdentifier("measurement-entry-unit")
                            .accessibilityHint(draftError?.field == "unit" ? draftError!.message : (submit.error ?? error ?? ""))
                        // The native date control stands in for web's "Now".
                        DateField("Taken date", value: date,
                                  max: todayAt(writeClock.wallMs(), context: DateFormatPrefs.context)) { date = $0; typedTime = true }
                            .accessibilityIdentifier("measurement-date")
                        TimeField("Taken time", value: time) { time = $0; offsetAt = nil; typedTime = true }
                        if editing == nil && generated == nil && timeOptions.count == 2 {
                            // The repeated hour of a clock change: nothing is chosen for the person.
                            ChipRow(options: timeOptions.map { (String($0.instantMs), "\(fmtTime($0.time)) \(utcOffsetLabel($0.offsetMinutes))") },
                                    selected: offsetAt.map(String.init) ?? "") { offsetAt = Int64($0) }
                                .accessibilityLabel("Time offset")
                        }
                        if let message = timeError ?? futureError { WriteErrorText(message: message) }
                        MultilineField("Notes", text: $notes)
                        if let savedNote { Text(savedNote).font(.callout) }
                        if creates {
                            // Side by side, or stacked where the words need the width.
                            ViewThatFits(in: .horizontal) {
                                HStack { saveAnother; Spacer(minLength: 16); enterSeveral }
                                VStack(alignment: .leading, spacing: 8) { saveAnother; enterSeveral }
                            }
                        }
                    }
                    .disabled(editsLocked)
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(editing != nil ? "Edit reading" : (lockedMetric != nil ? "Log \(prettyMetric(metric, nil))" : "Log a reading"))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: dismiss).disabled(isSaving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    HStack {
                        if softPrompt != nil && confirmedSoft {
                            Button("Go back") { confirmedSoft = false; valueFocused = true }.disabled(editsLocked)
                        }
                        Button(isSaving ? "Saving…" : softSaveLabel(softPrompt, confirmedSoft), action: save)
                            .fontWeight(.semibold)
                            .disabled(!valid || editsLocked || draftError != nil)
                    }
                }
            }
        }
        .safeAreaInset(edge: .bottom) {
            if creates {
                VStack(alignment: .leading, spacing: 8) {
                    FormActionMessage(error: submit.error,
                        onRetry: submit.canRetry ? { if let frozen = submit.snapshot { dispatch(frozen) } } : nil,
                        retryEnabled: !isSaving, failureRevision: submit.failureRevision)
                    if submit.phase == .PARKED {
                        Button("I've checked saved history") { submit.clear(); reviewed = true }.frame(minHeight: 44)
                    }
                    if reviewed { MutedText("Starting a new entry could create a duplicate if the earlier save completed.") }
                }.padding(.horizontal, 16).background(Color.brandCard)
            }
        }
        .leaveFormPrompt($leaving) { submit.clear(); onDismiss() }
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(isSaving || (creates && submit.snapshot != nil))
        // Focus the value field on open so the keyboard is right there to type into.
        .onAppear { valueFocused = true }
        // The series' own previous reading: its all-time newest (a limit alone lifts
        // the server's 90-day default), fetched only for the metrics the jump check covers. A
        // failed fetch just means no check — it never blocks Save.
        .loadTask(id: "\(familyId ?? "")|measurement-reference", into: $reference) {
            guard let repo, familyId != nil else { return nil }
            return try await repo.api.measurementReference()
        }
        .loadTask(id: "\(familyId ?? "")|\(memberId)|recent-series", into: $recentReadings) {
            guard editing == nil, lockedMetric == nil, let repo, let familyId else { return [] }
            // The person's own series over all time: a limit alone lifts the server's 90-day default.
            let index = try await repo.api.measurementIndex(familyId, memberId: memberId).readings
            let own = try await repo.api.measurements(familyId, memberId: memberId, metricType: "other", limit: 200)
            let known = Set(index.map(\.id))
            return index + own.filter { !known.contains($0.id) }
        }
        .loadTask(id: ("\(memberId)|\(metric)|prev") + "|\(displayZone().identifier)", into: $prevRows) {
            guard editing == nil, let repo, let familyId, hasJumpRule(metric) else { return [] }
            return try await repo.api.measurements(familyId, memberId: memberId, metricType: metric, limit: 1)
        }
        .onChange(of: softKey) { _, _ in confirmedSoft = false }
        // The refusal of a future time lifts once that time arrives. Short steps, because a sleep does
        // not count the time a phone spends asleep.
        .task(id: takenMs) {
            guard let takenMs else { return }
            while !Task.isCancelled, takenMs > writeClock.wallMs() {
                try? await Task.sleep(nanoseconds: UInt64(min(max(takenMs - writeClock.wallMs(), 1), 1_000)) * 1_000_000)
            }
            nowMs = writeClock.wallMs()
        }
        // A different person starts a fresh form — unless that person has a retained attempt, which
        // is restored and reseeds the fields (CreateSubmitStore). A different
        // unit or session erases them. TWIN: Android rememberCreateFormMemory(familyId, memberId, …).
        .retainsCreateSubmit(owner: writeOwner, row: editing?.id ?? "", onShow: { restored in
            if let restored, reseed(from: restored) { return }
            capturedAt = Date()
            date = isoDate(capturedAt, in: displayZone())
            time = readingClock(capturedAt)
            typedTime = false
            metric = lockedMetric ?? defaultMetric
            customName = defaultCustom
            openedSeries = pickedSeriesKey(metric, customName)
            pickedSeries = openedSeries
            unit = initialUnit ?? rememberedUnit(metric, country)
            value = ""
            value2 = ""
            notes = ""
        }, onAppearRestored: { _ = reseed(from: $0) })
        // Announced as it appears — web's role="status", Android's polite live region. SwiftUI never
        // reads newly inserted Text out, so VoiceOver heard only the button's label, never why.
        .onChange(of: softPrompt) { _, note in
            if let note { announce(note) }
        }
    }
}


/// Closed registry choices for known metrics; custom series alone admit text. Twins: web/Android.
struct MeasurementUnitField: View {
    let metric: String
    @Binding var unit: String
    var enabled: Bool = true
    var registry: [String: MetricUnitDefinitionOut] = MEASUREMENT_REGISTRY_V1
    var body: some View {
        Group {
            if metric == "other" { Field("Unit", text: $unit) }
            else {
                Picker("Unit", selection: Binding(get: { normaliseMeasurementUnit(metric, unit) ?? unit }, set: { unit = $0 })) {
                    if normaliseMeasurementUnit(metric, unit) == nil { Text(unit).tag(unit).disabled(true) }
                    ForEach(metricUnitOptions(metric, "metric", registry), id: \.self) { u in
                        Text(u.isEmpty ? "No unit" : u).tag(u)
                    }
                }
            }
        }.disabled(!enabled)
    }
}

/// The Person report-link dialog's Create action key. Twin: Android `REPORT_LINK_ACTION`.
let REPORT_LINK_ACTION = "report-link"

// The delete confirm's re-auth line. ↔ web PersonPage / Android ui/PersonScreen.kt.
let PERSON_DELETE_REAUTH = "Deleting a person can't be undone. Enter your password to confirm."

/// Deleting a person re-authenticates like leave (password, code when 2FA is on, owner admission,
/// and the passkey on a passkey-only account). Never queued offline. TWIN: Android PersonScreen.kt
/// remove dialog.
struct PersonDeleteDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberName: String
    let onCancel: () -> Void
    let onDelete: (MemberDeleteRequest) async throws -> Void
    /// A 409 with login departure guidance closes the sheet and says it on the page.
    let onDeparture: (String) -> Void
    /// The signed-in `/me`, so a passkey-only account knows up front (`passkeyNeededUpFront`).
    var me: Me? = nil

    @UntilLock private var password = ""
    @UntilLock private var totpCode = ""
    @State private var busy = false
    @State private var error: String?
    @State private var totpStatus: LoadState<TwoFAStatus> = .loading
    @StateObject private var ownerCode = SigninLinkState()
    @StateObject private var reauth = ReauthPasskeyState()

    private var totpEnabled: Bool { totpStatus.value?.enabled == true }
    private var canSubmit: Bool {
        !busy && !ownerCode.busy && !password.isEmpty &&
            (!totpEnabled || !totpCode.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
    }

    private func remove() {
        guard canSubmit else { return }
        busy = true
        error = nil
        let code = totpCode.trimmingCharacters(in: .whitespacesAndNewlines)
        let request = MemberDeleteRequest(password: password, totp_code: code.isEmpty ? nil : code)
        Task {
            defer { busy = false }
            do {
                try await reauth.send(repo.api, familyId: familyId) { proof in
                    var sending = request
                    sending.passkey_handle = proof?.handle
                    sending.passkey_assertion = proof?.assertion
                    try await ownerCode.perform(repo, sending) { body in try await onDelete(body) }
                }
            } catch is CancellationError {
            } catch {
                if let reauthCopy = reauthRefusalMessage(error) { self.error = reauthCopy; return }
                // TWIN: Android PersonScreen.kt — 409 also carries login departure guidance.
                if let api = error as? ApiError, api.status == 409 {
                    onDeparture(personDepartureMessage(api.body) ?? "Couldn't remove this person.")
                } else {
                    self.error = friendlyWriteError(error, "Couldn't remove this person.")
                }
            }
        }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("This deletes their record and everything recorded against it — measurements, documents, history. It can't be undone.")
                        MutedText(PERSON_DELETE_REAUTH)
                        SecureInput("Your password", text: $password).disabled(busy)
                        if totpEnabled {
                            Field("Authentication code", text: $totpCode, keyboard: .numberPad).disabled(busy)
                        }
                        ReauthPasskeyNote(reauth: reauth)
                        SigninCodeEntry(repo: repo, state: ownerCode, disabled: busy)
                        if let error { WriteErrorText(message: error) }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Remove \(memberName)?")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel", action: onCancel).disabled(busy) }
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "Removing…" : "Remove person", role: .destructive, action: remove)
                        .disabled(!canSubmit)
                }
            }
        }
        .loadTask(id: familyId, into: $totpStatus) { try await repo.api.twofaStatus() }
        .reauthPasskeyUpFront(reauth, me: me, twoFactorEnabled: totpStatus.value?.enabled)
        .interactiveDismissDisabled(busy)
        .onDisappear { ownerCode.clear(); password = ""; totpCode = "" }
    }
}
