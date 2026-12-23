import SwiftUI
import XCTest
@testable import DossierMD

/// A reading saved from document review names its document and opens it.
/// TWIN: Android ui/MeasurementSourceRenderTest.kt, web ReadingDocument.test.tsx.
@MainActor final class ReadingDocumentLinkTests: XCTestCase {
    private var fixture: VMFixture!

    override func setUp() async throws {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
    }

    override func tearDown() async throws {
        fixture?.tearDown()
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
    }

    private func link(documents: Bool = true, onOpen: @escaping (String) -> Void) throws -> DecimalFormHost<AnyView> {
        let me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Robert Ellison").utf8))
        let session = Session(me: me, activeFamilyId: "family-1", selfMemberId: "member-1",
                              featureFlags: ["documents": documents], role: "owner", flagResolution: .resolved)
        return DecimalFormHost(AnyView(VStack {
            Text("Reading")
            ReadingDocumentLink(repo: fixture.repository, session: session, documentId: "doc-1", onOpen: onOpen)
        }.environment(\.currentFeatureSession, { session })))
    }

    func testTheLinkNamesTheDocumentAndOpensIt() async throws {
        RecoveryURLProtocol.route("/documents/doc-1", .init(body: #"{"id":"doc-1","member_id":"member-1","filename":"scan-0031.pdf","display_name":"Clinic letter","content_type":"application/pdf","document_type":"letter"}"#))
        var opened: [String] = []
        let host = try link { opened.append($0) }
        defer { host.close() }
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == "From Clinic letter" } }
        try await host.activate("From Clinic letter")
        XCTAssertEqual(opened, ["doc-1"])
    }

    func testAFailedNameStillOpensTheDocument() async throws {
        RecoveryURLProtocol.route("/documents/doc-1", .init(status: 400, body: #"{"detail":"Not now"}"#))
        var opened: [String] = []
        let host = try link { opened.append($0) }
        defer { host.close() }
        try await host.activate("From a document")
        XCTAssertEqual(opened, ["doc-1"])
    }

    func testNoLinkWhenDocumentsAreOff() async throws {
        let host = try link(documents: false) { _ in }
        defer { host.close() }
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == "Reading" } }
        XCTAssertFalse(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").hasPrefix("From") })
    }

    func testTheLinkIsReadAndSentAsDocumentId() throws {
        let read = try JSONDecoder().decode(MeasurementOut.self, from: Data(#"{"id":"r","member_id":"m","metric_type":"weight","measured_at":"2026-10-16T08:15:00Z","value":80,"document_id":"doc-1"}"#.utf8))
        XCTAssertEqual(read.document_id, "doc-1")
        let sent = try JSONEncoder().encode(MeasurementCreate(member_id: "m", metric_type: "weight", value: 80, document_id: "doc-1"))
        XCTAssertEqual((try JSONSerialization.jsonObject(with: sent) as? [String: Any])?["document_id"] as? String, "doc-1")
    }
}
