import Foundation

// Twin: android ui/ShareScopePresentation.kt. Reuse the ONE canonical REPORT_SECTIONS labels
// (UI/ReportSections.swift), which now carry every section.
func shareScopeLabels(_ raw: String) -> [String] {
    let prefix = "Report link · "
    let scope = (raw.hasPrefix(prefix) ? String(raw.dropFirst(prefix.count)) : raw).trimmingCharacters(in: .whitespacesAndNewlines)
    if scope == "all sections" { return ["All sections"] }
    return scope.split(separator: ",").map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }.map { key in
        REPORT_SECTIONS.first { $0.0 == key }?.1 ?? "Unrecognized section: \(key)"
    }
}

func shareScopeSummary(_ raw: String) -> String {
    let labels = shareScopeLabels(raw)
    let unknown = labels.filter { $0.hasPrefix("Unrecognized section: ") }.count
    if labels.count <= 3 && unknown == 0 { return labels.joined(separator: " · ") }
    return "\(labels.count) section\(labels.count == 1 ? "" : "s")" + (unknown > 0 ? " · \(unknown) unrecognized" : "")
}

func shareSubtitle(_ item: ShareOverviewItem) -> String? {
    item.subtitle.map { item.kind == "report_link" ? shareScopeSummary($0) : $0 }
}
