import Foundation

func guidedChecks(fixture: Fixture) throws {
    for token in ["9007199254740993", "1.0000000000000001"] {
        check(explanationValue(.number(token)) == token,"exact patient numeric token \(token)")
        let record = SourceRef(id:"numeric",kind:.record)
        let lab = SourceRef(id:"numeric",kind:.lab_panel)
        let structured = EvidenceBlock(field_path:"/details",id:"number",label:"Details",source:record,text:"details: {\"value\":\(token)}")
        let result = EvidenceBlock(field_path:"/results/0",id:"lab-number",label:"Test",source:lab,text:"results: {\"analyte\":\"Synthetic\",\"value\":\(token)}")
        check(selectedExplanationFacts(.record,structured).contains { $0.1 == token },"exact structured numeric fact \(token)")
        check(selectedExplanationFacts(.lab_panel,result).contains { $0.1 == token },"exact lab numeric fact \(token)")
    }
    let vectors = try ExplanationJSONCodec.decode(Comparisons.self, from: Data(contentsOf: URL(fileURLWithPath: "tests/fixtures/record_comparison_conformance_v1.json")))
    check(vectors.cases.count == 12,"all comparison fixtures packaged")
    for row in vectors.cases {
        let built = try buildRecordComparison(row.sources)
        check(recordComparisonMatches(row.sources,row.expected),"full comparison equality " + row.name)
        check(built.items.count == row.expected.items.count,"comparison row coverage " + row.name)
        var swapped = row.expected; swapped.items[0].left_evidence_ids = row.expected.items[0].right_evidence_ids
        check(!recordComparisonMatches(row.sources,swapped),"comparison rejects swapped source citations " + row.name)
    }
    for raw in [#"{"x":1,}"#,"[1,]",#"{x:1}"#,#"{"x":NaN}"#,#"{"x":1e999}"#,#"{"x":1}{}"#,#"{/*c*/"x":1}"#] {
        rejects("strict selected JSON " + raw) { _ = try strictExplanationJSON(raw) }
    }
    let nested = String(repeating:"[",count:130) + "0" + String(repeating:"]",count:130)
    check((try? strictExplanationJSON(nested).serialized()) == nested,"preserve valid deep selected JSON without a new feature depth limit")
    let exact = try strictExplanationJSON(#"{"\u00e9":1,"e\u0301":2,"\u0061":3,"a":4}"#).objectValue!
    check(exact.count == 3,"scalar-key object membership")
    check(exact["é"] == .number("1") && exact["e\u{301}"] == .number("2") && exact["a"] == .number("4"),"exact-key lookup and last duplicate")
    let roundtrip = try strictExplanationJSON(ExplanationJSON.object(exact).serialized())
    check(roundtrip == .object(exact),"lossless canonical serializer")
    check(!typedExplanationEqual(.string("é"),.string("e\u{301}")),"exact string scalar equality")
    check(!typedExplanationEqual(.object(["é":.number("1")]),.object(["e\u{301}":.number("1")])),"exact object key equality")
    check(typedExplanationEqual(.number("1"),.number("1.0")),"numeric semantic equality")
    check(!typedExplanationEqual(.bool(false),.number("0")),"false zero distinction")
    var out = fixture.cases[0].explanation
    out.result!.statements = [ExplanationStatement(evidence_ids: [out.result!.sources[0].blocks[0].id], section: .questions, text: "Ask about the recorded plan?")]
    out.result!.saved_question_indices = [0]
    let keyedDTOs = ["entriesById": [out.id: out]]
    let nestedData = try ExplanationJSONCodec.encode(keyedDTOs)
    let nestedRoundtrip = try ExplanationJSONCodec.decode([String: [String: ExplanationOut]].self, from: nestedData)
    check(nestedRoundtrip["entriesById"]?[out.id] == out, "dictionary-keyed DTO cache encoding roundtrip")
    let encoded = try ExplanationJSONCodec.encode(out)
    let wire = String(decoding:encoded,as:UTF8.self)
    for token in ["0.0","0e0","-0","true","null","\"0\""] {
        rejects("strict saved question token " + token) { _ = try ExplanationJSONCodec.decode(ExplanationOut.self,from:Data(wire.replacingOccurrences(of: "\"saved_question_indices\":[0]",with:"\"saved_question_indices\":[\(token)]").utf8)) }
    }
    var source = out.result!.sources[0]; source.canonical["details"] = .object(exact)
    let sourceRoundtrip = try ExplanationJSONCodec.decode(SourceSnapshot.self,from:ExplanationJSONCodec.encode(source))
    check(sourceRoundtrip.canonical["details"] == .object(exact),"actual DTO cache wire roundtrip keeps exact keys")
    var partial = source
    partial.canonical = [:]; partial.occurred_on = "2020-01-01"; partial.coverage.scope = .selected_passages
    let sourceBlock = EvidenceBlock(field_path:"/source",id:"source",label:"Source",source:partial.source,text:"source: lab_import")
    check(explanationFacts(partial,sourceBlock).first?.1 == "Lab import","source token patient label")
    check(explanationDate(partial).contains("date certainty unavailable"),"legacy selected date uncertainty")
    let values = [explanationValue(nil),explanationValue(.null),explanationValue(.bool(false)),explanationValue(.number("0")),explanationValue(.string("false"))]
    check(values == ["Not recorded","Not recorded","No","0","false"],"patient value distinctions")
    out.result!.statements.append(ExplanationStatement(evidence_ids: [],section:.summary,text:"Recorded summary"))
    check(explanationSections(out.result!).map { $0.0 } == ["summary","questions"],"group order and empty omission")
    let primary = out.result!.sources[0]
    let candidates = [ExplanationCandidate(source:SourceRef(id:"other",kind:.document),title:"Other",member:primary.member_id,date:"2026-01-01",type:"letter"),ExplanationCandidate(source:SourceRef(id:"linked",kind:.document),title:"Linked",member:primary.member_id,date:"2020-01-01",type:"letter",linked:true),ExplanationCandidate(source:SourceRef(id:"wrong",kind:.record),title:"Wrong person",member:"wrong",date:nil,type:nil)]
    check(explanationCandidates(candidates,primary).map(\.source.id) == ["linked","other"],"candidate priority and member fence")
    out.result!.statements = (0..<4).map { ExplanationStatement(evidence_ids:[],section:.questions,text:"Question \($0)") }; out.result!.saved_question_indices = [0,1,2]
    let repeatedSave = try explanationQuestionSelection(out.result!,0,save:true)
    check(repeatedSave == [0,1,2],"repeated save preserves immutable question selection order")
    rejects("fourth save produces limit") { _ = try explanationQuestionSelection(out.result!,3,save:true) }
    // Actual comparison path: exact keys must survive both DTO serialization and reconciliation.
    var unicodeSources = vectors.cases.last!.sources
    for i in unicodeSources.indices {
        let key = i == 0 ? "é" : "e\u{301}"
        let object: ExplanationObject = [key:.number("1")]
        unicodeSources[i].canonical["details"] = .object(object)
        let text = "details: " + (try ExplanationJSON.object(object).serialized())
        for j in unicodeSources[i].blocks.indices where unicodeSources[i].blocks[j].field_path == "/details" { unicodeSources[i].blocks[j].text = text }
    }
    let decodedUnicode = try ExplanationJSONCodec.decode([SourceSnapshot].self,from:ExplanationJSONCodec.encode(unicodeSources))
    let exactComparison = try buildRecordComparison(decodedUnicode)
    check(exactComparison.items.first(where:{ $0.label == "Details" })?.status == .changed,"canonical-equivalent keys remain different through DTO/cache/comparator")
    var labs = vectors.cases.first(where:{ $0.name == "lab_qualifier_and_reference_change" })!.sources
    for i in labs.indices {
        let name = i == 0 ? "é" : "e\u{301}"
        let value: ExplanationObject = ["analyte":.string(name),"unit":.string("U"),"value":.number("1")]
        labs[i].canonical["results"] = .array([.object(value)])
        labs[i].blocks[0].text = "results: " + (try ExplanationJSON.object(value).serialized())
    }
    let analytes = try buildRecordComparison(labs)
    check(analytes.items.count == 2 && analytes.items.allSatisfy { $0.reason == .not_recorded_in_selection },"exact analyte membership cannot normalize different tests")
    check(analytes.items.map { ExplanationKey($0.label) } == [ExplanationKey("e\u{301}"),ExplanationKey("é")],"scalar lexical comparison ordering")
    for i in labs.indices {
        let value: ExplanationObject = ["analyte":.string(String(repeating:"e\u{301}",count:110)),"unit":.string("U"),"value":.number("1")]
        labs[i].canonical["results"] = .array([.object(value)]); labs[i].blocks[0].text = "results: " + (try ExplanationJSON.object(value).serialized())
    }
    let label = try buildRecordComparison(labs).items[0].label
    check(label.unicodeScalars.count == 200,"comparison label truncates by scalars not graphemes")
    for raw in ["null","\"false\"","0"] {
        let create = "{\"comparison\":\(raw),\"source\":{\"id\":\"fixture\",\"kind\":\"record\"},\"mode\":\"basic\"}"
        rejects("request comparison present malformed \(raw)") { _ = try ExplanationJSONCodec.decode(ExplanationCreate.self,from:Data(create.utf8)) }
    }
    let create = try ExplanationJSONCodec.decode(ExplanationCreate.self,from:Data(#"{"source":{"id":"fixture","kind":"record"},"mode":"basic"}"#.utf8))
    check(!create.comparison,"legacy request comparison absent only")
    DateFormatPrefs.dateStyle = "ymd"
    check(explanationDate("2026-09-22",approximate:true).hasPrefix("Approximate date: "),"production date formatter uses approximate label")

    for indices in [[-1],[22],[0,0],[0,1,2,3]] {
        out.result!.saved_question_indices = indices
        check(!explanationCacheEligible(out),"typed saved-index bounds uniqueness \(indices)")
    }
    out.result!.saved_question_indices = [0]; out.result!.mode = .basic
    check(!explanationCacheEligible(out),"basic results cannot retain saved questions")
    var titled = primary; titled.source.kind = .document; titled.canonical["filename"] = .string("clinic_follow-up.pdf")
    check(explanationTitle(titled).title == "clinic follow up" && explanationTitle(titled).exactFilename == "clinic_follow-up.pdf","document title humanized without changing filename")
    titled.canonical["filename"] = .string(".pdf")
    check(explanationTitle(titled).title == "Document","empty humanized filename fallback")

}
