import XCTest
import SwiftUI
@testable import DossierMD

/// Real SwiftUI layout tests; require the iOS XCTest host. Linux parsing is not execution.
@MainActor final class GuidedRecordExplanationLayoutTests: XCTestCase {
    private struct Fixture: Decodable { struct Row: Decodable { let explanation: ExplanationOut }; let cases: [Row] }
    private func result(_ count: Int) throws -> ExplanationOut {
        let url = try XCTUnwrap(Bundle(for:Self.self).url(forResource:"record_explanations_v1",withExtension:"json"))
        var out = try ExplanationJSONCodec.decode(Fixture.self,from:Data(contentsOf:url)).cases[0].explanation
        var source = out.result!.sources[0]
        let block = source.blocks[0]
        source.blocks = (0..<count).map { index in var item = block; item.id = "layout-\(index)"; return item }
        out.result!.sources = [source]
        out.result!.terms = []
        out.result!.statements = [ExplanationStatement(evidence_ids:source.blocks.map(\.id),section:.summary,text:"A recorded finding.")]
        return out
    }
    private func size(_ out: ExplanationOut, _ type: DynamicTypeSize = .large) -> CGSize {
        let content = RecordExplanationContent(out:out,canSave:false,saving:false,returningCitation:nil,evidence:{ _,_,_ in },save:{ _,_,_ in })
        let host = UIHostingController(rootView:content.environment(\.dynamicTypeSize,type))
        return host.sizeThatFits(in:CGSize(width:220,height:10000))
    }
    func testTwelveCitationsWrapRatherThanExpandingPhoneWidth() throws {
        let one = size(try result(1)), twelve = size(try result(12))
        XCTAssertLessThanOrEqual(twelve.width,220)
        XCTAssertGreaterThan(twelve.height,one.height + 20)
    }
    func testAccessibilityTextSizeCanGrowReaderVertically() throws {
        let out = try result(3)
        let normal = size(out), accessible = size(out,.accessibility3)
        XCTAssertLessThanOrEqual(accessible.width,220)
        XCTAssertGreaterThan(accessible.height,normal.height)
    }

    func testBasicModeRendersSuppliedDefinitionsAndCitations() throws {
        var out = try result(1)
        out.result!.mode = .basic
        out.result!.statements = []
        out.result!.terms = []
        out.result!.references = []
        let withoutTerms = size(out)
        out.result!.terms = [ExplainedTerm(evidence_ids:out.result!.sources[0].blocks.map(\.id),reference_id:"supplied",term:"Possible")]
        out.result!.references = [ReferenceDefinition(definition:String(repeating:"Supplied definition sentinel. ",count:20),id:"supplied",review_status:.clinical_reviewed,reviewed_on:"2026-09-01",source_title:"Supplied glossary",source_url:nil,version:"1")]
        let withTerms = size(out)
        XCTAssertLessThanOrEqual(withTerms.width,220)
        XCTAssertGreaterThan(withTerms.height,withoutTerms.height + 100,"Basic mode must render the supplied definition and citation controls")
    }

    private final class AccessFixture: ObservableObject {
        @Published var source: SourceSnapshot?
        @Published var pending = false
        @Published var expanded = false
        @Published var selected: Set<String> = []
        init(_ source: SourceSnapshot) { self.source = source }
    }
    private struct AccessScene: View {
        @ObservedObject var model: AccessFixture
        var body: some View {
            RecordExplanationProtectedScroll(pending:model.pending) {
                if let source = model.source {
                    VStack(alignment:.leading) {
                        Text(explanationTitle(source).title)
                        Text("Synthetic person · " + explanationDate(source))
                        DisclosureGroup("Choose specific parts",isExpanded:$model.expanded) {
                            RecordExplanationSourceSelection(blocks:source.blocks,selected:$model.selected,disabled:false)
                        }
                    }
                }
            }
        }
    }
    private func scrollView(_ view: UIView) -> UIScrollView? {
        if let value = view as? UIScrollView { return value }
        return view.subviews.lazy.compactMap { self.scrollView($0) }.first
    }
    private func pixels(_ view: UIView) -> Data? {
        UIGraphicsImageRenderer(bounds:view.bounds).image { context in
            UIColor.white.setFill(); context.fill(view.bounds)
            view.drawHierarchy(in:view.bounds,afterScreenUpdates:true)
        }.pngData()
    }
    func testExpandedSourceFieldsConcealDuringDelayedCheckRetainScrollAndWithdraw() async throws {
        let model = AccessFixture(try result(40).result!.sources[0])
        let host = UIHostingController(rootView:AccessScene(model:model))
        let window = UIWindow(frame:CGRect(x:0,y:0,width:320,height:480))
        window.rootViewController = host; window.makeKeyAndVisible()
        defer { window.isHidden = true }
        model.expanded = true
        try await Task.sleep(nanoseconds:100_000_000); host.view.layoutIfNeeded()
        let scroll = try XCTUnwrap(scrollView(host.view))
        XCTAssertGreaterThan(scroll.contentSize.height,scroll.bounds.height + 200)
        scroll.setContentOffset(CGPoint(x:0,y:200),animated:false)
        host.view.layoutIfNeeded()
        let before = try XCTUnwrap(pixels(host.view)), offset = scroll.contentOffset
        // Drive the same pending input as delayed discovery/polling without replacing content.
        model.pending = true
        try await Task.sleep(nanoseconds:100_000_000); host.view.layoutIfNeeded()
        let concealed = try XCTUnwrap(pixels(host.view))
        XCTAssertNotEqual(before,concealed)
        XCTAssertTrue(scrollView(host.view) === scroll)
        XCTAssertEqual(scroll.contentOffset.y,offset.y,accuracy:1)
        XCTAssertTrue(model.expanded)
        // A completed authorization withdrawal removes every source-owned field.
        model.source = nil; model.pending = false
        try await Task.sleep(nanoseconds:100_000_000); host.view.layoutIfNeeded()
        XCTAssertEqual(pixels(host.view),concealed)
        XCTAssertLessThanOrEqual(scroll.contentSize.height,scroll.bounds.height)
    }
    /// Opened offline on a record with no explanation yet, the Original is not checked, never
    /// denied: it closed with "This original is no longer available" because the device was offline.
    /// It must also settle: a check that never ran would leave "Checking access…" and not deny either.
    func testAnOriginalOpenedOfflineWithNothingSavedIsNotDenied() async throws {
        let source = try result(1).result!.sources[0]
        let me = try JSONDecoder().decode(Me.self,from:Data(#"{"id":"user-1","email":"test@example.com","display_name":"Person","units":[{"id":"family-1","name":"Family","is_personal":true,"role":"owner"}]}"#.utf8))
        let session = Session(me:me,activeFamilyId:source.family_id,selfMemberId:nil, flagResolution: .resolved)
        let repo = DossierMDRepository(api:ApiService(tokens:TokenStore(),baseURL:{ URL(string:"https://fixture.invalid/")! }),tokens:TokenStore())
        var denied = false
        func original(pending: Bool) -> RecordExplanationOriginal {
            RecordExplanationOriginal(repo:repo,session:session,source:source.source,member:source.member_id,ownerId:nil,owner:nil,offline:true,pending:pending,refreshKey:"",onDenied:{ denied = true })
        }
        // Renders until `settled` accepts the pixels (up to 3 s).
        func shown(_ view: RecordExplanationOriginal, settled: (Data) -> Bool) async throws -> Data {
            let host = UIHostingController(rootView:view)
            let window = UIWindow(frame:CGRect(x:0,y:0,width:320,height:480))
            window.rootViewController = host; window.makeKeyAndVisible()
            defer { window.isHidden = true }
            var image = Data()
            for _ in 0..<30 {
                try await Task.sleep(nanoseconds:100_000_000); host.view.layoutIfNeeded()
                image = try XCTUnwrap(pixels(host.view))
                if settled(image) { break }
            }
            return image
        }
        // A pending check shows only "Checking access…": the reference for a check that never ran.
        let checking = try await shown(original(pending:true)) { _ in true }
        let offline = try await shown(original(pending:false)) { $0 != checking }
        XCTAssertNotEqual(offline,checking,"the offline Original must settle, not stay on Checking access…")
        XCTAssertFalse(denied)
    }
}
