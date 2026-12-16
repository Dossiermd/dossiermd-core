import Foundation

// Twins: Android explanationCoverage and web coverageMessages; selection is not extraction loss.
func explanationCoverage(_ c: SourceCoverage, _ kind: SourceKind) -> String {
    var lines: [String] = []
    let document = kind == .document
    let selected = c.scope == .selected_passages
    if selected { lines.append(document ? "Selected passages only" : "Selected fields only") }
    if !document {
        if !selected || c.completeness == .unknown {
            switch c.completeness {
            case .complete: lines.append("Complete structured record")
            case .partial: lines.append("Only part of this source was available.")
            case .unknown: lines.append("The completeness of this saved source is unknown.")
            }
        }
    } else {
        if !selected {
            switch c.completeness {
            case .complete: lines.append("Complete extraction")
            case .partial: lines.append("Partial extraction")
            case .unknown: lines.append("Extraction coverage unknown")
            }
        } else if c.completeness == .unknown { lines.append("Extraction coverage unknown") }
        if let read = c.pages_read, let total = c.pages_total { lines.append("\(read) of \(total) pages read") }
        else { if let read = c.pages_read { lines.append("\(read) pages read") }; if let total = c.pages_total { lines.append("\(total) pages total") } }
        if let method = c.method { lines.append("Method: \(method)") }
    }
    if c.text_truncated { lines.append(document ? "Extracted text was truncated" : "Source text was truncated") }
    lines += c.warnings
    return lines.joined(separator: " · ")
}

// Twin: Android explanationSectionLabel; web RecordExplanationSurface section headings.
func explanationSectionLabel(_ section: ExplanationStatementSection) -> String {
    switch section {
    case .summary: return "What this record says"
    case .uncertainty: return "What remains unclear"
    case .next_steps: return "Plan recorded in this record"
    case .questions: return "Questions to take to an appointment"
    case .connections: return "Related-source connections"
    }
}

// Twins: Android explanationWithinBudget; web RecordExplanationPanel. Count code points, not graphemes.
func explanationWithinBudget(_ blocks: [EvidenceBlock]) -> Bool {
    blocks.count <= 256 && blocks.reduce(0) { $0 + $1.text.unicodeScalars.count } <= 24000
}
func explanationLinkedSources(_ primary: SourceRef, _ documents: [DocumentOut]) -> Set<SourceRef> {
    switch primary.kind {
    case .record: return Set(documents.filter { $0.linked_record_ids.contains(primary.id) }.map { SourceRef(id: $0.id, kind: .document) })
    case .document: return Set((documents.first { $0.id == primary.id }?.linked_record_ids ?? []).map { SourceRef(id: $0, kind: .record) })
    default: return []
    }
}

// Twins: Android ui/RecordExplanationPresentation.kt, web recordExplanationPresentation.ts.
private let explanationTechnicalFields: Set<String> = ["id","member_id","family_id","document_id","collection_id","created_at","updated_at","content_version","parse_status","exclude_from_processing","excluded_from_processing","occurred_on_approximate","flag_source","report_flag","code_system","code","date_precision","occurred_year"]
private let explanationLabels = ["analyte":"Test","body":"Recorded text","dose":"Dose","dose_unit":"Dose unit","ended_on":"End date","fasting":"Fasting","flag":"Recorded flag","form":"Form","frequency":"Frequency","intake_timing":"How it was taken","lab_name":"Laboratory","notes":"Notes","prescriber":"Prescriber","ref_high":"Recorded upper reference","ref_low":"Recorded lower reference","ref_source":"Reference range source","ref_text":"Recorded reference","route":"Route","source_url":"Recorded source","started_on":"Start date","status":"Recorded status","storage":"Storage","timing":"Timing","title":"Title","value_text":"Recorded value text"]
func explanationFieldLabel(_ key: String) -> String { explanationLabels[key] ?? (key.replacingOccurrences(of: "_", with: " ").prefix(1).uppercased() + key.replacingOccurrences(of: "_", with: " ").dropFirst()) }
func showExplanationField(_ key: String) -> Bool { !explanationTechnicalFields.contains(key) }
func explanationValue(_ value: ExplanationJSON?) -> String {
    guard let value, !value.isNull else { return "Not recorded" }
    switch value {
    case .bool(let b): return b ? "Yes" : "No"
    case .string(let s): return s.isEmpty ? "Not recorded" : s
    case .number(let n): return n
    default: return (try? value.serialized()) ?? "Not recorded"
    }
}
struct ExplanationTitle { let title: String; var exactFilename: String? = nil }
func explanationTitle(_ source: SourceSnapshot) -> ExplanationTitle {
    guard source.source.kind == .document else { return ExplanationTitle(title: source.title) }
    // Selected copies omit file metadata; their saved title is the display label.
    if source.coverage.scope == .selected_passages, source.canonical["filename"]?.stringValue == nil { return ExplanationTitle(title: source.title) }
    let filename = source.canonical["filename"]?.stringValue ?? source.title
    if let name = source.canonical["display_name"]?.stringValue { return ExplanationTitle(title: name, exactFilename: filename) }
    let title = filename.replacingOccurrences(of: #"\.[^./\\]+$"#, with: "", options: .regularExpression).replacingOccurrences(of: "[_-]+", with: " ", options: .regularExpression).replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression).trimmingCharacters(in: .whitespacesAndNewlines)
    return ExplanationTitle(title: title.isEmpty || title.allSatisfy { $0 == "." } ? "Document" : title, exactFilename: filename)
}
func explanationDate(_ date: String?, approximate: Bool = false) -> String { guard let date, !date.isEmpty else { return "Date not recorded" }; return (approximate ? "Approximate date: " : "") + fmtDate(date) }
func explanationDate(_ source: SourceSnapshot) -> String {
    let precision = source.canonical["date_precision"]?.stringValue
    if source.source.kind == .record, precision == "year" || precision == "unknown" {
        let number = source.canonical["occurred_year"]?.numberValue
        let year = number.flatMap { value -> Int? in
            guard value.isFinite, (1...9999).contains(value), value.rounded(.towardZero) == value else { return nil }
            return Int(value)
        }
        return recordDateLabel(precision: precision, year: year, day: source.occurred_on,
            approximate: source.canonical["occurred_on_approximate"]?.boolValue == true)
    }
    let date = explanationDate(source.occurred_on, approximate: source.canonical["occurred_on_approximate"]?.boolValue == true)
    return source.occurred_on?.isEmpty == false && source.coverage.scope == .selected_passages && source.canonical["occurred_on_approximate"]?.boolValue != true ? date + " (date certainty unavailable)" : date
}
func explanationSourceValue(_ value: String) -> String {
    ["lab_import":"Lab import", "manual":"Manually recorded", "document":"Document", "health_connect":"Health Connect", "healthkit":"Apple Health"][value] ?? value
}
func explanationSections(_ result: ExplanationResult) -> [(String,String)] {
    [("summary","What this record says"),("terms","Terms explained"),("next_steps",result.sources.first?.source.kind == .document ? "Plan recorded in the document" : "Plan recorded in this record"),("uncertainty","What remains unclear"),("questions","Questions to take to an appointment"),("connections","Related-source connections")].filter { key,_ in key == "terms" ? !result.terms.isEmpty : result.statements.contains { $0.section.rawValue == key } }
}
func explanationEvidenceNumbers(_ result: ExplanationResult) -> [String:Int] { Dictionary(uniqueKeysWithValues: result.sources.flatMap(\.blocks).enumerated().map { ($0.element.id,$0.offset + 1) }) }
func comparisonReasonText(_ reason: ComparisonReason) -> String {
    switch reason {
    case .chronology_unknown: return "The dates do not establish which record came earlier."
    case .chronology_equal: return "The records have the same date, so they do not establish an earlier and later result."
    case .chronology_reversed: return "The selected earlier record is dated after the current record."
    case .incompatible_sources: return "These selected record types cannot be compared directly."
    case .identity_not_established: return "The selected entries cannot be confirmed as the same clinical item."
    case .ambiguous_match: return "More than one selected item could be a match."
    case .incompatible_units: return "The recorded units are different and were not converted."
    case .partial_coverage: return "Only part of one or both records was selected or available."
    case .unsupported_numeric_precision: return "A selected number is too large for every reader to compare safely."
    case .not_recorded_in_selection: return "Not recorded in this selection"
    case .text_only: return "This compares literal selected text only."
    }
}
func selectedExplanationFacts(_ kind: SourceKind, _ block: EvidenceBlock) -> [(String,String)] {
    let path = block.field_path ?? "", parts = (block.field_path ?? "").split(separator: "/"), key = (block.field_path ?? "").split(separator: "/").first.map(String.init) ?? ""
    let indexed = parts.count == 2 && parts[1].allSatisfy { $0.isASCII && $0.isNumber }
    let structured = kind == .record && path == "/details" || kind == .lab_panel && key == "results" && indexed || kind == .supplement && (path == "/nutrients" || key == "spans" && indexed)
    let prefix = key + ": "
    if structured, block.text.hasPrefix(prefix), let object = try? strictExplanationJSON(String(block.text.dropFirst(prefix.count))).objectValue {
        return object.keys.filter(showExplanationField).map { (explanationFieldLabel($0),($0 == "source" ? object[$0]?.stringValue.map(explanationSourceValue) : nil) ?? explanationValue(object[$0])) }
    }
    guard kind == .document || showExplanationField(key) else { return [] }
    let text = kind != .document && block.text.hasPrefix(prefix) ? String(block.text.dropFirst(prefix.count)) : block.text
    return [(kind == .document ? block.label : explanationFieldLabel(key.isEmpty ? block.label : key),kind != .document && key == "source" ? explanationSourceValue(text) : text)]
}
func explanationFacts(_ source: SourceSnapshot, _ block: EvidenceBlock) -> [(String,String)] {
    let key = block.field_path?.split(separator: "/").first.map(String.init) ?? ""
    guard showExplanationField(key) else { return [] }
    if source.source.kind != .document, let value = source.canonical[key], value.stringValue == nil, value.arrayValue == nil, value.objectValue == nil,
       let literal = try? value.serialized(), block.text == key + ": " + literal { return [(explanationFieldLabel(key),explanationValue(value))] }
    return selectedExplanationFacts(source.source.kind,block)
}
func explanationVisibleCoverage(_ source: SourceSnapshot) -> String { var coverage = source.coverage; coverage.method = nil; return explanationCoverage(coverage,source.source.kind) }
struct ExplanationCandidate: Identifiable {
    let source: SourceRef; let title: String; let member: String; let date: String?; let type: String?
    var approximate = false; var linked = false
    // The record's canonical date; display only, never a sort key.
    var dateLabel: String? = nil
    var id: String { source.kind.rawValue + ":" + source.id }
}
func explanationSourceType(_ source: SourceSnapshot) -> String? { source.record_type?.rawValue ?? source.canonical[source.source.kind == .document ? "document_type" : source.source.kind == .lab_panel ? "panel_type" : "kind"]?.stringValue }
func explanationCandidates(_ candidates: [ExplanationCandidate], _ primary: SourceSnapshot) -> [ExplanationCandidate] {
    var seen: Set<SourceRef> = []
    return candidates.filter { $0.member == primary.member_id && $0.source != primary.source && seen.insert($0.source).inserted }.enumerated().sorted { a,b in
        if a.element.linked != b.element.linked { return a.element.linked }
        let sameA = a.element.source.kind == primary.source.kind && a.element.type == explanationSourceType(primary), sameB = b.element.source.kind == primary.source.kind && b.element.type == explanationSourceType(primary)
        if sameA != sameB { return sameA }
        if a.element.date != b.element.date { return (a.element.date ?? "") > (b.element.date ?? "") }
        return a.offset < b.offset
    }.map(\.element)
}
func explanationCandidateReason(_ candidate: ExplanationCandidate, _ primary: SourceSnapshot) -> String { candidate.linked ? "Linked to this record" : candidate.source.kind == primary.source.kind && candidate.type == explanationSourceType(primary) ? "Same record type" : "Other record for this person" }
func explanationQuestionSelection(_ result: ExplanationResult, _ index: Int, save: Bool) throws -> [Int] {
    guard result.mode == .explanation, result.statements.indices.contains(index), result.statements[index].section == .questions else { throw ExplanationJSONError.invalid }
    var next = save ? result.saved_question_indices : result.saved_question_indices.filter { $0 != index }
    if save && !next.contains(index) { next.append(index) }
    guard next.count <= 3 else { throw ExplanationJSONError.invalid }; return next
}
