import Foundation

// TWIN: web/src/lib/optionSearch.ts ↔ Android ui/OptionSearch.kt — keep the rules identical.
private enum SearchRegex {
    static let marks = try! NSRegularExpression(pattern: "\\p{M}+")
    static let separators = try! NSRegularExpression(pattern: "[^\\p{L}\\p{N}]+")
}

func foldForSearch(_ s: String) -> String {
    let decomposed = s.decomposedStringWithCanonicalMapping
    let lower = SearchRegex.marks.stringByReplacingMatches(in: decomposed,
        range: NSRange(decomposed.startIndex..., in: decomposed), withTemplate: "")
        .lowercased()
        .replacingOccurrences(of: "ς", with: "σ")
    return SearchRegex.separators.stringByReplacingMatches(in: lower,
        range: NSRange(lower.startIndex..., in: lower), withTemplate: " ")
        .trimmingCharacters(in: .whitespacesAndNewlines)
}

struct SearchIndexEntry {
    let option: (String, String)
    let label: [Unicode.Scalar]
    let aliases: [[Unicode.Scalar]]
    let value: [Unicode.Scalar]
}

func buildSearchIndex(
    _ options: [(String, String)],
    _ keywords: [String: [String]]
) -> [SearchIndexEntry] {
    func folded(_ s: String) -> [Unicode.Scalar] { Array(foldForSearch(s).unicodeScalars) }
    return options.map { option in
        SearchIndexEntry(option: option, label: folded(option.1),
            aliases: (keywords[option.0] ?? []).map(folded), value: folded(option.0))
    }
}

func rankIndex(
    _ index: [SearchIndexEntry],
    _ query: String
) -> [(String, String)] {
    // Compare Unicode scalars, not Characters: Swift's String ==/hasPrefix/contains work on
    // grapheme clusters, so a decomposed "하" would not prefix "한" here as it does on web/Android.
    let q = Array(foldForSearch(query).unicodeScalars)
    if q.isEmpty { return index.map { $0.option } }
    func hasPrefix(_ s: [Unicode.Scalar]) -> Bool { s.starts(with: q) }
    func contains(_ s: [Unicode.Scalar]) -> Bool {
        guard s.count >= q.count else { return false }
        return (0...(s.count - q.count)).contains { s[$0..<($0 + q.count)].elementsEqual(q) }
    }
    var tiers = Array(repeating: [(String, String)](), count: 4)
    for entry in index {
        let label = entry.label
        let aliases = entry.aliases
        let words = label.split(separator: " ").map { Array($0) }
        let tier: Int
        if label == q || aliases.contains(q) || entry.value == q {
            tier = 0
        } else if hasPrefix(label) {
            tier = 1
        } else if words.contains(where: hasPrefix) || aliases.contains(where: hasPrefix) {
            tier = 2
        } else if contains(label) || aliases.contains(where: contains) {
            tier = 3
        } else {
            tier = -1
        }
        if tier >= 0 { tiers[tier].append(entry.option) }
    }
    return tiers.flatMap { $0 }
}

func rankOptions(
    _ options: [(String, String)],
    _ query: String,
    _ keywords: [String: [String]]
) -> [(String, String)] {
    rankIndex(buildSearchIndex(options, keywords), query)
}

// TWIN: Android OptionSearch.kt — native picker scroll and announcement policy.
func pickerScrollIndex(_ options: [(String, String)], _ query: String, _ value: String) -> Int {
    foldForSearch(query).isEmpty ? options.firstIndex { $0.0 == value } ?? 0 : 0
}

func pickerAnnouncement(_ query: String, _ resultCount: Int) -> String? {
    !foldForSearch(query).isEmpty && resultCount == 0 ? "No matches for “\(query)”" : nil
}
