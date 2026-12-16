import SwiftUI
import UIKit

// ↔ Android MainActivity.kt setRecentsScreenshotEnabled(false): unconditional switcher privacy.
// Installed at connection by HubShortcutsSceneDelegate, before any SwiftUI view attaches.
// The scene owns privacy through full-screen presentations until its actual disconnection.
@MainActor
final class ScenePrivacyCoverController: NSObject {
    private(set) static var controllers: [ObjectIdentifier: ScenePrivacyCoverController] = [:]

    @discardableResult
    static func install(for scene: UIWindowScene) -> ScenePrivacyCoverController {
        if let controller = controllers[ObjectIdentifier(scene)] { return controller }
        let controller = ScenePrivacyCoverController(scene: scene)
        controllers[ObjectIdentifier(scene)] = controller
        return controller
    }

    static func coversAtConnection(_ state: UIScene.ActivationState) -> Bool {
        state != .foregroundActive
    }

    private weak var scene: UIWindowScene?
    private let sceneID: ObjectIdentifier
    private(set) var cover: UIWindow?

    private init(scene: UIWindowScene) {
        self.scene = scene
        sceneID = ObjectIdentifier(scene)
        super.init()
        // UIKit delivers scene lifecycle notifications on Main. Selectors keep their callbacks
        // on this actor without an asynchronous hop that could miss the system's snapshot.
        let center = NotificationCenter.default
        center.addObserver(self, selector: #selector(coverScene(_:)), name: UIScene.willDeactivateNotification, object: scene)
        center.addObserver(self, selector: #selector(coverScene(_:)), name: UIScene.didEnterBackgroundNotification, object: scene)
        center.addObserver(self, selector: #selector(activateScene(_:)), name: UIScene.didActivateNotification, object: scene)
        center.addObserver(self, selector: #selector(disconnectScene(_:)), name: UIScene.didDisconnectNotification, object: scene)
        if Self.coversAtConnection(scene.activationState) { showCover() }
    }

    @objc private func coverScene(_ notification: Notification) { showCover() }
    @objc private func activateScene(_ notification: Notification) { removeCover() }

    @objc private func disconnectScene(_ notification: Notification) {
        removeCover()
        NotificationCenter.default.removeObserver(self)
        Self.controllers.removeValue(forKey: sceneID)
    }

    private func showCover() {
        guard let scene else { return }
        if cover == nil {
            let controller = UIViewController()
            controller.view.backgroundColor = UIColor(Color.brandBackground)
            controller.view.isOpaque = true
            let privacyWindow = UIWindow(windowScene: scene)
            privacyWindow.rootViewController = controller
            privacyWindow.windowLevel = UIWindow.Level(rawValue: UIWindow.Level.alert.rawValue + 1)
            // Never become key or intercept the system authentication prompt/app-lock flow.
            privacyWindow.isUserInteractionEnabled = false
            privacyWindow.accessibilityElementsHidden = true
            cover = privacyWindow
        }
        cover?.frame = scene.coordinateSpace.bounds
        cover?.isHidden = false
    }

    private func removeCover() {
        cover?.isHidden = true
        cover = nil
    }
}
