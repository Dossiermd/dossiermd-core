import SwiftUI
import UIKit

// Port of android ui/theme/Theme.kt — brand tokens mirroring the web app's CSS variables
// (web/src/index.css), so the clients look like one product. The HSL values are copied
// VERBATIM from the Kotlin/web source; `Color(hsl:)` lets us keep them un-converted.
//
// Unlike Compose (which rebuilds a ColorScheme per theme state), iOS colors are ADAPTIVE:
// every `Color.brand*` token wraps a UIColor dynamic provider that resolves light/dark from
// the trait collection — and reads the app-level accent + high-contrast override from
// `ThemeSettings` (written by the root `DossierMDTheme` modifier) — so views just use
// `Color.brandPrimary` and auto-resolve.

// MARK: - HSL / hex helpers

/// HSL → RGB (all inputs defensively normalised: hue wraps into [0,360), s/l clamp to [0,1]
/// so a bad seed can never produce an out-of-range component).
private func hslToRGB(_ h: Double, _ s: Double, _ l: Double) -> (r: Double, g: Double, b: Double) {
    let hue = ((h.truncatingRemainder(dividingBy: 360)) + 360).truncatingRemainder(dividingBy: 360)
    let sat = min(max(s, 0), 1)
    let lig = min(max(l, 0), 1)
    let c = (1 - abs(2 * lig - 1)) * sat
    let hp = hue / 60
    let x = c * (1 - abs(hp.truncatingRemainder(dividingBy: 2) - 1))
    let (r1, g1, b1): (Double, Double, Double)
    switch hp {
    case ..<1: (r1, g1, b1) = (c, x, 0)
    case ..<2: (r1, g1, b1) = (x, c, 0)
    case ..<3: (r1, g1, b1) = (0, c, x)
    case ..<4: (r1, g1, b1) = (0, x, c)
    case ..<5: (r1, g1, b1) = (x, 0, c)
    default: (r1, g1, b1) = (c, 0, x)
    }
    let m = lig - c / 2
    return (r1 + m, g1 + m, b1 + m)
}

extension Color {
    /// `Color(hsl: 174, 0.74, 0.25)` — copies the Kotlin `Color.hsl(...)` / web CSS values verbatim.
    init(hsl hue: Double, _ saturation: Double, _ lightness: Double) {
        let (r, g, b) = hslToRGB(hue, saturation, lightness)
        self.init(red: r, green: g, blue: b)
    }

    /// ARGB hex literal, mirroring Kotlin `Color(0xFF2A2A2A)` / `Color(0x3322C55E)`.
    /// Values ≤ 0xFFFFFF are treated as opaque RGB.
    init(hex: UInt32) {
        let a = hex > 0xFFFFFF ? Double((hex >> 24) & 0xFF) / 255.0 : 1.0
        let r = Double((hex >> 16) & 0xFF) / 255.0
        let g = Double((hex >> 8) & 0xFF) / 255.0
        let b = Double(hex & 0xFF) / 255.0
        self.init(.sRGB, red: r, green: g, blue: b, opacity: a)
    }
}

// MARK: - Brand tokens (raw palette, values verbatim from Theme.kt / web index.css)

enum Brand {
    // Light — "Dossier" warm-paper palette (mirrors web index.css :root, redesign). The page
    // is a soft warm cream, cards a near-white paper, ink a warm near-black, primary a deep
    // teal.
    static let primary = Color(hsl: 174, 0.74, 0.25)
    static let primaryFg = Color(hsl: 0, 0, 1)
    static let background = Color(hsl: 40, 0.33, 0.93)
    static let foreground = Color(hsl: 38, 0.13, 0.12)
    static let card = Color(hsl: 40, 0.60, 0.98)
    /// surface-2 — chips, segmented controls, headers read as a distinct surface (web --muted).
    static let muted = Color(hsl: 40, 0.32, 0.89)
    static let mutedFg = Color(hsl: 42, 0.08, 0.38)
    static let accent = Color(hsl: 165, 0.25, 0.91)
    static let accentFg = Color(hsl: 174, 0.74, 0.25)
    static let destructive = Color(hsl: 7, 0.50, 0.43)
    static let success = Color(hsl: 104, 0.27, 0.34)
    static let border = Color(hsl: 40, 0.26, 0.87)

    // Dark (web .dark)
    static let dPrimary = Color(hsl: 169, 0.53, 0.53)
    static let dPrimaryFg = Color(hsl: 171, 0.66, 0.08)
    static let dBackground = Color(hsl: 30, 0.21, 0.07)
    static let dForeground = Color(hsl: 40, 0.41, 0.93)
    static let dCard = Color(hsl: 33, 0.15, 0.12)
    static let dMuted = Color(hsl: 27, 0.14, 0.16)
    static let dMutedFg = Color(hsl: 35, 0.13, 0.64)
    static let dAccent = Color(hsl: 170, 0.41, 0.15)
    static let dAccentFg = Color(hsl: 169, 0.53, 0.53)
    static let dDestructive = Color(hsl: 8, 0.70, 0.67)
    static let dDestructiveFg = Color(hsl: 30, 0.21, 0.07)
    static let dSuccess = Color(hsl: 96, 0.31, 0.66)
    static let dBorder = Color(hsl: 30, 0.12, 0.19)

    // Editorial accent set (web --ink-3/--sage/--clay/--ochre/--plum/--steel + tints), used
    // for category/status dots, badges, charts and tinted icon tiles. See Tone / toneColor().
    static let ink3 = Color(hsl: 39, 0.09, 0.38)
    static let sage = Color(hsl: 104, 0.30, 0.34); static let sageTint = Color(hsl: 92, 0.35, 0.90)
    static let clay = Color(hsl: 16, 0.45, 0.42); static let clayTint = Color(hsl: 23, 0.51, 0.91)
    static let ochre = Color(hsl: 38, 0.52, 0.33); static let ochreTint = Color(hsl: 42, 0.60, 0.88)
    static let plum = Color(hsl: 306, 0.14, 0.42); static let plumTint = Color(hsl: 305, 0.24, 0.91)
    static let steel = Color(hsl: 210, 0.26, 0.41); static let steelTint = Color(hsl: 208, 0.32, 0.91)
    static let dInk3 = Color(hsl: 36, 0.10, 0.55)
    static let dSage = Color(hsl: 96, 0.31, 0.66); static let dSageTint = Color(hsl: 103, 0.27, 0.13)
    static let dClay = Color(hsl: 18, 0.61, 0.66); static let dClayTint = Color(hsl: 20, 0.38, 0.14)
    static let dOchre = Color(hsl: 41, 0.64, 0.64); static let dOchreTint = Color(hsl: 42, 0.42, 0.13)
    static let dPlum = Color(hsl: 309, 0.25, 0.67); static let dPlumTint = Color(hsl: 311, 0.15, 0.14)
    static let dSteel = Color(hsl: 209, 0.34, 0.66); static let dSteelTint = Color(hsl: 207, 0.32, 0.13)

    // Calendar cells belonging to an adjacent month — a clearly recessed warm shade so
    // leading/trailing (next-month) days read as "not this month" (web --calendar-outside).
    static let calendarOutside = Color(hsl: 40, 0.24, 0.84)
    static let dCalendarOutside = Color(hsl: 30, 0.12, 0.05)
}

// MARK: - Theme state (written by DossierMDTheme, read by the dynamic color providers)

/// Process-level snapshot of the user's accent + high-contrast settings. Written ONLY by the
/// root `DossierMDTheme` modifier (main thread, before any draw); read by the UIColor dynamic
/// providers so `Color.brandPrimary` etc. resolve the live accent without plumbing.
enum ThemeSettings {
    static var currentAccent: Accent = .TEAL
    static var currentHighContrast = false
}

/// True when the app-level high-contrast override OR the system "Increase Contrast"
/// accessibility setting applies for the given traits.
private func highContrastActive(_ traits: UITraitCollection) -> Bool {
    ThemeSettings.currentHighContrast || traits.accessibilityContrast == .high
}

/// An adaptive Color: light/dark resolved from the trait collection, with optional
/// high-contrast overrides (mirrors the Compose scheme.copy(...) HC block).
private func dynamicBrand(
    light: Color,
    dark: Color,
    lightHC: Color? = nil,
    darkHC: Color? = nil
) -> Color {
    Color(uiColor: UIColor { traits in
        let isDark = traits.userInterfaceStyle == .dark
        if highContrastActive(traits), let hc = isDark ? darkHC : lightHC {
            return UIColor(hc)
        }
        return UIColor(isDark ? dark : light)
    })
}

// MARK: - Adaptive brand roles (the `MaterialTheme.colorScheme` equivalents)

extension Color {
    /// Accent-aware primary (Compose `colorScheme.primary`). Follows the selected `Accent`.
    static let brandPrimary = Color(uiColor: UIColor { traits in
        let a = accentColors(ThemeSettings.currentAccent)
        if highContrastActive(traits) {
            return UIColor(traits.userInterfaceStyle == .dark ? a.dAccentFg : a.accentFg)
        }
        return UIColor(traits.userInterfaceStyle == .dark ? a.dPrimary : a.primary)
    })
    /// Accent-aware text/icon on primary (Compose `onPrimary`).
    static let brandPrimaryFg = Color(uiColor: UIColor { traits in
        let a = accentColors(ThemeSettings.currentAccent)
        return UIColor(traits.userInterfaceStyle == .dark ? a.dPrimaryFg : Brand.primaryFg)
    })
    /// Page background (Compose `background`).
    static let brandBackground = dynamicBrand(light: Brand.background, dark: Brand.dBackground)
    /// Ink (Compose `onSurface`/`onBackground`) — pure black/white under high contrast.
    static let brandForeground = dynamicBrand(
        light: Brand.foreground, dark: Brand.dForeground,
        lightHC: .black, darkHC: .white
    )
    /// Card/paper surface (Compose `surface`).
    static let brandCard = dynamicBrand(light: Brand.card, dark: Brand.dCard)
    /// Recessed surface for chips/headers (Compose `surfaceVariant`).
    static let brandMuted = dynamicBrand(light: Brand.muted, dark: Brand.dMuted)
    /// Secondary text (Compose `onSurfaceVariant`) — less-washed under high contrast.
    static let brandMutedFg = dynamicBrand(
        light: Brand.mutedFg, dark: Brand.dMutedFg,
        lightHC: Color(hsl: 0, 0, 0.20), darkHC: Color(hsl: 0, 0, 0.85)
    )
    /// Accent-aware soft accent surface (Compose `secondaryContainer`).
    static let brandAccent = Color(uiColor: UIColor { traits in
        let a = accentColors(ThemeSettings.currentAccent)
        return UIColor(traits.userInterfaceStyle == .dark ? a.dAccent : a.accent)
    })
    /// Accent-aware text on the soft accent surface (Compose `onSecondaryContainer`).
    static let brandAccentFg = Color(uiColor: UIColor { traits in
        let a = accentColors(ThemeSettings.currentAccent)
        return UIColor(traits.userInterfaceStyle == .dark ? a.dAccentFg : a.accentFg)
    })
    /// Errors/destructive actions (Compose `error`).
    static let brandDestructive = dynamicBrand(light: Brand.destructive, dark: Brand.dDestructive)
    /// Text/icon on destructive (Compose `onError`).
    static let brandDestructiveFg = dynamicBrand(light: .white, dark: Brand.dDestructiveFg)
    /// Success (not a Material role on Android either — see `successColor`).
    static let brandSuccess = dynamicBrand(light: Brand.success, dark: Brand.dSuccess)
    /// Hairline borders (Compose `outline`/`outlineVariant`) — darker/lighter under high contrast.
    static let brandBorder = dynamicBrand(
        light: Brand.border, dark: Brand.dBorder,
        lightHC: Color(hsl: 0, 0, 0.35), darkHC: Color(hsl: 0, 0, 0.70)
    )
}

/// `success` isn't a Material role; expose it for status chips/charts (Theme.kt twin).
let successColor: Color = .brandSuccess

/// Recessed shade for adjacent-month calendar cells (web --calendar-outside).
let calendarOutsideColor: Color = dynamicBrand(light: Brand.calendarOutside, dark: Brand.dCalendarOutside)

// MARK: - Filled buttons

/// The app's one filled button. `.borderedProminent` always draws a white label, which can't be
/// read on the light accents of the dark theme; this gives it the accent's paired ink. A disabled
/// or destructive button keeps the system's own colours.
struct BrandProminentButtonStyle: PrimitiveButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        Button(role: configuration.role, action: { configuration.trigger() }) {
            BrandProminentLabel(label: configuration.label, destructive: configuration.role == .destructive)
        }
        .buttonStyle(.borderedProminent)
    }
}

private struct BrandProminentLabel<Label: View>: View {
    let label: Label
    let destructive: Bool
    @Environment(\.isEnabled) private var isEnabled

    var body: some View {
        label.foregroundStyle(isEnabled && !destructive ? AnyShapeStyle(Color.brandPrimaryFg) : AnyShapeStyle(.foreground))
    }
}

extension PrimitiveButtonStyle where Self == BrandProminentButtonStyle {
    static var brandProminent: BrandProminentButtonStyle { BrandProminentButtonStyle() }
}

// MARK: - Tones

/// Editorial accent tones (web `Tone`) for category/status dots, badges, charts and tinted
/// icon tiles. `toneColor` is the solid accent, `toneTint` the soft surface behind it; both
/// resolve light/dark. Mirrors `web/src/components/ui/section.tsx` + Android Theme.kt.
enum Tone {
    case TEAL, SAGE, CLAY, OCHRE, PLUM, STEEL, MUTED
}

private let toneColorTable: [Tone: Color] = [
    .TEAL: dynamicBrand(light: Brand.primary, dark: Brand.dPrimary),
    .SAGE: dynamicBrand(light: Brand.sage, dark: Brand.dSage),
    .CLAY: dynamicBrand(light: Brand.clay, dark: Brand.dClay),
    .OCHRE: dynamicBrand(light: Brand.ochre, dark: Brand.dOchre),
    .PLUM: dynamicBrand(light: Brand.plum, dark: Brand.dPlum),
    .STEEL: dynamicBrand(light: Brand.steel, dark: Brand.dSteel),
    .MUTED: dynamicBrand(light: Brand.mutedFg, dark: Brand.dMutedFg),
]

private let toneTintTable: [Tone: Color] = [
    .TEAL: dynamicBrand(light: Brand.accent, dark: Brand.dAccent),
    .SAGE: dynamicBrand(light: Brand.sageTint, dark: Brand.dSageTint),
    .CLAY: dynamicBrand(light: Brand.clayTint, dark: Brand.dClayTint),
    .OCHRE: dynamicBrand(light: Brand.ochreTint, dark: Brand.dOchreTint),
    .PLUM: dynamicBrand(light: Brand.plumTint, dark: Brand.dPlumTint),
    .STEEL: dynamicBrand(light: Brand.steelTint, dark: Brand.dSteelTint),
    .MUTED: dynamicBrand(light: Brand.muted, dark: Brand.dMuted),
]

func toneColor(_ tone: Tone) -> Color { toneColorTable[tone] ?? .brandPrimary }

func toneTint(_ tone: Tone) -> Color { toneTintTable[tone] ?? .brandMuted }

// MARK: - Accents

/// Selectable accent palettes — TEAL is the default (matches Brand). Hues mirror the
/// web `[data-accent]` overrides in index.css so the clients stay in lockstep.
enum Accent: String, CaseIterable {
    case TEAL, GREEN, BLUE, VIOLET, ROSE, ORANGE
}

struct AccentColors {
    let primary: Color
    let dPrimary: Color
    let accent: Color
    let accentFg: Color
    let dAccent: Color
    let dAccentFg: Color
    /// Violet and rose are too light in dark theme for the teal-tinted default.
    var dPrimaryFg: Color = Brand.dPrimaryFg
}

func accentColors(_ a: Accent) -> AccentColors {
    switch a {
    case .TEAL: return AccentColors(
        primary: Color(hsl: 174, 0.74, 0.25), dPrimary: Color(hsl: 169, 0.53, 0.53),
        accent: Color(hsl: 165, 0.25, 0.91), accentFg: Color(hsl: 174, 0.74, 0.25),
        dAccent: Color(hsl: 170, 0.41, 0.15), dAccentFg: Color(hsl: 169, 0.53, 0.53)
    )
    case .GREEN: return AccentColors(
        primary: Color(hsl: 142, 0.64, 0.27), dPrimary: Color(hsl: 142, 0.52, 0.49),
        accent: Color(hsl: 142, 0.50, 0.94), accentFg: Color(hsl: 142, 0.64, 0.22),
        dAccent: Color(hsl: 142, 0.34, 0.20), dAccentFg: Color(hsl: 142, 0.56, 0.70)
    )
    case .BLUE: return AccentColors(
        primary: Color(hsl: 217, 0.78, 0.45), dPrimary: Color(hsl: 213, 0.80, 0.66),
        accent: Color(hsl: 217, 0.60, 0.95), accentFg: Color(hsl: 217, 0.78, 0.32),
        dAccent: Color(hsl: 217, 0.40, 0.22), dAccentFg: Color(hsl: 213, 0.80, 0.76)
    )
    case .VIOLET: return AccentColors(
        primary: Color(hsl: 263, 0.62, 0.52), dPrimary: Color(hsl: 263, 0.70, 0.74),
        accent: Color(hsl: 263, 0.56, 0.95), accentFg: Color(hsl: 263, 0.62, 0.36),
        dAccent: Color(hsl: 263, 0.36, 0.24), dAccentFg: Color(hsl: 263, 0.70, 0.80),
        dPrimaryFg: Color(hsl: 263, 0.32, 0.10)
    )
    case .ROSE: return AccentColors(
        primary: Color(hsl: 346, 0.70, 0.43), dPrimary: Color(hsl: 346, 0.74, 0.71),
        accent: Color(hsl: 346, 0.70, 0.95), accentFg: Color(hsl: 346, 0.70, 0.34),
        dAccent: Color(hsl: 346, 0.40, 0.24), dAccentFg: Color(hsl: 346, 0.74, 0.78),
        dPrimaryFg: Color(hsl: 346, 0.32, 0.10)
    )
    case .ORANGE: return AccentColors(
        primary: Color(hsl: 24, 0.80, 0.35), dPrimary: Color(hsl: 28, 0.84, 0.58),
        accent: Color(hsl: 28, 0.80, 0.94), accentFg: Color(hsl: 24, 0.80, 0.32),
        dAccent: Color(hsl: 26, 0.44, 0.22), dAccentFg: Color(hsl: 30, 0.84, 0.74)
    )
    }
}

/// A representative swatch (light primary) for the accent picker UI.
func accentSwatch(_ a: Accent) -> Color { accentColors(a).primary }

// MARK: - Theme mode + root modifier

/// User appearance preference (mirrors the web app's light/dark/system toggle).
enum ThemeMode: String, CaseIterable {
    case SYSTEM, LIGHT, DARK

    /// nil = follow the system (SwiftUI `preferredColorScheme` semantics).
    var colorScheme: ColorScheme? {
        switch self {
        case .SYSTEM: return nil
        case .LIGHT: return .light
        case .DARK: return .dark
        }
    }
}

// Environment keys so any view (or helper reading the environment) can resolve the applied
// accent / high-contrast without reaching for globals.
private struct AccentKey: EnvironmentKey {
    static let defaultValue: Accent = .TEAL
}

private struct HighContrastKey: EnvironmentKey {
    static let defaultValue = false
}

extension EnvironmentValues {
    var accent: Accent {
        get { self[AccentKey.self] }
        set { self[AccentKey.self] = newValue }
    }

    var highContrast: Bool {
        get { self[HighContrastKey.self] }
        set { self[HighContrastKey.self] = newValue }
    }
}

/// Root theme modifier — the `DossierMDTheme { … }` equivalent. Applies the light/dark
/// override, the accent, and the high-contrast override; publishes accent/high-contrast
/// through the environment AND the `ThemeSettings` snapshot the dynamic colors read.
struct DossierMDTheme: ViewModifier {
    var mode: ThemeMode = .SYSTEM
    var accent: Accent = .TEAL
    var highContrast: Bool = false

    func body(content: Content) -> some View {
        // Snapshot for the UIColor dynamic providers (resolved lazily at draw time, i.e.
        // after this body ran on the main thread).
        ThemeSettings.currentAccent = accent
        ThemeSettings.currentHighContrast = highContrast
        return content
            .preferredColorScheme(mode.colorScheme)
            .tint(.brandPrimary)
            .environment(\.accent, accent)
            .environment(\.highContrast, highContrast)
    }
}

extension View {
    /// `content.dossierMDTheme(mode: vm.themeMode, accent: vm.accent, highContrast: vm.highContrast)`
    func dossierMDTheme(
        mode: ThemeMode = .SYSTEM,
        accent: Accent = .TEAL,
        highContrast: Bool = false
    ) -> some View {
        modifier(DossierMDTheme(mode: mode, accent: accent, highContrast: highContrast))
    }
}

// MARK: - Typography

extension Font {
    /// Editorial serif display face for big titles (mirrors Compose `BrandTypography`
    /// display/headline styles + the web Newsreader). Body/labels stay sans.
    static func brandDisplay(_ size: CGFloat, weight: Font.Weight = .semibold) -> Font {
        .system(size: size, weight: weight, design: .serif)
    }
}

extension View {
    /// Apply the serif display face at a fixed size — for headline/display text only
    /// (body text keeps Dynamic-Type text styles).
    func brandDisplay(_ size: CGFloat, weight: Font.Weight = .semibold) -> some View {
        font(.brandDisplay(size, weight: weight))
    }
}
