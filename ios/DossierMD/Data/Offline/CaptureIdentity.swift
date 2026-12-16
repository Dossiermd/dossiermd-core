import Foundation

// TWIN: Android CaptureStorageException. Local enqueue failed before any dispatch.
struct CaptureStorageError: Error {}

// TWIN: Android data/offline/CaptureIdentity.kt.
enum CaptureIdentity {
    @TaskLocal static var idempotencyKey: String?
    @TaskLocal static var notificationId: String?
    @TaskLocal static var sourceDocumentId: String?
    @TaskLocal static var capturedAtEpochMs: Int64?
    @TaskLocal static var ownerGeneration: Int?
    @TaskLocal static var frozenBodyJson: String?
    @TaskLocal static var userId: String?
    @TaskLocal static var familyId: String?
    @TaskLocal static var endpoint: String?
}
