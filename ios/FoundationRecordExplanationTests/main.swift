import Foundation

var failures = 0
var checks = 0
func check(_ condition: @autoclosure () -> Bool, _ name: String) {
    checks += 1
    if !condition() { failures += 1; print("FAIL: \(name)") }
}
func rejects(_ name: String, _ operation: () throws -> Void) {
    do { try operation(); check(false, name) } catch { check(true, name) }
}
func decode<T: Decodable>(_ type: T.Type, _ data: Data) throws -> T {
    return try ExplanationJSONCodec.decode(type, from: data)
}
struct Fixture: Decodable { struct Row: Decodable { var explanation: ExplanationOut }; var cases: [Row] }
let fixture = try decode(Fixture.self, Data(contentsOf: URL(fileURLWithPath: "tests/fixtures/record_explanations_v1.json")))
var original = fixture.cases[0].explanation
let originalData = try ExplanationJSONCodec.encode(original)
var object = try JSONSerialization.jsonObject(with: originalData) as! [String: Any]
var result = object["result"] as! [String: Any]
result.removeValue(forKey: "saved_question_indices"); result.removeValue(forKey: "comparison"); object["result"] = result
let legacy = try decode(ExplanationOut.self, JSONSerialization.data(withJSONObject: object))
check(legacy.result!.saved_question_indices.isEmpty, "absent legacy indices")
for invalid in [NSNull(), "bad", [true], [1.5], [1.0]] as [Any] {
    var r = result; r["saved_question_indices"] = invalid; object["result"] = r
    rejects("malformed saved indices \(invalid)") { _ = try decode(ExplanationOut.self, JSONSerialization.data(withJSONObject: object)) }
}
original.result!.saved_question_indices = [0]
check(!explanationCacheEligible(original), "typed nonquestion saved index cannot enter encrypted cache")
let ref = original.result!.sources[0].source
let facts = selectedExplanationFacts(.record, EvidenceBlock(field_path: "/details", id: "b", label: "Details", source: ref, text: "details: {\"no\":false,\"zero\":0,\"missing\":null}"))
check(facts.contains { $0.1 == "No" }, "patient false says No")
check(facts.contains { $0.1 == "Not recorded" }, "patient null says Not recorded")
check(explanationSectionLabel(.uncertainty) == "What remains unclear", "patient uncertainty heading")
struct Comparisons: Decodable { struct Row: Decodable { let name: String; let sources: [SourceSnapshot]; let expected: RecordComparison }; let cases: [Row] }
let vectors = try decode(Comparisons.self, Data(contentsOf: URL(fileURLWithPath: "tests/fixtures/record_comparison_conformance_v1.json")))
for row in vectors.cases {
    var candidate = fixture.cases[0].explanation
    candidate.state = .basic; candidate.result!.mode = .basic; candidate.result!.statements = []; candidate.result!.terms = []
    candidate.result!.sources = row.sources; candidate.result!.comparison = row.expected
    check(explanationCacheEligible(candidate), "accept authoritative " + row.name)
    candidate.result!.comparison!.items[0].label = "Forged label"
    check(!explanationCacheEligible(candidate), "reject forged " + row.name)
}
let sourceData = try ExplanationJSONCodec.encode(fixture.cases[0].explanation.result!.sources[0])
var sourceObject = try JSONSerialization.jsonObject(with: sourceData) as! [String: Any]
sourceObject["canonical"] = [:]
let emptySource = String(decoding: try JSONSerialization.data(withJSONObject: sourceObject, options: [.sortedKeys]), as: UTF8.self)
let exactSource = emptySource.replacingOccurrences(of: "\"canonical\":{}", with: #""canonical":{"\u00e9":1,"e\u0301":2}"#)
let exact = try decode(SourceSnapshot.self, Data(exactSource.utf8))
check(exact.canonical.count == 2, "actual snapshot decode preserves exact Unicode object keys")
let trailingSource = String(emptySource.dropLast()) + ",}"
rejects("feature snapshot rejects trailing comma") { _ = try decode(SourceSnapshot.self, Data(trailingSource.utf8)) }
try guidedChecks(fixture: fixture)
print("\(checks) checks, \(failures) failures")
if failures > 0 { exit(1) }
