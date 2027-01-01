import SwiftUI

// Port of android ui/SearchablePicker.kt.

/// A strict searchable dropdown (no free text) — the iOS twin of the web SearchableSelect /
/// Android SearchablePickerField. The visible field is read-only (like [DateField]); tapping
/// it opens a search sheet with a filtered list; picking commits an option's stable value.
struct SearchablePickerField: View {
    let label: String
    let value: String
    let sections: [PickerSection]
    let onPick: (String) -> Void
    var placeholder: String = "Tap to choose"
    var supportingText: String? = nil
    var keywords: [String: [String]] = [:]
    /// The list's own heading, where the field's label says too little on its own.
    var sheetTitle: String? = nil
    /// A quiet note at the end of an option's row, by value.
    var hints: [String: String] = [:]
    /// Draws each option's avatar before it: the options are people.
    var people = false
    @State private var show = false

    init(label: String, value: String, sections: [PickerSection], onPick: @escaping (String) -> Void,
         placeholder: String = "Tap to choose", supportingText: String? = nil, keywords: [String: [String]] = [:],
         sheetTitle: String? = nil, hints: [String: String] = [:], people: Bool = false) {
        self.label = label
        self.value = value
        self.sections = sections
        self.onPick = onPick
        self.placeholder = placeholder
        self.supportingText = supportingText
        self.keywords = keywords
        self.sheetTitle = sheetTitle
        self.hints = hints
        self.people = people
    }

    /// `options` pairs a value with its display label.
    init(label: String, value: String, options: [(String, String)], onPick: @escaping (String) -> Void,
         placeholder: String = "Tap to choose", supportingText: String? = nil, keywords: [String: [String]] = [:],
         sheetTitle: String? = nil, hints: [String: String] = [:], people: Bool = false) {
        self.init(label: label, value: value, sections: [PickerSection(title: nil, options: options)], onPick: onPick,
                  placeholder: placeholder, supportingText: supportingText, keywords: keywords,
                  sheetTitle: sheetTitle, hints: hints, people: people)
    }

    var body: some View {
        let display = sections.lazy.flatMap(\.options).first { $0.0 == value }?.1 ?? value
        Button {
            show = true
        } label: {
            ReadOnlyField(
                label: label,
                display: display,
                placeholder: placeholder,
                supportingText: supportingText
            )
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label)
        .accessibilityValue(display.isEmpty ? placeholder : display)
        .sheet(isPresented: $show) {
            SearchPickerSheet(title: sheetTitle ?? label, sections: sections, value: value, keywords: keywords,
                onPick: { picked in
                    onPick(picked)
                    show = false
                }, hints: hints, people: people)
                .environment(\.onCover, false)
        }
    }
}

/// The app's searchable list of choices, as a sheet. An empty search shows the sections; typing ranks
/// every option in one list. `onCreate` adds a last row that takes the typed words as a new choice.
/// TWIN: Android SearchPickerSheet.
struct SearchPickerSheet: View {
    let title: String
    let sections: [PickerSection]
    let value: String
    let keywords: [String: [String]]
    let onPick: (String) -> Void
    var searchLabel = "Search"
    /// A quiet note at the end of an option's row, by value.
    var hints: [String: String] = [:]
    var people = false
    var createLabel: ((String) -> String)? = nil
    var onCreate: ((String) -> Void)? = nil
    @State private var query = ""
    @State private var index: [SearchIndexEntry] = []
    @State private var filtered: [(String, String)] = []
    @Environment(\.dismiss) private var dismiss

    private struct Row: Identifiable {
        let id: String
        let value: String
        let label: String
        let heading: Bool
        let selected: Bool
    }

    private var searching: Bool { !foldForSearch(query).isEmpty }
    private var typed: String { query.trimmingCharacters(in: .whitespacesAndNewlines) }

    private var options: [(String, String)] {
        var seen = Set<String>()
        return sections.flatMap(\.options).filter { seen.insert($0.0).inserted }
    }

    private var rows: [Row] {
        let shown = searching ? [PickerSection(title: nil, options: filtered)] : sections
        // An option listed twice is marked where it comes first.
        let chosen = shown.firstIndex { $0.options.contains { $0.0 == value } }
        return shown.enumerated().flatMap { i, section -> [Row] in
            let heading = section.title.map { [Row(id: "heading:\($0)", value: "", label: $0, heading: true, selected: false)] } ?? []
            return heading + section.options.map {
                Row(id: "\(i):\($0.0)", value: $0.0, label: $0.1, heading: false, selected: i == chosen && $0.0 == value)
            }
        }
    }

    private var offersCreate: Bool {
        searching && onCreate != nil && !options.contains { foldForSearch($0.1) == foldForSearch(typed) }
    }

    private func updateFiltered() {
        filtered = rankIndex(index, query)
        if let announcement = pickerAnnouncement(query, filtered.count) {
            announce(announcement)
        }
    }

    private func updateOptions() {
        index = buildSearchIndex(options, keywords)
        updateFiltered()
    }

    var body: some View {
        let rows = rows
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(title).font(.headline).accessibilityAddTraits(.isHeader)
                Spacer()
                Button("Cancel") { dismiss() }
            }
            .padding(.horizontal)
            Field(searchLabel, text: $query, showLabel: false)
                .padding(.horizontal)
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 0) {
                        if let announcement = pickerAnnouncement(query, filtered.count) {
                            MutedText(announcement)
                                .padding(.vertical, 12)
                        }
                        ForEach(rows) { row in
                            if row.heading {
                                SectionLabel(row.label)
                                    .padding(.top, 16)
                                    .padding(.bottom, 4)
                                    .accessibilityAddTraits(.isHeader)
                            } else {
                                option(row)
                                Divider().overlay(Color.brandBorder)
                            }
                        }
                        if offersCreate, let onCreate, let createLabel {
                            Button(createLabel(typed)) { onCreate(typed) }
                                .frame(minHeight: 44)
                        }
                    }
                    .padding(.horizontal)
                }
                .onAppear { updateOptions() }
                .onChange(of: options.map { [$0.0, $0.1] }) { _, _ in updateOptions() }
                .onChange(of: keywords) { _, _ in updateOptions() }
                .onChange(of: query) { _, _ in updateFiltered() }
                .task(id: query) {
                    // Let the committed/result row lay out before scrolling, including first presentation.
                    await Task.yield()
                    guard !Task.isCancelled else { return }
                    let target = pickerScrollIndex(sections, query, value)
                    let current = self.rows
                    if current.indices.contains(target) { proxy.scrollTo(current[target].id, anchor: .top) }
                }
            }
        }
        .padding(.vertical, 16)
        .presentationDetents([.large])
    }

    private func option(_ row: Row) -> some View {
        Button {
            onPick(row.value)
        } label: {
            HStack {
                if people { GeneratedCircle(name: row.label, size: 32).accessibilityHidden(true) }
                Text(row.label).font(.body)
                Spacer()
                if let hint = hints[row.value] {
                    Text(hint).font(.footnote).foregroundStyle(Color.brandMutedFg)
                }
                if row.selected {
                    Image(systemName: "checkmark").accessibilityHidden(true)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.vertical, 12)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(row.selected ? .isSelected : [])
    }
}
