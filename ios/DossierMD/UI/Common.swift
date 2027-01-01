import SwiftUI

// Port of android ui/Common.kt — PLUS the shared components PORTING.md homes here
// (ExpandSection from Analytics.kt; ChipRow/MultiChipRow/Field/ToggleRow/DeleteRow/today from
// WriteDialogs.kt; ListState/RowItem from Screens.kt; the MenuPicker/confirm/toast SwiftUI
// equivalents of the Compose DropdownMenu/AlertDialog/Snackbar patterns). One concept, one
// component — every screen reuses these.

/// Labelled secure (masked) input with the shared outlined-field chrome — the
/// `OutlinedTextField(visualTransformation = PasswordVisualTransformation())` port.
struct SecureInput: View {
    let label: String
    @Binding var text: String
    var keyboard: UIKeyboardType = .default

    init(_ label: String, text: Binding<String>, keyboard: UIKeyboardType = .default) {
        self.label = label
        self._text = text
        self.keyboard = keyboard
    }

    var body: some View {
        FieldChrome(label: label) {
            SecureField(label, text: $text)
                .keyboardType(keyboard)
        }
    }
}

// MARK: - Section label / screen scaffolding

/// Small uppercase micro-label — the design's section/eyebrow tracking-wide caps (web
/// `SectionLabel`). `tone = .TEAL` for an eyebrow above a page title; default is muted.
struct SectionLabel: View {
    let text: String
    var tone: Tone = .MUTED

    init(_ text: String, tone: Tone = .MUTED) {
        self.text = text
        self.tone = tone
    }

    var body: some View {
        Text(text.uppercased())
            .font(.caption2)
            .fontWeight(.semibold)
            .tracking(1.3)
            .foregroundStyle(tone == .TEAL ? Color.brandPrimary : Color.brandMutedFg)
            // Capitals are styling: VoiceOver reads the title as written, not letter-shouted.
            .accessibilityLabel(text)
    }
}

/// Content-column wrapper: caps readable width at 760pt and centres it on regular width
/// (iPad) — PORTING.md "Responsiveness". Phones are unaffected.
struct ContentColumn<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        content
            .frame(maxWidth: 760, alignment: .leading)
            .frame(maxWidth: .infinity)
    }
}

/// Standard scrollable screen body with the design's editorial header — an optional teal
/// eyebrow above a serif title (web `PageHeader` + content). Used by every screen so
/// spacing/typography stay consistent.
struct ScreenColumn<Content: View>: View {
    let title: String
    var eyebrow: String? = nil
    var focusTitle = false
    /// Actions beside the title (Android ScreenColumn `trailing`).
    var trailing: AnyView? = nil
    @ViewBuilder let content: Content
    @Environment(\.onCover) private var onCover

    init(_ title: String, eyebrow: String? = nil, focusTitle: Bool = false, trailing: AnyView? = nil, @ViewBuilder content: () -> Content) {
        self.title = title
        self.eyebrow = eyebrow
        self.focusTitle = focusTitle
        self.trailing = trailing
        self.content = content()
    }

    var body: some View {
        ScrollView {
            ContentColumn {
                VStack(alignment: .leading, spacing: 12) {
                    ScreenHeader(title: title, eyebrow: eyebrow, focusTitle: focusTitle, trailing: trailing)
                    content
                }
                .padding(16)
            }
        }
        .background(onCover ? Color.clear : Color.brandBackground)
    }
}

/// Lazy variant of [ScreenColumn] for screens whose body is one long list of homogeneous
/// rows — rows compose on demand, so thousands (e.g. decades of documents) don't all build
/// at once. Same editorial header + 16pt padding + 12pt spacing as [ScreenColumn]. This is
/// the screen's top-level scroll container — use it INSTEAD of ScreenColumn, never inside one.
struct LazyScreenColumn<Content: View>: View {
    let title: String
    var eyebrow: String? = nil
    @ViewBuilder let content: Content

    init(_ title: String, eyebrow: String? = nil, @ViewBuilder content: () -> Content) {
        self.title = title
        self.eyebrow = eyebrow
        self.content = content()
    }

    var body: some View {
        ScrollView {
            ContentColumn {
                LazyVStack(alignment: .leading, spacing: 12) {
                    ScreenHeader(title: title, eyebrow: eyebrow)
                    content
                }
                .padding(16)
            }
        }
        .background(Color.brandBackground)
    }
}

private struct ScreenHeader: View {
    let title: String
    let eyebrow: String?
    var focusTitle = false
    var trailing: AnyView? = nil

    var body: some View {
        // One heading whether or not `trailing` is there yet: actions that arrive with the page's
        // data must not rebuild it, or VoiceOver loses its place.
        HStack(alignment: .top, spacing: 8) {
            VStack(alignment: .leading, spacing: 4) {
                if let eyebrow { SectionLabel(eyebrow, tone: .TEAL) }
                // The route heading (twin of Android ScreenHeader's routeFocusFallback): a
                // navigation lands here, and a final close whose launcher is gone falls back to it.
                // `focusTitle` keeps the existing focus-on-appear, keyed on the title as before.
                Text(title)
                    .font(.system(.title2, design: .serif))
                    .fontWeight(.semibold)
                    .routeFocusFallback(autoFocusKey: focusTitle ? title : nil)
                    .accessibilityIdentifier("route-heading")
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if let trailing { trailing }
        }
    }
}

// MARK: - Cards

/// The canonical card chrome: flat, hairline-bordered, 18pt radius on the paper surface.
private struct CardChrome: ViewModifier {
    func body(content: Content) -> some View {
        content
            .background(RoundedRectangle(cornerRadius: 18).fill(Color.brandCard))
            .overlay(RoundedRectangle(cornerRadius: 18).stroke(Color.brandBorder, lineWidth: 1))
    }
}

/// The canonical content card (web `SectionCard`): flat, hairline-bordered, 18pt radius, with
/// an optional uppercase section label and a trailing [action] (e.g. a "View all" link).
struct SectionCard<Content: View, Action: View>: View {
    var title: String? = nil
    var onClick: (() -> Void)? = nil
    let action: Action?
    let content: Content

    init(
        _ title: String? = nil,
        onClick: (() -> Void)? = nil,
        @ViewBuilder action: () -> Action,
        @ViewBuilder content: () -> Content
    ) {
        self.title = title
        self.onClick = onClick
        self.action = action()
        self.content = content()
    }

    var body: some View {
        let card = VStack(alignment: .leading, spacing: 8) {
            if title != nil || action != nil {
                HStack {
                    if let title { SectionLabel(title) }
                    Spacer(minLength: 0)
                    if let action { action }
                }
            }
            content
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .modifier(CardChrome())

        if let onClick {
            Button(action: onClick) { card }
                .buttonStyle(.plain)
        } else {
            card
        }
    }
}

extension SectionCard where Action == EmptyView {
    init(_ title: String? = nil, onClick: (() -> Void)? = nil, @ViewBuilder content: () -> Content) {
        self.title = title
        self.onClick = onClick
        self.action = nil
        self.content = content()
    }
}

/// A single stat tile — a tinted leading icon, a big serif value, and a label, in a flat
/// bordered card. Tappable when [onClick] is set (the dashboard overview). Mirrors the
/// web app's `StatCard`, so the clients' overviews look like one product.
struct StatCard: View {
    let label: String
    let value: String
    /// SF Symbol name (the ImageVector platform substitution).
    let icon: String
    var onClick: (() -> Void)? = nil
    var hint: String? = nil
    var tone: Tone = .TEAL

    var body: some View {
        let card = VStack(alignment: .leading, spacing: 0) {
            Image(systemName: icon)
                .font(.system(size: 17))
                .foregroundStyle(toneColor(tone))
                .accessibilityHidden(true)
            Text(value)
                .font(.system(.title2, design: .serif))
                .fontWeight(.semibold)
                .padding(.top, 10)
            Text(label)
                .font(.footnote)
                .fontWeight(.medium)
                .foregroundStyle(Color.brandMutedFg)
                .padding(.top, 6)
            if let hint {
                Text(hint)
                    .font(.caption2)
                    .foregroundStyle(Color.brandMutedFg)
                    .padding(.top, 2)
            }
        }
        .padding(18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .modifier(CardChrome())

        if let onClick {
            Button(action: onClick) { card }
                .buttonStyle(.plain)
        } else {
            card
        }
    }
}

// MARK: - Empty / loading states

/// A centered empty-state — an icon, a title, and a hint — matching the web app's
/// `EmptyState`. Use inside cards/lists when there's nothing to show yet.
struct EmptyState: View {
    /// SF Symbol name.
    let icon: String
    let title: String
    var description: String? = nil

    var body: some View {
        VStack(spacing: 6) {
            ZStack {
                RoundedRectangle(cornerRadius: 12)
                    .fill(Color.brandPrimary.opacity(0.10))
                    .frame(width: 44, height: 44)
                Image(systemName: icon)
                    .font(.system(size: 18))
                    .foregroundStyle(Color.brandPrimary)
            }
            .accessibilityHidden(true)
            Text(title)
                .font(.subheadline)
                .fontWeight(.semibold)
            if let description {
                Text(description)
                    .font(.footnote)
                    .foregroundStyle(Color.brandMutedFg)
                    .multilineTextAlignment(.center)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 24)
    }
}

/// "This feature is switched off — here's how to turn it back on."
///
/// Shown by the route guard (`RequireFlag`, App/RouteBuilder.swift) when a route is
/// unreachable because the USER hid it from their own nav (Settings → Menu features), not
/// because an operator switched the feature off. The distinction is deliberate: an
/// OPERATOR-disabled feature is meant to look ABSENT (the backend 404s it rather than 403ing
/// — `app/deps.py` `require_flag`), so naming it on its own route would advertise a feature
/// this deployment doesn't ship; the guard silently redirects home there. A SELF-hidden page
/// is a declutter preference the user chose and can undo, so a silent bounce is just
/// confusing — this names it and offers one tap to restore it.
///
/// Twin: web `FeatureOffPage` (components/FeatureOffPage.tsx), Android `FeatureOffPage`
/// (ui/Common.kt). The wording is shared across all three — keep them in sync.
struct FeatureOffPage: View {
    let flag: String
    var saving: Bool = false
    var error: String? = nil
    let onRestore: () -> Void
    let onManageFeatures: () -> Void

    var body: some View {
        let registryLabel = HIDEABLE_FEATURES.first { $0.key == flag }?.label ?? "This feature"
        let label = flag == "cycle" ? "Cycle" : registryLabel
        let title = flag == "cycle" ? "Cycle tracking is switched off" : "\(label) is switched off"
        let buttonLabel = saving ? "Turning on…" : "Turn \(label) on"
        ScreenColumn(label) {
            EmptyState(
                icon: "eye.slash",
                title: title,
                description: "Nothing has been deleted. Turning it back on restores everything that was already logged."
            )
            if let error {
                Text(error)
                    .font(.footnote)
                    .foregroundStyle(.red)
                    .multilineTextAlignment(.center)
                    .frame(maxWidth: .infinity)
            }
            VStack(spacing: 4) {
                Button(buttonLabel, action: onRestore)
                    .buttonStyle(.brandProminent)
                    .disabled(saving)
                Button("Manage features", action: onManageFeatures)
                    .buttonStyle(.plain)
                    .disabled(saving)
            }
            .frame(maxWidth: .infinity)
        }
    }
}

struct CenteredLoader: View {
    var body: some View {
        ProgressView()
            .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

struct MutedText: View {
    let text: String

    init(_ text: String) {
        self.text = text
    }

    var body: some View {
        Text(text)
            .font(.subheadline)
            .foregroundStyle(Color.brandMutedFg)
    }
}

// MARK: - Blurred first-run preview

/// The built-in sample visuals drawn — blurred — behind a first-run prompt, so a new user
/// sees what a screen becomes once they add data. Twin of the web `SampleKind`.
enum SampleKind {
    case CHART, RINGS, LIST, CALENDAR
}

private struct SampleMockCard<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        // Bare (no card chrome) so it can sit inside a SectionCard without nesting cards —
        // the blurred shapes alone read as "content behind".
        VStack(alignment: .leading, spacing: 12) { content }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(8)
    }
}

private struct SampleBar: View {
    let widthFraction: CGFloat
    var height: CGFloat = 10

    var body: some View {
        GeometryReader { g in
            Capsule()
                .fill(Color.brandMutedFg.opacity(0.18))
                .frame(width: g.size.width * widthFraction, height: height)
        }
        .frame(height: height)
    }
}

private struct SampleMock: View {
    let kind: SampleKind

    private var accent: Color { Color.brandPrimary.opacity(0.45) }

    var body: some View {
        switch kind {
        case .CHART:
            SampleMockCard {
                SampleBar(widthFraction: 0.4)
                let heights: [CGFloat] = [28, 44, 36, 56, 40, 64, 48, 72, 52, 80]
                HStack(alignment: .bottom, spacing: 6) {
                    ForEach(Array(heights.enumerated()), id: \.offset) { _, h in
                        UnevenRoundedRectangle(topLeadingRadius: 4, topTrailingRadius: 4)
                            .fill(accent)
                            .frame(height: h)
                            .frame(maxWidth: .infinity)
                    }
                }
                .frame(height: 96, alignment: .bottom)
            }
        case .RINGS:
            SampleMockCard {
                HStack(spacing: 16) {
                    Circle()
                        .fill(Color.brandPrimary.opacity(0.20))
                        .frame(width: 72, height: 72)
                    VStack(alignment: .leading, spacing: 10) {
                        SampleBar(widthFraction: 0.7)
                        SampleBar(widthFraction: 0.45)
                        SampleBar(widthFraction: 0.6)
                    }
                }
            }
        case .LIST:
            SampleMockCard {
                let widths: [CGFloat] = [0.9, 0.6, 0.75, 0.5]
                ForEach(0..<4, id: \.self) { i in
                    HStack(spacing: 12) {
                        Circle()
                            .fill(Color.brandPrimary.opacity(0.12))
                            .frame(width: 40, height: 40)
                        VStack(alignment: .leading, spacing: 6) {
                            SampleBar(widthFraction: widths[i])
                            SampleBar(widthFraction: 0.3, height: 8)
                        }
                    }
                }
            }
        case .CALENDAR:
            SampleMockCard {
                SampleBar(widthFraction: 0.35)
                ForEach(0..<5, id: \.self) { row in
                    HStack(spacing: 6) {
                        ForEach(0..<7, id: \.self) { col in
                            let on = (row * 7 + col) % 5 == 0
                            RoundedRectangle(cornerRadius: 5)
                                .fill(on ? accent : Color.brandMutedFg.opacity(0.10))
                                .frame(height: 22)
                                .frame(maxWidth: .infinity)
                        }
                    }
                }
            }
        }
    }
}

/// A first-run "empty" state that previews the screen filled with (blurred, decorative)
/// sample data — the iOS twin of the web/Android `BlurredPreview` (one concept, one
/// component). The blurred layer is hidden from accessibility, so VoiceOver only sees the
/// prompt.
struct BlurredPreview<Action: View>: View {
    let title: String
    var description: String? = nil
    var sample: SampleKind = .CHART
    /// SF Symbol name.
    var icon: String? = nil
    let action: Action?

    init(
        title: String,
        description: String? = nil,
        sample: SampleKind = .CHART,
        icon: String? = nil,
        @ViewBuilder action: () -> Action
    ) {
        self.title = title
        self.description = description
        self.sample = sample
        self.icon = icon
        self.action = action()
    }

    var body: some View {
        ZStack(alignment: .top) {
            SampleMock(kind: sample)
                .blur(radius: 8)
                .accessibilityHidden(true)
            VStack(spacing: 8) {
                if let icon {
                    ZStack {
                        RoundedRectangle(cornerRadius: 12)
                            .fill(Color.brandPrimary.opacity(0.10))
                            .frame(width: 44, height: 44)
                        Image(systemName: icon)
                            .font(.system(size: 18))
                            .foregroundStyle(Color.brandPrimary)
                    }
                    .accessibilityHidden(true)
                }
                Text(title)
                    .font(.headline)
                    .fontWeight(.semibold)
                    .multilineTextAlignment(.center)
                if let description {
                    Text(description)
                        .font(.footnote)
                        .foregroundStyle(Color.brandMutedFg)
                        .multilineTextAlignment(.center)
                }
                if let action { action }
            }
            .padding(24)
            .frame(maxWidth: 320)
            .background(RoundedRectangle(cornerRadius: 16).fill(Color.brandCard))
            .overlay(RoundedRectangle(cornerRadius: 16).stroke(Color.brandBorder, lineWidth: 1))
            .padding(.horizontal, 16)
            .padding(.top, 24)
        }
        .frame(maxWidth: .infinity)
    }
}

extension BlurredPreview where Action == EmptyView {
    init(title: String, description: String? = nil, sample: SampleKind = .CHART, icon: String? = nil) {
        self.title = title
        self.description = description
        self.sample = sample
        self.icon = icon
        self.action = nil
    }
}

// MARK: - Medical disclaimer

/// The canonical one-liner. Keep identical to the web/Android twin (`MEDICAL_DISCLAIMER_TEXT`).
let MEDICAL_DISCLAIMER_TEXT =
    "Informational only — not medical advice or a diagnosis. Talk to a healthcare " +
    "professional about any medical decision."

/// Inline "informational, not medical advice" notice — ONE shared view reused on every
/// interpretive surface (lab flags, BP/BMI categories, hereditary risk, analytics, goals,
/// assessments). Never hand-roll a disclaimer line; use this so wording + a11y stay
/// consistent. Pass [text] to override the copy for a surface-specific note. Twin of the web
/// `MedicalDisclaimer` (`components/ui/disclaimer.tsx`).
struct MedicalDisclaimer: View {
    var text: String = MEDICAL_DISCLAIMER_TEXT

    init(_ text: String = MEDICAL_DISCLAIMER_TEXT) {
        self.text = text
    }

    var body: some View {
        HStack(alignment: .top, spacing: 6) {
            Image(systemName: "info.circle")
                .font(.system(size: 12))
                .foregroundStyle(Color.brandMutedFg)
                .padding(.top, 2)
                .accessibilityHidden(true)
            Text(text)
                .font(.footnote)
                .foregroundStyle(Color.brandMutedFg)
        }
        .padding(.top, 4)
    }
}

/// Human-readable byte size (shared by documents + storage usage).
func formatBytes(_ bytes: Int64) -> String {
    if bytes >= 1_000_000 { return String(format: "%.1f MB", Double(bytes) / 1_000_000.0) }
    if bytes >= 1_000 { return String(format: "%.0f KB", Double(bytes) / 1_000.0) }
    return "\(bytes) B"
}

// MARK: - Disclosure

/// Collapsible sub-section — parity with the web Disclosure / Android `ExpandSection`
/// (collapsed by default).
struct ExpandSection<Content: View>: View {
    let label: String
    let alignStart: Bool
    let onOpenChange: (Bool) -> Void
    @ViewBuilder let content: () -> Content
    @State private var open: Bool

    init(_ label: String, defaultOpen: Bool = false, alignStart: Bool = false, onOpenChange: @escaping (Bool) -> Void = { _ in }, @ViewBuilder content: @escaping () -> Content) {
        self.label = label
        self.alignStart = alignStart
        self.onOpenChange = onOpenChange
        self._open = State(initialValue: defaultOpen)
        self.content = content
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Button {
                withAnimation { open.toggle() }
                // Report the event before a collapse/reopen can coalesce into one render.
                onOpenChange(open)
            } label: {
                Text((open ? "▾  " : "▸  ") + label)
                    .font(.subheadline)
                    .foregroundStyle(Color.brandPrimary)
                    .frame(maxWidth: .infinity, alignment: alignStart ? .leading : .center)
            }
            .buttonStyle(.plain)
            .accessibilityAddTraits(.isButton)
            // VoiceOver names the section, not the disclosure glyph; the value says open or closed.
            .accessibilityLabel(label)
            .accessibilityValue(open ? "Expanded" : "Collapsed")
            if open { content() }
        }
        .onDisappear { onOpenChange(false) }
    }
}

// MARK: - Text fields

/// Shared outlined-field chrome (the `OutlinedTextField` look): a small label above a
/// hairline-bordered input row.
private struct FieldChrome<Input: View>: View {
    let label: String
    @ViewBuilder let input: Input
    @Environment(\.onCover) private var onCover

    var body: some View {
        VStack(alignment: .leading, spacing: onCover ? 6 : 4) {
            // Empty where the same words already stand above the field; the caller names it for VoiceOver.
            if !label.isEmpty {
                Text(label)
                    .font(onCover ? .subheadline.weight(.semibold) : .caption)
                    .foregroundStyle(onCover ? Cover.paper : Color.brandMutedFg)
            }
            input
                .padding(.horizontal, 12)
                .padding(.vertical, 10)
                .frame(minHeight: onCover ? 56 : nil)
                .background(RoundedRectangle(cornerRadius: 12).fill(onCover ? Cover.raised : Color.brandCard))
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(onCover ? Cover.cream.opacity(0.46) : Color.brandBorder, lineWidth: 1))
        }
    }
}

/// Single-line labelled text input — the `OutlinedTextField`/Android `field(...)` port
/// (PORTING.md maps it to `Field`).
struct Field: View {
    let label: String
    @Binding var text: String
    var placeholder: String = ""
    var keyboard: UIKeyboardType = .default
    /// False where the words inside the box say enough, such as a search; VoiceOver still says them.
    var showLabel = true

    init(_ label: String, text: Binding<String>, placeholder: String = "", keyboard: UIKeyboardType = .default, showLabel: Bool = true) {
        self.label = label
        self._text = text
        self.placeholder = placeholder
        self.keyboard = keyboard
        self.showLabel = showLabel
    }

    var body: some View {
        FieldChrome(label: showLabel ? label : "") {
            // Without its own name, VoiceOver would call the field by the example shown inside it.
            TextField(placeholder.isEmpty ? label : placeholder, text: $text)
                .keyboardType(keyboard)
                .accessibilityLabel(label)
        }
    }
}

/// Multi-line labelled text input (notes fields).
struct MultilineField: View {
    let label: String
    @Binding var text: String
    var minLines: Int = 3

    init(_ label: String, text: Binding<String>, minLines: Int = 3) {
        self.label = label
        self._text = text
        self.minLines = minLines
    }

    var body: some View {
        FieldChrome(label: label) {
            TextField(label, text: $text, axis: .vertical)
                .lineLimit(minLines...max(minLines, 6))
        }
    }
}

/// Read-only tap-to-open field chrome shared by the picker fields (DateField/TimeField/
/// YearField/SearchablePickerField): shows the formatted value (or a muted placeholder);
/// the whole row is the trigger.
struct ReadOnlyField: View {
    let label: String
    let display: String
    var placeholder: String = "Tap to choose"
    var supportingText: String? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            FieldChrome(label: label) {
                HStack {
                    if display.isEmpty {
                        Text(placeholder).foregroundStyle(Color.brandMutedFg)
                    } else {
                        Text(display).foregroundStyle(Color.brandForeground)
                    }
                    Spacer(minLength: 0)
                    Image(systemName: "chevron.up.chevron.down")
                        .font(.caption2)
                        .foregroundStyle(Color.brandMutedFg)
                        .accessibilityHidden(true)
                }
            }
            if let supportingText {
                Text(supportingText)
                    .font(.caption2)
                    .foregroundStyle(Color.brandMutedFg)
            }
        }
    }
}

// MARK: - Chips

/// A single filter chip (the Material `FilterChip` port) — selected chips get a leading check
/// on the soft accent surface.
struct Chip: View {
    let label: String
    let selected: Bool
    let onTap: () -> Void
    /// The app's own chip colours are too dark to read on the green cover.
    @Environment(\.onCover) private var onCover

    var body: some View {
        Button(action: onTap) {
            HStack(spacing: 4) {
                if selected {
                    Image(systemName: "checkmark")
                        .font(.system(size: 11, weight: .semibold))
                        .accessibilityHidden(true)
                }
                Text(label)
                    .font(.footnote)
                    .fontWeight(.medium)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .background(
                RoundedRectangle(cornerRadius: 8)
                    .fill(onCover ? (selected ? Cover.mint : Cover.raised) : (selected ? Color.brandAccent : Color.brandCard))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 8)
                    .stroke(selected ? Color.clear : onCover ? Cover.cream.opacity(0.46) : Color.brandBorder, lineWidth: 1)
            )
            .foregroundStyle(onCover ? (selected ? Cover.ink : Cover.paper) : (selected ? Color.brandAccentFg : Color.brandForeground))
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
    }
}

/// Minimal wrapping row — the SwiftUI substitution for Compose's `FlowRow`. Lives here, once,
/// because it is what `ChipRow` is built on; `InsuranceScreen` and `IntakeWizard` used to carry
/// byte-identical private copies of it.
typealias FlowLayout = FlowRowLayout

struct FlowRowLayout: Layout {
    var spacing: CGFloat = 8

    /// A child keeps its own size unless it is wider than the row, where it gets the row's width: a
    /// long label at the largest text sizes wraps instead of running past the edge.
    private func proposal(_ sub: LayoutSubview, in maxWidth: CGFloat) -> ProposedViewSize {
        sub.sizeThatFits(.unspecified).width <= maxWidth ? .unspecified : ProposedViewSize(width: maxWidth, height: nil)
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .infinity
        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowHeight: CGFloat = 0
        var widest: CGFloat = 0
        for sub in subviews {
            let size = sub.sizeThatFits(self.proposal(sub, in: maxWidth))
            if x > 0, x + size.width > maxWidth {
                x = 0
                y += rowHeight + spacing
                rowHeight = 0
            }
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
            widest = max(widest, x - spacing)
        }
        return CGSize(width: maxWidth == .infinity ? widest : maxWidth, height: y + rowHeight)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX
        var y = bounds.minY
        var rowHeight: CGFloat = 0
        for sub in subviews {
            let fit = self.proposal(sub, in: bounds.width)
            let size = sub.sizeThatFits(fit)
            if x > bounds.minX, x + size.width > bounds.maxX {
                x = bounds.minX
                y += rowHeight + spacing
                rowHeight = 0
            }
            sub.place(at: CGPoint(x: x, y: y), proposal: fit)
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
        }
    }
}

/// Single-select chip row (Android WriteDialogs `ChipRow` twin) — WRAPS onto as many lines as it
/// needs. It used to be a horizontal `ScrollView` with `showsIndicators: false`, so an option past
/// the trailing edge was invisible with no affordance at all — the same defect as Android's old
/// `wrap = false` default. Pass `wrap: false` only for a row that is deliberately a scrolling
/// strip, and say why at the call site.
struct ChipRow: View {
    let options: [(String, String)] // value to display label
    let selected: String
    var wrap: Bool = true
    let onSelect: (String) -> Void

    var body: some View {
        if wrap {
            FlowRowLayout(spacing: 8) {
                ForEach(options, id: \.0) { value, label in
                    Chip(label: label, selected: selected == value) { onSelect(value) }
                }
            }
        } else {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    ForEach(options, id: \.0) { value, label in
                        Chip(label: label, selected: selected == value) { onSelect(value) }
                    }
                }
            }
        }
    }
}

/// Multi-select chip row (toggle in/out of a set) — twin of the web checkbox picker used to
/// book a class for several people at once. `wrap: true` as for ChipRow.
struct MultiChipRow: View {
    let options: [(String, String)]
    let selected: Set<String>
    var wrap: Bool = true
    let onToggle: (String) -> Void

    var body: some View {
        if wrap {
            FlowLayout(spacing: 8) { chips }
        } else {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) { chips }
            }
        }
    }

    private var chips: some View {
        ForEach(options, id: \.0) { value, label in
            Chip(label: label, selected: selected.contains(value)) { onToggle(value) }
        }
    }
}

// MARK: - Menu picker

/// Compact dropdown picker — the SwiftUI port of the Compose `DropdownMenu` picker pattern
/// (PORTING.md `MenuPicker`). Options are (value, display label); the trigger shows the
/// current selection.
struct MenuPicker: View {
    var label: String? = nil
    /// False keeps `label` for VoiceOver only, for a filter row whose choices speak for themselves.
    var showLabel = true
    let options: [(String, String)]
    let selected: String
    let onSelect: (String) -> Void

    var body: some View {
        let current = options.first { $0.0 == selected }?.1 ?? selected
        VStack(alignment: .leading, spacing: 4) {
            if let label, showLabel {
                Text(label)
                    .font(.caption)
                    .foregroundStyle(Color.brandMutedFg)
            }
            Menu {
                ForEach(options, id: \.0) { value, display in
                    Button {
                        onSelect(value)
                    } label: {
                        if value == selected {
                            Label(display, systemImage: "checkmark")
                        } else {
                            Text(display)
                        }
                    }
                }
            } label: {
                HStack(spacing: 4) {
                    Text(current)
                        .font(.subheadline)
                        .foregroundStyle(Color.brandForeground)
                    Image(systemName: "chevron.up.chevron.down")
                        .font(.caption2)
                        .foregroundStyle(Color.brandMutedFg)
                        .accessibilityHidden(true)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 7)
                .background(RoundedRectangle(cornerRadius: 8).fill(Color.brandMuted))
            }
            .accessibilityLabel(label ?? current)
            // VoiceOver hears the selection as the value ("Linked file, This email"). An unlabelled
            // picker is already named by its selection, so it gets no second copy of it.
            .accessibilityValue(label == nil ? "" : current)
        }
    }
}

// MARK: - Toggle / delete rows

/// Labelled switch row (Android WriteDialogs `ToggleRow` twin).
struct ToggleRow: View {
    let label: String
    let checked: Bool
    var enabled: Bool = true
    var subtitle: String? = nil
    let onChange: (Bool) -> Void

    var body: some View {
        Toggle(isOn: Binding(get: { checked }, set: onChange)) {
            VStack(alignment: .leading, spacing: 2) {
                Text(label).font(.subheadline)
                if let subtitle { MutedText(subtitle) }
            }
        }
        .disabled(!enabled)
    }
}

/// Prominent destructive action (shown at the top when editing) with two-tap confirm
/// (Android WriteDialogs `DeleteRow` twin).
struct DeleteRow: View {
    let noun: String
    let onDelete: () -> Void
    @State private var armed = false

    var body: some View {
        HStack {
            Spacer(minLength: 0)
            Button {
                if armed { onDelete() } else { armed = true }
            } label: {
                Text(armed ? "Tap again to delete" : "Delete \(noun)")
                    .font(.subheadline)
                    .foregroundStyle(Color.brandDestructive)
            }
            .buttonStyle(.plain)
        }
    }
}

/// A failed save's (or read's) one-line reason, spoken as well as shown. A failed save leaves the
/// sheet open and "Saving…" flips back to "Save" with nothing said, so VoiceOver announces the line
/// when it appears and whenever it changes. Twin of Android WriteError.kt (`liveRegion = Polite`).
struct WriteErrorText: View {
    let message: String
    @Environment(\.overAppLock) private var overLock

    var body: some View {
        Text(message)
            .font(.footnote)
            .foregroundStyle(Color.brandDestructive)
            // The sign-in form can appear with its reason just before the app lock's cover lifts: say it then.
            .task(id: message) {
                if !overLock { guard (try? await HiddenShell.awaitShown()) != nil else { return } }
                announce(message, overLock: overLock)
            }
    }
}

/// Today in the ACCOUNT's zone as "YYYY-MM-DD".
///
/// TWIN: Android `ui/DateFormat.kt today()` (it moved there from `WriteDialogs.kt`, which is
/// where this comment used to point) and web `today()` in `web/src/lib/utils.ts`.
///
/// It used to be `isoDate()`, whose default zone was `.current` — the DEVICE's. Every rendered
/// date already went through `displayZone()`, so two screens could disagree about what day it
/// is, and several sites write this into a medical record as a calendar day.
func today() -> String { todayAt(Int64(Date().timeIntervalSince1970 * 1000), context: DateFormatPrefs.context) }

// MARK: - Confirm dialog

extension View {
    /// Shared confirm dialog for destructive/irreversible actions — the `AlertDialog`
    /// confirm pattern (web `ConfirmDialog` twin), as a `.alert` per PORTING.md.
    func confirmDialog(
        _ title: String,
        isPresented: Binding<Bool>,
        message: String? = nil,
        confirmLabel: String = "Delete",
        isDestructive: Bool = true,
        confirmEnabled: Bool = true,
        onConfirm: @escaping () -> Void
    ) -> some View {
        alert(title, isPresented: isPresented) {
            Button(confirmLabel, role: isDestructive ? .destructive : nil, action: onConfirm)
                .disabled(!confirmEnabled)
            Button("Cancel", role: .cancel) {}
        } message: {
            if let message { Text(message) }
        }
    }
}

// MARK: - Toast

extension View {
    /// Transient bottom toast — the `SnackbarHost`/`Toast.makeText` equivalent. Bind a
    /// message string; it shows for ~2s then clears itself.
    func toast(message: Binding<String?>) -> some View {
        modifier(ToastModifier(message: message))
    }
}

private struct ToastModifier: ViewModifier {
    @Binding var message: String?

    func body(content: Content) -> some View {
        content.overlay(alignment: .bottom) {
            if let message {
                Text(message)
                    .font(.footnote)
                    .fontWeight(.medium)
                    .foregroundStyle(Color.brandForeground)
                    .padding(.horizontal, 16)
                    .padding(.vertical, 10)
                    .background(Capsule().fill(Color.brandCard))
                    .overlay(Capsule().stroke(Color.brandBorder, lineWidth: 1))
                    .shadow(color: .black.opacity(0.12), radius: 8, y: 2)
                    .padding(.bottom, 24)
                    .transition(.move(edge: .bottom).combined(with: .opacity))
                    .task(id: message) {
                        try? await Task.sleep(nanoseconds: 2_200_000_000)
                        withAnimation { self.message = nil }
                    }
            }
        }
        .animation(.default, value: message)
    }
}

// MARK: - Shared list/row rendering (Screens.kt twins)

/// Loading/error/empty/content switch for a fetched list — the Android `ListState` twin over
/// `LoadState` (nil-loading `Result` on Android). A caller can supply a richer empty (e.g. a
/// blurred first-run preview); else the standard centered EmptyState. `onRetry` is required, so
/// no list can fail without a way to read it again; it must re-run the read behind `state`.
struct ListState<T, Content: View, Empty: View>: View {
    let state: LoadState<T>
    let empty: String
    let failed: String
    let onRetry: () -> Void
    let emptyContent: Empty?
    @ViewBuilder let content: (T) -> Content

    init(
        state: LoadState<T>,
        empty: String,
        failed: String = LIST_READ_ERROR,
        onRetry: @escaping () -> Void,
        @ViewBuilder emptyContent: () -> Empty,
        @ViewBuilder content: @escaping (T) -> Content
    ) {
        self.state = state
        self.empty = empty
        self.failed = failed
        self.onRetry = onRetry
        self.emptyContent = emptyContent()
        self.content = content
    }

    var body: some View {
        switch state {
        case .loading:
            ProgressView()
                .controlSize(.small)
        case .failed:
            PollReadError(message: failed, checking: false, retryLabel: "Try again", onRetry: onRetry)
        case .loaded(let value):
            if let collection = value as? any Collection, collection.isEmpty {
                if let emptyContent {
                    emptyContent
                } else {
                    EmptyState(icon: "tray", title: empty)
                }
            } else {
                content(value)
            }
        }
    }
}

extension ListState where Empty == EmptyView {
    init(state: LoadState<T>, empty: String, failed: String = LIST_READ_ERROR, onRetry: @escaping () -> Void,
         @ViewBuilder content: @escaping (T) -> Content) {
        self.state = state
        self.empty = empty
        self.failed = failed
        self.onRetry = onRetry
        self.emptyContent = nil
        self.content = content
    }
}

/// The delete control at the end of a `RowItem` with no page of its own. The row itself takes no
/// tap, so a stray touch deletes nothing; `description` names the entry for VoiceOver.
/// TWIN: Android Screens.kt `RowDeleteButton`.
struct RowDeleteButton: View {
    let description: String
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Image(systemName: "trash")
                .frame(minWidth: 44, minHeight: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .foregroundStyle(Color.brandMutedFg)
        .accessibilityLabel(description)
    }
}

/// The canonical list row: title + muted subtitle, optional leading/trailing views, tap +
/// long-press actions, a chevron only when the row actually opens something, and a hairline
/// divider below (Android Screens.kt `RowItem` twin).
struct RowItem<Leading: View, Trailing: View>: View {
    let title: String
    let subtitle: String
    var onClick: (() -> Void)? = nil
    var onLongClick: (() -> Void)? = nil
    let leading: Leading?
    let trailing: Trailing?
    private var belowContent: AnyView? = nil

    init(
        title: String,
        subtitle: String,
        onClick: (() -> Void)? = nil,
        onLongClick: (() -> Void)? = nil,
        @ViewBuilder leading: () -> Leading,
        @ViewBuilder trailing: () -> Trailing
    ) {
        self.title = title
        self.subtitle = subtitle
        self.onClick = onClick
        self.onLongClick = onLongClick
        self.leading = leading()
        self.trailing = trailing()
    }

    var body: some View {
        VStack(spacing: 0) {
            rowCore
            belowContent
            Divider().overlay(Color.brandBorder)
        }
    }

    /// Content of this row under its text, above the divider (Android `RowItem` `below`).
    func below<Content: View>(@ViewBuilder _ content: () -> Content) -> Self {
        var row = self
        row.belowContent = AnyView(content())
        return row
    }

    @ViewBuilder private var rowCore: some View {
        let tappable = onClick != nil || onLongClick != nil
        let text = VStack(alignment: .leading, spacing: 2) {
            Text(title).font(.body)
            if !subtitle.isEmpty { MutedText(subtitle) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        let row = HStack(spacing: 12) {
            if let leading { leading }
            if tappable {
                // VoiceOver reaches a tappable row as ONE button that reads its title and subtitle
                // and runs the row's own action (a tap gesture alone answers no activation).
                text
                    .accessibilityElement(children: .combine)
                    .accessibilityAddTraits(.isButton)
                    .accessibilityAction { if let onClick { onClick() } else { onLongClick?() } }
            } else {
                text
            }
            if let trailing {
                // An optional trailing action (e.g. snooze); takes the place of the chevron.
                trailing
            } else if tappable {
                // A chevron signals the row opens something — only when it's actually tappable.
                Image(systemName: "chevron.right")
                    .font(.caption)
                    .foregroundStyle(Color.brandMutedFg.opacity(0.6))
                    .accessibilityHidden(true)
            }
        }
        .padding(.vertical, 10)
        .contentShape(Rectangle())

        if let onLongClick {
            row
                .onTapGesture { onClick?() }
                .onLongPressGesture { onLongClick() }
        } else if let onClick {
            row
                .onTapGesture { onClick() }
        } else {
            row
        }
    }
}

extension RowItem where Leading == EmptyView, Trailing == EmptyView {
    init(title: String, subtitle: String, onClick: (() -> Void)? = nil, onLongClick: (() -> Void)? = nil) {
        self.title = title
        self.subtitle = subtitle
        self.onClick = onClick
        self.onLongClick = onLongClick
        self.leading = nil
        self.trailing = nil
    }
}

extension RowItem where Trailing == EmptyView {
    init(
        title: String,
        subtitle: String,
        onClick: (() -> Void)? = nil,
        onLongClick: (() -> Void)? = nil,
        @ViewBuilder leading: () -> Leading
    ) {
        self.title = title
        self.subtitle = subtitle
        self.onClick = onClick
        self.onLongClick = onLongClick
        self.leading = leading()
        self.trailing = nil
    }
}

extension RowItem where Leading == EmptyView {
    init(
        title: String,
        subtitle: String,
        onClick: (() -> Void)? = nil,
        onLongClick: (() -> Void)? = nil,
        @ViewBuilder trailing: () -> Trailing
    ) {
        self.title = title
        self.subtitle = subtitle
        self.onClick = onClick
        self.onLongClick = onLongClick
        self.leading = nil
        self.trailing = trailing()
    }
}

/// A checkbox-styled Toggle (Compose `Checkbox` parity — used by consent rows like
/// the DisclaimerGate and form opt-ins).
struct CheckboxToggleStyle: ToggleStyle {
    func makeBody(configuration: Configuration) -> some View {
        Button {
            configuration.isOn.toggle()
        } label: {
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: configuration.isOn ? "checkmark.square.fill" : "square")
                    .font(.system(size: 20))
                    .foregroundStyle(configuration.isOn ? Color.brandPrimary : Color.brandMutedFg)
                    .accessibilityHidden(true)
                configuration.label
                    .multilineTextAlignment(.leading)
                    .foregroundStyle(Color.primary)
            }
            // ↔ Android EmailInSettings: the complete row is the consent target.
            .frame(maxWidth: .infinity, minHeight: 48, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
        .accessibilityValue(configuration.isOn ? "Checked" : "Unchecked")
        .accessibilityAddTraits(configuration.isOn ? .isSelected : [])
    }
}
