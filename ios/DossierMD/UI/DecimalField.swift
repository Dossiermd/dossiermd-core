import SwiftUI

/// Twin: web DecimalInput.tsx ↔ Android ui/DecimalField.kt. Domain validators own bounds.
/// The format hint is always spoken, and drawn only under an entry that can't be read as a number.
struct DecimalField: View {
    let label: String
    @Binding var text: String
    var placeholder: String = ""
    var enabled: Bool = true
    var error: String? = nil
    var showHint: Bool = true // Visual only; grouped fields retain their accessible hint.
    var compact: Bool = false
    /// Buttons on the field's own line, so a message below never moves them.
    var action: AnyView? = nil
    let onChange: (String, Double?) -> Void

    init(_ label: String, text: Binding<String>, placeholder: String = "", enabled: Bool = true,
         error: String? = nil, showHint: Bool = true, compact: Bool = false, action: AnyView? = nil,
         onChange: @escaping (String, Double?) -> Void) {
        self.label = label
        self._text = text
        self.placeholder = placeholder
        self.enabled = enabled
        self.error = error
        self.showHint = showHint
        self.compact = compact
        self.action = action
        self.onChange = onChange
    }

    private var fieldHint: String {
        if let error, error != DECIMAL_HINT { return "\(error) \(DECIMAL_HINT)" }
        return DECIMAL_HINT
    }

    private var drawsHint: Bool {
        showHint && error != DECIMAL_HINT && parseNumber(text) == nil
            && !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            if compact {
                Text(label).font(.caption2).foregroundStyle(Color.brandMutedFg)
                TextField(label, text: Binding(get: { text }, set: { raw in
                    text = raw; onChange(raw, parseNumber(raw))
                }))
                .keyboardType(.decimalPad)
                .multilineTextAlignment(.leading)
                .padding(.horizontal, 8).padding(.vertical, 8)
                .background(RoundedRectangle(cornerRadius: 8).fill(Color.brandCard))
                .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.brandBorder, lineWidth: 1))
                .accessibilityLabel(label)
                .accessibilityHint(fieldHint)
            } else {
                HStack(alignment: .bottom, spacing: 8) {
                    Field(label, text: Binding(get: { text }, set: { raw in
                        text = raw; onChange(raw, parseNumber(raw))
                    }), placeholder: placeholder, keyboard: .decimalPad)
                        .accessibilityLabel(label)
                        .accessibilityHint(fieldHint)
                    if let action { action }
                }
            }
            if let error {
                Text(error)
                    .font(.caption)
                    .foregroundStyle(Color.brandDestructive)
                    .accessibilityHidden(true)
            }
            if drawsHint {
                Text(DECIMAL_HINT)
                    .font(.caption)
                    .foregroundStyle(Color.brandMutedFg)
                    .accessibilityHidden(true)
            }
        }
        .disabled(!enabled)
    }
}

/// Full-width guidance for a compact group; each DecimalField already announces it.
struct DecimalGroupHint: View {
    var body: some View {
        Text(DECIMAL_HINT)
            .font(.caption)
            .foregroundStyle(Color.brandMutedFg)
            .frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityHidden(true)
    }
}
