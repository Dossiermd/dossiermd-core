import SwiftUI

// Port of android ui/Triggers.kt — keep in lockstep (see ios/PORTING.md).
//
// TWIN: web/src/lib/triggers.ts
//
// Presentation helpers for the trigger / pattern-finder panel. The engine (odds ratios, FDR,
// tiers) is authoritative server-side — this file holds only presentation (tier tone/label/copy).
// Keep in lockstep with the web twin.

/// Tier → plain-language label. Neutral/informational, never alarmist.
let TIER_LABEL: [String: String] = [
    "strong": "Strong pattern",
    "possible": "Possible pattern",
    "none": "No pattern",
    "insufficient": "Not enough data",
]

/// Tone colour for a tier chip — amber (strong) / sky (possible) / muted grey (else).
/// Mirrors the web `tierBadgeClass`; used as the chip tint with a translucent fill.
func tierColor(_ tier: String) -> Color {
    switch tier {
    case "strong": return composeColor(0xFFD97706) // amber-600
    case "possible": return composeColor(0xFF0284C7) // sky-600
    default: return composeColor(0xFF6B7280) // slate-500 (muted)
    }
}

/// "associated with" phrasing for a finding — never "causes".
func associationPhrase(_ f: TriggerFindingOut) -> String {
    guard let or = f.odds_ratio else { return "Not enough data yet" }
    let dir = or >= 1 ? "more" : "less"
    let times = or >= 1 ? or : 1 / or
    return "Attacks were \(String(format: "%.1f", times))× \(dir) likely after \(f.label.lowercased())"
}

/// Names the metrics left out of an analysis for having too many readings; nil for none.
/// TWIN: web lib/triggers.ts ↔ Android ui/Triggers.kt `tooManyReadings`.
func tooManyReadings(_ metrics: [String]) -> String? {
    let names = metrics.map(seriesLabel)
    guard let last = names.last else { return nil }
    let list = names.count == 1 ? last : "\(names.dropLast().joined(separator: ", ")) and \(last)"
    return "\(list) had too many readings to include in this analysis."
}

/// Findings worth showing prominently (a real or suggestive association).
func isNotable(_ tier: String) -> Bool { tier == "strong" || tier == "possible" }

/// Compose `Color(0xAARRGGBB)` literal parity.
private func composeColor(_ argb: UInt32) -> Color {
    Color(
        .sRGB,
        red: Double((argb >> 16) & 0xFF) / 255.0,
        green: Double((argb >> 8) & 0xFF) / 255.0,
        blue: Double(argb & 0xFF) / 255.0,
        opacity: Double((argb >> 24) & 0xFF) / 255.0
    )
}
