import SwiftUI

/// Canonical content shared by the current reader and saved appointment questions.
struct RecordExplanationContent: View {
    let out: ExplanationOut
    let canSave: Bool
    let saving: Bool
    let returningCitation: String?
    let evidence: (ExplanationOut, EvidenceBlock, String) -> Void
    let save: (ExplanationOut, Int, Bool) -> Void
    var isDemo = false
    @State private var details = false
    @State private var about = false
    @AccessibilityFocusState var focusedCitation: String?

    var body: some View {
        if let result = out.result {
            VStack(alignment: .leading, spacing: 14) {
                if result.historical || out.state == .historical { Text("Saved historical explanation — current record not verified").font(.footnote) }
                if result.comparison != nil { comparison(result) }
                else if result.mode == .basic {
                    Text("Original text and details").font(.title2)
                    Text(isDemo ? "No AI explanation has been saved for this demo record. You can still explore the original record, its details and comparisons." : "A plain-language explanation isn’t available for this record yet.")
                    ForEach(result.sources, id: \.source) { source in
                        if source.source != result.sources.first?.source { Text("Related context: " + explanationTitle(source).title).font(.headline) }
                        Text(explanationVisibleCoverage(source)).font(.footnote)
                        facts(source,result)
                    }
                    if !result.terms.isEmpty {
                        Text("Terms explained").font(.title2)
                        terms(result)
                    }
                } else {
                    ForEach(explanationSections(result), id: \.0) { section in
                        Text(section.1).font(.title2)
                        if section.0 == "next_steps" { Text("This is the plan recorded at that time, not a new instruction.").font(.footnote) }
                        if section.0 == "questions" { Text("Suggested questions to discuss, not statements from the source.").font(.footnote) }
                        if section.0 == "terms" {
                            terms(result)
                        } else {
                            ForEach(Array(result.statements.enumerated()).filter { $0.element.section.rawValue == section.0 }, id: \.offset) { index,statement in
                                Text(statement.text)
                                citations(statement.evidence_ids,result,"statement:\(index)")
                                if statement.section == .questions {
                                    let selected = result.saved_question_indices.contains(index)
                                    if selected { Text("Saved with this explanation").font(.footnote) }
                                    if canSave { Button(selected ? "Remove saved question" : "Save question") { save(out,index,!selected) }.disabled(saving) }
                                }
                            }
                        }
                    }
                    // Interpretation limitations remain visible independently of diagnostics.
                    ForEach(result.sources, id: \.source) { source in Text(explanationTitle(source).title + ": " + explanationVisibleCoverage(source)).font(.footnote) }
                    DisclosureGroup("Selected source details", isExpanded: $details) { ForEach(result.sources, id: \.source) { facts($0,result) } }
                }
                DisclosureGroup("About this explanation", isExpanded: $about) {
                    Text("The original record remains authoritative.")
                    ForEach(result.sources, id: \.source) { source in
                        if let name = explanationTitle(source).exactFilename { Text("Filename: " + name) }
                        if let method = source.coverage.method { Text("Extraction method: " + method) }
                    }
                    if let provenance = result.provenance { Text("Model: " + provenance.model); Text("Profile: " + provenance.profile_version) }
                    Text("Saved: " + fmtDateTime(result.generated_at))
                }.font(.footnote)
            }.frame(maxWidth: .infinity, alignment: .leading)
            .onChange(of: returningCitation) { _, key in if let key { focusedCitation = key } }
        }
    }
    @ViewBuilder private func terms(_ result: ExplanationResult) -> some View {
        ForEach(Array(result.terms.enumerated()), id: \.offset) { index,term in
            Text(term.term).font(.headline)
            if let ref = result.references.first(where: { $0.id == term.reference_id }) {
                Text(ref.definition)
                Text(ref.source_title + " · Reviewed " + fmtDate(ref.reviewed_on) + " · " + ref.version).font(.footnote)
                if let text = ref.source_url, let url = URL(string:text), ["https","http"].contains(url.scheme?.lowercased() ?? ""), url.host != nil { Link(ref.source_title,destination:url) }
            }
            citations(term.evidence_ids,result,"term:\(index)")
        }
    }
    @ViewBuilder private func facts(_ source: SourceSnapshot, _ result: ExplanationResult) -> some View {
        ForEach(source.blocks, id: \.id) { block in
            let fields = explanationFacts(source,block)
            if !fields.isEmpty {
                ForEach(Array(fields.enumerated()), id: \.offset) { _,field in
                    if source.source.kind != .document { Text(field.0).font(.headline) }
                    Text(field.1).textSelection(.enabled)
                }
                citations([block.id],result,"field:\(block.id)")
            }
        }
    }
    @ViewBuilder private func citations(_ ids: [String], _ result: ExplanationResult, _ context: String) -> some View {
        // Adaptive grid wraps instead of clipping long citation sets on small Dynamic Type widths.
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 48), alignment: .leading)], alignment: .leading) {
            ForEach(ids, id: \.self) { id in
                if let block = result.sources.flatMap(\.blocks).first(where: { $0.id == id }) {
                    let key = out.id + ":" + context + ":" + id
                    Button("[\(explanationEvidenceNumbers(result)[id] ?? 0)]") { focusedCitation = key; evidence(out,block,key) }
                        .accessibilityLabel("View source \(explanationEvidenceNumbers(result)[id] ?? 0): \(block.label)")
                        .accessibilityFocused($focusedCitation, equals: key).id(key)
                }
            }
        }
    }
    @ViewBuilder private func comparison(_ result: ExplanationResult) -> some View {
        Text("Compare with an earlier record").font(.title2)
        if result.sources.count == 2 {
            ForEach([1,0], id: \.self) { i in
                let source = result.sources[i]
                Text((i == 1 ? "Earlier: " : "Current: ") + explanationTitle(source).title).font(.headline)
                Text(explanationDate(source)); Text(explanationVisibleCoverage(source)).font(.footnote)
            }
        }
        ForEach([ComparisonItemStatus.changed,.same,.cannot_compare], id: \.self) { status in
            let rows = result.comparison?.items.enumerated().filter { $0.element.status == status } ?? []
            if !rows.isEmpty {
                Text(status == .changed ? "What changed" : status == .same ? "What stayed the same" : "What cannot be compared").font(.title3)
                ForEach(rows, id: \.offset) { index,row in
                    Text(row.label).font(.headline)
                    if let reason = row.reason { Text(comparisonReasonText(reason)) }
                    ForEach([true,false], id: \.self) { earlier in
                        let ids = earlier ? row.left_evidence_ids : row.right_evidence_ids
                        Text(earlier ? "Earlier" : "Current").font(.subheadline)
                        if ids.isEmpty { Text("Not recorded in this selection") }
                        ForEach(ids, id: \.self) { id in
                            if let source = result.sources.first(where: { $0.blocks.contains { $0.id == id } }), let block = source.blocks.first(where: { $0.id == id }) {
                                ForEach(Array(explanationFacts(source,block).enumerated()), id: \.offset) { _,field in Text(field.0 + ": " + field.1) }
                            }
                        }
                        citations(ids,result,"comparison:\(index):\(earlier)")
                    }
                }
            }
        }
    }
}
