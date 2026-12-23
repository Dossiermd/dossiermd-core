import XCTest
@testable import DossierMD

/// The device-local PHI registry (`LocalPHI`) — the iOS half of the web `LOCAL_PHI_KEYS` fix:
/// signing out used to leave the in-progress workout draft (exercise names, loads, reps, family
/// and member ids) in plaintext `UserDefaults` for the next person holding the phone.
/// `TokenStore.clear()` — the funnel every session end goes through — now clears it.
final class LocalPHITests: XCTestCase {
    func testLateWorkoutDraftSaveCannotRecreateContentAfterClearAll() throws {
        let generation = LocalPHI.generation
        let draft = WorkoutDraftData(familyId: "old-family", memberId: "old-member", day: "2026-10-12")
        let captured = try XCTUnwrap(WorkoutDraftStore.toJson(draft))
        LocalPHI.clearAll()

        XCTAssertThrowsError(try WorkoutDraftStore.save(captured, generation: generation))
        XCTAssertNil(WorkoutDraftStore.load())
    }

    func testClearAllRemovesLegacyLooseReportAndPhotoFiles() throws {
        let temp = FileManager.default.temporaryDirectory
        let report = temp.appendingPathComponent("DossierMD-report-\(UUID().uuidString).pdf")
        let photo = temp.appendingPathComponent("photo_\(UUID().uuidString).jpg")
        let unrelated = temp.appendingPathComponent("unrelated-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: unrelated) }
        for file in [report, photo, unrelated] { try Data("fixture".utf8).write(to: file) }

        LocalPHI.clearAll()

        XCTAssertFalse(FileManager.default.fileExists(atPath: report.path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: photo.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: unrelated.path))
    }

    func testDecryptedFilesUseCompleteProtection() throws {
        let file = LocalPHI.reports.appendingPathComponent("protected-fixture.pdf")
        defer { try? FileManager.default.removeItem(at: file) }
        try LocalPHI.write(Data("fixture".utf8), to: file, generation: LocalPHI.generation)
        XCTAssertEqual(try Data(contentsOf: file), Data("fixture".utf8))
        XCTAssertEqual(LocalPHI.writeOptions, [.atomic, .completeFileProtection])
        let source = try String(contentsOf: URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().appendingPathComponent("DossierMD/Data/LocalPHI.swift"), encoding: .utf8)
        XCTAssertTrue(source.contains("try bytes.write(to: file, options: writeOptions)"))
        // The simulator has no data protection and reports no class, so only a device can answer this.
        #if !targetEnvironment(simulator)
        let attributes = try FileManager.default.attributesOfItem(atPath: file.path)
        XCTAssertEqual(attributes[.protectionKey] as? FileProtectionType, .complete)
        #endif
    }

    func testADecryptedOriginalGoesWithItsLastHolderAndLeavesANewerCopy() throws {
        func make() throws -> DecryptedFile {
            try DecryptedFile(name: "same.bin", bytes: Data("fixture".utf8), generation: LocalPHI.documentsGeneration)
        }
        var first: DecryptedFile? = try make()
        let url = try XCTUnwrap(first?.url)
        let second = try make()
        XCTAssertTrue(FileManager.default.fileExists(atPath: url.path))
        first = nil
        XCTAssertFalse(FileManager.default.fileExists(atPath: url.path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: url.deletingLastPathComponent().path))
        XCTAssertEqual(try Data(contentsOf: second.url), Data("fixture".utf8))
    }

    func testAnUnreadableFolderDoesNotStopTheOtherSweeps() throws {
        LocalPHI.clearAll()
        try? FileManager.default.removeItem(at: LocalPHI.documents)
        try FileManager.default.createDirectory(at: LocalPHI.documents.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data("not a directory".utf8).write(to: LocalPHI.documents)
        defer {
            try? FileManager.default.removeItem(at: LocalPHI.documents)
            try? FileManager.default.createDirectory(at: LocalPHI.documents, withIntermediateDirectories: true)
        }
        for folder in [LocalPHI.exports, LocalPHI.reports, LocalPHI.pickedPhotos] {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try Data("fixture".utf8).write(to: folder.appendingPathComponent("fixture"))
        }

        LocalPHI.clearAll()

        for folder in [LocalPHI.exports, LocalPHI.reports, LocalPHI.pickedPhotos] {
            XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: folder.path), [])
        }
    }

    func testSessionEndRejectsALateDecryptedWrite() throws {
        let generation = LocalPHI.generation
        let file = LocalPHI.exports.appendingPathComponent("late-fixture.zip")
        LocalPHI.clearAll()

        XCTAssertThrowsError(try LocalPHI.write(Data("late fixture".utf8), to: file, generation: generation))
        XCTAssertFalse(FileManager.default.fileExists(atPath: file.path))
        try LocalPHI.write(Data("current fixture".utf8), to: file, generation: LocalPHI.generation)
        XCTAssertTrue(FileManager.default.fileExists(atPath: file.path))
    }

    func testClearAllEmptiesEveryDecryptedFileFolder() throws {
        XCTAssertEqual(LocalPHI.folders.count, 4)
        for folder in LocalPHI.folders {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try Data("private fixture".utf8).write(to: folder.appendingPathComponent("fixture"))
        }

        LocalPHI.clearAll()

        for folder in LocalPHI.folders {
            XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: folder.path), [])
        }
    }

    override func tearDown() {
        LocalPHI.clearAll()
        super.tearDown()
    }

    func testClearAllRemovesTheWorkoutDraft() throws {
        let draft = WorkoutDraftData(familyId: "fam-1", memberId: "mem-1", day: "2026-08-25")
        try WorkoutDraftStore.save(WorkoutDraftStore.toJson(draft) ?? "", generation: LocalPHI.generation)
        XCTAssertNotNil(WorkoutDraftStore.load())

        LocalPHI.clearAll()

        XCTAssertNil(WorkoutDraftStore.load())
        XCTAssertNil(UserDefaults.standard.string(forKey: WorkoutDraftStore.key))
    }

    func testRegistryLeavesPreferencesAlone() {
        // Starred exercise names are a picker preference, not user content — the web twin
        // `dm.exercise.favs` is out of its registry for the same reason.
        _ = ExerciseFavourites.toggle(FavouriteExercise(name: "Back Squat"))

        LocalPHI.clearAll()

        XCTAssertEqual(ExerciseFavourites.load().map(\.name), ["Back Squat"])
        _ = ExerciseFavourites.toggle(FavouriteExercise(name: "Back Squat")) // leave no residue
    }

    func testOldAcknowledgementCannotClearNewerCapture() throws {
        var draft = WorkoutDraftData(familyId: "f", memberId: "m", day: "2026-09-18")
        draft.submissionKey = "new-capture"
        try WorkoutDraftStore.save(WorkoutDraftStore.toJson(draft)!, generation: LocalPHI.generation)
        WorkoutDraftStore.clearCapture("old-capture")
        XCTAssertEqual(WorkoutDraftStore.load()?.submissionKey, "new-capture")
        WorkoutDraftStore.clearCapture("new-capture")
        XCTAssertNil(WorkoutDraftStore.load())
    }
}
