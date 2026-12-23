import SwiftUI

// Port of android ui/SearchablePicker.kt.

/// A strict searchable dropdown (no free text) — the iOS twin of the web SearchableSelect /
/// Android SearchablePickerField. The visible field is read-only (like [DateField]); tapping
/// it opens a search sheet with a filtered list; picking commits an option's stable value.
/// Used for the Settings country + timezone pickers (the backend validates the value too).
struct SearchablePickerField: View {
    let label: String
    let value: String
    let options: [(String, String)] // value to display label
    let onPick: (String) -> Void
    var placeholder: String = "Tap to choose"
    var supportingText: String? = nil
    var keywords: [String: [String]] = [:]
    @State private var show = false

    var body: some View {
        let display = options.first { $0.0 == value }?.1 ?? value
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
            SearchPickerSheet(title: label, options: options, value: value, keywords: keywords,
                onPick: { picked in
                    onPick(picked)
                    show = false
                })
                .environment(\.onCover, false)
        }
    }
}

struct SearchPickerSheet: View {
    let title: String
    let options: [(String, String)]
    let value: String
    let keywords: [String: [String]]
    let onPick: (String) -> Void
    @State private var query = ""
    @State private var index: [SearchIndexEntry] = []
    @State private var filtered: [(String, String)] = []
    @Environment(\.dismiss) private var dismiss

    private func updateFiltered() {
        filtered = rankIndex(index, query)
        if let announcement = pickerAnnouncement(query, filtered.count) {
            AccessibilityNotification.Announcement(announcement).post()
        }
    }

    private func updateOptions() {
        index = buildSearchIndex(options, keywords)
        updateFiltered()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(title).font(.headline)
                Spacer()
                Button("Cancel") { dismiss() }
            }
            .padding(.horizontal)
            Field("Search", text: $query)
                .padding(.horizontal)
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 0) {
                        if let announcement = pickerAnnouncement(query, filtered.count) {
                            MutedText(announcement)
                                .padding(.vertical, 12)
                        }
                        ForEach(filtered, id: \.0) { optionValue, label in
                            Button {
                                onPick(optionValue)
                            } label: {
                                HStack {
                                    Text(label).font(.body)
                                    Spacer()
                                    if optionValue == value {
                                        Image(systemName: "checkmark").accessibilityHidden(true)
                                    }
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(.vertical, 12)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .accessibilityAddTraits(optionValue == value ? .isSelected : [])
                            .id(optionValue)
                            Divider().overlay(Color.brandBorder)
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
                    // TWIN: Android SearchablePicker.kt — folded-empty returns to the committed row;
                    // searching scrolls to the first ranked result (or row 0 when nothing matches).
                    let target = pickerScrollIndex(options, query, value)
                    if filtered.indices.contains(target) { proxy.scrollTo(filtered[target].0, anchor: .top) }
                }
            }
        }
        .padding(.vertical, 16)
        .presentationDetents([.large])
    }
}
