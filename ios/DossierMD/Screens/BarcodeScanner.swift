import AVFoundation
import SwiftUI
import UIKit

// Port of android ui/BarcodeScanner.kt. Platform substitution (PORTING.md): ML Kit
// barcode + CameraX → AVFoundation `AVCaptureSession` + `AVCaptureMetadataOutput`
// (no third-party SDK). Detection is narrowed to the 1-D retail food codes
// (EAN-13, EAN-8, UPC-E, Code 128); note iOS reports UPC-A as EAN-13 with a
// leading zero — the backend barcode lookup accepts both forms.

/// Self-contained barcode scanner dialog: an AVFoundation camera preview (hosted via
/// UIViewRepresentable) with a metadata-output scanner running on-device. Requests
/// camera access lazily on first open; if denied (or no camera), falls back to a
/// manual text-entry field so a barcode can still be typed in. The capture session is
/// bound to the view lifecycle and stopped on close (dismantleUIView).
///
/// On the first detected non-blank barcode it invokes [onDetected] once and the caller
/// dismisses; no sensitive data leaves the device — the lookup is a normal audited API
/// call by the caller.
struct BarcodeScannerDialog: View {
    let onDetected: (String) -> Void
    let onDismiss: () -> Void
    let connectionCode: Bool

    @State private var authorization = AVCaptureDevice.authorizationStatus(for: .video)
    @State private var manual = ""
    @State private var behindLock = false
    @Environment(\.openURL) private var openURL

    init(onDetected: @escaping (String) -> Void, onDismiss: @escaping () -> Void, connectionCode: Bool = false) {
        self.onDetected = onDetected
        self.onDismiss = onDismiss
        self.connectionCode = connectionCode
    }

    /// Camera path available: permission granted AND the device actually has a camera
    /// (the simulator / some iPads-in-labs don't — manual entry is the only path there).
    private var hasCamera: Bool {
        authorization == .authorized && AVCaptureDevice.default(for: .video) != nil
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        if hasCamera && !behindLock {
                            CameraScannerPreview(connectionCode: connectionCode, onBarcode: { onDetected($0) })
                                .aspectRatio(4.0 / 3.0, contentMode: .fit)
                                .frame(maxWidth: .infinity)
                                .clipShape(RoundedRectangle(cornerRadius: 12))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 12)
                                        .stroke(Color.brandBorder, lineWidth: 1)
                                )
                                .accessibilityLabel(connectionCode ? "Camera viewfinder — point at a connection QR code" : "Camera viewfinder — point at a product barcode")
                            MutedText(connectionCode ? CONNECTION_COPY["scanAlternative"]! : "Point the camera at a product barcode, or type it below.")
                        } else if !hasCamera {
                            MutedText(connectionCode ? CONNECTION_COPY["scanAlternative"]! : "Camera unavailable — enter the barcode number manually.")
                            Button {
                                enableCamera()
                            } label: {
                                Text("Enable camera").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.bordered)
                        }
                        Field(connectionCode ? "Connection code" : "Barcode number", text: $manual, keyboard: connectionCode ? .default : .numberPad)
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(connectionCode ? "Scan connection code" : "Scan barcode")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: onDismiss)
                }
                ToolbarItem(placement: .confirmationAction) {
                    // Manual entry fallback (always available, and the only path without camera).
                    Button(connectionCode ? "Use code" : "Look up") {
                        onDetected(connectionCode ? manual : manual.trimmingCharacters(in: .whitespacesAndNewlines))
                    }
                    .fontWeight(.semibold)
                    .disabled(manual.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
        }
        .presentationDetents([.medium, .large])
        // Lazy permission ask at the feature (PORTING.md) — the Android LaunchedEffect twin.
        .onAppear {
            if authorization == .notDetermined { requestCameraAccess() }
        }
        // The camera never runs behind the app lock.
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged)
            .receive(on: DispatchQueue.main)) { _ in
            behindLock = true
            Task {
                try? await HiddenShell.awaitShown()
                behindLock = false
            }
        }
    }

    private func requestCameraAccess() {
        AVCaptureDevice.requestAccess(for: .video) { granted in
            DispatchQueue.main.async {
                authorization = granted ? .authorized : .denied
            }
        }
    }

    /// Android re-launches the permission prompt; on iOS a denied permission can only be
    /// changed in Settings, so the button deep-links there (or prompts when undecided).
    private func enableCamera() {
        if authorization == .notDetermined {
            requestCameraAccess()
        } else if let url = URL(string: UIApplication.openSettingsURLString) {
            openURL(url)
        }
    }
}

/// The live camera preview + metadata scanner, bound to the view lifecycle — the
/// CameraX `PreviewView` + ML Kit analyzer twin, hosted via UIViewRepresentable.
private struct CameraScannerPreview: UIViewRepresentable {
    let connectionCode: Bool
    let onBarcode: (String) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(connectionCode: connectionCode, onCode: onBarcode) }

    func makeUIView(context: Context) -> PreviewView {
        let view = PreviewView()
        view.videoPreviewLayer.videoGravity = .resizeAspectFill
        context.coordinator.start(attachingTo: view)
        return view
    }

    func updateUIView(_ uiView: PreviewView, context: Context) {}

    static func dismantleUIView(_ uiView: PreviewView, coordinator: Coordinator) {
        coordinator.stop()
    }

    /// A UIView whose backing layer IS the capture preview layer (resizes with the view).
    final class PreviewView: UIView {
        override class var layerClass: AnyClass { AVCaptureVideoPreviewLayer.self }
        var videoPreviewLayer: AVCaptureVideoPreviewLayer {
            layer as! AVCaptureVideoPreviewLayer
        }
    }

    final class Coordinator: NSObject, AVCaptureMetadataOutputObjectsDelegate {
        private let connectionCode: Bool
        private let onCode: (String) -> Void
        private let session = AVCaptureSession()
        // Session configuration/start/stop block — keep them off the main thread.
        private let sessionQueue = DispatchQueue(label: "com.dossiermd.barcode-scanner")
        private var configured = false
        // Latch so we only report the first detection (the dialog dismisses after).
        private var reported = false
        private let lifetime = ScanGeneration()
        private var scanToken = 0

        init(connectionCode: Bool, onCode: @escaping (String) -> Void) {
            self.onCode = onCode
            self.connectionCode = connectionCode
        }

        func start(attachingTo view: PreviewView) {
            let generation = lifetime.begin()
            view.videoPreviewLayer.session = session
            sessionQueue.async { [self] in
                guard lifetime.isCurrent(generation) else { return }
                scanToken = generation; reported = false
                configureIfNeeded()
                if !session.isRunning { session.startRunning() }
            }
        }

        func stop() {
            lifetime.clear()
            sessionQueue.async { [session] in
                if session.isRunning { session.stopRunning() }
            }
        }

        /// Back camera in, metadata (barcode) detection out — the retail 1-D types only.
        private func configureIfNeeded() {
            guard !configured else { return }
            configured = true
            session.beginConfiguration()
            defer { session.commitConfiguration() }
            guard
                let device = AVCaptureDevice.default(for: .video),
                let input = try? AVCaptureDeviceInput(device: device),
                session.canAddInput(input)
            else { return }
            session.addInput(input)
            let output = AVCaptureMetadataOutput()
            guard session.canAddOutput(output) else { return }
            session.addOutput(output)
            output.setMetadataObjectsDelegate(self, queue: sessionQueue)
            let wanted: [AVMetadataObject.ObjectType] = connectionCode ? [.qr] : [.ean13, .ean8, .upce, .code128]
            output.metadataObjectTypes = wanted.filter {
                output.availableMetadataObjectTypes.contains($0)
            }
        }

        func metadataOutput(
            _ output: AVCaptureMetadataOutput,
            didOutput metadataObjects: [AVMetadataObject],
            from connection: AVCaptureConnection
        ) {
            let generation = scanToken
            guard lifetime.isCurrent(generation), !reported else { return }
            let code = metadataObjects
                .compactMap { ($0 as? AVMetadataMachineReadableCodeObject)?.stringValue }
                .map { connectionCode ? $0 : $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                .first { !$0.isEmpty }
            guard let code else { return }
            reported = true
            DispatchQueue.main.async { [lifetime, onCode] in
                if lifetime.isCurrent(generation) { onCode(code) }
            }
        }
    }
}

// TWIN: Android ui/BarcodeScanner.kt; web ScanQrDialog.tsx scanGeneration.
// Thread-safe because capture/delivery and dismissal run on different queues.
final class ScanGeneration: @unchecked Sendable {
    private let lock = NSLock()
    private var generation = 0
    func begin() -> Int { lock.lock(); defer { lock.unlock() }; generation += 1; return generation }
    func clear() { lock.lock(); defer { lock.unlock() }; generation += 1 }
    func isCurrent(_ expected: Int) -> Bool { lock.lock(); defer { lock.unlock() }; return generation == expected }
}
