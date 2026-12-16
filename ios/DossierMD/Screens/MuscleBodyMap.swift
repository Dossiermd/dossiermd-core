import SwiftUI

// Body heat map: two solid schematic figures (front + back — muted body base with
// the muscle zones drawn on top, per the design's body-map) whose zones fill from this
// week's hard sets vs the volume landmarks (muscleSetStatus) — plain
// silhouette when untrained, 25% teal below MEV, teal scaled 60–100% through the MEV→MRV
// band, ochre over MRV. The REGION SET + colour rules are the cross-client twin (web
// `components/MuscleBodyMap.tsx` ↔ Android `ui/MuscleBodyMap.kt`); the silhouette shapes
// themselves need not be byte-identical. Tap a region for its "name — N sets this week
// (status)" line; the Canvas carries a full text alternative via accessibilityLabel.

// Region → the catalog muscle names it aggregates. The FIRST name is the region's primary
// landmark key (its MEV→MRV band drives the colour). Twin: keep this map identical across
// clients (web MuscleBodyMap.tsx REGION_MUSCLES / Android REGION_MUSCLES).
private let REGION_MUSCLES: [(String, [String])] = [
    ("chest", ["chest"]),
    ("back", ["back", "lats", "traps"]),
    ("shoulders", ["shoulders"]),
    ("biceps", ["biceps"]),
    ("triceps", ["triceps"]),
    ("forearms", ["forearms"]),
    ("quads", ["quadriceps", "quads"]),
    ("hamstrings", ["hamstrings"]),
    ("glutes", ["glutes"]),
    ("calves", ["calves"]),
    ("core", ["core", "abs"]),
]

private let REGION_LABELS: [String: String] = [
    "chest": "Chest",
    "back": "Back",
    "shoulders": "Shoulders",
    "biceps": "Biceps",
    "triceps": "Triceps",
    "forearms": "Forearms",
    "quads": "Quads",
    "hamstrings": "Hamstrings",
    "glutes": "Glutes",
    "calves": "Calves",
    "core": "Core",
]

private let STATUS_WORD: [String: String] = [
    "low": "below MEV",
    "optimal": "optimal",
    "high": "over MRV",
    "unknown": "",
]

private enum BodyShape {
    case rect(x: CGFloat, y: CGFloat, w: CGFloat, h: CGFloat, r: CGFloat)
    case circle(cx: CGFloat, cy: CGFloat, r: CGFloat)
    case ellipse(cx: CGFloat, cy: CGFloat, rx: CGFloat, ry: CGFloat)

    func contains(_ x: CGFloat, _ y: CGFloat) -> Bool {
        switch self {
        case .rect(let rx, let ry, let w, let h, _):
            return x >= rx && x <= rx + w && y >= ry && y <= ry + h
        case .circle(let cx, let cy, let r):
            let dx = x - cx
            let dy = y - cy
            return dx * dx + dy * dy <= r * r
        case .ellipse(let cx, let cy, let rx, let ry):
            let dx = (x - cx) / rx
            let dy = (y - cy) / ry
            return dx * dx + dy * dy <= 1
        }
    }
}

// The design's schematic figure: a SOLID muted body silhouette (head/neck/torso/arms/legs)
// with the muscle zones drawn on top. One 120×210 figure each for front and back, drawn side
// by side (back figure offset by FIGURE_DX). Same single-figure coordinates as the web/
// Android twins — illustrative only.
private let BODY_BASE: [BodyShape] = [
    .circle(cx: 60, cy: 20, r: 13), // head
    .rect(x: 52, y: 32, w: 16, h: 8, r: 3), // neck
    .rect(x: 40, y: 40, w: 40, h: 66, r: 14), // torso
    .rect(x: 22, y: 44, w: 15, h: 60, r: 7), // arm L
    .rect(x: 83, y: 44, w: 15, h: 60, r: 7), // arm R
    .rect(x: 44, y: 104, w: 15, h: 82, r: 7), // leg L
    .rect(x: 61, y: 104, w: 15, h: 82, r: 7), // leg R
]

// Muscle zones per figure — every region has exactly one home (front OR back): front =
// shoulders/chest/core/biceps/forearms/quads; back = back/triceps/glutes/hamstrings/calves.
private let FRONT_SHAPES: [(String, [BodyShape])] = [
    ("shoulders", [.ellipse(cx: 30, cy: 45, rx: 7, ry: 6), .ellipse(cx: 90, cy: 45, rx: 7, ry: 6)]),
    ("chest", [.ellipse(cx: 51, cy: 56, rx: 9, ry: 8), .ellipse(cx: 69, cy: 56, rx: 9, ry: 8)]),
    ("core", [.rect(x: 50, y: 70, w: 20, h: 26, r: 6)]),
    ("biceps", [.rect(x: 24, y: 56, w: 11, h: 20, r: 5), .rect(x: 85, y: 56, w: 11, h: 20, r: 5)]),
    ("forearms", [.rect(x: 24, y: 80, w: 11, h: 18, r: 5), .rect(x: 85, y: 80, w: 11, h: 18, r: 5)]),
    ("quads", [.rect(x: 46, y: 112, w: 11, h: 34, r: 5), .rect(x: 63, y: 112, w: 11, h: 34, r: 5)]),
]

private let BACK_SHAPES: [(String, [BodyShape])] = [
    ("back", [.rect(x: 45, y: 48, w: 30, h: 30, r: 8)]),
    ("triceps", [.rect(x: 25, y: 58, w: 11, h: 18, r: 5), .rect(x: 84, y: 58, w: 11, h: 18, r: 5)]),
    ("glutes", [.rect(x: 48, y: 82, w: 24, h: 18, r: 6)]),
    ("hamstrings", [.rect(x: 46, y: 112, w: 11, h: 30, r: 5), .rect(x: 63, y: 112, w: 11, h: 30, r: 5)]),
    ("calves", [.rect(x: 46, y: 156, w: 11, h: 24, r: 5), .rect(x: 63, y: 156, w: 11, h: 24, r: 5)]),
]

private let FIGURE_DX: CGFloat = 134 // back-figure x offset (120 + 14 gap)
private let VIEW_W: CGFloat = 254
private let VIEW_H: CGFloat = 210

/// Colour rule (the twin contract): no sets → plain silhouette (no zone); below MEV → 25%
/// teal; MEV..MRV → 60–100% teal scaled by position in the band; over MRV → ochre;
/// trained-but-no-landmark → 45% teal.
private func regionFill(_ primaryMuscle: String, _ sets: Double, _ teal: Color, _ ochre: Color) -> Color? {
    if sets <= 0 { return nil }
    switch muscleSetStatus(primaryMuscle, sets) {
    case "high":
        return ochre
    case "low":
        return teal.opacity(0.25)
    case "optimal":
        let lm = MUSCLE_LANDMARKS[primaryMuscle.lowercased()]
        let span = Double(lm.map { max(1, $0.1 - $0.0) } ?? 1)
        let pos = lm.map { min(1.0, max(0.0, (sets - Double($0.0)) / span)) } ?? 0.5
        return teal.opacity(0.6 + 0.4 * pos)
    default:
        return teal.opacity(0.45)
    }
}

private struct RegionState {
    let key: String
    let label: String
    let sets: Double
    let word: String
    let fill: Color?
}

private func fmtSets(_ v: Double) -> String {
    v == Double(Int64(v)) ? String(Int64(v)) : String(v)
}

private func regionDetail(_ r: RegionState) -> String {
    "\(r.label) — \(fmtSets(r.sets)) set\(r.sets == 1.0 ? "" : "s") this week (\(r.word.isEmpty ? "no landmark" : r.word))"
}

// Draws a shape at the figure offset. `fill` paints the body/zone; a non-nil `stroke`
// outlines it (used only for the selected zone).
private func drawShape(_ ctx: inout GraphicsContext, _ shape: BodyShape, fill: Color?, scale: CGFloat, dx: CGFloat, stroke: Color? = nil) {
    let path: Path
    switch shape {
    case .rect(let x, let y, let w, let h, let r):
        path = Path(
            roundedRect: CGRect(x: (x + dx) * scale, y: y * scale, width: w * scale, height: h * scale),
            cornerRadius: r * scale
        )
    case .circle(let cx, let cy, let r):
        path = Path(ellipseIn: CGRect(x: (cx - r + dx) * scale, y: (cy - r) * scale, width: 2 * r * scale, height: 2 * r * scale))
    case .ellipse(let cx, let cy, let rx, let ry):
        path = Path(ellipseIn: CGRect(x: (cx - rx + dx) * scale, y: (cy - ry) * scale, width: 2 * rx * scale, height: 2 * ry * scale))
    }
    if let fill { ctx.fill(path, with: .color(fill)) }
    if let stroke { ctx.stroke(path, with: .color(stroke), lineWidth: 1.5 * scale) }
}

/// Front + back body silhouettes coloured by weekly hard sets per muscle region. `sets` is
/// the output of `setsByMuscle` over the current week's sessions (muscle name → weekly hard
/// sets). Tap a region for its detail line; the Canvas carries a full text alternative.
struct MuscleBodyMap: View {
    let sets: [(String, Double)]

    @State private var selected: String? = nil

    var body: some View {
        let teal = Color.brandPrimary
        let ochre = toneColor(Tone.OCHRE)
        let baseColor = Color.brandMuted
        let selectedStroke = Color.brandForeground.opacity(0.6)

        var byMuscle: [String: Double] = [:]
        for (m, v) in sets { byMuscle[m.lowercased(), default: 0.0] += v }
        let regions: [RegionState] = REGION_MUSCLES.map { key, muscles in
            let total = (muscles.reduce(0.0) { $0 + (byMuscle[$1] ?? 0.0) } * 10).rounded() / 10.0
            return RegionState(
                key: key,
                label: REGION_LABELS[key] ?? key,
                sets: total,
                word: total > 0 ? (STATUS_WORD[muscleSetStatus(muscles[0], total)] ?? "") : "no sets",
                fill: regionFill(muscles[0], total, teal, ochre)
            )
        }
        let trained = regions.filter { $0.sets > 0 }
        let untrained = regions.filter { $0.sets <= 0 }
        let summary: String = {
            var out = "Weekly training by muscle."
            for r in trained { out += " \(r.label): \(fmtSets(r.sets)) sets (\(r.word.isEmpty ? "no landmark" : r.word))." }
            if !untrained.isEmpty { out += " No sets: \(untrained.map { $0.label }.joined(separator: ", "))." }
            return out
        }()
        func regionOf(_ key: String) -> RegionState { regions.first { $0.key == key }! }

        return VStack(spacing: 4) {
            GeometryReader { geo in
                Canvas { ctx, size in
                    let scale = size.width / VIEW_W
                    // Solid muted body base for each figure, zones painted on top (design-style).
                    for dx in [CGFloat(0), FIGURE_DX] {
                        for shape in BODY_BASE { drawShape(&ctx, shape, fill: baseColor, scale: scale, dx: dx) }
                    }
                    for (key, shapes) in FRONT_SHAPES {
                        let fill = regionOf(key).fill
                        for shape in shapes {
                            drawShape(&ctx, shape, fill: fill, scale: scale, dx: 0, stroke: selected == key ? selectedStroke : nil)
                        }
                    }
                    for (key, shapes) in BACK_SHAPES {
                        let fill = regionOf(key).fill
                        for shape in shapes {
                            drawShape(&ctx, shape, fill: fill, scale: scale, dx: FIGURE_DX, stroke: selected == key ? selectedStroke : nil)
                        }
                    }
                }
                .onTapGesture { pos in
                    let scale = geo.size.width / VIEW_W
                    guard scale > 0 else { return }
                    let x = pos.x / scale
                    let y = pos.y / scale
                    // Front figure at dx=0, back figure at dx=FIGURE_DX — translate the tap
                    // into single-figure coordinates per side.
                    let hit = FRONT_SHAPES.first { _, shapes in
                        shapes.contains { $0.contains(x, y) }
                    }?.0 ?? BACK_SHAPES.first { _, shapes in
                        shapes.contains { $0.contains(x - FIGURE_DX, y) }
                    }?.0
                    if let hit { selected = selected == hit ? nil : hit }
                }
            }
            .aspectRatio(VIEW_W / VIEW_H, contentMode: .fit)
            .frame(maxWidth: .infinity)
            .accessibilityLabel(summary)
            HStack {
                MutedText("Front").frame(maxWidth: .infinity)
                MutedText("Back").frame(maxWidth: .infinity)
            }
            Text(
                selected.flatMap { key in regions.first { $0.key == key }.map(regionDetail) }
                    ?? "Tap a muscle for its weekly sets"
            )
            .font(.caption)
            .foregroundStyle(Color.brandMutedFg)
            .multilineTextAlignment(.center)
            .frame(maxWidth: .infinity)
        }
    }
}
