import SwiftUI

// The look of every signed-out screen: the deep green, paper lettering and cream button the
// homepage opens with. TWIN: Android ui/SignInCover.kt (same colours and sizes).

/// The cover's own colours. They never follow the accent.
enum Cover {
    static let forest = Color(hex: 0x102F2D)
    static let glow = Color(hex: 0x1F4F49)
    static let raised = Color(hex: 0x1C3F3B)
    static let cream = Color(hex: 0xF3EFE7)
    static let paper = Color(hex: 0xF5F1E7)
    static let muted = Color(hex: 0xC6D4CC)
    static let sand = Color(hex: 0xE8D6AE)
    static let mint = Color(hex: 0xA6D9CB)
    static let ink = Color(hex: 0x221F1A)
}

private struct OnCoverKey: EnvironmentKey {
    static let defaultValue = false
}

extension EnvironmentValues {
    /// True inside `signInCover()`, where fields are larger and drawn on the green.
    var onCover: Bool {
        get { self[OnCoverKey.self] }
        set { self[OnCoverKey.self] = newValue }
    }
}

private struct SignInCoverModifier: ViewModifier {
    @Environment(\.highContrast) private var highContrast

    func body(content: Content) -> some View {
        content
            .foregroundStyle(Cover.paper)
            .tint(Cover.mint)
            .environment(\.onCover, true)
            // The brand colours take their dark values here, whatever the phone's own theme is.
            .environment(\.colorScheme, .dark)
            .background {
                GeometryReader { area in
                    ZStack {
                        Cover.forest
                        if !highContrast {
                            RadialGradient(colors: [Cover.glow, Cover.glow.opacity(0)],
                                           center: UnitPoint(x: 0.85, y: 0), startRadius: 0, endRadius: area.size.width)
                        }
                    }
                }
                .ignoresSafeArea()
            }
    }
}

extension View {
    func signInCover() -> some View { modifier(SignInCoverModifier()) }
}

/// The one filled button of a signed-out screen: cream, full width, 56 pt.
struct CoverButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        CoverButtonLabel(configuration: configuration)
    }

    private struct CoverButtonLabel: View {
        let configuration: ButtonStyleConfiguration
        @Environment(\.isEnabled) private var isEnabled

        var body: some View {
            configuration.label
                .font(.headline)
                .foregroundStyle(isEnabled ? Cover.ink : Cover.cream.opacity(0.6))
                .frame(maxWidth: .infinity, minHeight: 56)
                .background(RoundedRectangle(cornerRadius: 12).fill(isEnabled ? Cover.cream : Cover.cream.opacity(0.16)))
                .opacity(configuration.isPressed ? 0.8 : 1)
                .contentShape(Rectangle())
        }
    }
}

/// The outlined second button of the sign-in form.
struct CoverOutlineButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.headline)
            .foregroundStyle(Cover.paper)
            .frame(maxWidth: .infinity, minHeight: 56)
            .overlay(RoundedRectangle(cornerRadius: 12).stroke(Cover.cream.opacity(0.46), lineWidth: 1))
            .opacity(configuration.isPressed ? 0.8 : 1)
            .contentShape(Rectangle())
    }
}

/// A plain link of a signed-out screen, centred, with a full touch target.
struct CoverLink: View {
    let label: String
    let action: () -> Void

    init(_ label: String, action: @escaping () -> Void) {
        self.label = label
        self.action = action
    }

    var body: some View {
        Button(action: action) {
            Text(label).font(.subheadline.weight(.medium)).frame(maxWidth: .infinity, minHeight: 44)
        }
    }
}

/// Explanations on the cover.
struct AuthNote: View {
    let text: String
    @Environment(\.highContrast) private var highContrast

    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text)
            .font(.subheadline)
            .foregroundStyle(highContrast ? Color.white : Cover.muted)
            .fixedSize(horizontal: false, vertical: true)
    }
}

/// The frame of every signed-out screen after the sign-in form: a Back arrow, one title, one line of
/// explanation, then the content. Each holds one filled button. TWIN: Android ui/SignInSteps.kt.
struct AuthStep<Content: View>: View {
    let title: String
    var intro: String?
    var backEnabled: Bool
    let onBack: () -> Void
    @ViewBuilder let content: Content

    init(_ title: String, intro: String? = nil, backEnabled: Bool = true, onBack: @escaping () -> Void,
         @ViewBuilder content: () -> Content) {
        self.title = title
        self.intro = intro
        self.backEnabled = backEnabled
        self.onBack = onBack
        self.content = content()
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Button(action: onBack) {
                    Image(systemName: "chevron.backward")
                        .font(.title3.weight(.semibold))
                        .foregroundStyle(Cover.paper)
                        .frame(width: 44, height: 44, alignment: .leading)
                        .contentShape(Rectangle())
                }
                .accessibilityLabel("Back")
                .disabled(!backEnabled)
                VStack(alignment: .leading, spacing: 8) {
                    Text(title)
                        .font(.system(.largeTitle, design: .serif))
                        .accessibilityAddTraits(.isHeader)
                    if let intro { AuthNote(intro) }
                }
                content
            }
            .frame(maxWidth: 420, alignment: .leading)
            .padding(.horizontal, 24)
            .padding(.top, 8)
            .padding(.bottom, 24)
            .frame(maxWidth: .infinity)
        }
        .scrollDismissesKeyboard(.interactively)
        .accessibilityAction(.escape) { if backEnabled { onBack() } }
    }
}
