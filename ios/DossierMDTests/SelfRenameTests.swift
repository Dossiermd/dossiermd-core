import XCTest
@testable import DossierMD

// Twin: web lib/selfRename.test.ts ↔ Android SelfRenameTest.kt.
final class SelfRenameTests: XCTestCase {
    private func member(_ id: String, _ name: String, self isSelf: Bool) throws -> MemberDto {
        let json = #"{"id":"\#(id)","display_name":"\#(name)","is_self":\#(isSelf),"journal_visibility":"private"}"#
        return try JSONDecoder().decode(MemberDto.self, from: Data(json.utf8))
    }

    func testRenamesOnlyTheSelfPersonWhoseNameDiffers() async throws {
        let members = [
            "fam_a": [try member("m1", "", self: true), try member("m2", "Other", self: false)],
            "fam_b": [try member("m3", "Sam", self: true)],
        ]
        var renamed: [String] = []
        await renameSelfInFamilies(["fam_a", "fam_b"], name: "Sam", listMembers: { members[$0] ?? [] }) { f, m, n in
            renamed.append("\(f)/\(m)/\(n)")
        }
        XCTAssertEqual(renamed, ["fam_a/m1/Sam"])
    }

    func testAFailingFamilyDoesNotStopTheOthers() async throws {
        let other = try member("m3", "Old", self: true)
        var renamed: [String] = []
        await renameSelfInFamilies(["fam_a", "fam_b"], name: "Sam", listMembers: { f in
            if f == "fam_a" { throw URLError(.notConnectedToInternet) }
            return [other]
        }) { f, _, _ in renamed.append(f) }
        XCTAssertEqual(renamed, ["fam_b"])
    }
}
