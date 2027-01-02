import SwiftUI

// Port of android ui/PeopleDialogs.kt — AddMemberDialog + EditMemberDialog.
// NOTE: AddRelationshipDialog (also in the Kotlin file) was already homed in
// Screens/WriteDialogs.swift by the port plan — it is NOT redefined here.
//
// Presentation: Compose `AlertDialog` forms → `.sheet` content views (PORTING.md); each
// dialog carries its own Cancel / Save chrome so callers just present it.

private let SEXES: [(String, String)] = ["female", "male", "intersex", "unknown"]
    .map { ($0, $0.prefix(1).uppercased() + $0.dropFirst()) }

// The relationship choices, copy and payload are the twin in UI/Relationships.swift.

/// Add a person AND relate them to an existing member in ONE POST /members (like web
/// AddMemberDialog): [onSave] receives the body with its `relationship` already inside and this
/// form's create key, so a failure saves neither. It closes the sheet itself once the person
/// exists; a throw keeps the form open as typed, with the reason, and the retry re-sends the same
/// key — never a second person holding a second seat. The relationship starts unselected and "No
/// relationship recorded" is a deliberate choice; only a validated `defaultAnchorId` is preselected.
/// `title`/`submitLabel` let the family-history capture reuse this one person form.
/// TWIN: Android PeopleDialogs.kt AddMemberDialog.
struct AddMemberDialog: View {
    let tokens: TokenStore
    var isPresented: Binding<Bool>?
    let writeOwner: WriteOwner
    let members: [MemberDto]
    let defaultAnchorId: String?
    let title: String
    let submitLabel: String?
    let onDismiss: () -> Void
    let onSave: @MainActor (FamilyMemberCreate, _ createKey: String) async throws -> Void
    // TWIN: Android PeopleDialogs.kt; connectivity changes gate Save, never the editor identity.
    @ObservedObject private var offline = OfflineState.shared

    @State private var name = ""
    @State private var term = UNSELECTED_RELATIONSHIP
    // Empty until the person picks.
    @State private var pickedAnchor = UNSELECTED_RELATIONSHIP
    @State private var sex = ""
    @State private var birthDate = ""
    @State private var birthYear = ""
    // An explicit "nobody knows when they were born" (web BirthDateField `allowUnknown`).
    @State private var birthUnknown = false
    @State private var deceased = false
    @State private var deceasedOn = ""
    @State private var deceasedApprox = false
    // Cause of death — captured inline for a person added as deceased (stored as a hereditary
    // condition server-side).
    @State private var cause = ""
    @State private var causeHereditary = true
    @State private var fullSibling = true
    @State private var biological = true
    // One-time acknowledgment that you're recording a third party's health data (remembered
    // per-device; silent after the first add). Mirrors the web localStorage gate
    // (Android SharedPreferences "managed_person_ack" → UserDefaults).
    @State private var managedAcked: Bool
    @State private var ackChecked = false
    // The create key, busy guard and last error — minted with the fields above, gone with them.
    @State private var submit = CreateSubmit()
    @Environment(\.dynamicTypeSize) private var typeSize

    init(
        members: [MemberDto],
        defaultAnchorId: String?,
        onDismiss: @escaping () -> Void,
        onSave: @escaping @MainActor (FamilyMemberCreate, _ createKey: String) async throws -> Void,
        writeOwner: WriteOwner,
        isPresented: Binding<Bool>? = nil,
        tokens: TokenStore,
        title: String = "Add person",
        submitLabel: String? = nil
    ) {
        self.tokens = tokens
        self.isPresented = isPresented
        self.writeOwner = writeOwner
        self.members = members
        self.defaultAnchorId = defaultAnchorId
        self.title = title
        self.submitLabel = submitLabel
        self.onDismiss = onDismiss
        self.onSave = onSave
        self._managedAcked = State(initialValue: UserDefaults.standard.bool(forKey: "managed_person_ack"))
    }

    private var rel: RelationOption? { relationOption(term) }
    private var anchorId: String {
        pickedAnchor.isEmpty ? initialRelationshipAnchor(defaultAnchorId, members.map(\.id)) : pickedAnchor
    }

    private var datesProblem: String? {
        lifeDatesProblem(birthDate: birthDate, birthYear: birthYear, deceased: deceased, deceasedOn: deceasedOn,
                         deceasedApproximate: deceasedApprox, today: today())?.message
    }

    // Name + a deliberate relationship (anchored in this roster) + sex + date of birth (or an
    // explicit unknown) are all required (mirrors web).
    private var valid: Bool {
        datesProblem == nil && !name.trimmingCharacters(in: .whitespaces).isEmpty &&
            (members.isEmpty || relationshipChoiceReady(term, anchorId, members.map(\.id))) && !sex.isEmpty &&
            (!birthDate.isEmpty || !birthYear.isEmpty || birthUnknown) && (managedAcked || ackChecked)
    }

    private func save() {
        guard !offline.offline, valid, !submit.editsLocked else { return }
        // Remember the third-party acknowledgment so it's a one-time gate.
        UserDefaults.standard.set(true, forKey: "managed_person_ack")
        managedAcked = true
        let member = FamilyMemberCreate(
            display_name: name.trimmingCharacters(in: .whitespaces),
            sex: sex,
            // Year-only members carry just birth_year; an exact DOB derives it.
            birth_year: birthUnknown ? nil : Int(birthYear),
            birth_date: birthUnknown || birthDate.isEmpty ? nil : birthDate,
            is_deceased: deceased,
            deceased_on: deceased ? (deceasedOn.isEmpty ? nil : deceasedOn) : nil,
            deceased_on_approximate: deceased && !deceasedOn.isEmpty && deceasedApprox,
            cause_of_death: deceased ? {
                let c = cause.trimmingCharacters(in: .whitespaces)
                return c.isEmpty ? nil : c
            }() : nil,
            cause_of_death_hereditary: causeHereditary,
            relationship: members.isEmpty ? nil :
                memberRelationship(term, anchorId, shareParents: fullSibling, biological: biological)
        )
        do {
            dispatch(try formWriteSnapshot(member, owner: writeOwner, submit: submit))
        } catch { submit.end(formWriteFailureMessage(error, "Could not prepare this person.")) }
    }
    private func dispatch(_ proposed: WriteSnapshot) {
        guard let frozen = submit.begin(snapshot: proposed) else { return }
        Task { @MainActor in
            guard submit.snapshot == frozen, writeOwner == frozen.owner else { return }
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                let member = try JSONDecoder().decode(FamilyMemberCreate.self, from: Data(snapshot.bodyJson.utf8))
                try await onSave(member, snapshot.key)
                return .SYNCED
            }
            guard submit.snapshot == frozen, writeOwner == frozen.owner else { return }
            submit.end(outcome: result.outcome, error: result.error)
        }
    }

    private func clearRetainedDraft() {
        submit.clear()
        name = ""; birthDate = ""; birthYear = ""; birthUnknown = false; deceasedOn = ""; cause = ""
        pickedAnchor = UNSELECTED_RELATIONSHIP
        term = UNSELECTED_RELATIONSHIP; sex = ""
        deceased = false; deceasedApprox = false; ackChecked = false
        isPresented?.wrappedValue = false
    }

    var body: some View {
        DialogSheet(
            title: title,
            saveLabel: submitLabel ?? "Save",
            valid: valid && !offline.offline,
            busy: submit.saving,
            error: submit.error,
            blockedReason: offline.offline ? "Connect to add this person. Your draft is kept." : datesProblem,
            editsLocked: submit.editsLocked,
            unresolved: submit.unconfirmed,
            onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
            failureRevision: submit.failureRevision,
            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil,
            onDismiss: onDismiss,
            onSave: save
        ) {
            if !members.isEmpty {
                // Side by side as on Android; enlarged text gives each field the full width.
                let pair = typeSize.isAccessibilitySize
                    ? AnyLayout(VStackLayout(alignment: .leading, spacing: 10)) : AnyLayout(HStackLayout(alignment: .top, spacing: 10))
                pair {
                    // Nothing is preselected; "No relationship recorded" is a deliberate choice.
                    SearchablePickerField(
                        label: "Relation", value: term,
                        options: RELATION_OPTIONS.map { ($0.label, $0.label) } + [(NO_RELATIONSHIP, NO_RELATIONSHIP_LABEL)],
                        onPick: { t in
                            term = t
                            pickedAnchor = anchorId // a change to the roster must not take back the person shown
                            if let s = relationOption(t)?.sex { sex = s }
                        },
                        placeholder: RELATIONSHIP_PLACEHOLDER
                    )
                    if term != NO_RELATIONSHIP {
                        SearchablePickerField(
                            label: "Of", value: anchorId,
                            options: (members.filter(\.is_self) + members.filter { !$0.is_self }).map { ($0.id, $0.display_name) },
                            onPick: { pickedAnchor = $0 },
                            placeholder: RELATIONSHIP_ANCHOR_PLACEHOLDER,
                            sheetTitle: RELATIONSHIP_ANCHOR_QUESTION,
                            hints: Dictionary(uniqueKeysWithValues: members.filter(\.is_self).map { ($0.id, "You") }),
                            people: true
                        )
                    }
                }
                // The preview names the relationship only once it is chosen (relationshipPreview).
                if let anchor = members.first(where: { $0.id == anchorId }), rel != nil {
                    preview(relationshipPreview(name, term, anchor.display_name, anchor.is_self))
                } else if term == NO_RELATIONSHIP {
                    preview(relationshipPreview(name, term, "", false))
                }
            } else {
                MutedText("Start this family's first person record. You can add relationships after another person is added.")
            }
            Field("Full name", text: $name)
            BirthDateField(
                birthDate: birthDate,
                birthYear: birthYear,
                onChange: { d, y in
                    birthDate = d
                    birthYear = y
                },
                required: true,
                allowUnknown: true,
                unknown: birthUnknown,
                onUnknownChange: { birthUnknown = $0 }
            )
            VStack(alignment: .leading, spacing: 6) {
                MutedText("Sex at birth")
                ChipRow(options: SEXES, selected: sex) { sex = $0 }
                if let prefilled = rel?.sex, !members.isEmpty, prefilled == sex { MutedText("Pre-filled from the relation.") }
            }
            if !members.isEmpty && rel?.relation == "sibling" {
                ToggleRow(label: "Half sibling", checked: !fullSibling, subtitle: "Shares one parent") { fullSibling = !$0 }
            }
            if !members.isEmpty && (rel?.relation == "parent" || rel?.relation == "sibling") {
                ToggleRow(label: "Biological relative", checked: biological) { biological = $0 }
            }
            ToggleRow(label: "Deceased", checked: deceased) { deceased = $0 }
            if deceased {
                DateField("Date of passing (optional)", value: deceasedOn) { deceasedOn = $0 }
                if !deceasedOn.isEmpty {
                    ToggleRow(label: "Approximate date", checked: deceasedApprox) { deceasedApprox = $0 }
                }
                Field("Cause of death (optional)", text: $cause)
                MutedText(
                    "Saved as a condition on their record — one of the most valuable " +
                        "pieces of family history you can keep."
                )
                if !cause.isEmpty {
                    ToggleRow(label: "Runs in the family (hereditary)", checked: causeHereditary) {
                        causeHereditary = $0
                    }
                }
            }
            if !managedAcked {
                Toggle(isOn: $ackChecked) {
                    Text("I'm recording health information about another person. I'm their parent " +
                        "or guardian, have their consent, or it's family-history information " +
                        "it's appropriate for me to keep.")
                        .font(.subheadline)
                }
                .toggleStyle(CheckboxToggleStyle())
                .padding(12)
                .background(RoundedRectangle(cornerRadius: 12).fill(Color.brandCard))
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.brandBorder, lineWidth: 1))
            }
        }
        .formPresentation(isPresented)
        .onChange(of: writeOwner) { _, _ in clearRetainedDraft() }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: tokens).receive(on: DispatchQueue.main)) { _ in clearRetainedDraft() }
    }

    private func preview(_ text: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            SectionLabel("Relation", tone: .TEAL)
            Text(text).font(.headline)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 12).fill(Color.brandAccent))
    }
}

/// Edit a person's demographics, or delete them.
struct EditMemberDialog: View {
    let member: MemberDto
    let onDismiss: () -> Void
    let onSave: @MainActor (FamilyMemberCreate) async throws -> Void
    /// The save landed: the host closes the sheet and reads again.
    let onSaved: @MainActor () -> Void
    // Nil suppresses the in-dialog delete (e.g. a person linked from a connected
    // account, who can only be removed by unlinking on the Connections page).
    var onDelete: (() -> Void)? = nil
    // TWIN: Android PeopleDialogs.kt; only network writes are connection-gated.
    @ObservedObject private var offline = OfflineState.shared

    @State private var name: String
    @State private var sex: String
    @State private var birthYear: String
    @State private var birthDate: String
    @State private var deceased: Bool
    @State private var deceasedOn: String
    @State private var deceasedApprox: Bool
    @State private var bloodType: String
    // Cause of death — captured inline when a living person is newly marked deceased, and
    // stored server-side as a (by default hereditary) condition. Only sent on that transition.
    @State private var cause = ""
    @State private var causeHereditary = true
    @State private var submit = CreateSubmit()

    init(
        member: MemberDto,
        onDismiss: @escaping () -> Void,
        onSave: @escaping @MainActor (FamilyMemberCreate) async throws -> Void,
        onSaved: @escaping @MainActor () -> Void,
        onDelete: (() -> Void)? = nil
    ) {
        self.member = member
        self.onDismiss = onDismiss
        self.onSave = onSave
        self.onSaved = onSaved
        self.onDelete = onDelete
        self._name = State(initialValue: member.display_name)
        self._sex = State(initialValue: member.sex ?? "unknown")
        self._birthYear = State(initialValue: member.birth_year.map(String.init) ?? "")
        self._birthDate = State(initialValue: member.birth_date ?? "")
        self._deceased = State(initialValue: member.is_deceased)
        self._deceasedOn = State(initialValue: member.deceased_on ?? "")
        self._deceasedApprox = State(initialValue: member.deceased_on_approximate)
        self._bloodType = State(initialValue: member.blood_type ?? "")
    }

    private var marksNewlyDeceased: Bool { deceased && !member.is_deceased }

    private var datesProblem: String? {
        if lifeDatesUnchanged(member, birthDate: birthDate, birthYear: birthYear, deceased: deceased,
                              deceasedOn: deceasedOn, deceasedApproximate: deceasedApprox) { return nil }
        return lifeDatesProblem(birthDate: birthDate, birthYear: birthYear, deceased: deceased, deceasedOn: deceasedOn,
                                deceasedApproximate: deceasedApprox, today: today())?.message
    }

    private func save() {
        guard !offline.offline else { return }
        let trimmedCause = cause.trimmingCharacters(in: .whitespaces)
        let update = FamilyMemberCreate(
            display_name: name.trimmingCharacters(in: .whitespaces),
            sex: sex,
            birth_year: Int(birthYear.trimmingCharacters(in: .whitespaces)),
            // Editable now via the shared BirthDateField. (A nil is omitted from the PATCH
            // body — Codable `encodeIfPresent`, the Gson-drops-null parity — so downgrading
            // an existing exact DOB to year-only can't clear it here; web can. Tracked
            // as an issue.)
            birth_date: birthDate.isEmpty ? nil : birthDate,
            is_deceased: deceased,
            deceased_on: deceased ? (deceasedOn.isEmpty ? nil : deceasedOn) : nil,
            deceased_on_approximate: deceased && !deceasedOn.isEmpty && deceasedApprox,
            // "" (not nil): nil fields are dropped from the PATCH body, which would make a
            // wrong blood type impossible to clear — the server normalises blank to NULL.
            blood_type: bloodType,
            cause_of_death: marksNewlyDeceased ? (trimmedCause.isEmpty ? nil : trimmedCause) : nil,
            cause_of_death_hereditary: causeHereditary
        )
        sendEdit($submit, failure: "Couldn't save this person.", { try await onSave(update) }, onSaved: onSaved)
    }

    var body: some View {
        DialogSheet(title: "Edit person", valid: !name.isEmpty && datesProblem == nil && !offline.offline,
            edit: submit,
            blockedReason: offline.offline ? "Connect to update this person. Your draft is kept." : datesProblem,
            onDismiss: onDismiss, onSaved: onSaved, onSave: save) {
            if !member.is_self, let onDelete {
                DeleteRow(noun: "person", onDelete: { if !offline.offline { onDelete() } })
                    .disabled(offline.offline || submit.saving)
            }
            Field("Name", text: $name)
            MutedText("Sex at birth")
            ChipRow(options: SEXES, selected: sex) { sex = $0 }
            BirthDateField(
                birthDate: birthDate,
                birthYear: birthYear,
                onChange: { d, y in
                    birthDate = d
                    birthYear = y
                }
            )
            MutedText("Blood type (shown on the emergency card)")
            ChipRow(
                options: [("", "Unknown")] +
                    ["O+", "O−", "A+", "A−", "B+", "B−", "AB+", "AB−"].map { ($0, $0) },
                selected: bloodType
            ) { bloodType = $0 }
            ToggleRow(label: "Deceased", checked: deceased) { deceased = $0 }
            if deceased {
                DateField("Date of passing (optional)", value: deceasedOn) { deceasedOn = $0 }
                if !deceasedOn.isEmpty {
                    ToggleRow(label: "Approximate date", checked: deceasedApprox) { deceasedApprox = $0 }
                }
                if marksNewlyDeceased {
                    MutedText("Their standing reminders are silenced.")
                    Field("Cause of death (optional)", text: $cause)
                    MutedText(
                        "Saved as a condition on their record — one of the most valuable " +
                            "pieces of family history you can keep."
                    )
                    if !cause.isEmpty {
                        ToggleRow(label: "Runs in the family (hereditary)", checked: causeHereditary) {
                            causeHereditary = $0
                        }
                    }
                }
            }
        }
    }
}

/// Removes a sibling link and, for each one ticked, a parent link the two share: while both have a
/// recorded parent in common they stay siblings. The sibling link goes first; a parent link that fails
/// doesn't stop the rest. TWINS: Android PersonScreen's relationship ConfirmDialog, web RelationshipsCard.tsx.
struct RemoveSiblingDialog: View {
    let parentLinks: [RelationshipOut]
    let nameOf: (String) -> String
    let onDismiss: () -> Void
    /// Deletes one link; one that is already gone counts as removed.
    let onRemove: @MainActor (_ parentLinkIds: [String]) async throws -> Void
    let onRemoved: @MainActor () -> Void
    @State private var ticked: Set<String> = []
    @State private var submit = CreateSubmit()

    private var parents: [String] {
        parentLinks.map(\.from_member_id).reduce(into: []) { if !$0.contains($1) { $0.append($1) } }
    }

    var body: some View {
        DialogSheet(title: "Remove relationship?", saveLabel: "Remove", valid: true, edit: submit,
                    onDismiss: onDismiss, onSaved: onRemoved, onSave: {
            let ids = parentLinks.map(\.id).filter(ticked.contains)
            sendEdit($submit, failure: "Couldn't remove this relationship.", { try await onRemove(ids) }, onSaved: onRemoved)
        }) {
            Text("This removes the link, not the person.")
            MutedText(sharedParentsNote(parents.map(nameOf)))
            ForEach(parentLinks) { link in
                ToggleRow(label: "\(nameOf(link.from_member_id)) — parent of \(nameOf(link.to_member_id))",
                          checked: ticked.contains(link.id)) { on in
                    if on { ticked.insert(link.id) } else { ticked.remove(link.id) }
                }
            }
        }
    }
}
