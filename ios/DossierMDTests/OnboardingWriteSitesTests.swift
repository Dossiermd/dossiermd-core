import XCTest

/// Source tripwires for the getting-started wizard's quick-add forms.
///
/// Each form did `try?` on an unkeyed create and then called `onSaved()` whatever happened, so an
/// offline or refused save advanced the wizard as if it had landed, and a retry after a lost answer
/// filed a second person, edge or record. The person's edge was dropped silently when it failed, and
/// the first upload advanced on a password prompt or a failure. These pin that no form goes back to
/// that shape: every create carries a key, the edge gets its own key once the person exists, and the
/// upload advances only on `.Success`. Twin: Android ui/OnboardingScreens.kt.
///
/// Xcode-only like the rest of DossierMDTests: a source scan, so it needs no simulator state.
final class OnboardingWriteSitesTests: XCTestCase {
    private static func source() throws -> String {
        let file = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/Onboarding.swift")
        return try String(contentsOf: file, encoding: .utf8)
    }

    /// The argument text of every `<call>` in [source], up to its balanced closing parenthesis.
    private static func callArguments(_ call: String, in source: String) -> [String] {
        var out: [String] = []
        var rest = source[...]
        while let hit = rest.range(of: call) {
            var depth = 1
            var index = hit.upperBound
            while index < rest.endIndex, depth > 0 {
                if rest[index] == "(" { depth += 1 }
                if rest[index] == ")" { depth -= 1 }
                index = rest.index(after: index)
            }
            out.append(String(rest[hit.upperBound..<index]))
            rest = rest[index...]
        }
        return out
    }

    /// The text of `private struct <name>: View {` up to the next private struct.
    private static func form(_ name: String, in source: String) -> String? {
        guard let start = source.range(of: "private struct \(name): View {") else { return nil }
        let rest = source[start.upperBound...]
        let end = rest.range(of: "\nprivate struct ")?.lowerBound ?? rest.endIndex
        return String(rest[..<end])
    }

    func testNoOnboardingWriteSwallowsItsAnswer() throws {
        let source = try Self.source()
        for pattern in ["try? await repo.api.create", "try? await repo.log", "_ = await vm.uploadDocument("] {
            XCTAssertFalse(source.contains(pattern), "Onboarding.swift swallows a write's answer: \(pattern)")
        }
    }

    /// Every create carries a key, so a retry after a lost answer replays the first one.
    func testEveryOnboardingCreateIsKeyed() throws {
        let source = try Self.source()
        // The relationship rides on the person's own create (POST /members carries it), so there is
        // no separate relationship write to key.
        XCTAssertTrue(Self.callArguments("repo.api.createRelationship(", in: source).isEmpty,
                      "onboarding sends the relationship as a second write")
        for call in ["repo.api.createMember(", "repo.api.createRecord(", "vm.uploadDocument("] {
            let calls = Self.callArguments(call, in: source)
            XCTAssertFalse(calls.isEmpty, "Onboarding.swift no longer calls \(call): update this tripwire")
            for arguments in calls {
                XCTAssertTrue(arguments.contains("idempotencyKey:"), "Onboarding.swift sends \(call) without a key")
            }
        }
        // The upload sends its frozen attempt under that attempt's own key.
        for arguments in Self.callArguments("vm.uploadDocument(", in: source) {
            XCTAssertTrue(arguments.contains("frozen: sending, idempotencyKey: sending.key"), "the upload is not keyed by its frozen attempt")
        }
    }

    /// The person and the record go through the bounded keyed submit and keep a failure on the form;
    /// the edge's key is minted only after the person exists (the TreeScreen pattern), so a failed
    /// link retries without adding the person twice.
    func testTheFormsHoldAKeyedSubmit() throws {
        let source = try Self.source()
        for name in ["OnboardMemberForm", "OnboardRecordForm"] {
            guard let form = Self.form(name, in: source) else { return XCTFail("\(name) moved: update this tripwire") }
            let draftName = name.replacingOccurrences(of: "Form", with: "Draft")
            let draftStart = try XCTUnwrap(source.range(of: "private final class \(draftName): ObservableObject {"))
            let draftSource = String(source[draftStart.upperBound...]).components(separatedBy: "private struct ").first ?? ""
            XCTAssertTrue(draftSource.contains("@Published var submit = CreateSubmit()"), "\(name) lost its launcher-owned create key and busy guard")
            XCTAssertTrue(form.contains("@ObservedObject var draft: \(draftName)"), "\(name) must use the retained draft")
            XCTAssertTrue(form.contains("runFormWrite("), "\(name)'s save is not bounded")
            XCTAssertTrue(form.contains("FormActionMessage("), "\(name) no longer shows why a save failed")
        }
        guard let member = Self.form("OnboardMemberForm", in: source),
              let record = Self.form("OnboardRecordForm", in: source) else { return }
        // Each form advances from one place, and only once the save is acknowledged.
        let created = try XCTUnwrap(member.range(of: "if result.outcome != nil && result.error == nil, let id = createdId {"))
        XCTAssertTrue(member[created.upperBound...].contains("onSaved()"), "the person's step no longer advances")
        XCTAssertFalse(member[..<created.lowerBound].contains("onSaved()"), "the person's step advances on a failed save")
        XCTAssertTrue(record.contains("guard result.outcome != nil else { return }"), "the record step advances without an answer")
        XCTAssertTrue(record.contains("if failure == nil { onSaved() }"), "the record step advances on a failed save")
        for form in [member, record] { XCTAssertEqual(form.components(separatedBy: "onSaved()").count - 1, 1) }
        XCTAssertTrue(member.contains("relationship: memberRelationship("), "the person's create lost its relationship")
    }

    /// The onboarding record delegates its dates to the canonical fields and body builder
    /// (UI/Records.swift) and never seeds today; the keyed, bounded submit above still owns the send.
    func testTheRecordStepUsesTheCanonicalDateFields() throws {
        let source = try Self.source()
        guard let form = Self.form("OnboardRecordForm", in: source) else { return XCTFail("OnboardRecordForm moved: update this tripwire") }
        XCTAssertTrue(form.contains("RecordDateFields(state: draft.dates"), "the record step lost the canonical date fields")
        XCTAssertTrue(form.contains(".withDates(recordDates(draft.dates))"), "the record step builds its own date body")
        XCTAssertTrue(form.contains("recordDateError(draft.dates) == nil"), "an invalid date can be saved")
        XCTAssertFalse(form.contains("today()"), "the record step seeds today")
        XCTAssertTrue(form.contains("formWriteSnapshot("), "the record step left the keyed write shell")
    }

    /// The reading keeps DossierMD's refusal on the form; the upload advances only on `.Success`
    /// and holds one key per picked file, dropped with the step.
    func testTheReadingAndUploadAdvanceOnlyOnSuccess() throws {
        let source = try Self.source()
        guard let reading = Self.form("OnboardMeasurementForm", in: source) else {
            return XCTFail("OnboardMeasurementForm moved: update this tripwire")
        }
        XCTAssertTrue(reading.contains("try await repo.logMeasurement("), "the reading no longer reports its answer")
        XCTAssertTrue(reading.contains("FormActionMessage("), "the reading no longer shows why a save failed")
        guard let upload = Self.form("OnboardDocumentForm", in: source) else {
            return XCTFail("OnboardDocumentForm moved: update this tripwire")
        }
        // One canonical keyed attempt — bytes read once, frozen, locked, Retry.
        XCTAssertTrue(upload.contains("@State private var submit = CreateSubmit()"), "the upload lost its canonical attempt")
        XCTAssertTrue(upload.contains("begin(snapshot:"), "the upload no longer freezes its attempt")
        XCTAssertTrue(upload.contains("runFormWrite(snapshot:"), "the upload is not bounded")
        XCTAssertTrue(upload.contains(#"readUploadParts([url], field: "file")"#), "the upload no longer reads its file once")
        XCTAssertTrue(upload.contains("case .Success:"), "the upload no longer checks its outcome")
        XCTAssertTrue(upload.contains("FormActionMessage("), "the upload no longer shows why it did not complete")
        XCTAssertTrue(upload.contains("onRetry:"), "the upload no longer offers Retry of the same attempt")
        XCTAssertTrue(upload.contains("if result.outcome != nil && result.error == nil { onSaved() }"), "the upload advances on a failed save")
    }
    func testPeopleStepsFreezeBeforeDispatchAndLockTheDraft() throws {
        let source = try Self.source()
        for name in ["OnboardMemberForm", "OnboardRecordForm"] {
            let form = try XCTUnwrap(Self.form(name, in: source))
            XCTAssertTrue(form.contains("begin(snapshot:"), name)
            XCTAssertTrue(form.contains("runFormWrite(snapshot:"), name)
            XCTAssertTrue(form.contains("editsLocked"), name)
            XCTAssertTrue(form.contains("onRetry:"), name)
        }
        for call in ["repo.api.createMember(", "repo.api.createRecord("] {
            for arguments in Self.callArguments(call, in: source) {
                XCTAssertTrue(arguments.contains("bodyJson:"), call)
            }
        }
    }

    // MARK: Goal gate, recap, discard guard (onboarding goal gate, shell task)

    private static func read(_ relative: String) throws -> String {
        let file = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent(relative)
        return try String(contentsOf: file, encoding: .utf8)
    }

    /// The goal gate's PATCH /me is the one new write site in the shell: it goes through the
    /// repository's `saveOnboardingGoals`, only when the goals changed, and a failure keeps the user
    /// on the gate with an error and a way on ("Continue without saving") instead of advancing.
    /// Twin: Android `saveGoalsAndAdvance`.
    func testTheGoalsWriteIsGatedOnAChangeAndAFailureNeverAdvancesSilently() throws {
        let source = try Self.source()
        let calls = Self.callArguments("repo.saveOnboardingGoals(", in: source)
        XCTAssertEqual(calls.count, 1, "the goal gate's write moved: update this tripwire")
        XCTAssertTrue(source.contains("if !goalsChanged(session.me.goals, picked) { advance(); return }"), "the goals are written even when unchanged")
        XCTAssertTrue(source.contains("Couldn't save your choices. Try again, or continue without saving."), "a failed goals save no longer says so")
        XCTAssertTrue(source.contains("Button(\"Continue without saving\")"), "a failed goals save has no way on")
        let repository = try Self.read("DossierMD/Data/DossierMDRepository.swift")
        XCTAssertTrue(repository.contains("ProfileUpdate(goals: goals)"), "the repository no longer sends the goals through the profile PATCH")
        // The write is a `do`/`catch`, never a swallowed `try?`.
        XCTAssertFalse(source.contains("try? await vm.repo.saveOnboardingGoals"), "the goals write swallows its answer")
    }

    /// Every form that saves reports what it saved to the recap, only after a confirmed save, and the
    /// final footer button finishes the run (the document step is no longer last).
    func testEverySaveListsItselfInTheRecapAndTheFooterEndsAtFinish() throws {
        let source = try Self.source()
        for (name, kind) in [("OnboardMemberForm", "member"), ("OnboardRecordForm", "record"),
                             ("OnboardMeasurementForm", "measurement"), ("OnboardDocumentForm", "document")] {
            let form = try XCTUnwrap(Self.form(name, in: source), "\(name) moved: update this tripwire")
            XCTAssertTrue(form.contains("let onRecap: (RecapItem) -> Void"), "\(name) cannot report to the recap")
            XCTAssertTrue(form.contains("onRecap("), "\(name) never reports to the recap")
            XCTAssertTrue(source.contains("kind: \"\(kind)\""), "no \(kind) recap item")
        }
        XCTAssertFalse(source.contains("Upload and finish"), "the document step is no longer last: its footer button must not finish over the recap")
        XCTAssertFalse(source.contains("Button(\"Done\")"), "the wizard ends at the recap's Finish button")
        XCTAssertTrue(source.contains("Button(\"Finish\") { finish(\"done\") }"), "the recap has no Finish button")
        XCTAssertTrue(source.contains("OnboardRecap(items: recapItems)"), "the wizard never shows the recap")
    }

    /// The setup is a page, not a sheet that can be swiped away, and nothing closes it before the
    /// measurement units are saved.
    func testTheRequiredUnitsCannotBeDismissed() throws {
        let source = try Self.source()
        XCTAssertTrue(source.contains(".fullScreenCover("), "the setup can be swiped away")
        XCTAssertFalse(source.contains(".sheet("), "the setup can be swiped away")
        XCTAssertTrue(source.contains("guard !busy, !closed, !unitsNeeded else { return }"), "the units can be dismissed")
        // A full-screen cover makes the page behind it disappear: clearing drafts there would drop a
        // held save as the setup reopens on it.
        XCTAssertFalse(source.contains(".onDisappear { memberDraft.reset()"), "reopening the setup drops an unconfirmed save")
        XCTAssertTrue(source.contains("let unit = accountDisplayUnit(metric, me)"), "the first reading ignores the chosen units")
    }

    /// Skip, Next over typed input and Finish later all go through ONE guard; the unconfirmed-save
    /// prompt wins; typed input in every form is visible to it.
    func testTheDiscardGuardCoversEveryWayOutOfAForm() throws {
        let source = try Self.source()
        XCTAssertTrue(source.contains("needsDiscardConfirm(dirty: isDirty(key), unresolved: unresolved)"), "the discard decision lost the unconfirmed-save priority")
        XCTAssertTrue(source.contains("guarded(s.key) { step = stepIndex + 1 }"), "Skip step / Next bypasses the discard guard")
        XCTAssertTrue(source.contains("guarded(key) { dismissFrom(key) }"), "Finish later bypasses the discard guard")
        XCTAssertTrue(source.contains(".alert(DISCARD_TITLE, isPresented: discardOpen)"), "the discard prompt is gone")
        XCTAssertTrue(source.contains("Button(\"Finish later\", action: requestDismiss)"), "the wizard has no guarded way out")
        for draft in ["OnboardMemberDraft", "OnboardRecordDraft", "OnboardDocumentDraft"] {
            let start = try XCTUnwrap(source.range(of: "private final class \(draft): ObservableObject {"), draft)
            let body = String(source[start.upperBound...]).components(separatedBy: "\nprivate ").first ?? ""
            XCTAssertTrue(body.contains("var isDirty: Bool"), "\(draft) does not report typed input")
        }
        // The profile and reading forms have no draft holder: they report through onDirty.
        for name in ["OnboardProfileForm", "OnboardMeasurementForm"] {
            let form = try XCTUnwrap(Self.form(name, in: source), name)
            XCTAssertTrue(form.contains("onDirty(") || form.contains("onDirty:"), "\(name) does not report typed input")
        }
    }

    /// Registered write sites of the targets / more-documents steps (iOS steps B).
    func testTargetsAndMoreDocumentsWriteSitesAreRegistered() throws {
        let directory = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/Onboarding")
        let targets = try String(contentsOf: directory.appendingPathComponent("TargetsStep.swift"), encoding: .utf8)
        // Every target write is one of these idempotent PUT/PATCH calls, each inside the bounded write.
        for call in ["repo.api.setNutritionGoal(", "repo.api.setWeightGoal(", "repo.api.setMetricRange(",
                     "repo.api.setWorkoutGoal(", "repo.api.updateMemberSleepTarget("] {
            XCTAssertTrue(targets.contains(call), "TargetsStep no longer calls \(call): update this tripwire")
        }
        XCTAssertTrue(targets.contains("try await boundedFormWrite { try await writeTarget("), "target writes are not bounded")
        XCTAssertFalse(targets.contains("try? await"), "TargetsStep swallows a write's answer")
        XCTAssertTrue(targets.contains("formWriteFailureMessage("), "a failed or unconfirmed target write is not reported")
        // A saved field is locked and recapped only after its write was confirmed.
        XCTAssertTrue(targets.contains("settled.insert(field)\n                    scope.addRecap("), "a target is recapped before its write was confirmed")
        // More documents: no write of its own; it reuses the wizard's keyed upload form.
        let more = try String(contentsOf: directory.appendingPathComponent("MoreDocumentsStep.swift"), encoding: .utf8)
        XCTAssertTrue(more.contains("OnboardMoreDocumentForm("))
        XCTAssertFalse(more.contains("uploadDocument("), "MoreDocumentsStep must upload through the wizard's keyed document form")
        let source = try Self.source()
        XCTAssertTrue(source.contains("OnboardDocumentForm(vm: vm, session: session, memberId: memberId, onRecap: onRecap, onSaved: onSaved, draft: draft)"))
    }

    /// The eight follow-up step files: medication, lab, relatives and invite write (registered below);
    /// the rest are placeholders until their lane lands. Whoever adds a write must keep it keyed and
    /// bounded; this fails until the write is registered here.
    func testFollowUpStepsWriteOnlyThroughKeyedBoundedWrites() throws {
        let directory = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/Onboarding")
        let files = try FileManager.default.contentsOfDirectory(atPath: directory.path).filter { $0.hasSuffix("Step.swift") }.sorted()
        XCTAssertEqual(files, ["DeviceStep.swift", "EmailInStep.swift", "InviteStep.swift", "LabStep.swift",
                               "MedicationStep.swift", "MoreDocumentsStep.swift", "RelativesStep.swift", "TargetsStep.swift"])
        for file in files {
            let text = try String(contentsOf: directory.appendingPathComponent(file), encoding: .utf8)
            XCTAssertFalse(text.contains("try? await"), "\(file) swallows a write's answer")
            // TargetsStep writes only idempotent value-REPLACING PUT/PATCH calls (never a create), so a
            // retry needs no key; its writes must still be bounded (`boundedFormWrite`, the primitive
            // `runFormWrite` wraps) and are registered in the test below.
            let idempotentReplace: [String] = file == "TargetsStep.swift" ? ["repo.api.update"] : []
            for call in ["repo.api.create", "repo.api.update", "repo.api.put", "repo.api.delete", "repo.api.add",
                         "repo.api.invite", "repo.log", "repo.save"] where text.contains(call) {
                if idempotentReplace.contains(call) {
                    XCTAssertTrue(text.contains("boundedFormWrite {"), "\(file) writes (\(call)) without a bounded write")
                } else {
                    XCTAssertTrue(text.contains("idempotencyKey:") && text.contains("runFormWrite("), "\(file) writes (\(call)) without a key and a bounded form write")
                }
            }
        }
    }

    // MARK: Medication, lab, relatives and invite steps (onboarding goal gate, iOS steps A)

    private static func step(_ name: String) throws -> String {
        try read("DossierMD/Screens/Onboarding/\(name).swift")
    }

    /// Each step's one write: a keyed call sent from the frozen snapshot's own body, bounded, with the
    /// answer settled against the live attempt, so a retry after a lost answer replays the first write
    /// and a late answer from a step that left cannot advance the wizard.
    func testTheFourStepsSendOneKeyedFrozenBoundedWriteAndAdvanceOnlyOnItsAnswer() throws {
        for (name, call, endpoint) in [("MedicationStep", "repo.api.addSupplement(", "supplements"),
                                       ("LabStep", "repo.api.createLabPanel(", "lab-panels"),
                                       ("RelativesStep", "repo.api.createMember(", "members"),
                                       ("InviteStep", "repo.api.inviteMember(", "invitations")] {
            let text = try Self.step(name)
            let calls = Self.callArguments(call, in: text)
            XCTAssertEqual(calls.count, 1, "\(name) must make exactly one \(call) write")
            for arguments in calls {
                XCTAssertTrue(arguments.contains("idempotencyKey: snapshot.key"), "\(name) sends its write without the attempt's key")
                // `sendRegimen` hands the medication its frozen body, less a confirmation that no longer applies.
                XCTAssertTrue(arguments.contains(name == "MedicationStep" ? "bodyJson: body" : "bodyJson: snapshot.bodyJson"),
                              "\(name) does not send the frozen body")
            }
            if name == "MedicationStep" {
                XCTAssertTrue(text.contains("try await sendRegimen(snapshot) { body in"), "\(name) does not send the frozen body")
            }
            // The wizard holds the attempt (`scope.write`), so an unconfirmed save outlives the step.
            XCTAssertTrue(text.contains("@ObservedObject private var write: FollowUpWrite"), "\(name) lost its retained attempt")
            XCTAssertTrue(text.contains("formWriteOwner(repo, scope.familyId, scope.selfId, \"\(endpoint)\")"), "\(name) lost its write owner")
            XCTAssertTrue(text.contains("begin(snapshot:"), "\(name) no longer freezes its attempt")
            XCTAssertTrue(text.contains("runFormWrite(snapshot:"), "\(name) is not bounded")
            XCTAssertTrue(text.contains("submit.settle(frozen: frozen, attempt: attempt, result: result)"), "\(name) applies a stale answer")
            XCTAssertTrue(text.contains("if result.outcome != nil && result.error == nil"), "\(name) advances on a failed save")
            XCTAssertTrue(text.contains("FormActionMessage("), "\(name) no longer shows why a save failed")
            XCTAssertTrue(text.contains("onRetry:"), "\(name) no longer offers Retry of the same attempt")
            XCTAssertTrue(text.contains("formWriteCurrent("), "\(name) does not check the session still owns the write")
            XCTAssertTrue(text.contains("scope.markDirty("), "\(name) hides typed input from the discard guard")
            XCTAssertTrue(text.contains("parkForPersonSwitch()"), "\(name) lets a hidden send settle later")
            XCTAssertTrue(text.contains("scope.addRecap("), "\(name) never reports to the recap")
        }
    }

    /// Medication and lab leave the private default to the server; the relatives step carries the person and
    /// the link in ONE request; the person limit becomes its plain sentence.
    func testTheStepsKeepTheirDocumentedBodiesAndTheLimitSentence() throws {
        XCTAssertFalse(try Self.step("MedicationStep").contains("default_private"), "the server applies the private default, never a session's older copy")
        XCTAssertFalse(try Self.step("LabStep").contains("default_private"), "the server applies the private default, never a session's older copy")
        let relatives = try Self.step("RelativesStep")
        XCTAssertFalse(relatives.contains("createRelationship("), "the relative's link must ride the person's request")
        XCTAssertTrue(relatives.contains("peopleLimitRefusal(error, billing: billing)"), "the person limit is no longer mapped to its sentence")
        XCTAssertTrue(try Self.step("OnboardingStepsLogic").contains("relationship: choice.map { choice in NewMemberRelationship("), "the relative's body lost its relationship")
        XCTAssertFalse(try Self.step("InviteStep").contains("member_id"), "the invite step invites a login, not a managed person")
    }

    /// The record step's Medication type saves a REAL medication through the medication step's own form,
    /// and a medication completes the step. TWIN: web GettingStartedWizard.test.tsx "record step,
    /// Medication" / Android OnboardingShellTest.
    func testTheRecordStepSavesAMedicationThroughTheMedicationStep() throws {
        let source = try Self.source()
        let form = try XCTUnwrap(Self.form("OnboardRecordForm", in: source))
        XCTAssertTrue(form.contains("MedicationStep(scope: medicationScope, name: $draft.title)"), "the Medication type lost its real form")
        XCTAssertTrue(form.contains("medicationsOn || $0.0 != \"medication\""), "Medication is offered while the feature is off")
        XCTAssertTrue(form.contains("draft.submit.clear(); medicationWrite.submit.clear(); draft.selection.clear()"),
                      "a refused attempt or a picked term outlives its type")
        XCTAssertTrue(source.contains("let recordDone = !records.isEmpty || !(medications ?? []).isEmpty"), "a medication no longer completes the record step")
        XCTAssertTrue(source.contains("recordDraft.submit.snapshot != nil || recordMedicationWrite.submit.snapshot != nil { return \"record\" }"),
                      "an unconfirmed medication no longer reopens on its own step")
        let host = try Self.read("DossierMD/Screens/DashboardScreen.swift")
        XCTAssertTrue(host.contains("medications: session.flag(\"medications\") ? medications.value : []"), "the wizard waits for a read that is switched off")
        XCTAssertTrue(host.contains("repo.api.supplements(fid, includeInactive: true, kind: \"medication\")"), "the wizard no longer reads the medications")
    }

    /// A switched-off page leaves out its goal step, but never once the goal steps have started.
    /// TWIN: web GettingStartedWizard.test.tsx / Android OnboardingShellTest.
    func testTheGoalStepsFollowTheirPagesFlags() throws {
        let source = try Self.source()
        XCTAssertTrue(source.contains("medicationsEnabled: session.flag(\"medications\")"), "the medication step ignores its flag")
        XCTAssertTrue(source.contains("labsEnabled: session.flag(\"labs\")"), "the lab step ignores its flag")
        XCTAssertTrue(source.contains("if currentKey == GOAL_GATE_KEY { stepCtx = goalCtx }"), "a page switched off later takes its step away")
    }

    /// Documents switched off leaves out its steps, and the wizard doesn't wait for a read that never
    /// runs. TWIN: web GettingStartedWizard.test.tsx / Android OnboardingShellTest.
    func testTheDocumentStepsFollowTheDocumentsFlag() throws {
        let source = try Self.source()
        XCTAssertTrue(source.contains("var documentsOn: Bool { documentsPage ?? session.flag(\"documents\") }"), "the document step ignores its flag")
        XCTAssertTrue(source.contains("if documentsOn {\n            baseSteps.append("), "the document step is always offered")
        XCTAssertTrue(source.contains("documentsEnabled: documentsOn"), "the goal steps ignore the documents flag")
        XCTAssertTrue(source.contains("if step > 0 && documentsPage == nil && session.flagResolution == .resolved { documentsPage = documentsOn }"), "Documents switched off later takes the step away")
        XCTAssertTrue(source.contains("if !begun && (documents == nil || medications == nil) { return nil }"), "a page switched on mid-setup closes the wizard")
        let host = try Self.read("DossierMD/Screens/DashboardScreen.swift")
        XCTAssertTrue(host.contains("documents: session.flag(\"documents\") || session.flagResolution != .resolved ? documents.value : []"), "the wizard waits for a read that is switched off")
    }
}
