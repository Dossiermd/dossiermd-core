import SwiftUI
@testable import DossierMD

@MainActor extension CreateRetryFixtures {
    static var specs: [Spec] {
        people + clinical + tracking + exercise + composed + reminders + assessments + moreTracking + workouts + uploads + finalJourneys + onboardingSteps
    }

    private static var people: [Spec] { [
        Spec(ids: ["ios:ios/DossierMD/Screens/AllergiesScreen.swift:AllergiesScreen:createRecord:1"],
            group: "people", endpoint: "/records", response: record,
            prepare: [.tap("Add allergy or intolerance")], fill: [.text("Title", "Fixture allergy")], submit: "Save",
            view: { AnyView(AllergiesScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/MedicalHistoryScreen.swift:MedicalHistoryScreen:createRecord:1"],
            group: "people", endpoint: "/records", response: record,
            // A first record marks the "records" onboarding step done (PATCH /me).
            followingPatches: ["/me": Context.me],
            prepare: [.tap("Add a record")], fill: [.text("Title", "Fixture condition")], submit: "Save",
            view: { AnyView(MedicalHistoryScreen(vm: $0.vm, session: $0.session, preselectMemberId: "m")) }),
        // The person and their relationship are ONE POST /members (no edge request follows).
        Spec(ids: ["ios:ios/DossierMD/Screens/TreeScreen.swift:TreeScreen:createMember:1"],
            group: "people", endpoint: "/members", response: #"{"id":"new-member","display_name":"Fixture relative","journal_visibility":"private"}"#,
            // The tree passes no anchor: "…of" starts empty and is chosen deliberately.
            // A first person marks the "people" onboarding step done (PATCH /me).
            followingPatches: ["/me": Context.me],
            prepare: [.tap("Add person")], fill: [.tap("Fixture Person")] + newPersonFields, submit: "Save",
            view: { AnyView(TreeScreen(vm: $0.vm, session: $0.session, onOpenPerson: { _ in })) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/CalendarScreen.swift:EventAgenda:createEvent:2"],
            group: "people", endpoint: "/events", response: event,
            prepare: [.tap("Add event")], fill: [.text("Title", "Fixture appointment")], submit: "Save",
            view: { AnyView(CalendarScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m", onOpenReminders: {})) }),
        // The relationship rides the same POST /members.
        Spec(ids: ["ios:ios/DossierMD/Screens/Onboarding.swift:save:createMember:1"],
            group: "people", endpoint: "/members", response: #"{"id":"new-member","display_name":"Fixture relative","journal_visibility":"private"}"#,
            // Setup records each finished step on the account.
            followingPatches: ["/me": Context.me],
            prepare: [.tap("Next")], fill: [.text("Their name", "Fixture relative"), .tap("Father")], submit: "Save",
            // A saved person moves setup on to its records step.
            successLabel: "Record a condition, medication or allergy",
            view: { onboarding($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/Onboarding.swift:OnboardRecordForm:createRecord:1"],
            group: "people", endpoint: "/records", response: record,
            followingPatches: ["/me": Context.me],
            prepare: [.tap("Next"), .see("Add a family member"), .tap("Skip step"), .see("Record a condition, medication or allergy")], fill: [.text("What is it? (e.g. Asthma)", "Fixture asthma")], submit: "Save",
            // A saved record moves setup on to its measurement step.
            successLabel: "Log a measurement",
            view: { onboarding($0) }),
    ] }

    /// The record step's Medication type: a real medication, sent by the medication step's own form. Not in
    /// `specs`, which holds one case per registered sender, and that sender has its own.
    static var onboardingRecordMedication: Spec {
        Spec(ids: ["ios/onboarding-record-medication"],
            group: "people", endpoint: "/supplements", response: supplement,
            followingPatches: ["/me": Context.me],
            prepare: [.tap("Next"), .tap("Skip step"), .tap("Medication")],
            fill: [.text("Medication", "Fixture medicine")], submit: "Add medication",
            successLabel: "Log a measurement",
            view: { onboarding($0) })
    }

    private struct ViewModelHost: View {
        @ObservedObject var vm: MainViewModel
        let content: () -> AnyView
        var body: some View { content() }
    }
    /// Names the schedule writes' open template on screen (a failure lists it).
    private struct ScheduleProbe: View {
        @ObservedObject var writes: ReportScheduleWrites
        var body: some View {
            Text("schedule probe: \(writes.template?.id ?? "none"), \(ObjectIdentifier(writes).hashValue)").font(.caption2)
        }
    }
    private struct OnboardingRetryHost: View {
        let context: Context
        let person: MemberDto
        @ObservedObject private var welcome = WelcomeWizard.shared
        var body: some View {
            Button("Reopen setup") { welcome.forceOpen = true }
            GettingStartedCard(vm: context.vm, session: context.session, forceOpen: welcome.forceOpen,
                members: [person], records: [], measurements: [], documents: [])
                .onAppear { welcome.forceOpen = true }
        }
    }
    private static func onboarding(_ c: Context) -> AnyView {
        let person = try! JSONDecoder().decode(MemberDto.self, from: Data(member.utf8))
        return AnyView(OnboardingRetryHost(context: c, person: person))
    }

    /// The goal gate's follow-up steps mount as the wizard hosts them: the real step over a
    /// `FollowUpScope` whose keyed write is a `FollowUpWrite` held by the host (the wizard's own role).
    private struct FollowUpRetryHost: View {
        let context: Context
        let key: String
        @StateObject private var write = FollowUpWrite()
        var body: some View {
            followUpDef(key).content(FollowUpScope(
                familyId: "family-1", selfId: "m", onDone: { context.saved() }, markDirty: { _ in },
                addRecap: { _ in }, vm: context.vm, session: context.session, write: write))
        }
    }

    private static var onboardingSteps: [Spec] { [
        Spec(ids: ["ios:ios/DossierMD/Screens/Onboarding/MedicationStep.swift:dispatch:addSupplement:1"],
            group: "clinical", endpoint: "/supplements", response: supplement,
            fill: [.text("Medication", "Fixture medicine")], submit: "Add medication",
            view: { c in AnyView(FollowUpRetryHost(context: c, key: FollowUpKey.medication)) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/Onboarding/LabStep.swift:dispatch:createLabPanel:1"],
            group: "clinical", endpoint: "/lab-panels", response: lab,
            fill: [.text("Test name", "Fixture marker"), .text("Result", "5.4")], submit: "Save result",
            view: { c in AnyView(FollowUpRetryHost(context: c, key: FollowUpKey.lab)) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/Onboarding/RelativesStep.swift:dispatch:createMember:1"],
            group: "people", endpoint: "/members", response: newMember,
            // Nothing is preselected; the relationship is a deliberate choice.
            fill: [.text("Their name", "Fixture relative"), .tap("Mother")], submit: "Save",
            // The step finishes by offering the next relative.
            successLabel: "Add another",
            view: { c in AnyView(FollowUpRetryHost(context: c, key: FollowUpKey.relatives)) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/Onboarding/InviteStep.swift:dispatch:inviteMember:1"],
            group: "people", endpoint: "/units/family-1/invitations", response: invitation,
            fill: [.text("Email", "relative@example.test")], submit: "Create invite",
            // The step finishes on the invite's result, which offers Done.
            successLabel: "Done",
            view: { c in AnyView(FollowUpRetryHost(context: c, key: FollowUpKey.invite)) }),
    ] }

    private struct IntakeRetryHost: View {
        let context: Context
        @State private var open = true
        var body: some View {
            Button("Reopen intake") { open = true }
            IntakeWizardBody(repo: context.repo, familyId: "family-1", memberId: "m", memberName: "Fixture Person",
                catalog: try! JSONDecoder().decode(IntakeCatalogOut.self, from: Data(#"{"version":1,"groups":[{"key":"demographics","label":"Profile","kind":"fields","questions":[{"id":"blood_type","group":"demographics","kind":"text","label":"Blood type"}]}]}"#.utf8)),
                screenerDefs: [], preferred: "none", onDismiss: { open = false }, onApplied: { context.saved(); open = false }, isPresented: $open)
        }
    }

    private struct VoiceRetryHost: View {
        let context: Context
        @State private var open = true
        var body: some View {
            Button("Reopen voice") { open = true }
            VoiceAssistant(isPresented: $open, repo: context.repo, session: context.session)
        }
    }

    private static var clinical: [Spec] { [
        Spec(ids: ["ios:ios/DossierMD/Screens/CareTeamScreen.swift:CareTeamScreen:createCareProvider:1"],
            group: "clinical", endpoint: "/care-providers",
            response: #"{"id":"saved-1","name":"Dr Fixture","record_ids":[],"created_at":"2026-10-20T12:00:00Z"}"#,
            prepare: [.tap("Add provider")], fill: [.text("e.g. Dr Elena Marsh, Greenway Pharmacy", "Dr Fixture")], submit: "Add provider",
            view: { AnyView(CareTeamScreen(repo: $0.repo, session: $0.session)) }),
        Spec(ids: ["ios/genetics-create"],
            group: "clinical", endpoint: "/genetic-variants",
            response: #"{"id":"saved-1","member_id":"m","gene":"BRCA1","exclude_from_processing":true,"created_at":"2026-10-20T12:00:00Z"}"#,
            prepare: [.tap("Add variant")], fill: [.text("e.g. BRCA1", "BRCA1")], submit: "Add variant",
            view: { AnyView(GeneticsScreen(repo: $0.repo, session: $0.session)) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/LabsScreen.swift:LabsScreen:createLabPanel:1"],
            group: "clinical", endpoint: "/lab-panels", response: lab,
            prepare: [.tap("Add lab panel")],
            fill: [.text("Panel name", "Fixture panel"), .tap("Add analyte"), .text("Analyte name", "Fixture analyte"), .text("Value", "5.2"), .text("Unit", "mmol/L")],
            submit: "Save results", view: { AnyView(LabsScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: [
            "ios:ios/DossierMD/Screens/TreatmentScreen.swift:saveCycle:createTreatmentCycle:1",
        ], group: "clinical", endpoint: "/treatment-cycles",
            response: #"{"id":"saved-1","member_id":"m","regimen":"Fixture regimen","started_on":"2026-10-20","cycle_length_days":14,"status":"active","created_at":"2026-10-20T12:00:00Z"}"#,
            prepare: [.tap("Add treatment")], fill: [.text("e.g. FOLFOX, R-CHOP, Humira", "Fixture regimen")], submit: "Add treatment",
            view: { AnyView(TreatmentScreen(repo: $0.repo, session: $0.session)) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/HubsScreen.swift:create:createHub:1"],
            group: "clinical", endpoint: "/members/m/hubs",
            response: #"{"id":"saved-1","member_id":"m","title":"Fixture hub","is_virtual":false,"customized":true,"hidden":false,"tile_count":0,"position":0,"version":1,"default_window":{"preset":"30d"},"tiles":[]}"#,
            fill: [.text("e.g. My energy", "Fixture hub")], submit: "Create",
            view: { c in AnyView(NewHubDialog(repo: c.repo, familyId: "family-1", memberId: "m", onDismiss: {}, onCreated: { _ in c.saved() })) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/InsuranceScreen.swift:PoliciesTab:createInsurancePolicy:1"],
            group: "clinical", endpoint: "/insurance-policies",
            response: #"{"id":"saved-1","insurer":"Fixture insurer","created_at":"2026-10-20T12:00:00Z"}"#,
            prepare: [.tap("Policies"), .tap("Add policy")], fill: [.text("e.g. Aegis Health", "Fixture insurer")], submit: "Add policy",
            view: { AnyView(InsuranceScreen(repo: $0.repo, session: $0.session, onOpenDocument: { _ in })) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/InsuranceScreen.swift:ClaimsTab:createInsuranceClaim:1"],
            group: "clinical", endpoint: "/insurance-claims",
            response: #"{"id":"saved-1","provider":"Fixture clinic","status":"submitted","created_at":"2026-10-20T12:00:00Z"}"#,
            prepare: [.tap("Claims"), .tap("Add claim")], fill: [.text("Provider (who billed)", "Fixture clinic")], submit: "Add claim",
            view: { AnyView(InsuranceScreen(repo: $0.repo, session: $0.session, onOpenDocument: { _ in })) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/InsuranceScreen.swift:ExpensesTab:createMedicalExpense:1"],
            group: "clinical", endpoint: "/medical-expenses",
            response: #"{"id":"saved-1","expense_date":"2026-10-20","category":"other","reimbursable":false,"amount":42.5,"created_at":"2026-10-20T12:00:00Z"}"#,
            prepare: [.tap("Expenses"), .tap("Add expense")], fill: [.text("Amount", "42.50")], submit: "Add expense",
            view: { AnyView(InsuranceScreen(repo: $0.repo, session: $0.session, onOpenDocument: { _ in })) }),
    ] }

    private static var tracking: [Spec] { [
        Spec(ids: ["ios:ios/DossierMD/Screens/AccountDialogs.swift:IntimacyDialog:logIntimacy:1"],
            group: "tracking", endpoint: "/intimacy-log", response: marker, responseStatus: 200, submit: "Protected", successLabel: "Done",
            view: { AnyView(IntimacyDialog(repo: $0.repo, familyId: "family-1", memberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/EpisodesScreen.swift:EpisodesScreen:logEpisode:2"],
            group: "tracking", endpoint: "/episodes", response: marker, responseStatus: 200,
            // A resolved episode (the default status) needs how long it lasted before Save.
            prepare: [.tap("Log episode")], fill: [.text("How long (hours)", "2"), .text("Notes (optional)", "Fixture headache · café")], submit: "Save",
            view: { AnyView(EpisodesScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/JournalScreen.swift:JournalDayEditor:saveJournalEntry:2"],
            group: "tracking", endpoint: "/journal-entries", method: "PUT", response: marker, responseStatus: 200,
            fill: [.text("How was your day?", "A quiet fixture day · café")], submit: "Save today's entry",
            view: { c in
                // The person's own private prose is sealed with their journal key on the device.
                VaultCustody.storeJournalKey("user-1", vkJournal: Data((0..<32).map { UInt8($0 + 7) }))
                return AnyView(JournalScreen(repo: c.repo, session: c.session, preselectMemberId: "m"))
            }),
        Spec(ids: ["ios:ios/DossierMD/Screens/SleepScreen.swift:SleepScreen:logSleep:2"], group: "tracking", endpoint: "/sleep-entries", response: marker, responseStatus: 200,
            prepare: [.tap("Log sleep")], fill: [.text("Journal", "Fixture night")], submit: "Save",
            view: { AnyView(SleepScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/NewbornScreen.swift:NewbornScreen:logNewborn:2"],
            group: "tracking", endpoint: "/newborn-logs", response: marker, responseStatus: 200, submit: "Nurse · left",
            view: { AnyView(NewbornScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/UI/HubPanels.swift:StandTestPanel:logStandTest:2"],
            group: "tracking", endpoint: "/stand-tests", response: marker, responseStatus: 200,
            prepare: [.tap("Log a test")], fill: [.text("Resting (lying) heart rate", "60"), .text("1 min", "80")], submit: "Save",
            view: { AnyView(StandTestPanel(repo: $0.repo, session: $0.session, fid: "family-1", memberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/Onboarding.swift:OnboardMeasurementForm:logMeasurement:2"],
            group: "tracking", endpoint: "/measurements", response: marker, responseStatus: 200,
            prepare: [.tap("Next"), .see("Add a family member"), .tap("Skip step"), .see("Record a condition, medication or allergy"), .tap("Skip step"), .see("Log a measurement")], fill: [.text("Value (kg)", "72.5")], submit: "Save",
            // A saved reading moves setup on to its document step.
            successLabel: "Upload a document", view: { onboarding($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/NutritionDialogs.swift:AddFoodDialog:logFood:2"], group: "tracking", endpoint: "/food-entries", response: marker, responseStatus: 200,
            followingPatches: ["/me": Context.me],
            prepare: [.tap("Custom")], fill: [.text("Food name", "Fixture oatmeal")], submit: "Add to diary",
            view: { food($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/NutritionDialogs.swift:AddFoodDialog:logFood:1"],
            group: "tracking", endpoint: "/food-entries", response: marker, responseStatus: 200,
            reads: ["/families/family-1/food-catalog": #"[{"id":"food-1","name":"Fixture oats","calories":200,"serving_qty":100,"serving_unit":"g","is_custom":true}]"#],
            fill: [.search("Search foods", "Fixture oats"), .tap("Fixture oats"), .text("Amount", "2")], submit: "Add to diary",
            view: { food($0) }),
    ] }

    private static func food(_ c: Context) -> AnyView {
        AnyView(AddFoodDialog(repo: c.repo, familyId: "family-1", memberId: "m", day: c.day,
            initialMeal: "breakfast", imperial: false, onDismiss: {}, onLogged: { _ in c.saved() }))
    }

    private static var exercise: [Spec] { [
        Spec(ids: ["ios:ios/DossierMD/Screens/ExerciseScreen.swift:content:createWorkoutPlan:1"],
            group: "exercise_uploads", endpoint: "/workout-plans", response: #"{"id":"saved-1","name":"Fixture plan","days":[]}"#,
            // A plan is built from routines: "New plan" stays off until there is one.
            reads: ["/families/family-1/workout-routines": #"[{"id":"routine-1","name":"Fixture routine","member_id":"m","exercises":[]}]"#],
            prepare: [.tap("Manage routines, plans & goal"), .tap("New plan")], fill: [.text("Plan name (e.g. PPL)", "Fixture plan")], submit: "Create",
            view: { AnyView(ExerciseScreen(repo: $0.repo, session: $0.session, view: "overview", preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/WorkoutEditor.swift:AddWorkoutDialog:createExercise:1"],
            group: "exercise_uploads", endpoint: "/exercise-catalog",
            response: #"{"id":"saved-1","name":"Fixture exercise","measurement_type":"weight_reps","is_custom":true}"#,
            prepare: [.text("Search exercises to add", "Fixture exercise"), .tap("Add “Fixture exercise” as custom")], submit: "Add",
            view: { workout($0) }),
    ] }

    private static func workout(_ c: Context) -> AnyView {
        AnyView(AddWorkoutDialog(repo: c.repo, familyId: "family-1", memberId: "m", day: c.day,
            existing: nil, priorSessions: [], onDismiss: {}, onSaved: { c.saved() }))
    }

    private static var composed: [Spec] { [
        // Family-history capture: stage 1 is the ONE member POST (relationship inside); stage 2
        // is the canonical record form for that saved relative, retried alone under its own key.
        Spec(ids: ["ios:ios/DossierMD/Screens/FamilyHistoryCapture.swift:FamilyHistoryCapture:createMember:1"],
            group: "people", endpoint: "/members", response: newMember,
            reads: familyHistoryReads,
            // A first person marks the "people" onboarding step done (PATCH /me).
            followingPatches: ["/me": Context.me],
            prepare: [.tap("Add a relative")], fill: newPersonFields, submit: "Save relative",
            // A saved relative moves the capture on to the condition form.
            successLabel: "Relevant to blood relatives",
            view: { AnyView(FamilyHistoryScreen(repo: $0.repo, session: $0.session)) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/FamilyHistoryCapture.swift:FamilyHistoryCapture:createRecord:1"],
            group: "people", endpoint: "/records", response: record,
            reads: familyHistoryReads,
            precedingWrites: ["/members": newMember],
            prepare: [.tap("Add a relative")] + newPersonFields + [.tap("Save relative")],
            fill: [.text("Title", "Fixture condition")], submit: "Save",
            view: { AnyView(FamilyHistoryScreen(repo: $0.repo, session: $0.session)) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/UsersScreen.swift:UsersScreen:inviteMember:1"],
            group: "people", endpoint: "/units/family-1/invitations", response: invitation,
            reads: ["/families/family-1/memberships": "[]", "/units/family-1/invitations": "[]"],
            prepare: [.tap("Invite")], fill: [.text("Email", "relative@example.test")], submit: "Send invite",
            view: { AnyView(UsersScreen(repo: $0.repo, session: $0.session, onOpenSecurity: {})) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/PersonScreen.swift:PersonScreen:createRelationship:1"],
            group: "people", endpoint: "/relationships", response: relationship,
            reads: ["/families/family-1/members": "[\(member),\(newMember)]"],
            prepare: [.tap("Add relationship")], fill: [.tap("Fixture relative")], submit: "Save", view: { person($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/PersonScreen.swift:create:inviteMember:1"],
            group: "people", endpoint: "/units/family-1/invitations", response: invitation,
            reads: ["/families/family-1/members/m": #"{"id":"m","display_name":"Fixture Person","journal_visibility":"private"}"#],
            prepare: [.tap("More"), .tap("Give login access")], fill: [.text("Their email", "relative@example.test")], submit: "Create invite",
            // The editor finishes by showing the invite it made.
            successLabel: "Done", view: { person($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/PersonSections.swift:PersonHealthSections:createRecord:1"],
            group: "people", endpoint: "/records", response: record,
            prepare: [.tap("Add allergy / intolerance")], fill: [.text("Title", "Fixture allergy")], submit: "Save", view: { personSections($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/PersonSections.swift:PersonHealthSections:createRecord:2"],
            group: "people", endpoint: "/records", response: record,
            prepare: [.tap("Add record")], fill: [.text("Title", "Fixture condition")], submit: "Save", view: { personSections($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/PersonSections.swift:PersonHealthSections:createLabPanel:1"],
            group: "clinical", endpoint: "/lab-panels", response: lab,
            prepare: [.tap("Add lab panel")], fill: panelFields, submit: "Save results", view: { personSections($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/DocumentLabPanelButton.swift:DocumentLabPanelButton:createLabPanel:1"],
            group: "clinical", endpoint: "/lab-panels", response: lab,
            prepare: [.tap("Add lab results by hand")], fill: panelFields, submit: "Save results",
            view: { c in AnyView(DocumentLabPanelButton(repo: c.repo, fid: "family-1", doc: decodedDocument, session: c.session, currentSession: { c.session })) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/PersonSections.swift:DosesSection:logDose:2"],
            group: "tracking", endpoint: "/doses", response: marker, responseStatus: 200,
            prepare: [.tap("Log dose")], fill: [.text("Name (e.g. Insulin rapid)", "Fixture insulin"), .text("Amount", "2")], submit: "Log",
            view: { AnyView(DosesSection(repo: $0.repo, fid: "family-1", memberId: "m", editable: true)) }),
        Spec(ids: [
            "ios:ios/DossierMD/Screens/MeasurementsScreen.swift:resolvedContent:notesCard:1",
            "ios:ios/DossierMD/Screens/MeasurementsScreen.swift:notesCard:createAnnotation:1",
        ], group: "tracking", endpoint: "/measurement-annotations", response: #"{"id":"saved-1","member_id":"m","metric_type":"weight","at":"2026-10-20T12:00:00Z","note":"Fixture chart note"}"#,
            // One reading on record: with none, first-run setup stands in for the page.
            reads: ["/families/family-1/measurements": #"[{"id":"reading-1","member_id":"m","metric_type":"weight","unit":"kg","value":70,"measured_at":"2026-10-19T08:00:00Z","source":"manual"}]"#,
                    "/families/family-1/measurements/index": #"{"complete":true,"readings":[{"id":"reading-1","member_id":"m","metric_type":"weight","unit":"kg","value":70,"measured_at":"2026-10-19T08:00:00Z","source":"manual"}]}"#],
            fill: [.text("Note (e.g. started insulin)", "Fixture chart note")], submit: "Add note",
            view: { AnyView(MeasurementsScreen(vm: $0.vm, session: $0.session, preselectMemberId: "m", preselectMetric: "weight")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/ImmunizationsScreen.swift:ImmunizationsScreen:createImmunization:1"],
            group: "clinical", endpoint: "/immunizations", response: immunization,
            fill: [.text("Provider (optional)", "Fixture clinic")], submit: "Record dose",
            view: { AnyView(ImmunizationsScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: [
            "ios:ios/DossierMD/Screens/ImmunizationsScreen.swift:ImmunizationsScreen:markGiven:1",
            "ios:ios/DossierMD/Screens/ImmunizationsScreen.swift:markGiven:createImmunization:1",
        ], group: "clinical", endpoint: "/immunizations", response: immunization,
            reads: ["/families/family-1/members": childMember], submit: markFirstDose,
            submitActions: [.tap(markFirstDose), .tap("Record dose")],
            view: { AnyView(ImmunizationsScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/SupplementDialogs.swift:AddSupplementDialog:addSupplement:1"],
            group: "tracking", endpoint: "/supplements", response: supplement,
            prepare: [.tap("Custom")], fill: [.text("Name", "Fixture supplement"), .toggle(DOSE_NOT_KNOWN)], submit: "Add supplement",
            view: { supplementForm($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/SupplementDialogs.swift:AddSupplementDialog:createSupplementCatalog:1"],
            group: "tracking", endpoint: "/supplement-catalog",
            response: #"{"id":"catalog-1","name":"Fixture supplement","kind":"supplement","is_custom":true}"#,
            precedingWrites: ["/supplements": supplement],
            prepare: [.tap("Custom")], fill: [.text("Name", "Fixture supplement"), .toggle(DOSE_NOT_KNOWN), .toggle("Save to my supplements for next time")], submit: "Add supplement",
            view: { supplementForm($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/NutritionDialogs.swift:AddFoodDialog:createFood:1"],
            group: "tracking", endpoint: "/food-catalog",
            response: #"{"id":"food-1","name":"Fixture oats","calories":200,"serving_qty":100,"serving_unit":"g","is_custom":true}"#,
            precedingWrites: ["/food-entries": marker],
            prepare: [.tap("Custom")], fill: [.text("Food name", "Fixture oats"), .toggle("Save to my foods for next time")], submit: "Add to diary", view: { food($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/NutritionDialogs.swift:AddFoodDialog:logFood:3"],
            group: "tracking", endpoint: "/food-entries", response: marker, responseStatus: 200,
            reads: ["/families/family-1/food-entries": #"[{"id":"food-history","member_id":"m","logged_on":"2026-10-20","meal":"breakfast","name":"Fixture oats","quantity":1,"serving_unit":"serving","nutrients":{"calories":200},"source":"manual"}]"#],
            prepare: [.tap("Recents")], submit: "Fixture oats", view: { food($0) }),
    ] }

    private static var reminders: [Spec] { [
        Spec(ids: [
            "ios:ios/DossierMD/Screens/InsuranceScreen.swift:PoliciesTab:addRenewalReminder:1",
            "ios:ios/DossierMD/Screens/InsuranceScreen.swift:addRenewalReminder:createEvent:1",
        ], group: "clinical", endpoint: "/events", response: event,
            reads: ["/families/family-1/insurance-policies": #"[{"id":"policy-1","member_id":"m","renewal_date":"2026-11-01","insurer":"Fixture insurer","created_at":"2026-10-20T12:00:00Z"}]"#],
            prepare: [.tap("Policies")], submit: "Add a renewal reminder for Fixture insurer",
            view: { AnyView(InsuranceScreen(repo: $0.repo, session: $0.session, onOpenDocument: { _ in })) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/SleepScreen.swift:createReminder:createEvent:1"],
            group: "tracking", endpoint: "/events", response: event, submit: "Set reminder",
            view: { AnyView(SleepScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: [
            "ios:ios/DossierMD/Screens/ExerciseScreen.swift:analytics:upcomingClassesSection:1",
            "ios:ios/DossierMD/Screens/ExerciseScreen.swift:upcomingClassesSection:attend:1",
            "ios:ios/DossierMD/Screens/ExerciseScreen.swift:attend:resolveEvent:1",
        ], group: "exercise_uploads", endpoint: "/events/event-1/resolve", response: event, responseStatus: 200,
            reads: ["/families/family-1/events": "[\(classEvent)]"], submit: "Attended",
            view: { AnyView(ExerciseScreen(repo: $0.repo, session: $0.session, view: "classes", preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/ExerciseScreen.swift:content:createEvent:2"],
            group: "exercise_uploads", endpoint: "/events", response: classEvent,
            prepare: [.tap("Book a class")], fill: [.text("Title", "Fixture class")], submit: "Save",
            view: { AnyView(ExerciseScreen(repo: $0.repo, session: $0.session, view: "classes", preselectMemberId: "m")) }),
        // The single-person class booking (AddEventDialog onSave) — the same sheet
        // and fixture as the several-people case above, which owns ordinal 2.
        Spec(ids: ["ios:ios/DossierMD/Screens/ExerciseScreen.swift:content:createEvent:1"],
            group: "exercise_uploads", endpoint: "/events", response: classEvent,
            prepare: [.tap("Book a class")], fill: [.text("Title", "Fixture class")], submit: "Save",
            view: { AnyView(ExerciseScreen(repo: $0.repo, session: $0.session, view: "classes", preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/CalendarScreen.swift:EventAgenda:resolveEvent:1"],
            group: "people", endpoint: "/events/event-1/resolve", response: event, responseStatus: 200,
            reads: ["/families/family-1/events": "[\(event.replacingOccurrences(of: "2026-10-21", with: isoDate(Date().addingTimeInterval(-86_400))))]"], submit: "Attended",
            view: { AnyView(CalendarScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m", initialEventId: "event-1", onOpenReminders: {})) }),
    ] }

    private static let familyHistoryReads: [String: String] = [
        "/families/family-1/family-history": #"{"entries":[]}"#,
        "/families/family-1/tree": #"{"root_member_id":"m","nodes":[],"edges":[]}"#,
    ]
    private static let newPersonFields: [Action] = [
        .tap("Father"), .text("Name", "Fixture relative"), .tap("Year only"), .tap("Year of birth"), .tap("1990"),
        .toggle("I'm recording health information about another person. I'm their parent or guardian, have their consent, or it's family-history information it's appropriate for me to keep."),
    ]

    private static let relationship = #"{"id":"edge-1","from_member_id":"m","to_member_id":"new-member","relation_type":"parent","biological":true}"#
    private static let newMember = #"{"id":"new-member","display_name":"Fixture relative","journal_visibility":"private"}"#
    private static let invitation = #"{"id":"invite-1","family_id":"family-1","created_at":"2026-10-20T12:00:00Z","email":"relative@example.test","role":"member","status":"pending","invite_url":"https://example.test/invite/fictional","expires_at":"2026-10-27T12:00:00Z"}"#
    private static let classEvent = #"{"id":"event-1","member_id":"m","event_type":"class","title":"Fixture class","scheduled_for":"2099-10-21","status":"scheduled","reminder_days_before":0,"created_at":"2026-10-20T12:00:00Z"}"#
    private static let supplement = #"{"id":"supplement-1","member_id":"m","name":"Fixture supplement","kind":"supplement","active":true,"frequency":"daily","schedule":{"version":1,"pattern":"daily","slots":[{"id":"morning","time":"08:00","amount":1}],"remind":false}}"#
    /// The same item tracking its supply.
    private static let trackedSupplement = #"{"id":"supplement-1","member_id":"m","name":"Fixture supplement","kind":"supplement","active":true,"frequency":"daily","schedule":{"version":1,"pattern":"daily","slots":[{"id":"morning","time":"08:00","amount":1}],"remind":false},"supply":{"unit":"tablet","per_dose":1,"pack_size":30,"warn_days":7,"warn_left":5,"on_hand":23,"status":"ok","as_needed":false,"days_left":23,"beyond_horizon":false,"as_of":"2026-10-20"}}"#
    private static let panelFields: [Action] = [.text("Panel name", "Fixture panel"), .tap("Add analyte"), .text("Analyte name", "Fixture analyte"), .text("Value", "5.2"), .text("Unit", "mmol/L")]
    private static var decodedDocument: DocumentOut {
        try! JSONDecoder().decode(DocumentOut.self, from: Data(#"{"id":"doc-1","member_id":"m","filename":"fixture.pdf","content_type":"application/pdf","document_type":"lab_report","document_date":"2026-10-20","scan_status":"clean"}"#.utf8))
    }
    private static func supplementForm(_ c: Context) -> AnyView {
        AnyView(AddSupplementDialog(repo: c.repo, familyId: "family-1", memberId: "m", kind: "supplement", onDismiss: {}, onSaved: { c.saved() }))
    }
    private static func person(_ c: Context) -> AnyView {
        AnyView(PersonScreen(vm: c.vm, session: c.session, memberId: "m", onBack: {}))
    }
    private static func personSections(_ c: Context) -> AnyView {
        AnyView(PersonHealthSections(repo: c.repo, session: c.session, currentSession: { c.session }, memberId: "m", memberName: "Fixture Person", editable: true, actions: ActionWrites(),
            onOpenCollection: { _ in }, onOpenSleep: {}, onOpenCycle: {}, onOpenNutrition: {}, onOpenExercise: {}, onOpenMeasurements: {}, onOpenLabs: {}, labsEnabled: true))
    }

    private static var assessments: [Spec] { [
        Spec(ids: ["ios:ios/DossierMD/Screens/AssessmentsScreen.swift:AssessmentsScreen:createAssessment:1"],
            group: "clinical", endpoint: "/assessments", response: assessment,
            reads: questionnaireReads, fill: [.text("0–10", "3")], submit: "Save",
            // A saved first take offers a retake reminder at once.
            successLabel: "No thanks",
            view: { AnyView(AssessmentsScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m", initialTakeKey: "fixture")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/AssessmentsScreen.swift:ScopedAssessmentsPersonSection:createAssessment:1"],
            group: "clinical", endpoint: "/assessments", response: assessment,
            reads: questionnaireReads, prepare: [.tap("Take questionnaire"), .tap("Fixture questionnaire")],
            fill: [.text("0–10", "3")], submit: "Save", successLabel: "No thanks",
            view: { AnyView(AssessmentsPersonSection(repo: $0.repo, fid: "family-1", memberId: "m", editable: true)) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/AssessmentsScreen.swift:AssessmentsScreen:createEvent:1"],
            group: "clinical", endpoint: "/events", response: event,
            reads: questionnaireReads, precedingWrites: ["/assessments": assessment],
            prepare: [.text("0–10", "3"), .tap("Save")], submit: "Every month",
            view: { AnyView(AssessmentsScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m", initialTakeKey: "fixture")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/AssessmentsScreen.swift:ScopedAssessmentsPersonSection:createEvent:1"],
            group: "clinical", endpoint: "/events", response: event,
            reads: questionnaireReads, precedingWrites: ["/assessments": assessment],
            prepare: [.tap("Take questionnaire"), .tap("Fixture questionnaire"), .text("0–10", "3"), .tap("Save")], submit: "Every month",
            view: { AnyView(AssessmentsPersonSection(repo: $0.repo, fid: "family-1", memberId: "m", editable: true)) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/AssessmentsScreen.swift:AssessmentsScreen:createEvent:2"],
            group: "clinical", endpoint: "/events", response: event,
            reads: questionnaireReads, prepare: [.tap("Reminders"), .tap("Fixture questionnaire")], submit: "Every month",
            view: { AnyView(AssessmentsScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/AssessmentsScreen.swift:MoodCheckinCard:logMeasurement:2"],
            group: "clinical", endpoint: "/measurements", response: marker, responseStatus: 200,
            reads: questionnaireReads, submit: "Mood 7 of 10", successLabel: "Saved — refreshing before another edit",
            view: { AnyView(AssessmentsScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/WorkoutEditor.swift:AddWorkoutDialog:createAssessment:1"],
            group: "exercise_uploads", endpoint: "/assessments", response: assessment,
            reads: ["/families/family-1/questionnaire-catalog": questionnaireCatalog.replacingOccurrences(of: "fixture", with: "readiness_checkin")],
            prepare: [.tap("How ready are you today?")], fill: [.text("0–10", "3")], submit: "Save", view: { workout($0) }),
    ] }

    private static let questionnaireCatalog = #"{"questionnaires":[{"key":"fixture","name":"Fixture questionnaire","short_name":"Fixture","category":"mood","description":"Fixture questionnaire description","instructions":"Enter a count","disclaimer":"Fixture questionnaire","citation":"Fixture","max_score":10,"questions":[{"id":"q1","text":"Fixture count","input":"count","count_min":0,"count_max":10,"options":[]}],"bands":[{"min":0,"max":10,"label":"Fixture band","severity":"minimal"}]}],"crisis_resources":{"lines":[],"fallback_url":"https://example.test/help","emergency_hint":"Fixture help"}}"#
    private static var questionnaireReads: [String: String] { ["/families/family-1/questionnaire-catalog": questionnaireCatalog] }
    private static let assessment = #"{"id":"assessment-1","member_id":"m","questionnaire_key":"fixture","taken_on":"2026-10-20","score":3,"max_score":10,"answers":{"q1":3},"created_at":"2026-10-20T12:00:00Z"}"#

    private static var moreTracking: [Spec] { [
        Spec(ids: ["ios:ios/DossierMD/Screens/CycleScreen.swift:CycleScreen:logCycleDay:2"],
            group: "tracking", endpoint: "/cycle-logs", response: marker, responseStatus: 200,
            // The day editor holds Save until the family's privacy default is known.
            reads: ["/families/family-1/usage": #"{"members_used":1,"member_seats":10,"storage_used_bytes":0,"storage_quota_bytes":1000000,"preferred_taxonomy":"none","default_private":false}"#],
            fill: [.text("Notes", "Fixture cycle day")], submit: "Save day",
            view: { AnyView(CycleScreen(vm: $0.vm, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/CycleScreen.swift:createReminder:createEvent:1"],
            group: "tracking", endpoint: "/events", response: event, submit: "Remind me daily",
            view: { AnyView(CycleScreen(vm: $0.vm, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/NutritionScreen.swift:NutritionBody:logMeasurement:2"],
            group: "tracking", endpoint: "/measurements", response: marker, responseStatus: 200,
            fill: [.text("ml", "250")], submit: "Add",
            view: { AnyView(NutritionScreen(vm: $0.vm, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/NutritionScreen.swift:NutritionBody:createMealPreset:1"],
            group: "tracking", endpoint: "/meal-presets", response: meal,
            prepare: [.tap("New saved meal")], fill: [.text("Name", "Fixture meal"), .text("Calories (kcal)", "250")], submit: "Save",
            view: { AnyView(NutritionScreen(vm: $0.vm, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/NutritionScreen.swift:NutritionBody:logMealPreset:1"],
            group: "tracking", endpoint: "/meal-presets/meal-1/log", response: marker, responseStatus: 200,
            reads: ["/families/family-1/meal-presets": "[\(meal)]"], submit: "Log",
            view: { AnyView(NutritionScreen(vm: $0.vm, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/UI/HubPanels.swift:TriggersPanel:logEpisode:2"],
            group: "tracking", endpoint: "/episodes", response: marker, responseStatus: 200,
            reads: packReads, submit: "Log headache", view: { triggers($0) }),
        Spec(ids: ["ios:ios/DossierMD/UI/HubPanels.swift:TriggersPanel:logCheckin:2"],
            group: "tracking", endpoint: "/daily-checkins", response: marker, responseStatus: 200,
            reads: packReads, prepare: [.tap("Check in")], fill: [.tap("3")], submit: "Save",
            // The check-in finishes by closing; its toolbar Save can read as enabled for a moment.
            successWhenGone: "Today's check-in", view: { triggers($0) }),
        Spec(ids: [
            "ios:ios/DossierMD/UI/HubPanels.swift:TriggersPanel:setReminder:1",
            "ios:ios/DossierMD/UI/HubPanels.swift:setReminder:createEvent:1",
        ], group: "tracking", endpoint: "/events", response: event,
            reads: packReads, submit: "Remind me to check in daily", view: { triggers($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/PregnancyScreen.swift:PregnancyScreen:logPregnancyEvent:2"],
            group: "tracking", endpoint: "/pregnancy-logs", response: marker, responseStatus: 200,
            reads: ["/families/family-1/pregnancies": "[\(pregnancy)]"],
            prepare: [.tap("Start & count first kick")], fill: [.tap("Record a kick")], submit: "Finish & save", successLabel: "Start & count first kick",
            view: { AnyView(PregnancyScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/PregnancyScreen.swift:PregnancyScreen:logPregnancyEvent:4"],
            group: "tracking", endpoint: "/pregnancy-logs", response: marker, responseStatus: 200,
            reads: ["/families/family-1/pregnancies": "[\(pregnancy)]"],
            prepare: [.tap("Start a contraction")], submit: "Stop", successLabel: "Start a contraction",
            view: { AnyView(PregnancyScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: [
            "ios:ios/DossierMD/Screens/ReportsScreen.swift:ReportsScreen:saveTemplate:1",
            "ios:ios/DossierMD/Screens/ReportsScreen.swift:saveTemplate:createReportTemplate:1",
        ], group: "clinical", endpoint: "/report-templates", response: reportTemplate,
            prepare: [.tap("Save as template")], fill: [.text("Template name (e.g. GP visit pack)", "Fixture template")], submit: "Save",
            view: { AnyView(ReportsScreen(vm: $0.vm, session: $0.session)) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/ReportsScreen.swift:create:createReportSchedule:1"],
            group: "clinical", endpoint: "/report-schedules",
            response: #"{"id":"schedule-1","template_id":"template-1","member_id":"m","template_name":"Fixture template","recipient_email":"recipient@example.test","cadence":"monthly","active":true,"password_set":true,"next_run_at":"2026-11-01T12:00:00Z","created_at":"2026-10-20T12:00:00Z"}"#,
            reads: ["/families/family-1/report-templates": "[\(reportTemplate)]"],
            prepare: [.tap("Schedule")], fill: [.text("Recipient email", "recipient@example.test")], submit: "Schedule",
            // Built under the view model, as the app's signed-in shell is: the schedule writes the
            // screen holds follow the session the model publishes.
            view: { c in AnyView(ViewModelHost(vm: c.vm) {
                AnyView(VStack {
                    ScheduleProbe(writes: c.vm.reportScheduleWrites(c.session))
                    ReportsScreen(vm: c.vm, session: c.session)
                })
            }) }),
    ] }

    private static let meal = #"{"id":"meal-1","name":"Fixture meal","meal":"breakfast","nutrients":{"calories":250},"created_at":"2026-10-20T12:00:00Z"}"#
    /// A child: an adult has no due or overdue dose to tap.
    private static let markFirstDose = "Record Hepatitis B dose 1 as given"
    private static let childMember = #"[{"id":"m","display_name":"Fixture Person","is_self":true,"birth_date":"2019-01-01","journal_visibility":"private"}]"#
    private static let immunization = #"{"id":"saved-1","member_id":"m","vaccine_code":"yellow_fever","dose_number":1,"given_on":"2026-10-20","provider":"Fixture clinic"}"#
    private static let pregnancy = #"{"id":"pregnancy-1","member_id":"m","started_on":"2026-06-01","due_date":"2027-03-08","active":true}"#
    private static let reportTemplate = #"{"id":"template-1","member_id":"m","name":"Fixture template","sections":["records"],"selection_policy_version":"doctor-v1","created_at":"2026-10-20T12:00:00Z"}"#
    private static let packReads = ["/families/family-1/condition-pack-catalog": #"{"packs":[{"key":"migraine","label":"Fixture migraine","symptom_kinds":["headache"],"checkin_fields":[{"key":"stress","label":"Stress","kind":"scale"}]}]}"#]
    private static func triggers(_ c: Context) -> AnyView {
        AnyView(TriggersPanel(repo: c.repo, session: c.session, fid: "family-1", memberId: "m", packKey: "migraine", recordId: nil, openCheckin: false))
    }

    private static var workouts: [Spec] { [
        Spec(ids: [
            "ios:ios/DossierMD/Screens/WorkoutEditor.swift:AddWorkoutDialog:editorContent:1",
            "ios:ios/DossierMD/Screens/WorkoutEditor.swift:editorContent:saveAsRoutine:1",
            "ios:ios/DossierMD/Screens/WorkoutEditor.swift:saveAsRoutine:createRoutine:1",
        ], group: "exercise_uploads", endpoint: "/workout-routines", response: routine,
            fill: [.text("Workout name", "Fixture routine")], submit: "Save as routine",
            view: { workoutWithExercise($0) }),
        Spec(ids: [
            "ios:ios/DossierMD/Screens/WorkoutEditor.swift:AddWorkoutDialog:replaceRoutine:1",
            "ios:ios/DossierMD/Screens/WorkoutEditor.swift:replaceRoutine:createRoutine:1",
        ], group: "exercise_uploads", endpoint: "/workout-routines", response: routine,
            followingDeletes: ["/workout-routines/routine-1"],
            fill: [.text("Workout name", "Updated fixture routine")], submit: "Update routine",
            view: { workoutWithExercise($0, editRoutine: true) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/WorkoutEditor.swift:editorContent:replaceRoutine:1"],
            group: "exercise_uploads", endpoint: "/workout-routines", response: routine,
            followingDeletes: ["/workout-routines/routine-1"],
            fill: [.text("Workout name", "Updated fixture routine")], submit: "Update routine “Fixture routine”",
            view: { workoutWithExercise($0, fromRoutine: true) }),
        Spec(ids: [
            "ios:ios/DossierMD/Screens/WorkoutEditor.swift:AddWorkoutDialog:saveSession:3",
            "ios:ios/DossierMD/Screens/WorkoutEditor.swift:sendSession:logWorkout:1",
        ], group: "exercise_uploads", endpoint: "/workout-sessions", response: marker, responseStatus: 200,
            prepare: [.tap("Log")], submit: "Done", view: { workoutWithExercise($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/WorkoutEditor.swift:AddWorkoutDialog:saveSession:1"],
            group: "exercise_uploads", endpoint: "/workout-sessions", response: marker, responseStatus: 200,
            fill: [.text("Workout name", "Fixture workout")], submit: "Log",
            view: { workoutWithExercise($0, historyAvailable: false) }),
    ] }

    private static func workoutWithExercise(_ c: Context, editRoutine: Bool = false, fromRoutine: Bool = false, historyAvailable: Bool = true) -> AnyView {
        let exercise = try! JSONDecoder().decode(WorkoutExerciseDto.self, from: Data(#"{"name":"Fixture press","measurement_type":"weight_reps","sets":[{"set_type":"working","weight":10,"reps":5,"completed":true}]}"#.utf8))
        let routine = try! JSONDecoder().decode(RoutineOut.self, from: Data(Self.routine.utf8))
        return AnyView(AddWorkoutDialog(repo: c.repo, familyId: "family-1", memberId: "m", day: c.day,
            existing: nil, priorSessions: [], prefill: [exercise], prefillTitle: "Fixture workout",
            startedFromRoutine: fromRoutine ? routine : nil, routineEdit: editRoutine ? routine : nil,
            onDismiss: {}, onSaved: { c.saved() }, onRoutineSaved: { c.saved() }, historyAvailable: historyAvailable))
    }

    private static var uploads: [Spec] { [
        Spec(ids: [
            "ios:ios/DossierMD/Screens/DocumentsScreen.swift:DocumentsScreen:uploadDocument:1",
        ], group: "exercise_uploads", endpoint: "/documents", response: "[\(document)]",
            prepare: [.tap("Upload document"), .tap("Choose a file"), .file("fixture.txt", Data("Fictional document · café".utf8))], submit: "Upload",
            view: { documents($0) }),
        Spec(ids: [
            "ios:ios/DossierMD/Screens/DocumentsScreen.swift:DocumentsScreen:uploadCollection:1",
        ], group: "exercise_uploads", endpoint: "/collections",
            response: #"{"id":"collection-1","member_id":"m","name":"Fixture collection","document_type":"other","document_count":1,"size_bytes":24,"created_at":"2026-10-20T12:00:00Z"}"#,
            prepare: [.tap("Upload collection / study"), .tap("Choose files or a .zip"), .file("fixture.txt", Data("Fictional collection · café".utf8))],
            fill: [.text("Study name (e.g. Brain MRI 2024)", "Fixture collection")], submit: "Upload 1 file(s)", view: { documents($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/Onboarding.swift:dispatch:uploadDocument:1"],
            group: "exercise_uploads", endpoint: "/documents", response: "[\(document)]",
            prepare: [.tap("Next"), .see("Add a family member"), .tap("Skip step"), .see("Record a condition, medication or allergy"), .tap("Skip step"), .see("Log a measurement"), .tap("Skip step"), .see("Upload a document"),
                .tap("Choose a file"), .file("fixture.txt", Data("Fictional onboarding document".utf8))], submit: "Save",
            // A saved document moves setup on to its goals screen.
            successLabel: "What do you want to use DossierMD for?", view: { onboarding($0) }),
        Spec(ids: [
            "ios:ios/DossierMD/Screens/ParseDocumentScreen.swift:ExtractSection:logMeasurement:2",
        ], group: "exercise_uploads", endpoint: "/measurements", response: marker, responseStatus: 200,
            reads: ["/families/family-1/documents": "[\(document)]", "/families/family-1/documents/doc-1": document], precedingWrites: extractionWrites,
            // The onboarding upload case before this one marks its step done (PATCH /me) as it leaves.
            followingPatches: ["/documents/doc-1": document, "/me": Context.me],
            prepare: [.tap("fixture.txt")], submit: "Import 1 reading(s)", successLabel: "Saved 1 reading.",
            view: { c in AnyView(ParseDocumentScreen(repo: c.repo, session: c.session, currentSession: { c.session })) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/ParseDocumentScreen.swift:ExtractSection:createLabPanel:1"],
            group: "exercise_uploads", endpoint: "/lab-panels", response: lab,
            reads: ["/families/family-1/documents": "[\(document)]", "/families/family-1/documents/doc-1": document], precedingWrites: extractionWrites,
            // The onboarding upload case before this one marks its step done (PATCH /me) as it leaves.
            followingPatches: ["/documents/doc-1": document, "/me": Context.me],
            prepare: [.tap("fixture.txt"), .tap("Review 1 lab result")], fill: [.text("Panel name", "Fixture panel")], submit: "Save results",
            view: { c in AnyView(ParseDocumentScreen(repo: c.repo, session: c.session, currentSession: { c.session })) }),
        // The day sheet walks its rows in order; one row is one keyed create, recovered by its Retry.
        Spec(ids: ["ios:ios/DossierMD/Screens/MeasurementDaySheet.swift:runDay:submitMeasurement:2"],
            group: "tracking", endpoint: "/measurements", response: #"{"id":"saved-1","idempotent_replay":true}"#, responseStatus: 200,
            reads: ["/families/family-1/measurements": "[]"],
            fill: [.date("Time"), .text("Value", "72.5")], submit: "Save readings",
            // The sheet stays open on its saved, locked row; its progress line says the row landed.
            successWhenGone: measurementDaySummary(total: 1, confirmed: 0, queued: 0),
            view: { c in AnyView(MeasurementDaySheet(repo: c.repo, familyId: "family-1",
                owner: formWriteOwner(c.repo, "family-1", "m", "measurements", userId: "user-1"), clock: .system,
                memberId: "m", metric: "weight", customMetric: nil, unit: "kg", initialDate: c.day, prev: nil, importRoute: nil,
                onImport: { _ in }, onDismiss: {}, onDone: { c.saved() }, onReadingSaved: {}, onSingle: {})) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/VoiceAssistant.swift:confirm:voiceIntentApplyBatch:1"],
            group: "people", endpoint: "/voice-intent/apply-batch", response: #"{"results":[],"idempotent_replay":true}"#, responseStatus: 200,
            precedingWrites: ["/voice-intent": #"{"kind":"measurement","confidence":1,"transcript":"Weight 72.5 kilograms","member_id":"m","member_name":"Fixture Person","summary":"Weight 72.5 kg","metric_type":"weight","value":72.5,"unit":"kg"}"#],
            // An onboarding case before this one marks its step done (PATCH /me) as it leaves.
            followingPatches: ["/me": Context.me],
            prepare: [.text("Or type what to log", "Weight 72.5 kilograms"), .tap("Parse")], submit: "Confirm & log", successLabel: "Done",
            view: { AnyView(VoiceRetryHost(context: $0)) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/FoodEstimateDialog.swift:dispatch:logFoodBatch:1"],
            group: "exercise_uploads", endpoint: "/food-entries/batch",
            response: #"{"id":"m","idempotent_replay":true}"#, responseStatus: 200,
            precedingWrites: ["/food-estimate": #"{"items":[{"name":"Fixture toast","quantity":1,"serving_unit":"slice","nutrients":{"calories":80},"source":"text_estimate"}]}"#],
            prepare: [.text("Describe your meal", "One slice of toast"), .tap("Estimate")], fill: [.text("Food", "Fixture toast")], submit: "Save 1 item",
            view: { c in AnyView(FoodEstimateRetryHost(context: c)) }),
        // The plate photo's own keyed upload, sent by Estimate before the estimate.
        Spec(ids: ["ios:ios/DossierMD/Screens/FoodEstimateDialog.swift:uploadPhoto:uploadMealPhoto:1"],
            group: "exercise_uploads", endpoint: "/meal-photos",
            response: #"{"id":"photo-1","member_id":"m","logged_on":"2026-10-20","meal":"breakfast","content_type":"image/jpeg","size_bytes":4}"#,
            precedingWrites: ["/food-estimate": #"{"items":[],"ai_disclosure":"Fixture disclosure"}"#],
            // Closing the editor with the photo unsaved discards the uploaded plate.
            followingDeletes: ["/meal-photos/photo-1"],
            submit: "Estimate", successLabel: "Start over",
            view: { c in AnyView(FoodEstimateRetryHost(context: c, photo: fixtureMealPhoto())) }),
    ] }

    private static let document = #"{"id":"doc-1","member_id":"m","filename":"fixture.txt","content_type":"text/plain","document_type":"lab_report","document_date":"2026-10-20","scan_status":"clean","parse_status":"done","extracted_count":1}"#
    private static let extractionWrites = [
        "/documents/doc-1/extract": #"{"member_id":"m","text_preview":"Weight 72.5 kg","candidates":[{"metric_type":"weight","value":72.5,"unit":"kg","label":"Weight","context":"Weight 72.5 kg","measured_at":"2026-10-20T12:00:00Z"}],"extraction_review_version":1}"#,
        "/documents/doc-1/lab-extract": #"{"member_id":"m","panel_type_guess":"custom","collected_on":"2026-10-20","candidates":[{"analyte":"glucose","analyte_label":"Glucose","value":5.2,"unit":"mmol/L","label":"Glucose","context":"Glucose 5.2 mmol/L"}],"extraction_review_version":1}"#,
    ]
    private static func documents(_ c: Context) -> AnyView {
        AnyView(DocumentsScreen(vm: c.vm, session: c.session, preselectMemberId: "m", onOpenCollection: { _ in }))
    }

    private static var finalJourneys: [Spec] { [
        Spec(ids: [
            "ios:ios/DossierMD/Screens/TravelScreen.swift:TravelScreen:addMedication:1",
            "ios:ios/DossierMD/Screens/TravelScreen.swift:dispatchMedication:addSupplement:1",
        ], group: "clinical", endpoint: "/supplements", response: supplement,
            reads: travelReads, submit: "Add", successLabel: "Added", view: { travel($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/TravelScreen.swift:record:createImmunization:1"],
            group: "clinical", endpoint: "/immunizations", response: immunization,
            reads: travelReads, submit: "Record", successLabel: "Recorded", view: { travel($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/ScreeningScreen.swift:content:createEvent:1"],
            group: "clinical", endpoint: "/events", response: event,
            prepare: [.tap("Schedule")], fill: [.date("Date")], submit: "Schedule",
            view: { AnyView(ScreeningScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/UI/HubPanels.swift:HubScreeningBody:createEvent:1"],
            group: "clinical", endpoint: "/events", response: event,
            prepare: [.tap("Schedule")], fill: [.date("Date")], submit: "Schedule",
            view: { c in AnyView(HubScreeningBody(ctx: HubTileContext(repo: c.repo, session: c.session,
                familyId: "family-1", memberId: "m", recordId: nil, window: DEFAULT_RANGE, tz: "UTC"),
                keys: GENERAL_SCREENINGS.map(\.key))) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/ExerciseScreen.swift:dispatchCopy:copyRoutine:1"],
            group: "exercise_uploads", endpoint: "/connections/connection-1/copy-routine", response: routine,
            reads: ["/units/family-1/connections": #"[{"id":"connection-1","status":"accepted","direction":"outgoing","other_family_id":"other-family","other_family_name":"Fixture family"}]"#,
                "/connections/connection-1/shared-routines": "[\(routine)]"],
            prepare: [.tap("Manage routines, plans & goal")], submit: "Copy",
            view: { AnyView(ExerciseScreen(repo: $0.repo, session: $0.session, view: "overview", preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/ExerciseScreen.swift:dispatchRoute:importWorkoutRoute:1"],
            group: "exercise_uploads", endpoint: "/workout-sessions/import",
            response: #"{"id":"saved-1","member_id":"m","performed_on":"2026-10-20","activity_type":"walking","title":"Fixture walk","source":"file_import","duration_min":1,"exercises":[]}"#,
            // The case before it (copying a shared routine) can still be re-reading its list.
            reads: ["/connections/connection-1/shared-routines": "[]"],
            prepare: [.tap("Import route")], submit: "System file selection",
            submitActions: [.file("fixture.gpx", Data(#"<?xml version="1.0"?><gpx version="1.1" creator="Fixture"><trk><name>Fixture walk</name><trkseg><trkpt lat="51.5" lon="-0.1"><time>2026-10-20T12:00:00Z</time></trkpt><trkpt lat="51.5001" lon="-0.1001"><time>2026-10-20T12:01:00Z</time></trkpt></trkseg></trk></gpx>"#.utf8))],
            successLabel: "Import route",
            view: { AnyView(ExerciseScreen(repo: $0.repo, session: $0.session, view: "cardio", preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/CalendarScreen.swift:EventAgenda:createEvent:1"],
            group: "people", endpoint: "/events", response: event,
            reads: ["/families/family-1/events": "[\(event)]"],
            prepare: [.tap("Reschedule"), .tap("New date"), .tap("OK")], submit: "Reschedule",
            view: { AnyView(CalendarScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m", initialEventId: "event-1", onOpenReminders: {})) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/ImmunizationsScreen.swift:ImmunizationsScreen:mark:2"],
            group: "clinical", endpoint: "/immunizations", response: immunization,
            // The same dose's row in the full schedule: "Needs attention" shows it first.
            reads: ["/families/family-1/members": childMember], submit: markFirstDose,
            submitActions: [.tap(markFirstDose, 1), .tap("Record dose")],
            view: { AnyView(ImmunizationsScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: [
            "ios:ios/DossierMD/Screens/NotificationsScreen.swift:SupplementTakeDialog:logSupplementIntake:2",
        ], group: "tracking", endpoint: "/supplements/supplement-1/log", response: marker, responseStatus: 200,
            reads: notificationReads, prepare: [.tap("Fixture dose"), .tap("Taken — adjust")],
            fill: [.text("Dose taken", "2 tablets")], submit: "Log adjusted", view: { notifications($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/SupplementsScreen.swift:RegimenScreenContent:logSupplementIntake:2"],
            group: "tracking", endpoint: "/supplements/supplement-1/log", response: marker, responseStatus: 200,
            reads: supplementReads, prepare: [.tap("Earlier…")], submit: "Log", view: { supplements($0) }),
        // The medications page's titration card (trigger_finder): one keyed dose-change log per person.
        Spec(ids: ["ios:ios/DossierMD/Screens/SupplementsScreen.swift:MedChangeCard:logEpisode:2"],
            group: "tracking", endpoint: "/episodes", response: marker, responseStatus: 200,
            reads: supplementReads.merging(["/families/family-1/members/m/trigger-analysis":
                #"{"pack":"med_change","status":"locked","attacks_logged":0,"attacks_needed":1,"window_days":180,"findings":[]}"#]) { _, next in next },
            prepare: [.tap("Log a change")], fill: [.text("Medication", "Fixture medication")], submit: "Save",
            view: { c in
                var session = c.session
                session.featureFlags["trigger_finder"] = true
                return AnyView(SupplementsScreen(vm: c.vm, session: session, kind: "medication", preselectMemberId: "m"))
            }),
        Spec(ids: ["ios:ios/DossierMD/UI/DoseLogState.swift:deferDose:logSupplementIntake:2"],
            group: "tracking", endpoint: "/supplements/supplement-1/log", response: marker, responseStatus: 200,
            reads: supplementReads, submit: "Log dose", view: { supplements($0) }),
        // Refilled on a tracked item (UI/SupplyPanel.swift StockDialog, the screen's sheet): an
        // online-only keyed POST …/stock answering the item; it opens on the pack size, 30.
        Spec(ids: ["ios:ios/DossierMD/UI/SupplyPanel.swift:StockDialog:recordSupplyStock:1"],
            group: "tracking", endpoint: "/supplements/supplement-1/stock", response: trackedSupplement, responseStatus: 200,
            reads: trackedSupplementReads, prepare: [.tap("Refilled")], submit: "Add to supply", view: { supplements($0) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/PregnancyScreen.swift:PregnancyScreen:createPregnancy:1"],
            group: "tracking", endpoint: "/pregnancies", response: pregnancy,
            prepare: [.tap("Estimated due date"), .tap("OK")], fill: [.text("Notes (optional)", "Fixture pregnancy")], submit: "Start tracking",
            view: { AnyView(PregnancyScreen(repo: $0.repo, session: $0.session, preselectMemberId: "m")) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/PregnancyScreen.swift:ReviewPregnancySession:logPregnancyEvent:2"],
            group: "tracking", endpoint: "/pregnancy-logs", response: marker, responseStatus: 200,
            fill: [.text("Kicks", "12")], submit: "Save session",
            view: { c in AnyView(ReviewPregnancySession(repo: c.repo, fid: "family-1",
                refused: OfflineQueue.PendingWrite(idempotencyKey: "fixture-refused-session", kind: "pregnancy_log",
                    familyId: "family-1", pathSuffix: "pregnancy-logs",
                    bodyJson: #"{"member_id":"m","pregnancy_id":"pregnancy-1","kind":"kick_session","started_at":"2026-10-20T12:00:00Z","ended_at":"2026-10-20T12:01:00Z","count":10}"#,
                    capturedAtEpochMs: 1_792_497_600_000), onDismiss: {}, onSaved: { _ in c.saved() })) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/IntakeWizard.swift:submit:submitIntake:1"],
            group: "people", endpoint: "/members/m/intake-submissions",
            response: #"{"id":"submission-1","member_id":"m","status":"applied","source":"local","created_at":"2026-10-20T12:00:00Z"}"#,
            prepare: [.text("Blood type", "O+"), .tap("Next")], submit: "Submit",
            view: { c in AnyView(IntakeRetryHost(context: c)) }),
        Spec(ids: ["ios:ios/DossierMD/Screens/WorkoutEditor.swift:AddWorkoutDialog:saveSession:2"],
            group: "exercise_uploads", endpoint: "/workout-sessions", response: marker, responseStatus: 200,
            // The alert's Retry follows a capture this device could not keep.
            prepare: [.blockWorkoutDraft(true), .tap("Log")], submit: "Retry save",
            submitActions: [.blockWorkoutDraft(false), .tap("Retry save")],
            view: { workoutWithExercise($0, historyAvailable: false) }),
    ] }

    private static let travelReads = ["/families/family-1/travel-catalog": #"{"destinations":[{"key":"fixture","name":"Fixture destination","vaccines":[{"code":"yellow_fever","name":"Fixture vaccine","requirement":"recommended"}],"medications":[{"name":"Fixture prophylaxis","category":"malaria"}]}]}"#]
    private static var supplementReads: [String: String] { [
        "/families/family-1/supplements": "[\(supplement)]", "/families/family-1/supplement-intakes": "[]",
    ] }
    private static var trackedSupplementReads: [String: String] { [
        "/families/family-1/supplements": "[\(trackedSupplement)]", "/families/family-1/supplement-intakes": "[]",
    ] }
    private static var notificationReads: [String: String] {
        supplementReads.merging(["/families/family-1/notifications": #"[{"id":"notification-1","kind":"reminder","title":"Fixture dose","event_type":"supplement","supplement_id":"supplement-1","member_id":"m","member_name":"Fixture Person","read":true}]"#]) { _, next in next }
    }
    private static func travel(_ c: Context) -> AnyView {
        AnyView(TravelScreen(repo: c.repo, session: c.session, preselectMemberId: "m"))
    }
    private static func supplements(_ c: Context) -> AnyView {
        AnyView(SupplementsScreen(vm: c.vm, session: c.session, kind: "supplement", preselectMemberId: "m"))
    }
    private static func notifications(_ c: Context) -> AnyView {
        AnyView(NotificationsScreen(repo: c.repo, session: c.session, onChanged: {}, onNavigate: { _ in }))
    }

}

@MainActor private struct FoodEstimateRetryHost: View {
    let context: CreateRetryFixtures.Context
    var photo: Data? = nil
    @State private var submit = CreateSubmit()
    @State private var retryAction: (() -> Void)?

    var body: some View {
        FoodEstimatePanel(repo: context.repo, familyId: "family-1", memberId: "m", day: context.day,
            meal: "breakfast", photoEnabled: false, status: nil, submit: $submit,
            retryAction: $retryAction, seedPhoto: photo, onLogged: { _ in context.saved() })
    }
}

/// A fictional 2×2 plate photo, encoded as the JPEG the panel uploads.
@MainActor private func fixtureMealPhoto() -> Data {
    UIGraphicsImageRenderer(size: CGSize(width: 2, height: 2)).jpegData(withCompressionQuality: 0.8) { context in
        UIColor.systemOrange.setFill(); context.fill(CGRect(x: 0, y: 0, width: 2, height: 2))
    }
}
