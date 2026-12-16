import Foundation

// Twins: Android data/RecordComparison.kt, web/src/lib/recordComparison.ts and backend comparison.py.
func typedExplanationEqual(_ a: ExplanationJSON, _ b: ExplanationJSON) -> Bool {
    switch (a,b) {
    case (.number(let x),.number(let y)): return Double(x)?.isFinite == true && Double(y)?.isFinite == true && Double(x) == Double(y)
    case (.array(let x),.array(let y)): return x.count == y.count && zip(x,y).allSatisfy(typedExplanationEqual)
    case (.object(let x),.object(let y)): return x.count == y.count && x.keys.allSatisfy { key in y[key].map { typedExplanationEqual(x[key]!, $0) } == true }
    default: return a == b
    }
}
private func truthy(_ v: ExplanationJSON) -> Bool {
    switch v { case .null: return false; case .bool(let b): return b; case .number(let n): return Double(n) != 0; case .string(let s): return !s.isEmpty; case .array(let a): return !a.isEmpty; case .object(let o): return o.count > 0 }
}
private func unsafePrecision(_ v: ExplanationJSON) -> Bool {
    switch v { case .number(let n): return abs(Double(n) ?? .infinity) > 9007199254740991; case .array(let a): return a.contains(where: unsafePrecision); case .object(let o): return o.keys.contains { unsafePrecision(o[$0]!) }; default: return false }
}
private func fields(_ source: SourceSnapshot) -> [ExplanationKey: [EvidenceBlock]] { Dictionary(grouping: source.blocks, by: { ExplanationKey($0.field_path ?? "") }) }
private func canonicalValue(_ source: SourceSnapshot, _ path: String) -> ExplanationJSON {
    let parts = path.trimmingCharacters(in: CharacterSet(charactersIn: "/")).components(separatedBy: "/")
    let v = source.canonical[parts[0]] ?? .null
    if parts.count == 2, let a = v.arrayValue, parts[1].range(of: "^[0-9]+$", options: .regularExpression) != nil, let i = Int(parts[1]) { return a.indices.contains(i) ? a[i] : .null }
    return v
}
private func selectedValue(_ source: SourceSnapshot, _ path: String, _ blocks: [EvidenceBlock]) -> ExplanationJSON {
    let v = canonicalValue(source,path)
    let text = blocks.map(\.text).joined()
    let prefix = path.trimmingCharacters(in: CharacterSet(charactersIn: "/")).components(separatedBy: "/")[0] + ": "
    guard text.unicodeScalars.starts(with: prefix.unicodeScalars) else { return .null }
    let literal = String(String.UnicodeScalarView(text.unicodeScalars.dropFirst(prefix.unicodeScalars.count)))
    if case .string(let s) = v { return explanationExact(s,literal) ? v : .null }
    guard let parsed = try? strictExplanationJSON(literal), typedExplanationEqual(parsed,v) else { return .null }
    return v
}
private func identity(_ source: SourceSnapshot) -> ExplanationJSON {
    let f = fields(source)
    func value(_ key: String) -> ExplanationJSON { selectedValue(source,"/" + key,f[ExplanationKey("/" + key)] ?? []) }
    if source.source.kind == .record {
        let code = value("code"), system = value("code_system")
        if truthy(code) || truthy(system) { return truthy(code) && truthy(system) ? .array([system,code]) : .null }
        let title = value("title")
        return title.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false ? .array([title]) : .null
    }
    let name = value("name"), kind = value("kind")
    return name.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false && truthy(kind) ? .array([kind,name,value("unii_code"),value("form"),value("route")]) : .null
}
private let omittedComparisonFields: Set<String> = ["id","member_id","created_at","updated_at","document_id","collection_id","exclude_from_processing","excluded_from_processing","content_version","occurred_on","occurred_on_approximate","collected_on","started_on","record_type","code_system","code","kind","date_precision","occurred_year"]
func buildRecordComparison(_ sources: [SourceSnapshot]) throws -> RecordComparison {
    guard sources.count == 2, sources.allSatisfy({ !$0.blocks.isEmpty }) else { throw ExplanationJSONError.invalid }
    let right = sources[0], left = sources[1]
    guard right.family_id == left.family_id, right.member_id == left.member_id, right.source != left.source else { throw ExplanationJSONError.invalid }
    let typeKey = right.source.kind == .document ? "document_type" : right.source.kind == .lab_panel ? "panel_type" : nil
    let limitation: ComparisonReason?
    if right.source.kind != left.source.kind || right.record_type != left.record_type || (typeKey.map { !typedExplanationEqual(right.canonical[$0] ?? .null,left.canonical[$0] ?? .null) } ?? false) { limitation = .incompatible_sources }
    else if (left.occurred_on ?? "").isEmpty || (right.occurred_on ?? "").isEmpty || sources.contains(where: { truthy($0.canonical["occurred_on_approximate"] ?? .null) }) { limitation = .chronology_unknown }
    else if left.occurred_on == right.occurred_on { limitation = .chronology_equal }
    else if left.occurred_on! > right.occurred_on! { limitation = .chronology_reversed }
    else if sources.contains(where: { $0.coverage.completeness != .complete || $0.coverage.text_truncated || $0.coverage.scope == .selected_passages }) { limitation = .partial_coverage }
    else if sources.contains(where: { source in fields(source).keys.contains { unsafePrecision(canonicalValue(source,$0.text)) } }) { limitation = .unsupported_numeric_precision }
    else if [.record,.supplement].contains(right.source.kind) && (identity(right).isNull || !typedExplanationEqual(identity(right),identity(left))) { limitation = .identity_not_established }
    else { limitation = nil }
    func item(_ label: String, _ l: [EvidenceBlock], _ r: [EvidenceBlock], _ lv: ExplanationJSON = .null, _ rv: ExplanationJSON = .null, _ supplied: ComparisonReason? = nil, text: Bool = false) -> ComparisonItem {
        let reason = limitation ?? supplied ?? ((l.isEmpty || r.isEmpty || lv.isNull || rv.isNull) ? .not_recorded_in_selection : nil)
        let label = String(String.UnicodeScalarView(label.unicodeScalars.prefix(200)))
        return ComparisonItem(label: label.isEmpty ? "Recorded field" : label, status: reason != nil ? .cannot_compare : typedExplanationEqual(lv,rv) ? .same : .changed, reason: reason ?? (text ? .text_only : nil), left_evidence_ids: l.map(\.id), right_evidence_ids: r.map(\.id))
    }
    func result(_ items: [ComparisonItem]) -> RecordComparison { RecordComparison(method: .literal_fields_v1, items: items) }
    if limitation != nil { return result([item("Selected records",left.blocks,right.blocks)]) }
    if right.source.kind == .document { return result([item("Selected text",left.blocks,right.blocks,.string(left.blocks.map(\.text).joined()),.string(right.blocks.map(\.text).joined()),text: true)]) }
    if right.source.kind == .lab_panel {
        func labs(_ source: SourceSnapshot) -> [ExplanationKey: [(ExplanationJSON,[EvidenceBlock])]] {
            var out: [ExplanationKey: [(ExplanationJSON,[EvidenceBlock])]] = [:]
            for (path,blocks) in fields(source) where path.text.hasPrefix("/results/") {
                let value = selectedValue(source,path.text,blocks), name = selectedValue(source,path.text,blocks).objectValue?["analyte"]?.stringValue
                out[ExplanationKey(name?.isEmpty == false ? name! : "Recorded test"),default: []].append((value,blocks))
            }
            return out
        }
        let ll = labs(left), rr = labs(right)
        let items = Set(ll.keys).union(rr.keys).sorted().map { name -> ComparisonItem in
            let lm = ll[name] ?? [], rm = rr[name] ?? []
            var lv = lm.first?.0.objectValue, rv = rm.first?.0.objectValue
            let reason: ComparisonReason?
            if lm.count > 1 || rm.count > 1 { reason = .ambiguous_match }
            else if lv == nil || rv == nil { reason = .not_recorded_in_selection }
            else if !typedExplanationEqual(lv!["unit"] ?? .null,rv!["unit"] ?? .null) { reason = .incompatible_units }
            else if [lv!,rv!].contains(where: { ($0["value"] ?? .null).isNull && ($0["value_text"] ?? .null).isNull }) { reason = .not_recorded_in_selection }
            else if !typedExplanationEqual(lv!["analyte"] ?? .null,rv!["analyte"] ?? .null) { reason = .identity_not_established }
            else { reason = nil }
            lv?["id"] = nil; rv?["id"] = nil
            return item(name.text,lm.flatMap { $0.1 },rm.flatMap { $0.1 },lv.map(ExplanationJSON.object) ?? .null,rv.map(ExplanationJSON.object) ?? .null,reason)
        }
        return result(items.isEmpty ? [item("Selected tests",left.blocks,right.blocks)] : items)
    }
    let lf = fields(left), rf = fields(right)
    let items = Set(lf.keys).union(rf.keys).sorted().compactMap { path -> ComparisonItem? in
        let name = path.text.trimmingCharacters(in: CharacterSet(charactersIn: "/")).components(separatedBy: "/")[0]
        if omittedComparisonFields.contains(name) { return nil }
        let lb = lf[path] ?? [], rb = rf[path] ?? [], lv = selectedValue(left,path.text,lf[path] ?? []), rv = selectedValue(right,path.text,rf[path] ?? [])
        var reason: ComparisonReason?
        if name == "dose" && !typedExplanationEqual(left.canonical["dose_unit"] ?? .null,right.canonical["dose_unit"] ?? .null) { reason = .incompatible_units }
        if name == "details", let lo = lv.objectValue, let ro = rv.objectValue,
           (lo.keys + ro.keys).contains(where: { $0.hasSuffix("unit") && !typedExplanationEqual(lo[$0] ?? .null,ro[$0] ?? .null) }) { reason = .incompatible_units }
        let words = name.replacingOccurrences(of: "_", with: " ").lowercased()
        return item(words.prefix(1).uppercased() + words.dropFirst(),lb,rb,lv,rv,reason,text: ["body","notes"].contains(name))
    }
    return result(items.isEmpty ? [item("Selected fields",left.blocks,right.blocks)] : items)
}
func recordComparisonMatches(_ sources: [SourceSnapshot], _ comparison: RecordComparison) -> Bool {
    guard let expected = try? buildRecordComparison(sources), expected.method == comparison.method, expected.items.count == comparison.items.count else { return false }
    return zip(expected.items,comparison.items).allSatisfy { a,b in
        explanationExact(a.label,b.label) && a.status == b.status && a.reason == b.reason && a.left_evidence_ids == b.left_evidence_ids && a.right_evidence_ids == b.right_evidence_ids
    }
}

func validExplanationResult(_ result: ExplanationResult) -> Bool {
    guard result.schema_version == 1, (1...6).contains(result.sources.count), let primary = result.sources.first else { return false }
    let blocks = result.sources.flatMap(\.blocks)
    guard !blocks.isEmpty, explanationWithinBudget(blocks), Set(blocks.map(\.id)).count == blocks.count,
          Set(result.sources.map(\.source)).count == result.sources.count,
          result.sources.allSatisfy({ source in source.family_id == primary.family_id && source.member_id == primary.member_id && !source.blocks.isEmpty && source.blocks.allSatisfy { $0.source == source.source } }) else { return false }
    let byId = Dictionary(uniqueKeysWithValues: blocks.map { ($0.id,$0) })
    guard result.statements.count <= 22, result.statements.allSatisfy({ statement in
        Set(statement.evidence_ids).count == statement.evidence_ids.count && statement.evidence_ids.allSatisfy { byId[$0] != nil } && (statement.section != .connections || Set(statement.evidence_ids.compactMap { byId[$0]?.source }).count >= 2)
    }), result.terms.allSatisfy({ term in term.evidence_ids.allSatisfy { byId[$0] != nil } && result.references.contains { $0.id == term.reference_id } }) else { return false }
    let saved = result.saved_question_indices
    guard saved.count <= 3, Set(saved).count == saved.count, saved.allSatisfy({ (0...21).contains($0) && result.statements.indices.contains($0) && result.statements[$0].section == .questions }), saved.isEmpty || result.mode == .explanation else { return false }
    if let comparison = result.comparison {
        return result.mode == .basic && result.statements.isEmpty && !comparison.items.isEmpty && comparison.items.count <= blocks.count && recordComparisonMatches(result.sources,comparison)
    }
    return true
}
func explanationCacheEligible(_ out: ExplanationOut) -> Bool { out.result.map { [.ready,.basic,.historical].contains(out.state) && validExplanationResult($0) } ?? false }
