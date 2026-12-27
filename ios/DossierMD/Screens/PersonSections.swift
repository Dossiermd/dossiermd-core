import SwiftUI

/// On screen, when one section's read failed. TWIN: Android `ReadFactSection`, web
/// `emergencySectionError`. Shared by Emergency card, Reports and Medical history.
func emergencySectionError(_ subject: String) -> String {
    "We can't tell you about \(subject) yet — this didn't load. Nothing has been lost."
}

// Port of android ui/PersonScreen.kt — the per-person HEALTH SECTIONS half (the Kotlin
// file split in two to stay reviewable; the screen + photo header + share/invite dialogs
// live in Screens/PersonScreen.swift). The shared chart block (MeasurementChart +
// measuredMillis/trim/parseNumber/seriesKey/measuredAtIso helpers) was already ported to
// UI/MeasurementChart.swift and is NOT redefined here.

// TWIN: Android ui/design/ReadFact.kt ReadFactSection
// ↔ web/src/lib/readState.ts sectionReadError.
// One section-read vocabulary and retry row for Reports, history and the ICE card.
@ViewBuilder
func ReadFactSection<T, Content: View>(_ state: LoadState<T>, subject: String,
    onRetry: @escaping () -> Void, @ViewBuilder known: (T) -> Content) -> some View {
    switch state {
    case .loading: MutedText("Checking \(subject)…")
    case .failed: ReadFactSectionError(message: emergencySectionError(subject), retryLabel: "Try again", onRetry: onRetry)
    case .loaded(let value): known(value)
    }
}

/// A summary card that brings its own `SectionCard`: drawn only from a read that landed. Until
/// then, and after a failure, the same titled card says which. Twin of Android `PersonReadCard`.
private struct PersonReadCard<T, Card: View>: View {
    let title: String
    let state: LoadState<T>
    let subject: String
    let onRetry: () -> Void
    @ViewBuilder let card: (T) -> Card

    var body: some View {
        if let value = state.value {
            card(value)
        } else {
            SectionCard(title) { ReadFactSection(state, subject: subject, onRetry: onRetry) { _ in EmptyView() } }
        }
    }
}

struct ReadFactSectionError: View {
    let message: String
    var checking = false
    var retryLabel = "Retry"
    var failure: ReadFailure? = nil
    var succeededAt: Int64? = nil
    var onRetry: (() -> Void)? = nil

    var body: some View {
        PollReadError(message: message, checking: checking, retryLabel: retryLabel, failure: failure, includeReason: true, succeededAt: succeededAt, onRetry: onRetry)
    }
}

/// The health sections of a person's profile — records, measurements (+ glucose
/// analytics), lab results, supplements, and documents. Only rendered for a person
/// tracked in *this* family; a "shared-in" (linked) person hides all of these, so this
/// view owns its own data loads (they never run for a linked member).
struct PersonHealthSections: View {
    let repo: DossierMDRepository
    let session: Session
    let currentSession: () -> Session?
    private var explanationSession: Session? { session }
    private var fid: String { session.activeFamilyId }
    let memberId: String
    let memberName: String
    let editable: Bool
    /// The person page's own: it shows a failed action at the foot of the page.
    @ObservedObject var actions: ActionWrites
    let onOpenCollection: (String) -> Void
    var onOpenDocument: (String) -> Void = { _ in }
    let onOpenSleep: () -> Void
    let onOpenCycle: () -> Void
    let onOpenNutrition: () -> Void
    let onOpenExercise: () -> Void
    let onOpenMeasurements: () -> Void
    let onOpenLabs: () -> Void
    let labsEnabled: Bool
    // Plan-tiered document flags (lab_extraction / imaging_viewer), resolved by the
    // caller via Session.flag() — forwarded to the shared DocumentRow.
    var labExtractionEnabled: Bool = true
    var imagingViewerEnabled: Bool = true
    var onOpenHub: (String) -> Void = { _ in }
    var onOpenHubs: (String) -> Void = { _ in }
    var onOpenAllergies: (String) -> Void = { _ in }
    /// The person's Growth screen, when reachable (a known child's BMI note links there).
    var onOpenGrowth: (() -> Void)? = nil
    var hubsEnabled: Bool = false
    var hubBuilderEnabled: Bool = false
    var geneticsEnabled: Bool = false
    var treatmentsEnabled: Bool = false
    var country: String? = nil
    var sex: String? = nil
    var bloodType: String? = nil
    var birthYear: Int? = nil
    var birthDate: String? = nil
    var minor: Bool? = false
    var isDeceased: Bool = false
    var deceasedOn: String? = nil
    // The outer screen's relationship-reload counter — adding/removing a relationship changes
    // this person's hereditary-risk (which blood relatives are counted), so fold it into that fetch.
    var relRefresh: Int = 0

    // Reloaded on SupplementsRefresh, so a quick-add dose updates "Taken today" here too —
    // android PersonScreen reloads the same way.
    @ObservedObject private var suppRefresh = SupplementsRefresh.shared
    @State private var measRefresh = 0
    @State private var recRefresh = 0
    @State private var addReadingOpen = false
    // The reading's save in flight, and why the last one failed (AddMeasurementDialog has no slot).
    @State private var addRecordOpen = false
    @State private var addRecordOpenRevision = 0
    @State private var addAllergyOpen = false
    @State private var addAllergyOpenRevision = 0
    @State private var editRecord: RecordOut? = nil
    @State private var deleteReading: MeasurementOut? = nil
    @State private var labRefresh = 0
    @State private var hereditaryRetry = 0
    @State private var hubsRetry = 0
    @State private var labLifetime = UUID()
    @State private var addLabOpen = false
    @State private var confirmDeletePanel: LabPanelOut? = nil
    @State private var editLabPanel: LabPanelOut? = nil

    // Documents: filter by linked condition + type, sort by date, and share the
    // condition-scoped subset via a documents-only report link. Mirrors the web
    // PersonDocumentsCard.
    @State private var docType = ""
    @State private var docSort = "newest"
    @State private var docConditionIds: Set<String> = []
    @State private var shareDocsOpen = false
    @State private var documentRefresh = 0
    @State private var sleepRetry = 0
    @State private var cycleRetry = 0
    @State private var nutritionRetry = 0
    @State private var exerciseRetry = 0

    @State private var records: LoadState<[RecordOut]> = .loading
    @State private var personReadings: LoadState<PersonReadings> = .loading
    private var measurements: LoadState<[MeasurementOut]> { personReadings.map { $0.readings } }
    private var measurementDays: [MeasurementDailyOut]? { personReadings.value?.days }
    @State private var metricRanges: LoadState<[MetricRangeOut]> = .loading
    @State private var panels: LoadState<[LabPanelOut]> = .loading
    @State private var labCatalog: LoadState<LabCatalog> = .loading
    @State private var hereditaryRisk: LoadState<[HereditaryRiskOut]> = .loading
    @State private var supplements: LoadState<[SupplementOut]> = .loading
    @State private var medications: LoadState<[SupplementOut]> = .loading
    @State private var documents: LoadState<[DocumentOut]> = .loading
    @State private var collections: LoadState<[CollectionOut]> = .loading
    @State private var sleep: LoadState<[SleepEntryOut]> = .loading
    @State private var cycle: LoadState<[CycleLogOut]> = .loading
    // Cycle-card context so its summary matches the full Cycle screen: an active pregnancy
    // suspends predictions; the expected lengths seed them before averages are measurable.
    @State private var cyclePregnancies: LoadState<[PregnancyOut]> = .loading
    @State private var cyclePref: LoadState<CyclePreferenceOut> = .loading
    @State private var foodEntries: LoadState<FoodHistoryRead> = .loading
    @StateObject private var foodCaptures = PendingCaptures()
    @State private var nutritionGoal: LoadState<NutritionGoalOut> = .loading
    @State private var workouts: LoadState<[WorkoutSessionOut]> = .loading
    @State private var workoutGoal: LoadState<WorkoutGoalOut> = .loading
    // The condition/allergy picker queries the catalog server-side (debounced) from
    // inside AddRecordDialog — we only need the unit's preferred taxonomy here.
    @State private var taxonomy: LoadState<String> = .loading
    @State private var nutImperial: LoadState<Bool> = .loading
    // This person's hubs (server-matched templates + their own). One fetch drives the Hubs section
    // and the record rows' "Open … →" links.
    @ObservedObject private var hubsRefresh = HubsRefresh.shared
    @State private var memberHubs: LoadState<[HubSummaryOut]> = .loading

    private var preferred: String { taxonomy.value ?? "none" }

    // Active allergies/intolerances have their own section below. Historical entries
    // and medication/lab-result records remain readable in general clinical history.
    private let dedicatedTypes = ["allergy", "intolerance"]

    // Split into stages: as one expression the page passed the type checker's time limit.
    private func editRecordDialog(_ rec: RecordOut) -> some View {
        AddRecordDialog(
            memberId: memberId,
            repo: repo,
            familyId: fid,
            session: session, currentSession: currentSession,
            onDismiss: { editRecord = nil },
            onSave: { upd, _ in
                // An edit is a PATCH: no key. A throw keeps the edit open with its reason
                // instead of closing as if it had saved.
                _ = try await repo.api.updateRecord(fid, rec.id, upd)
                editRecord = nil
                recRefresh += 1
            },
            preferredTaxonomy: preferred,
            existing: rec,
            onDelete: { deletePersonRecord(rec) }
        )
        .id("\(fid)|\(rec.member_id)|\(rec.id)|\(repo.tokens.formEpoch())")
    }

    private func deletePersonRecord(_ rec: RecordOut) {
        // The sheet goes first: a failure is said, with its retry, on the page behind it.
        editRecord = nil
        actions.run("record|\(rec.id)", "Couldn't delete the record.", deleting: true) {
            try await repo.api.deleteRecord(fid, rec.id)
        } onDone: { recRefresh += 1 }
    }

    private var sections: some View {
        VStack(alignment: .leading, spacing: 12) {
            ExpandSection("Records", defaultOpen: true) { recordsCard }
            if hubsEnabled {
                PersonHubsSection(
                    repo: repo,
                    familyId: fid,
                    memberId: memberId,
                    hubs: memberHubs,
                    editable: editable,
                    builderEnabled: hubBuilderEnabled,
                    session: explanationSession,
                    onOpenHub: onOpenHub,
                    onOpenAll: { onOpenHubs(memberId) },
                    onRetry: { hubsRetry += 1 },
                    memberName: memberName
                )
                .loadTask(id: "\(fid)|\(memberId)|\(hubsRefresh.layout)|\(hubsRetry)|hubs", into: $memberHubs) {
                    try await repo.api.memberHubs(fid, memberId)
                }
            }
            ExpandSection("Allergies & intolerances", defaultOpen: true) { allergiesCard }
            emergencyCard
            // Geriatric snapshot — suggest-only surfacing for adults 65+ (never for the deceased).
            if !isDeceased && (memberAgeYears(birthDate, birthYear, isDeceased, deceasedOn) ?? 0) >= 65 {
                CaregiverSection(
                    repo: repo,
                    fid: fid,
                    memberId: memberId,
                    records: records,
                    medications: medications,
                    onRetryRecords: { recRefresh += 1 },
                    onRetryMedications: { suppRefresh.bump() }
                )
            }
            Group {
                snapshotBlock
                ExpandSection("Measurements", defaultOpen: true) { measurementsCard }
                // CGM-style analytics for blood-glucose readings (time-in-range, GMI, CV).
                glucoseBlock
                DosesSection(repo: repo, fid: fid, memberId: memberId, editable: editable)
                AssessmentsPersonSection(repo: repo, fid: fid, memberId: memberId, editable: editable)
                SocialHistorySection(repo: repo, familyId: fid, memberId: memberId, editable: editable)
                // Weight goals are adults-only (children get growth percentiles; the server
                // enforces it too).
                if birthYear == nil || (Calendar.current.component(.year, from: Date()) - birthYear!) >= 18 {
                    WeightGoalSection(repo: repo, familyId: fid, memberId: memberId, editable: editable)
                }
            }
            Group {
                // Derived from the same bloodwork, so it sits directly above it (mirrors web,
                // where it opens the Labs section). Renders nothing unless all nine PhenoAge
                // markers are present and recent — the endpoint 404s otherwise.
                if session.flag("labs") {
                    BiologicalAgeCard(repo: repo, session: session, memberId: memberId, currentSession: currentSession)
                    labsCard
                }
                if session.flag("family_history") { hereditaryCard }
                // Structured genetics — self-hides when empty (mirrors GeneticsCard.tsx). Tier-2
                // by default; the editor lives on the Genetics screen.
                if geneticsEnabled {
                    GeneticsPersonSection(repo: repo, session: session, memberId: memberId, currentSession: currentSession)
                }
                // Read-only mirror of this person's active supplement stack — full logging lives
                // on the Supplements page; here it's a summary alongside records/measurements/labs.
                ExpandSection("Medications", defaultOpen: true) {
                    SupplementStackSection(title: "Medications", data: medications, repo: repo, explanationSession: explanationSession)
                }
                SupplementStackSection(title: "Supplements", data: supplements, repo: repo, explanationSession: explanationSession)
                // Active treatment cycles (chemo / biologics) with their current C×D — self-hides
                // when there are none active (mirrors TreatmentsCard.tsx). Full editor on the
                // Treatments screen.
                if treatmentsEnabled {
                    TreatmentsPersonSection(repo: repo, fid: fid, memberId: memberId)
                }
            }
            domainCards
            if session.flag("documents") { documentsCard }
        }
    }

    private var loadedSections: some View {
        sections
        .loadTask(id: "\(memberId)|\(recRefresh)|records", session: session, flags: [], currentSession: currentSession, into: $records) {
            try await repo.api.records(fid, memberId: memberId)
        }
        .loadTask(id: ("\(memberId)|\(measRefresh)|meas") + "|\(displayZone().identifier)", into: $personReadings) {
            try await repo.personReadings(fid, memberId)
        }
        .loadTask(id: "\(memberId)|\(measRefresh)|ranges", into: $metricRanges) {
            try await repo.api.metricRanges(fid, memberId: memberId)
        }
        .loadTask(id: "\(memberId)|\(labRefresh)|panels", session: session, flags: ["labs"], currentSession: currentSession, into: $panels) {
            try await repo.api.labPanelHistory(fid, memberId: memberId).items
        }
        .loadTask(id: "\(fid)|labcat", session: session, flags: ["labs"], currentSession: currentSession, into: $labCatalog) {
            try await repo.api.labCatalog(fid)
        }
        .loadTask(id: "\(memberId)|\(relRefresh)|\(hereditaryRetry)|hered", session: session, flags: ["family_history"], currentSession: currentSession, into: $hereditaryRisk) {
            try await repo.api.hereditaryRisk(fid, memberId)
        }
        .loadTask(id: "\(memberId)|\(suppRefresh.version)|supps", into: $supplements) {
            try await repo.api.supplements(fid, memberId: memberId, kind: "supplement")
        }
        .loadTask(id: "\(memberId)|\(suppRefresh.version)|meds", into: $medications) {
            try await repo.api.supplements(fid, memberId: memberId, kind: "medication")
        }
        .loadTask(id: "\(memberId)|\(documentRefresh)|docs", session: session, flags: ["documents"], currentSession: currentSession, into: $documents) {
            try await repo.api.documents(fid, memberId: memberId, ungrouped: true)
        }
        // Background malware scan: drop settled local copies, and re-read while a file is pending.
        .onChange(of: documents.value ?? [], initial: true) { _, listed in evictScanned(listed) }
        .scanPolling(session.flag("documents") && (documents.value ?? []).contains { $0.scan_status == "pending" && $0.file_available }, scope: "\(session.featureReadKey)|\(memberId)") {
            await scanRefresh($documents, session: session, flags: ["documents"], currentSession: currentSession) { try await repo.api.documents(fid, memberId: memberId, ungrouped: true) }
        }
        .loadTask(id: "\(memberId)|\(documentRefresh)|cols", session: session, flags: ["documents"], currentSession: currentSession, into: $collections) {
            try await repo.api.collections(fid, memberId: memberId)
        }
        .loadTask(id: "\(memberId)|\(sleepRetry)|sleep", into: $sleep) {
            try await repo.api.sleepEntries(fid, memberId: memberId)
        }
        .loadTask(id: "\(memberId)|\(cycleRetry)|cycle", into: $cycle) {
            try await repo.cycleLogs(fid, memberId)
        }
        .loadTask(id: "\(memberId)|\(cycleRetry)|\(session.flagResolution)|\(session.operatorFlag("pregnancy"))|pregnancies", into: $cyclePregnancies) {
            // Off by the operator: the route answers 403, and there is nothing to pause for. Flags
            // that are pending or failed are not "off", so the read decides.
            if session.flagResolution == .resolved, !session.operatorFlag("pregnancy") { return [] }
            return try await repo.api.pregnancyHistory(fid, memberId: memberId).completeOrThrow()
        }
        .loadTask(id: "\(memberId)|\(cycleRetry)|cyclepref", into: $cyclePref) {
            try await repo.api.cyclePreference(fid, memberId: memberId)
        }
        .observeCaptures(repo, foodCaptures, "\(fid)|\(memberId)")
        .onFoodConfirmed(foodCaptures) { nutritionRetry += 1 }
        // 14-day window covers the person-screen Nutrition card's "today + recent days".
        .loadTask(id: "\(memberId)|\(nutritionRetry)|food", into: $foodEntries) {
            // Day totals over the whole window, or the card's read failure — never a prefix.
            try await repo.foodHistory(fid, memberId: memberId, start: isoDaysAgo(13), end: today()).requireFrom(isoDaysAgo(13))
        }
        .loadTask(id: "\(memberId)|nutgoal", into: $nutritionGoal) {
            try await repo.api.nutritionGoal(fid, memberId: memberId)
        }
        .loadTask(id: "\(memberId)|\(exerciseRetry)|workouts", into: $workouts) {
            try await repo.api.workoutSessionHistory(fid, memberId: memberId, start: isoDaysAgo(27), end: today()).completeOrThrow()
        }
        .loadTask(id: "\(memberId)|workoutgoal", into: $workoutGoal) {
            try await repo.api.workoutGoal(fid, memberId: memberId)
        }
        .loadTask(id: "\(fid)|taxonomy", into: $taxonomy) {
            try await repo.api.usage(fid).preferred_taxonomy
        }
        .loadTask(id: "\(fid)|nutunits", into: $nutImperial) {
            try await repo.api.usage(fid).nutrition_units == "imperial"
        }
    }

    private var withRecordSheets: some View {
        loadedSections
        .background {
            AddRecordDialog(
                memberId: memberId,
                repo: repo,
                familyId: fid,
                session: session, currentSession: currentSession,
                onDismiss: { addAllergyOpen = false },
                onSave: { create, createKey in
                    // A throw keeps the form open with its fields, for a retry under the same key.
                    _ = try await repo.api.createRecord(fid, idempotencyKey: createKey, bodyJson: try formWriteBody(create))
                    try formWriteCheckCurrent(repo)
                    addAllergyOpen = false
                    addAllergyOpenRevision += 1
                    recRefresh += 1
                },
                preferredTaxonomy: preferred,
                defaultType: "allergy",
                allowedTypes: ["allergy", "intolerance"],
                isPresented: $addAllergyOpen
            )
            .id("\(session.me.id)|\(fid)|\(memberId)|addAllergyOpen|\(addAllergyOpenRevision)")
        }
        .background {
            AddRecordDialog(
                memberId: memberId,
                repo: repo,
                familyId: fid,
                session: session, currentSession: currentSession,
                onDismiss: { addRecordOpen = false },
                onSave: { create, createKey in
                    // A throw keeps the form open with its fields, for a retry under the same key.
                    _ = try await repo.api.createRecord(fid, idempotencyKey: createKey, bodyJson: try formWriteBody(create))
                    try formWriteCheckCurrent(repo)
                    addRecordOpen = false
                    addRecordOpenRevision += 1
                    recRefresh += 1
                },
                preferredTaxonomy: preferred,
                memberName: memberName,
                isPresented: $addRecordOpen
            )
            .id("\(session.me.id)|\(fid)|\(memberId)|addRecordOpen|\(addRecordOpenRevision)")
        }
        .sheet(item: $editRecord) { rec in editRecordDialog(rec) }
        .onChange(of: fid) { _, _ in editRecord = nil }
        .onChange(of: memberId) { _, _ in editRecord = nil }
        .onChange(of: editable) { _, _ in editRecord = nil }
        .sheet(isPresented: $addReadingOpen) {
            AddMeasurementDialog(
                memberId: memberId,
                onDismiss: { addReadingOpen = false },
                onSave: { _ in },
                country: country,
                // The dialog fetches the logged series' own previous reading (big-jump check, C4).
                repo: repo,
                familyId: fid,
                customSuggestions: customMetricNames(measurements.value ?? []),
                userId: explanationSession?.me.id,
                onCreated: { addReadingOpen = false },
                // Each acknowledged reading refreshes; only an ordinary Save or Done closes.
                onReadingSaved: { measRefresh += 1 },
                memberName: memberName
            )
            // Twin: Android PersonReadingScreen account/unit/route draft owner. This caller's
            // patient is fixed; rotation retains the sheet and an owner change resets its fields.
            .id("\(explanationSession?.me.id ?? "")|\(fid)|\(memberId)")
            .safeAreaInset(edge: .top) {
                Text("Reading for \(memberName)").font(.subheadline).padding(8)
            }

        }
        // One dialog serves create AND edit — `panel` + `onUpdate` switch it to PATCH.
        // TWIN: Android PersonScreen. (The catalog gate lives on the row's `onEdit` above.)
    }

    var body: some View {
        let labTicket = labLifetime
        return withRecordSheets
        .sheet(item: $editLabPanel, onDismiss: { labLifetime = UUID() }) { target in
            AddLabPanelDialog(repo: repo, familyId: fid, 
                memberId: memberId,
                catalog: labCatalog.value,
                onDismiss: { editLabPanel = nil },
                onSave: { _, _ in },
                panel: target,
                onUpdate: { update in
                    // A throw keeps the edit open with its reason instead of closing as if saved.
                    try session.assertCurrentWrite(["labs"], currentSession: currentSession)
                    guard labTicket == labLifetime, editLabPanel?.id == target.id else { throw CancellationError() }
                    _ = try await repo.api.updateLabPanel(fid, target.id, update)
                    try session.assertCurrentRead(["labs"], currentSession: currentSession)
                    guard labTicket == labLifetime, editLabPanel?.id == target.id else { throw CancellationError() }
                    editLabPanel = nil
                    labRefresh += 1
                }
            )
        }
        .background {
            AddLabPanelDialog(repo: repo, familyId: fid, isPresented: $addLabOpen, 
                memberId: memberId,
                catalog: labCatalog.value,
                onDismiss: { addLabOpen = false },
                onSave: { create, createKey in
                    // A throw keeps the form open with its rows, for a retry under the same key.
                    try session.assertCurrentRead(["labs"], currentSession: currentSession)
                    guard session.canEdit, labTicket == labLifetime else { throw CancellationError() }
                    _ = try await repo.api.createLabPanel(fid, idempotencyKey: createKey, bodyJson: formWriteBody(create))
                    try formWriteCheckCurrent(repo)
                    try session.assertCurrentRead(["labs"], currentSession: currentSession)
                    guard labTicket == labLifetime else { throw CancellationError() }
                    addLabOpen = false
                    labRefresh += 1
                }
            )
            .id("\(session.featureReadKey(["labs"]))|\(memberId)")
        }
        .onChange(of: "\(session.featureReadKey(["labs"]))|\(memberId)") { _, _ in
            labLifetime = UUID()
            addLabOpen = false; editLabPanel = nil; confirmDeletePanel = nil
        }
        .onDisappear { labLifetime = UUID() }
        .sheet(isPresented: $shareDocsOpen) {
            // Documents only, scoped to the conditions the Documents filter shows. The
            // flow runs under this view's required session — never one rebuilt from `fid`.
            DoctorSharingFlow(
                repo: repo,
                session: session,
                preset: documentDoctorSharingPreset(memberId: memberId, conditionIds: effectiveDocConditions),
                onDismiss: { shareDocsOpen = false }
            )
        }
        .alert(
            "Delete reading?",
            isPresented: Binding(get: { deleteReading != nil }, set: { if !$0 { deleteReading = nil } }),
            presenting: deleteReading
        ) { m in
            Button("Delete", role: .destructive) {
                actions.run("reading|\(m.id)", "Couldn't delete this reading.", deleting: true) {
                    try await repo.api.deleteMeasurement(fid, m.id)
                } onDone: { measRefresh += 1 }
            }
            Button("Cancel", role: .cancel) {}
        } message: { m in
            Text("\(prettyMetric(m.metric_type, m.custom_metric)) · \(m.display()) · \(fmtInstant(measuredMillis(m.measured_at)))")
        }
        .alert(
            Text("Delete “\(confirmDeletePanel?.panel_name ?? "")”?"),
            isPresented: Binding(get: { confirmDeletePanel != nil }, set: { if !$0 { confirmDeletePanel = nil } }),
            presenting: confirmDeletePanel
        ) { p in
            Button("Delete", role: .destructive) {
                actions.run("panel|\(p.id)", "Could not delete this panel. Try again.", deleting: true) {
                    try await repo.api.deleteLabPanel(fid, p.id)
                } onDone: { labRefresh += 1 }
            }
            Button("Cancel", role: .cancel) {}
        } message: { _ in
            Text("This removes the panel and all its results. This can't be undone.")
        }
    }

    // --- records + allergies -------------------------------------------------

    private var recordsCard: some View {
        SectionCard("Records") {
            if editable {
                Button {
                    addRecordOpen = true
                } label: {
                    Text("Add record").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                MutedText("General clinical history — tap a record to edit or delete it.")
            } else {
                MutedText("General clinical history.")
            }
            ListState(state: records, empty: "No records recorded.", onRetry: { recRefresh += 1 }) { list in
                let general = list.filter { !dedicatedTypes.contains($0.record_type) || $0.ended_on != nil }
                if general.isEmpty {
                    MutedText("No records yet.")
                } else {
                    ForEach(general.sorted { recordSortKey($0) > recordSortKey($1) }) { r in
                        RecordRow(r: r, repo: repo, explanationSession: explanationSession, onClick: editable ? { editRecord = r } : nil)
                        // The hub the server linked to this condition (templates match server-side).
                        // An optional link: a failed hub read just omits it — it never claims "no hub".
                        if hubsEnabled, let hub = memberHubs.value?.first(where: { $0.record_id == r.id && !$0.hidden }) {
                            Button {
                                onOpenHub(hub.id)
                            } label: {
                                Text("Open \(hub.title) →")
                                    .font(.subheadline)
                                    .foregroundStyle(Color.brandPrimary)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }
        }
    }

    // Allergies & intolerances — a focused section (add/edit reuses the record dialog).
    private var allergiesCard: some View {
        SectionCard("Allergies & intolerances") {
            Button("Allergies") { onOpenAllergies(memberId) }
            if editable {
                Button {
                    addAllergyOpen = true
                } label: {
                    Text("Add allergy / intolerance").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            ListState(state: records, empty: "None recorded.", onRetry: { recRefresh += 1 }) { list in
                let allergies = list
                    .filter { ["allergy", "intolerance"].contains($0.record_type) && $0.ended_on == nil }
                    .sorted { allergySeverityRank($0.details?["severity"]) > allergySeverityRank($1.details?["severity"]) }
                if allergies.isEmpty {
                    MutedText("None recorded.")
                } else {
                    ForEach(allergies) { r in
                        RecordExplanationButton(repo: repo, session: explanationSession, source: SourceRef(id: r.id, kind: .record))
                        let sev = r.details?["severity"]
                        RowItem(
                            title: r.title,
                            subtitle: [
                                r.record_type == "allergy" ? "Allergy" : "Intolerance",
                                sev.map { $0.prefix(1).uppercased() + $0.dropFirst() },
                                r.details?["reaction"],
                            ].compactMap { $0 }.joined(separator: " · "),
                            onClick: editable ? { editRecord = r } : nil
                        )
                    }
                }
            }
        }
    }

    // --- emergency (ICE) -------------------------------------------------------

    /// What we may honestly SAY about one of this card's reads, kept as a type so a derivation
    /// cannot lose it. TWIN: Android `ui/design/ReadFact.kt`.
    private enum EmergencyRead {
        case pending
        case unavailable
        case known([String])

        var lines: [String]? { if case .known(let l) = self { return l }; return nil }
        var isKnown: Bool { if case .known = self { return true }; return false }
    }

    /// What an emergency reader needs, in the order they need it.
    ///
    /// Each section carries its OWN read state. Gating the whole card on one read is honest but
    /// trades a false assertion for a withheld fact: a failed MEDICATIONS read then hid the
    /// allergy that WAS read successfully. On the one card that exists for the moment nobody can
    /// ask the patient, the withheld fact can be the adrenaline auto-injector.
    /// TWIN: Android `EmergencySummary`.
    private struct EmergencySummary {
        let allergies: EmergencyRead
        let conditions: EmergencyRead
        let medications: EmergencyRead

        /// May this card be shared at all? Yes as soon as ANY section landed — the payload names
        /// the ones that did not. TWIN: Android `EmergencySummary.anyKnown`, web `anyKnown`.
        var anyKnown: Bool { allergies.isKnown || conditions.isKnown || medications.isKnown }
    }

    /// The card's one caveat, on screen and in the shared text.
    /// TWIN: Android `EMERGENCY_CAVEAT`; web `EMERGENCY_CAVEAT`.
    private static let emergencyCaveat =
        "Composed from this family's own records — verify anything critical."

    /// The phrase for a section we could not read. ONE string.
    /// TWIN: Android + web `EMERGENCY_UNREADABLE`.
    private static let emergencyUnreadable = "could not be read"

    /// The full line a PAYLOAD carries for such a section — the shared text. It is read OUTSIDE
    /// the app, by someone who may not have it, which is why it names the app. The on-screen
    /// wording is `emergencySectionError` and is deliberately different.
    /// TWIN: Android + web `EMERGENCY_UNREADABLE_LINE`.
    private static let emergencyUnreadableLine =
        "\(emergencyUnreadable) — check the DossierMD app or ask the patient/carer"

    /// One read in the vocabulary above. `LoadState.value` (`UI/Loadable.swift`) is nil for
    /// `.loading` AND `.failed`, so `?? []` printed "None recorded" to a paramedic about a child
    /// on two inhalers and an adrenaline auto-injector. Value first, so data that HAS
    /// landed is never discarded. TWIN: web `emergencyRead`.
    private func emergencyRead<T>(
        _ state: LoadState<[T]>,
        _ select: ([T]) -> [String]
    ) -> EmergencyRead {
        if let value = state.value { return .known(select(value)) }
        return state.error != nil ? .unavailable : .pending
    }

    /// The ICE card's facts, per section, or an honest statement that we do not have one of them.
    /// TWIN: Android `emergencySummary`.
    private var emergencySummary: EmergencySummary {
        EmergencySummary(
            allergies: emergencyRead(records) { recs in
                recs
                    .filter { ["allergy", "intolerance"].contains($0.record_type) && $0.ended_on == nil }
                    .sorted { allergySeverityRank($0.details?["severity"]) > allergySeverityRank($1.details?["severity"]) }
                    .map { r in
                        // `body` is where "Carries adrenaline auto-injector." lives. AllergiesScreen
                        // already names the treatment; on an ICE card every allergy's "what to do"
                        // matters more than anywhere else in the app.
                        [
                            r.title,
                            r.details?["severity"],
                            r.details?["reaction"],
                            r.body.flatMap {
                                $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : $0
                            },
                        ].compactMap { $0 }.joined(separator: " · ")
                    }
            },
            // Active conditions — the field web's print card has had all along and both mobile
            // clients lacked.
            conditions: emergencyRead(records) { recs in
                recs.filter { $0.record_type == "condition" && $0.ended_on == nil }.map(\.title)
            },
            // "Current" = the product-wide stack definition: active AND not a finished course.
            medications: emergencyRead(medications) { meds in
                meds
                    .filter { $0.active && !$0.course_complete }
                    .map { sup in
                        [
                            sup.name,
                            sup.dose.map { d in "\(trim(d))\(sup.dose_unit.map { " \($0)" } ?? "")" },
                            scheduleSummary(sup),
                        ].compactMap { $0 }.joined(separator: " · ")
                    }
            }
        )
    }

    /// The "Share as text" payload. It must never assert an absence the app could not verify.
    /// The negative also names the list it is reporting on — "none recorded in DossierMD" —
    /// because a paramedic reading this has no other way to tell a complete record from a thin
    /// one. It TAKES the summary rather than recomputing it, so the payload and the card it was
    /// shared from cannot disagree. TWIN: Android `emergencyShareText`.
    private func emergencyText(_ summary: EmergencySummary) -> String {
        var out = "IN CASE OF EMERGENCY — \(memberName)\n"
        out += [
            birthYear.map { "Born \($0)" },
            "Blood type: \(bloodType ?? "unknown")",
        ].compactMap { $0 }.joined(separator: " · ") + "\n\n"
        func section(_ title: String, _ read: EmergencyRead) {
            out += "\(title):\n"
            // Pending and unavailable are the same claim here — "we do not have this" — and
            // neither may be rendered as an absence.
            guard let lines = read.lines else {
                out += "  \(Self.emergencyUnreadableLine)\n"
                return
            }
            if lines.isEmpty { out += "  none recorded in DossierMD\n" }
            for line in lines { out += "  - \(line)\n" }
        }
        section("Allergies", summary.allergies)
        section("Conditions", summary.conditions)
        section("Current medications", summary.medications)
        out += "\n\(Self.emergencyCaveat)\n"
        return out
    }

    /// One labelled section of the ICE card. One concept, one component — there are three of
    /// them, and each answers for its own read. `subject` names the LIST, because what an
    /// emergency reader needs to know is WHICH claim is missing.
    /// TWIN: Android `EmergencySection`, web `EmergencySection`.
    @ViewBuilder private func emergencySection(
        _ title: String,
        _ subject: String,
        _ read: EmergencyRead
    ) -> some View {
        MutedText(title)
        switch read {
        case .pending:
            MutedText("Checking \(subject)…")
        case .unavailable:
            ReadFactSectionError(message: emergencySectionError(subject))
        case .known(let lines):
            if lines.isEmpty { MutedText("None recorded in DossierMD") }
            ForEach(lines, id: \.self) { line in
                Text("• \(line)").font(.subheadline)
            }
        }
    }

    // Emergency (ICE) — blood type + active allergies + active conditions + current meds,
    // composed from what's already recorded; shareable as plain text. TWIN: web EmergencyCard,
    // Android PersonScreen.kt.
    private var emergencyCard: some View {
        let summary = emergencySummary
        return SectionCard("Emergency (ICE)") {
            MutedText(
                [
                    "Blood type: \(bloodType ?? "unknown")",
                    birthYear.map { "Born \($0)" },
                ].compactMap { $0 }.joined(separator: " · ")
            )
            emergencySection("Allergies", "this person's allergies", summary.allergies)
            emergencySection("Conditions", "this person's conditions", summary.conditions)
            emergencySection("Current medications", "this person's medications", summary.medications)
            MutedText(Self.emergencyCaveat)
            if summary.anyKnown {
                // Shareable as soon as ANY section landed — the payload names the ones that did
                // not, so a partial card informs rather than misleads.
                ShareButton(item: emergencyText(summary)) {
                    Text("Share as text").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            } else {
                // Nothing behind it at all: that document would be three "could not be read"
                // lines and no way to tell.
                Button(action: {}) {
                    Text("Share as text").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(true)
            }
        }
    }

    // --- measurements ----------------------------------------------------------

    @ViewBuilder private var snapshotBlock: some View {
        if let list = measurements.value, !list.isEmpty {
            SectionCard("Snapshot") {
                MutedText("Most recent metrics — tap to open the full chart.")
                MeasurementSparklines(
                    points: list,
                    days: measurementDays,
                    onPick: { _ in onOpenMeasurements() },
                    overrides: metricRanges.value ?? [],
                    onToggleFavorite: editable ? { mt, cm, fav in
                    actions.setFavorite(repo, fid, MetricRangeFavorite(member_id: memberId, metric_type: mt, custom_metric: cm, favorite: fav)) { measRefresh += 1 }
                    } : nil,
                    favoriteBusy: actions.busy(ActionWrites.FAVORITE),
                    me: explanationSession?.me,
                    repo: repo,
                    familyId: fid
                )
            }
            BodyCompositionCard(readings: list, sex: sex, minor: minor, onOpenGrowth: onOpenGrowth)
        }
    }

    private var measurementsCard: some View {
        SectionCard("Measurements") {
            HStack(spacing: 8) {
                if editable {
                    Button {
                        addReadingOpen = true
                    } label: {
                        Text("Log a reading").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                }
                Button {
                    onOpenMeasurements()
                } label: {
                    Text("Open").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            ListState(state: measurements, empty: "No measurements yet.", onRetry: { measRefresh += 1 }) { list in
                MeasurementsBody(
                    list: list,
                    days: measurementDays,
                    overrides: metricRanges.value ?? [],
                    editable: editable,
                    repo: repo,
                    familyId: fid,
                    memberId: memberId,
                    minor: minor != false,
                    onChanged: { measRefresh += 1 },
                    onDeleteReading: { m in deleteReading = m },
                    me: explanationSession?.me,
                    session: session,
                    onOpenDocument: onOpenDocument
                )
            }
        }
    }

    @ViewBuilder private var glucoseBlock: some View {
        let glucose = (measurements.value ?? []).filter { $0.metric_type == "blood_glucose" }
        if !glucose.isEmpty {
            if lineDays(glucose, measurementDays) == nil {
                GlucoseAnalyticsCard(points: glucose, unit: accountGlucoseUnit(explanationSession?.me))
            } else {
                PersonGlucoseAnalytics(repo: repo, familyId: fid, memberId: memberId, unit: accountGlucoseUnit(explanationSession?.me), refresh: measRefresh)
            }
        }
    }

    // --- labs + hereditary -------------------------------------------------------

    private var labsCard: some View {
        SectionCard("Lab results") {
            if editable {
                Button {
                    addLabOpen = true
                } label: {
                    Text("Add lab panel").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            ListState(state: panels, empty: "No lab results yet.", onRetry: { labRefresh += 1 }) { list in
                // Per-analyte trend across panels (mirrors the web LabResultsCard chart).
                LabTrendSection(
                    repo: repo,
                    familyId: fid,
                    session: session,
                    memberId: memberId,
                    panels: list,
                    catalog: labCatalog.value,
                    refresh: labRefresh
                )
                ForEach(list.sorted { $0.collected_on > $1.collected_on }) { p in
                    LabPanelRow(
                        panel: p,
                        explanationRepo: repo, explanationSession: explanationSession,
                        catalog: labCatalog.value,
                        // Gated on the catalog too: the dialog hydrates ONCE, so opening it
                        // before the analytes have loaded would turn every known analyte into a
                        // free-text custom row.
                        onEdit: editable && labCatalog.value != nil ? { editLabPanel = p } : nil,
                        onDelete: editable ? { confirmDeletePanel = p } : nil
                    )
                }
                MedicalDisclaimer(LAB_DISCLAIMER)
            }
            if labsEnabled {
                Button {
                    onOpenLabs()
                } label: {
                    Text("Open Lab results").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
        }
    }

    // Hereditary conditions among this person's blood relatives — drawn from the
    // family tree + relatives' hereditary records (server-computed).
    private var hereditaryCard: some View {
        SectionCard("Hereditary risk") {
            MutedText("Hereditary conditions among this person's blood relatives.")
            ListState(state: hereditaryRisk, empty: "No hereditary conditions among blood relatives.", onRetry: { hereditaryRetry += 1 }) { list in
                ForEach(Array(list.enumerated()), id: \.offset) { _, risk in
                    HereditaryRiskRow(risk: risk)
                }
                MedicalDisclaimer(
                    "Hereditary risk reflects conditions recorded for blood relatives — it is " +
                        "informational, not a diagnosis or a genetic-risk assessment. Discuss your " +
                        "family history with a healthcare professional."
                )
            }
        }
    }

    // --- per-domain summary cards ------------------------------------------------

    // Compact per-person summaries of the domains that have their own screens. All reuse
    // the canonical compute (PersonSleepCard / PersonNutritionCard / …) so the numbers match
    // the full pages; each handles its own empty state and opens that page for details. That empty
    // state ("No sleep logged…") is a statement about the person, so a card is drawn only from a
    // read that landed.
    @ViewBuilder private var domainCards: some View {
        PersonReadCard(title: "Sleep", state: sleep, subject: "this person's sleep", onRetry: { sleepRetry += 1 }) { entries in
            PersonSleepCard(entries: entries, onOpenSleep: onOpenSleep)
        }

        // Cycle — self-hides when the person has zero logs (mirrors CycleCard.tsx), so nothing
        // renders while loading or for a non-tracker. Its summary also needs the pregnancies and
        // the preference, and neither is read as "no" from a failure: that is a period predicted
        // for someone pregnant, or a "Fertile window" told to someone on the pill.
        if let logs = cycle.value, !logs.isEmpty {
            switch zipKnown(cyclePregnancies, cyclePref) {
            case .loaded(let basis):
                PersonCycleCard(logs: logs, options: cycleOptionsFor(basis.0, basis.1), onOpen: onOpenCycle)
            case .failed:
                SectionCard("Cycle") {
                    SectionReadError(message: "This person's cycle summary couldn't be loaded.") { cycleRetry += 1 }
                }
            case .loading:
                EmptyView()
            }
        }

        PersonReadCard(title: "Nutrition", state: foodEntries, subject: "this person's food diary",
                       onRetry: { nutritionRetry += 1 }) { food in
            PersonNutritionCard(
                entries: food.rows,
                goal: nutritionGoal.value,
                onOpenNutrition: onOpenNutrition,
                imperial: nutImperial.value ?? false
            )
            if foodWaiting(foodCaptures.current(repo).writes, fid, memberId, isoDaysAgo(13)...max(isoDaysAgo(13), today()), food) {
                MutedText(FOOD_WAITING)
            }
        }

        NutrientsCard(repo: repo, familyId: fid, memberId: memberId, country: country, day: today(),
                      zone: displayZone().identifier, imperial: nutImperial.value ?? false, editable: editable)

        PersonReadCard(title: "Exercise", state: workouts, subject: "this person's workouts",
                       onRetry: { exerciseRetry += 1 }) { window in
            PersonExerciseCard(
                window: window,
                goal: workoutGoal.value,
                onOpen: onOpenExercise
            )
        }
    }

    // --- documents -----------------------------------------------------------------

    // Twin: web PersonDocumentsCard — the library's own labels for this person only;
    // a stored ID filters only while this person's options still offer it.
    private var docConditionOptions: [ConditionOption] {
        documentConditionOptions(records.value ?? [], memberNames: [memberId: memberName], memberId: memberId)
    }

    private var effectiveDocConditions: Set<String> {
        keptConditionSelection(docConditionIds, records: records, docConditionOptions)
    }

    private func matchesCondition(_ linked: [String]) -> Bool {
        let effective = effectiveDocConditions
        return effective.isEmpty || linked.contains { effective.contains($0) }
    }

    private func matchesType(_ t: String) -> Bool {
        docType.isEmpty || t == docType
    }

    private var documentsCard: some View {
        SectionCard("Documents") {
            let recordList = records.value ?? []
            let conditions = docConditionOptions
            let effective = effectiveDocConditions
            let cols = collections.value ?? []
            let docs = documents.value ?? []
            let hasAny = !cols.isEmpty || !docs.isEmpty
            // Two reads make this one list: it is whole, and may say "No documents yet", only once
            // both have landed.
            let documentsFact = zipKnown(documents, collections)

            if hasAny {
                if documentsFact.error != nil {
                    SectionReadError(message: "Some of this person's documents could not be loaded, so this list is incomplete.") {
                        documentRefresh += 1
                    }
                }
                MutedText("Type")
                ChipRow(options: [("", "All types")] + DOCUMENT_TYPE_FILTERS, selected: docType) { docType = $0 }
                MutedText("Sort")
                ChipRow(
                    options: [("newest", "Newest first"), ("oldest", "Oldest first")],
                    selected: docSort
                ) { docSort = $0 }
                if records.error != nil {
                    SectionReadError("this person's conditions") { recRefresh += 1 }
                }
                if !conditions.isEmpty || !effective.isEmpty {
                    MutedText(conditions.isEmpty ? "Showing only documents for the conditions you picked." : "Conditions")
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            Chip(label: "All", selected: effective.isEmpty) { docConditionIds = [] }
                            ForEach(conditions, id: \.id) { c in
                                Chip(label: c.label, selected: effective.contains(c.id)) {
                                    var next = effective
                                    if next.contains(c.id) { next.remove(c.id) } else { next.insert(c.id) }
                                    docConditionIds = next
                                }
                            }
                        }
                    }
                }
                if editable {
                    Button {
                        shareDocsOpen = true
                    } label: {
                        Text(
                            effective.isEmpty
                                ? "Share documents with a physician"
                                : "Share these with a physician"
                        )
                        .font(.subheadline)
                        .foregroundStyle(Color.brandPrimary)
                    }
                    .buttonStyle(.plain)
                }
            }

            if !hasAny {
                ReadFactSection(documentsFact, subject: "this person's documents", onRetry: { documentRefresh += 1 }) { _ in
                    MutedText("No documents yet.")
                }
            } else {
                let shownCols = cols.filter { matchesCondition($0.linked_record_ids) && matchesType($0.document_type) }
                let shownDocs = docs.filter { matchesCondition($0.linked_record_ids) && matchesType($0.document_type) }
                let feed: [(String?, DocFeedItem)] =
                    shownCols.map { ($0.collection_date, DocFeedItem.Col($0)) } +
                    shownDocs.map { ($0.document_date, DocFeedItem.Doc($0)) }
                // Stable date sort (index tiebreak — Kotlin sortedBy is stable).
                let dated = feed.enumerated()
                    .filter { !($0.element.0 ?? "").isEmpty }
                    .sorted { a, b in
                        a.element.0! == b.element.0! ? a.offset < b.offset : a.element.0! < b.element.0!
                    }
                    .map(\.element)
                let undated = feed.filter { ($0.0 ?? "").isEmpty }
                let ordered = (docSort == "oldest" ? dated : dated.reversed()) + undated
                if ordered.isEmpty {
                    MutedText("No documents match the filter.")
                } else {
                    ForEach(Array(ordered.enumerated()), id: \.offset) { _, entry in
                        switch entry.1 {
                        case .Col(let c):
                            CollectionRow(
                                repo: repo,
                                familyId: fid,
                                collection: c,
                                editable: editable,
                                onOpen: onOpenCollection
                            )
                        case .Doc(let d):
                            DocumentRow(
                                repo: repo,
                                familyId: fid,
                                doc: d,
                                explanationSession: explanationSession,
                                records: recordList,
                                editable: editable,
                                labExtractionEnabled: labExtractionEnabled,
                                imagingViewerEnabled: imagingViewerEnabled
                            )
                        }
                    }
                }
            }
        }
    }
}

/// ISO date `days` calendar days ago (system zone — Kotlin `LocalDate.now().minusDays(n)`).
private func isoDaysAgo(_ days: Int) -> String {
    isoDate(Calendar.current.date(byAdding: .day, value: -days, to: Date()) ?? Date())
}

/// ISO date `months` calendar months ago (TWIN: web CaregiverCard `localMonthsAgo`).
private func isoMonthsAgo(_ months: Int) -> String {
    isoDate(Calendar.current.date(byAdding: .month, value: -months, to: Date()) ?? Date())
}

/// Caregiver dashboard — a compact geriatric overview shown for adults 65+ (suggest-only,
/// like questionnaire audience hints): polypharmacy + adherence (medications), falls /
/// incidents in the last 6 months (the "2 falls in 6 months" clinical trigger), the
/// latest cognition/function/falls screens, and the next appointment. Records and
/// medications reuse the loads the person page already holds. TWIN: web
/// `components/CaregiverCard.tsx`.
private struct CaregiverSection: View {
    let repo: DossierMDRepository
    let fid: String
    let memberId: String
    let records: LoadState<[RecordOut]>
    let medications: LoadState<[SupplementOut]>
    let onRetryRecords: () -> Void
    let onRetryMedications: () -> Void

    @State private var assessments: LoadState<[AssessmentOut]> = .loading
    @State private var events: LoadState<[EventOut]> = .loading
    @State private var catalog: LoadState<QuestionnaireCatalogOut> = .loading

    @State private var screensRefresh = 0
    @State private var eventsRefresh = 0

    // Four independent reads, so four facts: "0 active", "None" and "None scheduled" are said
    // only from a read that landed, and one failure never hides what the others did answer.
    var body: some View {
        // Calendar-6-months window (TWIN: web CaregiverCard localMonthsAgo(6)).
        let cutoff = isoMonthsAgo(6)
        let incidents = records.map { list in
            list.filter { $0.record_type == "incident" && $0.occurred_on != nil && $0.occurred_on! >= cutoff }
        }
        // Only decides the advice below and the count beside a known list, so unknown reads as 0.
        let falls = (incidents.value ?? []).filter { $0.title.localizedCaseInsensitiveContains("fall") }.count

        SectionCard("Caregiver overview") {
            MutedText("A geriatric snapshot — meds, falls, function screens, appointments.")
            medicationRows
            ReadFactSection(incidents, subject: "this person's falls and incidents", onRetry: onRetryRecords) { recent in
                CaregiverFactRow(
                    label: "Falls / incidents (6 mo)",
                    value: recent.isEmpty
                        ? "None"
                        : "\(recent.count)" + (falls > 0 ? " (\(falls) fall\(falls == 1 ? "" : "s"))" : ""),
                    warn: falls >= 2 || recent.count >= 2
                )
            }
            ReadFactSection(zipKnown(catalog, assessments), subject: "this person's function screens",
                            onRetry: { screensRefresh += 1 }) { offered, taken in
                screenRows(caregiverScreens(offered.questionnaires), taken)
            }
            ReadFactSection(events, subject: "this person's appointments", onRetry: { eventsRefresh += 1 }) { list in
                CaregiverFactRow(label: "Next appointment", value: nextAppointment(list) ?? "None scheduled")
            }
            if falls >= 2 {
                MutedText(
                    "Two or more falls in six months is the point clinicians recommend a falls " +
                        "assessment — consider the STEADI questionnaire and a doctor's visit."
                )
            }
        }
        .loadTask(id: "\(memberId)|\(screensRefresh)|caregiver-assessments", into: $assessments) {
            try await repo.api.assessments(fid, memberId: memberId)
        }
        .loadTask(id: "\(memberId)|\(eventsRefresh)|caregiver-events", into: $events) {
            try await repo.api.events(fid, memberId: memberId)
        }
        .loadTask(id: "\(fid)|\(screensRefresh)|caregiver-catalog", into: $catalog) {
            try await repo.api.questionnaireCatalog(fid)
        }
    }

    private var medicationRows: some View {
        ReadFactSection(medications, subject: "this person's medications", onRetry: onRetryMedications) { list in
            let active = list.filter { $0.active }
            let adherences = active.compactMap { $0.adherence_30d }
            CaregiverFactRow(
                label: "Medications",
                value: "\(active.count) active" + (active.count >= 5 ? " — polypharmacy" : ""),
                warn: active.count >= 5
            )
            if !adherences.isEmpty {
                let average = Int((adherences.reduce(0, +) / Double(adherences.count) * 100).rounded())
                CaregiverFactRow(label: "Adherence (30 d)", value: "\(average)%", warn: average < 80)
            }
        }
    }

    // Latest function screen per instrument the catalog offers (sorted so the newest
    // taken_on wins). TWIN: web caregiverScreens.
    private func screenRows(_ screens: [(key: String, label: String)], _ taken: [AssessmentOut]) -> some View {
        var latest: [String: AssessmentOut] = [:]
        for a in taken.sorted(by: { $0.taken_on < $1.taken_on }) { latest[a.questionnaire_key] = a }
        return ForEach(screens.filter { latest[$0.key] != nil }, id: \.key) { screen in
            if let a = latest[screen.key] {
                CaregiverFactRow(label: screen.label, value: "\(a.interpretation ?? "Taken") · \(fmtDate(a.taken_on))")
            }
        }
    }

    private func nextAppointment(_ events: [EventOut]) -> String? {
        let todayIso = today()
        return events
            .filter { $0.status == "scheduled" && $0.scheduled_for >= todayIso }
            .min { $0.scheduled_for < $1.scheduled_for }
            .map { fmtDate($0.scheduled_for) }
    }
}

private struct CaregiverFactRow: View {
    let label: String
    let value: String
    var warn = false

    var body: some View {
        HStack(alignment: .center) {
            MutedText(label)
            Spacer()
            Text(value)
                .font(.subheadline)
                .fontWeight(.medium)
                .foregroundStyle(warn ? toneColor(.OCHRE) : Color.brandForeground)
        }
        .padding(.vertical, 4)
        Divider().overlay(Color.brandBorder)
    }
}

/// Read-only stack summary for a person's supplements OR medications (one component, two
/// uses — mirrors the web SupplementsCard with a `kind`).
private struct SupplementStackSection: View {
    let title: String
    let data: LoadState<[SupplementOut]>

    let repo: DossierMDRepository
    let explanationSession: Session?

    var body: some View {
        SectionCard(title) {
            ListState(state: data, empty: "No \(title.lowercased()) yet.", onRetry: { SupplementsRefresh.shared.bump() }) { list in
                let stack = list.filter { $0.active && !$0.course_complete }
                if stack.isEmpty {
                    MutedText("No active \(title.lowercased()). Add them on the \(title) page.")
                } else {
                    let trackable = stack.filter { $0.frequency != "as_needed" && $0.adherence_30d != nil }
                    let overall: Int? = trackable.isEmpty
                        ? nil
                        : Int(trackable.reduce(0.0) { $0 + ($1.adherence_30d ?? 0.0) } / Double(trackable.count) * 100)
                    let takenToday = stack.filter { $0.taken_today }.count
                    HStack {
                        MutedText("Taken today")
                        Spacer()
                        Text(
                            "\(takenToday) / \(stack.count)" +
                                (overall.map { "  ·  \($0)% (30d)" } ?? "")
                        )
                        .font(.subheadline)
                        .fontWeight(.semibold)
                    }
                    Divider().overlay(Color.brandBorder)
                    ForEach(stack) { s in
                        SupplementSummaryRow(s: s, repo: repo, explanationSession: explanationSession)
                    }
                }
            }
        }
    }
}

/// Read-only summary of one active supplement, reusing the shared text helpers.
private struct SupplementSummaryRow: View {
    let s: SupplementOut
    let repo: DossierMDRepository
    let explanationSession: Session?

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(s.name)
                .font(.body)
                .fontWeight(.medium)
            if let next = regimenNextDueLabel(s, s.doses_today, Date()) { MutedText(next) }
            let summary = supplementSummary(s)
            if !summary.isEmpty { MutedText(summary) }
            if let url = s.source_url, !url.isEmpty { SourceUrlLink(url) }
            MutedText(supplementAdherenceLabel(s))
            RecordExplanationButton(repo: repo, session: explanationSession, source: SourceRef(id: s.id, kind: .supplement))
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 8)
        Divider().overlay(Color.brandBorder)
    }
}

// --- records ---------------------------------------------------------------

/// Render one entry of a record's type-specific `details` map as "Label: Value".
/// The key is humanized generically (`_`→space, capitalised); a few keys whose
/// *values* are enums (e.g. `intake_timing`) are humanized via their shared label
/// helper so a medication doesn't read "intake timing: with_food".
func recordDetailLine(_ key: String, _ value: String) -> String {
    let label: String
    switch key {
    case "er_visit": label = "A&E / ER visit"
    default:
        let spaced = key.replacingOccurrences(of: "_", with: " ")
        label = spaced.prefix(1).uppercased() + spaced.dropFirst()
    }
    let shown: String
    switch key {
    case "intake_timing": shown = intakeTimingLabel(value)
    case "er_visit": shown = value == "true" ? "Yes" : "No"
    default: shown = value
    }
    return "\(label): \(shown)"
}

struct RecordRow: View {
    let r: RecordOut
    let repo: DossierMDRepository
    let explanationSession: Session?
    let onClick: (() -> Void)?

    var body: some View {
        RecordExplanationButton(repo: repo, session: explanationSession, source: SourceRef(id: r.id, kind: .record))
        if let onClick {
            Button(action: onClick) { content }
                .buttonStyle(.plain)
            Divider().overlay(Color.brandBorder)
        } else {
            content
            Divider().overlay(Color.brandBorder)
        }
    }

    private var content: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(r.title)
                .font(.body)
                .fontWeight(.medium)
            let typeLabel: String = {
                let spaced = r.record_type.replacingOccurrences(of: "_", with: " ")
                return spaced.prefix(1).uppercased() + spaced.dropFirst()
            }()
            MutedText([typeLabel, recordDateLine(r)].compactMap { $0 }.joined(separator: " · "))
            if let body = r.body, !body.isEmpty { MutedText(body) }
            // The reserved onset keys are shown by the typed label below, never as raw details.
            if let d = withoutOnsetKeys(r.details) {
                // NB: dictionary order isn't preserved in Swift — sort keys for a stable line.
                MutedText(
                    d.sorted { $0.key < $1.key }
                        .filter { !$0.value.isEmpty }
                        .map { recordDetailLine($0.key, $0.value) }
                        .joined(separator: " · ")
                )
            }
            if r.is_hereditary {
                Text(
                    "Hereditary" +
                        (r.inheritance_pattern.map { " · \($0.replacingOccurrences(of: "_", with: " "))" } ?? "") +
                        " · " + onsetAgeLabel(r.onset_age_years, r.onset_age_precision)
                )
                .font(.caption)
                .fontWeight(.medium)
                .foregroundStyle(Color.brandPrimary)
            }
            if let coded = codedTermLabel(r.code_system, r.code, r.code_display) {
                MutedText(coded)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 8)
        .contentShape(Rectangle())
    }
}

/// A muted line for a record's official coded concept, e.g.
/// "Coded as ICD-10 E11.9 — Type 2 diabetes mellitus without complications".
/// Returns nil when there's no code to show.
func codedTermLabel(_ system: String?, _ code: String?, _ display: String?) -> String? {
    guard let c = code, !c.isEmpty else { return nil }
    let sys: String?
    switch system {
    case "icd10": sys = "ICD-10"
    case "snomed": sys = "SNOMED CT"
    default: sys = system?.uppercased()
    }
    var out = "Coded as "
    if let sys, !sys.isEmpty { out += "\(sys) " }
    out += c
    if let display, !display.isEmpty { out += " — \(display)" }
    return out
}

// The canonical start (UI/Records.swift) — a year stays a year — then the end. Nil when unknown.
private func recordDateLine(_ r: RecordOut) -> String? {
    guard recordDateGroup(r) != .unknown else { return nil }
    if let ended = r.ended_on, !ended.isEmpty { return "\(recordDateLabel(r)) → \(fmtDate(ended))" }
    return recordDateLabel(r)
}

// --- measurements + chart ----------------------------------------------------
// (seriesKey / measuredAtIso / parseNumber / MeasurementChart already live in
// UI/MeasurementChart.swift.)

/// The person-page card's chart series: checked values in the account's display unit
/// (`measurementForAccount`), and the unit its axis and reference range read in — the range
/// resolves in that same unit, so a verdict never compares a converted value to a canonical band.
/// TWIN: Android ui/PersonScreen.kt `personCardSeries`; web MeasurementsCard `shown`/`activeUnit`.
func personCardSeries(_ originals: [MeasurementOut], _ metric: String, _ me: Me?) -> (points: [MeasurementOut], unit: String?) {
    let points = originals.compactMap { measurementForAccount($0, me) }
    let fallback = defaultUnit(metric)
    return (points, points.first?.unit ?? accountDisplayUnit(metric, me) ?? (fallback.isEmpty ? nil : fallback))
}

/// The glucose card over a history too dense for the page's own read: time in range needs every
/// reading, so each chosen window is read in full, up to `rawTirDays`, and never from the thinned saved copy. TWIN: Android PersonScreen.kt.
private struct PersonGlucoseAnalytics: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let unit: String
    let refresh: Int

    @State private var range = TimeRangeSel(preset: "14d")
    @State private var retry = 0
    @State private var points: LoadState<[MeasurementOut]> = .loading
    @ObservedObject private var offline = OfflineState.shared

    var body: some View {
        let asked = editableMeasurementWindow(range)
        let window = asked.map { clampMeasurementWindow($0, maxDays: rawTirDays) }
        Group {
            if let asked, let window, let rows = points.value {
                GlucoseAnalyticsCard(
                    points: rows,
                    unit: unit,
                    controlledWindow: range,
                    windowNote: window.start == asked.start ? nil
                        : "Individual readings since \(fmtDate(window.startDate)). Time in range needs every reading, so it looks back at most \(rawTirDays) days.",
                    onWindow: { range = $0 }
                )
            } else {
                SectionCard("Glucose analytics") {
                    TimeRangeChips(value: range, onChange: { range = $0 })
                    if window == nil {
                        MutedText("Choose valid measurement dates.")
                    } else if offline.offline {
                        MutedText(GLUCOSE_NEEDS_CONNECTION)
                    } else {
                        ReadFactSection(points, subject: "this person's glucose readings", onRetry: { retry += 1 }) { _ in EmptyView() }
                    }
                }
            }
        }
        .loadTask(id: "\(familyId)|\(memberId)|\(window?.start ?? "")|\(window?.end ?? "")|\(refresh)|\(retry)", into: $points) {
            guard let window else { return [] }
            return try await repo.rawApi.measurements(familyId, memberId: memberId, metricType: "blood_glucose",
                                                   start: window.start, end: window.end, tz: window.tz)
                .sorted { $0.measured_at < $1.measured_at }
        }
    }
}

private struct MeasurementsBody: View {
    let list: [MeasurementOut]
    /// The lines of a dense history (`PersonReadings.days`); nil when `list` holds every reading.
    let days: [MeasurementDailyOut]?
    let overrides: [MetricRangeOut]
    let editable: Bool
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    /// `mayBeMinor`: the range editor never opens on the built-in adult band.
    let minor: Bool
    let onChanged: () -> Void
    let onDeleteReading: (MeasurementOut) -> Void
    /// The signed-in account: the chart, range and axis read in its display unit.
    let me: Me?
    let session: Session
    let onOpenDocument: (String) -> Void

    @State private var selected: String? = nil
    @State private var editRangeOpen = false
    // The chart's window is held here only for a bucketed line, which is read again for it (`cardLine`).
    @State private var range = TimeRangeSel(preset: "14d")
    @State private var line: (key: String, read: LoadState<CardLine>)? = nil
    @State private var lineRetry = 0
    @ObservedObject private var offline = OfflineState.shared
    // The visible span's complete label summary — the SERVER-RESOLVED band and the
    // policy each row is judged against (no local resolution).
    @State private var policy: ScopedSummaryState? = nil

    private var policyScope: SummaryScope? { visibleSpanScope(originals, displayZone()) }
    /// With `minor`: a corrected birth date changes what the server suggests.
    private var policyKey: String { "\(summaryScopeKey(familyId, policyScope))|\(minor)" }
    private var deliveredPolicy: SummaryState {
        guard let policy, policy.key == policyKey else { return .unavailable(SUMMARY_UNAVAILABLE) }
        return policy.state
    }

    /// Group by series identity, preserving first-encounter order (Kotlin groupBy = LinkedHashMap).
    private var series: [(String, [MeasurementOut])] {
        var order: [String] = []
        var groups: [String: [MeasurementOut]] = [:]
        for m in list {
            let key = measurementComputationKey(m)
            if groups[key] == nil { order.append(key) }
            groups[key, default: []].append(m)
        }
        return order.map { ($0, groups[$0]!) }
    }

    private var keys: [String] { series.map(\.0) }

    // Default to the series with the most-recent reading (ISO timestamps sort
    // lexicographically), so the chart opens on what the person logged last.
    private var latestKey: String? {
        list.max { $0.measured_at < $1.measured_at }.map { measurementComputationKey($0) }
    }

    /// The effective selection — the user's pick while it's still a valid series, else the
    /// latest-reading series (Kotlin `remember(keys)` reset parity).
    private var effSelected: String? {
        if let selected, keys.contains(selected) { return selected }
        return latestKey ?? keys.first
    }

    private var originals: [MeasurementOut] {
        guard let effSelected else { return [] }
        return (series.first { $0.0 == effSelected }?.1 ?? []).sorted { $0.measured_at < $1.measured_at }
    }

    private var cumulative: Bool { isCumulativeMetric(activeMetric, activeCustom) }
    /// The shown series' day buckets in its display unit, or nil when its readings draw the chart.
    private var buckets: [MeasurementDailyOut]? {
        if shownLine?.readings != nil { return nil }
        // Once each: these regroup the whole list, and there can be 2,160 hours.
        let (isOther, unit) = (self.isOther, self.unit)
        return (shownLine?.hours ?? lineDays(originals, days))?.sorted { ($0.day, $0.hour ?? -1) < ($1.day, $1.hour ?? -1) }
            .compactMap { d in isOther ? d : unit.map { measurementDailyForDisplay(d, $0) } ?? d }
    }

    private func bands(_ buckets: [MeasurementDailyOut]) -> [ChartBand] {
        let window = cardBucketWindow()
        return buckets.compactMap { bucketToBand($0, within: window) }
    }

    private var lineWindow: MeasurementWindow? {
        lineDays(originals, days)?.isEmpty == false ? editableMeasurementWindow(range) : nil
    }
    private var lineKey: String {
        guard let lineWindow else { return "" }
        return "\(familyId)|\(memberId)|\(effSelected ?? "")|\(lineWindow.start)|\(lineWindow.end)|\(originals.last?.id ?? "")|"
            + "\((days ?? []).hashValue)"
    }
    private var lineRead: LoadState<CardLine> { line.flatMap { $0.key == lineKey ? $0.read : nil } ?? .loading }
    private var shownLine: CardLine? { lineRead.value }

    private var isOther: Bool { (effSelected ?? "").hasPrefix("other:") }
    private var activeMetric: String { originals.first?.metric_type ?? "" }
    private var activeCustom: String? {
        originals.first?.custom_metric
    }
    private var unit: String? { personCardSeries(originals, activeMetric, me).unit }

    var body: some View {
        let override = findRangeOverride(overrides, activeMetric, activeCustom)
        let current = deliveredPolicy
        let policyRange: ResolvedRangeOut? = { if case .ready(let delivered) = current { return delivered.resolved_range }; return nil }()
        // What the server SUGGESTS where no range is set (canonical unit, as received); nil otherwise.
        let policySuggestion: ResolvedRangeOut? = { if case .ready(let delivered) = current { return delivered.suggested_range }; return nil }()
        // Whether a ready summary arrived at all: only without one does the range editor fall back to the built-in band.
        let policyDelivered: Bool = { if case .ready = current { return true }; return false }()
        let resolved = effectiveRange(policyRange, activeMetric, unit)
        let eff = drawableBand(resolved)
        let personal = resolved?.label == "Personal target"
        let recent = Array(originals.reversed().prefix(8))
        let ownDays = lineDays(originals, days)
        let buckets = self.buckets
        let points = buckets?.compactMap { cardBucketPoint($0, cumulative: cumulative) } ?? personCardSeries(shownLine?.readings ?? originals, activeMetric, me).points

        ChipRow(
            options: series.map { key, rows in
                (key, prettyMetric(rows.first!.metric_type,rows.first!.custom_metric) + (rows.first!.metric_type == "other" ? " (\(rows.first!.unit ?? ""))" : ""))
            },
            selected: effSelected ?? ""
        ) { selected = $0 }
            .task(id: policyKey) {
                guard let scope = policyScope else { return }
                let key = policyKey
                let state = await repo.measurementSummaryState(familyId, scope)
                if !Task.isCancelled { policy = ScopedSummaryState(key: key, state: state) }
            }
            .task(id: "\(lineKey)|\(offline.recoveryVersion)|\(lineRetry)") {
                guard let window = lineWindow, let latest = originals.last, let own = lineDays(originals, days) else { return }
                let key = lineKey
                let read = await LoadState<CardLine>.bounded {
                    try await cardLine(repo.rawApi, familyId, latest, own, window, cumulative: cumulative)
                }
                if let read, !Task.isCancelled { line = (key, read) }
            }

        HStack(alignment: .center) {
            MutedText(
                rangeCaptionText(eff, unit: unit)
                    ?? (policy?.key == policyKey ? "No reference range" : SUMMARY_UNAVAILABLE)
            )
            Spacer()
            if editable {
                // "Choose a range" while the server has a suggestion to offer.
                let action = rangeActionLabel(policySuggestion, activeMetric, unit)
                Button(action) { editRangeOpen = true }
                    .accessibilityLabel(rangeActionAccessibilityLabel(action, prettyMetric(activeMetric, activeCustom)))
                    .font(.subheadline)
                    .foregroundStyle(Color.brandPrimary)
                    .buttonStyle(.plain)
            }
        }

        if let note = ownDays.map({ measurementExclusionNote(excluded: $0.reduce(0) { $0 + $1.excluded_unconvertible }) }) ?? measurementExclusionNote(originals) { MutedText(note) }
        if ownDays?.isEmpty == false { TimeRangeChips(value: range, onChange: { range = $0 }) }
        if ownDays?.isEmpty == true { MutedText(LINE_UNAVAILABLE) }
        else if lineWindow != nil && lineRead.isLoading { MutedText("Loading chart…") }
        else if lineWindow != nil && lineRead.error != nil { ReadFactSection(lineRead, subject: "these readings", onRetry: { lineRetry += 1 }) { _ in EmptyView() } }
        else if shownLine?.hours?.isEmpty == true { MutedText("No readings in this range.") }
        else if points.isEmpty && !originals.isEmpty { MutedText("Measurement chart unavailable — retained readings need review.") } else { MeasurementChart(
            points: points,
            range: ownDays?.isEmpty == false ? range : nil,
            refLow: eff.low,
            refHigh: eff.high,
            target: eff.target,
            refLabel: personal ? "your range" : resolved?.label == "Condition-based target" ? "target range" : "typical range",
            cumulative: cumulative,
            // A unitless custom metric used to get no Y-axis title at all.
            yLabel: effSelected.map { seriesAxisTitle($0.components(separatedBy:"\u{001f}")[0], unit) },
            grain: buckets == nil ? .raw : shownLine?.hours != nil ? .hour : .day,
            bands: cumulative ? [] : bands(buckets ?? []),
            // The person's own diastolic band (else the built-in), as web MeasurementsCard passes
            // it. Labelled init order: after `domain`, so after every argument passed here.
            ref2Low: eff.value2Low,
            ref2High: eff.value2High,
            measurementDates: true
        )
        }
        ReadingDocumentRows(repo: repo, session: session, rows: recent) { documents in
            ForEach(recent) { m in
                RowItem(
                    title: m.display(),
                    // Date AND time in the account's zone and format — two same-day readings were
                    // indistinguishable here too. The Measurements screen's row line.
                    subtitle: recentReadingLine(m) + (measurementForComputation(m) == nil ? " · Unit needs review — excluded from calculations" : "")
                        + (readingStatus(m, current).map { " · " + measurementRowStatus(m.metric_type, rangeVerdictText($0)) } ?? "")
                        + (editable ? " · tap to delete" : ""),
                    onClick: editable ? { onDeleteReading(m) } : nil
                )
                .below {
                    if let id = m.document_id {
                        ReadingDocumentLink(session: session, documents: documents, documentId: id, onOpen: onOpenDocument)
                    }
                }
            }
        }
        .sheet(isPresented: $editRangeOpen) {
            EditRangeDialog(
                repo: repo,
                familyId: familyId,
                memberId: memberId,
                memberName: "",
                metric: activeMetric,
                customMetric: activeCustom,
                unit: unit,
                override: override,
                suggestion: policySuggestion,
                summaryDelivered: policyDelivered,
                minor: minor,
                onDismiss: { editRangeOpen = false },
                onSaved: {
                    editRangeOpen = false
                    onChanged()
                }
            )
        }
    }
}

// --- hereditary risk -------------------------------------------------------

struct HereditaryRiskRow: View {
    let risk: HereditaryRiskOut

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(risk.title)
                .font(.body)
                .fontWeight(.medium)
            let who = [
                risk.relative_name,
                (risk.relation?.isEmpty == false ? risk.relation : nil)
                    ?? risk.degree.map { "\($0)° relative" },
            ].compactMap { $0 }.joined(separator: " · ")
            if !who.isEmpty { MutedText(who) }
            let detail = [
                risk.inheritance_pattern.map { p -> String in
                    let spaced = p.replacingOccurrences(of: "_", with: " ")
                    return spaced.prefix(1).uppercased() + spaced.dropFirst()
                },
                recordDateGroup(precision: risk.date_precision, year: risk.occurred_year, day: risk.occurred_on) == .unknown ? nil
                    : recordDateLabel(precision: risk.date_precision, year: risk.occurred_year, day: risk.occurred_on, approximate: risk.occurred_on_approximate),
                // The age at onset, independent of the date. Twin: Android HereditaryRiskRow.
                onsetAgeLabel(risk.onset_age_years, risk.onset_age_precision),
            ].compactMap { $0 }.joined(separator: " · ")
            if !detail.isEmpty { MutedText(detail) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 8)
        Divider().overlay(Color.brandBorder)
    }
}

// --- ad-hoc doses (insulin units / one-off meds) ---------------------------

/// The canonical interactive Doses section — a "Log dose" button, the insulin-over-time chart +
/// dose list ([DosesBody]), and delete. Owns its own load/refresh so it can be dropped into any
/// screen. Reused by the person screen and the condition hub, so there's ONE implementation.
/// TWIN: web `DosesCard`.
struct DosesSection: View {
    let repo: DossierMDRepository
    let fid: String
    let memberId: String
    let editable: Bool

    @StateObject private var captures = PendingCaptures()
    @State private var projection = PendingProjection<DoseLogOut>()
    @State private var receipt: CaptureReceipt?
    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var addOpen = false
    // The dose's save in flight, and why the last one failed (LogDoseDialog has no slot).
    // The dose attempt lives in the session's CreateSubmitStore.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var doseSubmit: CreateSubmit {
        get { submitStore[doseOwner] } nonmutating set { submitStore[doseOwner] = newValue }
    }
    /// Bumped once a dose lands, so the retained dialog opens on a fresh draft next time.
    @State private var doseFormRevision = 0
    @State private var doses: LoadState<[DoseLogOut]> = .loading

    private var doseOwner: WriteOwner { formWriteOwner(repo, fid, memberId, "doses") }
    private func saveDose(_ body: DoseLogCreate) {
        guard !doseSubmit.editsLocked else { return }
        var draft = body
        draft.member_id = memberId
        draft.taken_at = ISO8601DateFormatter().string(from: Date())
        do { dispatchDose(try formWriteSnapshot(draft, owner: doseOwner, submit: doseSubmit)) }
        catch { doseSubmit.end(formWriteFailureMessage(error, "Could not prepare this dose.")) }
    }
    /// The ONE sender for Save and Retry (a closure, so both resend this exact frozen dose through
    /// the keyed wrapper). TWIN: Android PersonScreen DosesSection doseWrite.runKeyed.
    private var dispatchDose: (WriteSnapshot) -> Void { { proposal in
        guard formWriteCurrent(proposal, repo: repo), let frozen = doseSubmit.begin(snapshot: proposal) else { return }
        let attempt = doseSubmit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await repo.logDose(snapshot.owner.familyId, try snapshot.decoded(DoseLogCreate.self), idempotencyKey: snapshot.key)
            }
            // A send hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, attempt: attempt, result) else { return }
            if let outcome = result.outcome {
                receipt = CaptureReceipt(key: frozen.key, outcome: outcome)
                addOpen = false; doseFormRevision += 1; refresh += 1
            }
        }
    } }

    var body: some View {
        let captureRead = captures.current(repo)
        let awaiting = !projectCapturedRows([], captureRead.writes.filter { $0.willReplay }, fid, memberId, "dose", DoseLogOut.self).isEmpty
        let saved = projection.baseline(doses.value, !captureRead.ready || awaiting, failed: doses.error != nil, scope: "\(fid)|\(memberId)") ?? []
        let pending = projection.update(captureRead.writes, Set(saved.map(\.id)), scope: "\(fid)|\(memberId)")
        let projected = projectCapturedRows(saved, pending, fid, memberId, "dose", DoseLogOut.self)
        let displayed: LoadState<[DoseLogOut]> = projected.isEmpty ? doses : .loaded(projected)
        SectionCard("Doses") {
            if let text = receipt?.text(captures.current(repo).writes) { MutedText(text) }
            ForEach(captures.current(repo).writes.filter {
                $0.familyId == fid && $0.kind == "dose" && $0.failureStatus != nil &&
                (try? JSONDecoder().decode(DoseLogCreate.self, from: Data($0.bodyJson.utf8)))?.member_id == memberId
            }, id: \.idempotencyKey) { write in
                let name = (try? JSONDecoder().decode(DoseLogCreate.self, from: Data(write.bodyJson.utf8)))?.name ?? "Dose"
                RefusedCaptureReceipt(repo: repo, write: write, title: "Dose refused: \(name)", noun: "dose")
            }
            if editable {
                Button {
                    addOpen = true
                } label: {
                    Text("Log dose").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            MutedText(
                "Insulin, a painkiller, a rescue inhaler — one-off doses." +
                    (editable ? " Tap a dose to delete." : "")
            )
            ActionWriteErrors(writes: actions)
            ListState(state: displayed, empty: "No doses logged.", onRetry: { refresh += 1 }) { list in
                DosesBody(
                    list: list,
                    onDelete: !editable ? nil : { d in
                        actions.run("delete|\(d.id)", "Couldn't delete this dose.", deleting: true) {
                            try await repo.api.deleteDose(fid, d.id)
                        } onDone: { refresh += 1 }
                    }
                )
            }
        }
        .observeCaptures(repo, captures, "\(repo.offlineScope()?.user ?? "")|\(fid)")
        .onChange(of: captures.confirmations) { _, _ in refresh += 1 }
        .loadTask(id: "\(memberId)|doses-section|\(refresh)", into: $doses) {
            try await repo.api.doses(fid, memberId: memberId)
        }
        .background {
            LogDoseDialog(onDismiss: { addOpen = false }, onSave: saveDose,
                isPresented: $addOpen, write: doseSubmit,
                onRetry: { if let snapshot = doseSubmit.snapshot { dispatchDose(snapshot) } },
                onStartNewAfterReview: { doseSubmit.startNewAfterReview() })
                .id("\(doseOwner.epoch ?? -1)|\(doseOwner.userId)|\(fid)|\(memberId)|\(doseFormRevision)")
        }
        // A person switch hides an unresolved dose (restored, same key, when
        // that person is shown again); the session boundary erases every one.
        .retainsCreateSubmit(owner: doseOwner, onShow: { _ in addOpen = false; receipt = nil })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            addOpen = false; receipt = nil
        }
    }
}

struct DosesBody: View {
    let list: [DoseLogOut]
    let onDelete: ((DoseLogOut) -> Void)?

    private var insulin: [DoseLogOut] {
        list.filter { $0.kind == "insulin" && $0.amount != nil }.sorted { $0.taken_at < $1.taken_at }
    }

    var body: some View {
        if insulin.count >= 2 {
            MutedText("Insulin over time")
            let pts = insulin.map { d in
                MeasurementOut(
                    id: d.id,
                    member_id: d.member_id,
                    metric_type: "other",
                    unit: d.unit ?? "units",
                    measured_at: d.taken_at,
                    value: d.amount ?? 0.0,
                    value2: nil,
                    notes: d.notes,
                    source: d.source,
                    custom_metric: "Insulin"
                )
            }
            MeasurementChart(points: pts, refLow: nil, refHigh: nil)
        }
        ForEach(list.prefix(12)) { d in
            let amt = d.amount.map { a in "\(trim(a))\(d.unit.map { " \($0)" } ?? "")" } ?? (d.unit ?? "")
            RowItem(
                title: [
                    d.name.isEmpty ? nil : d.name,
                    amt.isEmpty ? nil : amt,
                ].compactMap { $0 }.joined(separator: " · "),
                subtitle: [
                    fmtDate(d.taken_at),
                    d.source == "manual" ? nil : d.source,
                    d.notes,
                ].compactMap { $0 }.joined(separator: " · ") +
                    (onDelete != nil && !d.id.hasPrefix("pending:") ? " · tap to delete" : ""),
                onClick: d.id.hasPrefix("pending:") ? nil : onDelete.map { del in { del(d) } },
                trailing: { if d.id.hasPrefix("pending:") { Text("Pending") } }
            )
        }
    }
}

struct LogDoseDialog: View {
    let onDismiss: () -> Void
    let onSave: (DoseLogCreate) -> Void
    var isPresented: Binding<Bool>? = nil
    var write: CreateSubmit? = nil
    var onRetry: (() -> Void)? = nil
    var onStartNewAfterReview: (() -> Void)? = nil
    @State private var leaving = false
    private func close() {
        guard write?.saving != true else { return }
        if write?.snapshot != nil { leaving = true } else { onDismiss() }
    }

    @State private var kind = "insulin"
    @State private var name = ""
    @State private var amount = ""
    @State private var unit = "units"
    @State private var notes = ""
    @State private var localError: String?

    private var nameLabel: String {
        switch kind {
        case "insulin": return "Name (e.g. Insulin rapid)"
        case "inhaler": return "Name (e.g. Salbutamol)"
        default: return "Name"
        }
    }

    private func save() {
        guard write?.editsLocked != true else { return }
        let parsedAmount = parseNumber(amount)
        if !amount.isBlank && !(parsedAmount.map { $0 > 0 } ?? false) {
            localError = "Enter a positive amount."
            return
        }
        localError = nil
        onSave(
            DoseLogCreate(
                member_id: "",
                name: name.trimmingCharacters(in: .whitespaces),
                amount: parsedAmount,
                unit: unit.isEmpty ? nil : unit,
                kind: kind,
                notes: notes.isEmpty ? nil : notes
            )
        )
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        ChipRow(
                            options: [
                                ("insulin", "Insulin"),
                                ("inhaler", "Inhaler (rescue)"),
                                ("medication", "Medication"),
                                ("other", "Other"),
                            ],
                            selected: kind
                        ) { k in
                            kind = k
                            if k == "insulin" && unit.isEmpty { unit = "units" }
                            if k == "inhaler" && unit.isEmpty { unit = "puffs" }
                        }
                        Field(nameLabel, text: $name)
                        HStack(spacing: 8) {
                            DecimalField("Amount", text: $amount, error: localError) { _, _ in localError = nil }
                            Field("Unit", text: $unit)
                        }
                        MutedText("Leave the amount blank for the usual dose."
                            + (kind == "insulin" ? " Insulin with no amount is left out of charts and totals." : ""))
                        Field("Notes (optional)", text: $notes)
                    }
                    .padding(16)
                    .disabled(write?.editsLocked == true)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Log a dose")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: close).disabled(write?.saving == true)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Log", action: save)
                        .fontWeight(.semibold)
                        .disabled(write?.editsLocked == true || name.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
        }
        .safeAreaInset(edge: .bottom) {
            if let write {
                FormActionMessage(error: write.error, onRetry: write.canRetry ? onRetry : nil,
                    retryEnabled: !write.saving, failureRevision: write.failureRevision,
                    onStartNewAfterReview: write.phase == .PARKED ? onStartNewAfterReview : nil)
            }
        }
        .leaveFormPrompt($leaving, onLeave: onDismiss)
        .interactiveDismissDisabled(write?.editsLocked == true)
        .formPresentation(isPresented)
        .onChange(of: write?.key) { _, _ in
            if write?.phase == .CONFIRMED || write?.phase == .QUEUED {
                kind = "insulin"; name = ""; amount = ""; unit = "units"; notes = ""; localError = nil
            }
        }
        // A retained attempt — incl. one restored when its person is shown again —
        // reopens on exactly what was sent. TWIN: Android DosesSection log-dose memory.
        .onAppear {
            guard let sent = write?.snapshot.flatMap({ try? $0.decoded(DoseLogCreate.self) }) else { return }
            kind = sent.kind; name = sent.name; amount = sent.amount.map { formatDecimalInput($0) } ?? ""
            unit = sent.unit ?? ""; notes = sent.notes ?? ""
        }
        .presentationDetents([.medium, .large])
    }
}
