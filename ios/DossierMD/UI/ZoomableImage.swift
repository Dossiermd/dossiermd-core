import SwiftUI

// TWIN: Android ui/ZoomableImage.kt, rule for rule: the one zoomable surface, for scans
// (Screens/DicomViewer.swift) and full-screen document pages and photos (Screens/DocumentsScreen.swift).

let ZOOM_GESTURE_HINT = "Pinch to zoom · drag to pan · double-tap to fit width · at 1×, swipe down to close"
let ZOOM_MAX_SCALE: CGFloat = 6
private let ZOOM_BUTTON_STEP: CGFloat = 1.5
private let ZOOM_SCALE_EPSILON: CGFloat = 0.001
private let ZOOM_DISMISS_DISTANCE: CGFloat = 96
private let ZOOM_VERTICAL_DOMINANCE: CGFloat = 1.25

/// Scale and pan of content drawn whole (`scaledToFit`) in the viewport at 1×. Scale stays in
/// 1...maxScale, and a pan stops at the content's edge, so it can never leave the screen.
@MainActor
final class ZoomState: ObservableObject {
    @Published private(set) var scale: CGFloat = 1
    @Published private(set) var offset: CGSize = .zero
    @Published private var viewport: CGSize = .zero
    @Published private var content: CGSize = .zero

    private var measured: Bool {
        viewport.width > 0 && viewport.height > 0 && content.width > 0 && content.height > 0
    }

    /// The scale at which the content is as wide as the viewport.
    var fitWidthScale: CGFloat {
        guard measured else { return 1 }
        return max(viewport.width * content.height / (viewport.height * content.width), 1)
    }

    /// A long narrow image, such as a tall screenshot, may need more than `ZOOM_MAX_SCALE` to fill the width.
    var maxScale: CGFloat { max(ZOOM_MAX_SCALE, fitWidthScale) }

    var isFitWidth: Bool { abs(scale - fitWidthScale) <= ZOOM_SCALE_EPSILON }

    /// What VoiceOver reads as the picture's value.
    var spoken: String {
        let percent = Int((scale * 100).rounded())
        return fitWidthScale > 1 + ZOOM_SCALE_EPSILON && isFitWidth ? "Fit to width, \(percent)%" : "Zoom \(percent)%"
    }

    func measure(viewport: CGSize? = nil, content: CGSize? = nil) {
        self.viewport = viewport ?? self.viewport
        self.content = content ?? self.content
        scale = min(scale, maxScale)
        offset = clamped(offset, scale)
    }

    /// Zoom about the viewport's centre, then move by `pan`.
    func transform(zoom: CGFloat = 1, pan: CGSize = .zero) {
        let next = min(max(scale * zoom, 1), maxScale)
        let ratio = next / scale
        offset = clamped(CGSize(width: offset.width * ratio + pan.width, height: offset.height * ratio + pan.height), next)
        scale = next
    }

    func zoomIn() { transform(zoom: ZOOM_BUTTON_STEP) }

    func zoomOut() { transform(zoom: 1 / ZOOM_BUTTON_STEP) }

    func fitWidth() { scale = fitWidthScale; offset = .zero }

    func reset() { scale = 1; offset = .zero }

    private func clamped(_ offset: CGSize, _ scale: CGFloat) -> CGSize {
        guard measured else { return .zero }
        let fit = min(viewport.width / content.width, viewport.height / content.height)
        let maxX = max((content.width * fit * scale - viewport.width) / 2, 0)
        let maxY = max((content.height * fit * scale - viewport.height) / 2, 0)
        return CGSize(width: min(max(offset.width, -maxX), maxX), height: min(max(offset.height, -maxY), maxY))
    }
}

/// A one-finger downward swipe on a picture at 1× closes it.
func shouldDismissZoomSwipe(startScale: CGFloat, pan: CGSize, pinched: Bool) -> Bool {
    !pinched &&
        abs(startScale - 1) <= ZOOM_SCALE_EPSILON &&
        pan.height >= ZOOM_DISMISS_DISTANCE &&
        pan.height > abs(pan.width) * ZOOM_VERTICAL_DOMINANCE
}

/// Pinch-to-zoom, drag-to-pan, double-tap fit and base-scale swipe dismissal. `detail` is a
/// sharper render of the same `bitmap`, drawn in its place without disturbing the zoom.
struct ZoomableImage: View {
    let bitmap: UIImage
    let description: String
    @ObservedObject var state: ZoomState
    var detail: UIImage? = nil
    let onDismiss: () -> Void

    // SwiftUI reports each gesture's total so far; the state takes the change since the last report.
    @State private var lastMagnification: CGFloat = 1
    @State private var lastTranslation: CGSize = .zero
    @State private var startScale: CGFloat = 1
    @State private var pinched = false
    // Goes false when the touch ends or the system takes it away, which onEnded does not report.
    @GestureState private var touching = false

    var body: some View {
        let pinch = MagnificationGesture()
            .onChanged { value in
                pinched = true
                state.transform(zoom: value / lastMagnification)
                lastMagnification = value
            }
            // A second pinch can start while one finger is still panning.
            .onEnded { _ in lastMagnification = 1 }
        let drag = DragGesture()
            .onChanged { value in
                if lastTranslation == .zero { startScale = state.scale }
                state.transform(pan: CGSize(
                    width: value.translation.width - lastTranslation.width,
                    height: value.translation.height - lastTranslation.height
                ))
                lastTranslation = value.translation
            }
            .onEnded { value in
                if shouldDismissZoomSwipe(startScale: startScale, pan: value.translation, pinched: pinched) { onDismiss() }
            }

        GeometryReader { viewport in
            Image(uiImage: detail ?? bitmap)
                .resizable()
                .scaledToFit()
                .frame(width: viewport.size.width, height: viewport.size.height)
                .scaleEffect(state.scale)
                .offset(state.offset)
                .onChange(of: viewport.size, initial: true) { _, size in state.measure(viewport: size) }
        }
        .contentShape(Rectangle())
        .clipped()
        .onTapGesture(count: 2) { state.fitWidth() }
        .gesture(pinch.simultaneously(with: drag).updating($touching) { _, touching, _ in touching = true })
        .onChange(of: touching) { _, touching in
            if !touching {
                lastMagnification = 1
                lastTranslation = .zero
                pinched = false
            }
        }
        // Reset the zoom when the displayed bitmap changes (scrolling the series).
        .onChange(of: bitmap, initial: true) { _, bitmap in
            state.reset()
            state.measure(content: bitmap.size)
        }
        .accessibilityElement()
        .accessibilityAddTraits(.isImage)
        .accessibilityLabel(description)
        .accessibilityValue(state.spoken)
        .accessibilityAction(named: "Fit to width") { state.fitWidth() }
    }
}

/// The gestures in words, under the picture.
struct ZoomHint: View {
    var body: some View {
        Text(ZOOM_GESTURE_HINT)
            .font(.footnote)
            .foregroundStyle(.white.opacity(0.7))
            .multilineTextAlignment(.center)
            .padding(.horizontal, 16)
    }
}

/// The gestures of `ZoomableImage` as buttons, for one hand, a switch or VoiceOver.
struct ZoomControls: View {
    @ObservedObject var state: ZoomState

    var body: some View {
        ViewerIconButton(icon: "minus.magnifyingglass", label: "Zoom out") { state.zoomOut() }
            .disabled(state.scale <= 1)
        Text("\(Int((state.scale * 100).rounded()))%")
            .font(.callout)
            .monospacedDigit()
            .foregroundStyle(.white)
            .accessibilityLabel(state.spoken)
        ViewerIconButton(icon: "plus.magnifyingglass", label: "Zoom in") { state.zoomIn() }
            .disabled(state.scale >= state.maxScale)
        ViewerIconButton(icon: "arrow.left.and.right", label: "Fit width") { state.fitWidth() }
            .disabled(state.isFitWidth && state.offset == .zero)
    }
}

/// An icon button on the viewers' black canvas.
struct ViewerIconButton: View {
    let icon: String
    let label: String
    let action: () -> Void
    @Environment(\.isEnabled) private var isEnabled

    var body: some View {
        Button(action: action) {
            Image(systemName: icon)
                .foregroundStyle(.white.opacity(isEnabled ? 1 : 0.38))
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
        }
        .accessibilityLabel(label)
    }
}
