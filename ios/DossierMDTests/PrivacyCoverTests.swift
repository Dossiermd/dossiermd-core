import SwiftUI
import UIKit
import XCTest
@testable import DossierMD

final class PrivacyCoverTests: XCTestCase {
    @MainActor
    func testInactiveAndBackgroundCoverEveryWindowWithoutTakingKeyWindow() throws {
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let originalKeyWindow = scene.windows.first { $0.isKeyWindow }
        let content = UIWindow(windowScene: scene)
        let controller = UIViewController()
        content.rootViewController = controller
        content.makeKeyAndVisible()
        defer { content.isHidden = true; originalKeyWindow?.makeKeyAndVisible() }
        ScenePrivacyCoverController.install(for: scene)
        let view = UIView()
        controller.view.addSubview(view)
        let privacy = try XCTUnwrap(ScenePrivacyCoverController.controllers[ObjectIdentifier(scene)])
        let center = NotificationCenter.default
        defer {
            center.post(name: UIScene.didActivateNotification, object: scene)
            view.removeFromSuperview()
        }

        for notification in [UIScene.willDeactivateNotification, UIScene.didEnterBackgroundNotification] {
            center.post(name: notification, object: scene)
            let cover = try XCTUnwrap(privacy.cover)
            XCTAssertFalse(cover.isHidden)
            XCTAssertFalse(cover.isKeyWindow)
            XCTAssertTrue(content.isKeyWindow)
            XCTAssertTrue(cover.windowScene === scene)
            XCTAssertEqual(cover.frame, scene.coordinateSpace.bounds)
            XCTAssertGreaterThan(cover.windowLevel.rawValue, UIWindow.Level.alert.rawValue)
            XCTAssertTrue(cover.accessibilityElementsHidden)
            XCTAssertFalse(cover.isUserInteractionEnabled)
            XCTAssertTrue(cover.rootViewController!.view.isOpaque)
            XCTAssertEqual(try XCTUnwrap(cover.rootViewController?.view.backgroundColor).cgColor.alpha, 1)
            XCTAssertTrue(content.rootViewController === controller)
            center.post(name: UIScene.didActivateNotification, object: scene)
            XCTAssertNil(privacy.cover)
            XCTAssertTrue(cover.isHidden)
            XCTAssertTrue(content.isKeyWindow)
        }
        center.post(name: UIScene.willDeactivateNotification, object: scene)
        let cover = try XCTUnwrap(privacy.cover)
        // Detachment happens during a full-screen presentation; the scene still owns privacy.
        view.removeFromSuperview()
        XCTAssertTrue(privacy.cover === cover)
        XCTAssertFalse(cover.isHidden)
        center.post(name: UIScene.didActivateNotification, object: scene)
        XCTAssertNil(privacy.cover)
        XCTAssertTrue(cover.isHidden)
    }

    @MainActor
    func testFullScreenPresentationKeepsScenePrivacyAfterHostingRootDetaches() async throws {
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let originalKeyWindow = scene.windows.first { $0.isKeyWindow }
        let content = UIWindow(windowScene: scene)
        // Scene connection installs privacy before the hosting root exists.
        ScenePrivacyCoverController.install(for: scene)
        let host = UIHostingController(rootView: Text("Private content"))
        content.rootViewController = host
        content.makeKeyAndVisible()
        host.view.layoutIfNeeded()
        let center = NotificationCenter.default
        defer {
            center.post(name: UIScene.didActivateNotification, object: scene)
            host.dismiss(animated: false)
            content.isHidden = true
            originalKeyWindow?.makeKeyAndVisible()
        }
        let privacy = try XCTUnwrap(ScenePrivacyCoverController.controllers[ObjectIdentifier(scene)])
        center.post(name: UIScene.didActivateNotification, object: scene)
        let presentation = UIViewController()
        presentation.view.backgroundColor = .red
        presentation.modalPresentationStyle = .fullScreen
        let presented = expectation(description: "Full-screen controller presented")
        host.present(presentation, animated: false) { presented.fulfill() }
        await fulfillment(of: [presented], timeout: 30)
        XCTAssertNil(host.view.window, "The presenting root must actually be detached for this regression")
        XCTAssertTrue(presentation.view.window === content)

        center.post(name: UIScene.willDeactivateNotification, object: scene)
        let cover = try XCTUnwrap(privacy.cover)
        center.post(name: UIScene.didEnterBackgroundNotification, object: scene)
        XCTAssertTrue(privacy.cover === cover)
        XCTAssertFalse(cover.isHidden)
        XCTAssertTrue(cover.rootViewController!.view.isOpaque)
        XCTAssertEqual(try XCTUnwrap(cover.rootViewController?.view.backgroundColor).cgColor.alpha, 1)
        XCTAssertEqual(cover.frame, scene.coordinateSpace.bounds)
        XCTAssertGreaterThan(cover.windowLevel.rawValue, content.windowLevel.rawValue)
        XCTAssertTrue(content.isKeyWindow)
        XCTAssertFalse(cover.isKeyWindow)
        center.post(name: UIScene.didActivateNotification, object: scene)
        XCTAssertNil(privacy.cover)
        XCTAssertTrue(cover.isHidden)
        XCTAssertTrue(presentation.view.window === content)
        XCTAssertTrue(content.isKeyWindow)
    }

    /// Another scene, as far as object identity goes. UIKit's own observers of these notifications
    /// message the posted object, so everything else is answered by the real scene.
    private final class OtherScene: NSObject {
        private let scene: UIScene
        init(_ scene: UIScene) { self.scene = scene }
        override func responds(to selector: Selector!) -> Bool { super.responds(to: selector) || scene.responds(to: selector) }
        override func forwardingTarget(for selector: Selector!) -> Any? { scene }
    }

    @MainActor
    func testSceneNotificationsAreScopedAndDisconnectionCleansUp() throws {
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let privacy = ScenePrivacyCoverController.install(for: scene)
        let other = OtherScene(scene)
        let center = NotificationCenter.default
        defer { _ = ScenePrivacyCoverController.install(for: scene) }
        center.post(name: UIScene.didActivateNotification, object: scene)
        center.post(name: UIScene.willDeactivateNotification, object: other)
        XCTAssertNil(privacy.cover, "Another scene must not cover this scene")
        center.post(name: UIScene.willDeactivateNotification, object: scene)
        let cover = try XCTUnwrap(privacy.cover)
        center.post(name: UIScene.didActivateNotification, object: other)
        XCTAssertTrue(privacy.cover === cover, "Another scene must not uncover this scene")
        center.post(name: UIScene.didDisconnectNotification, object: scene)
        XCTAssertNil(privacy.cover)
        XCTAssertTrue(cover.isHidden)
        XCTAssertNil(ScenePrivacyCoverController.controllers[ObjectIdentifier(scene)])
        center.post(name: UIScene.willDeactivateNotification, object: scene)
        XCTAssertNil(privacy.cover, "A disconnected controller must no longer observe lifecycle events")
    }

    @MainActor
    func testInstallingOnTheHostSceneIsIdempotent() throws {
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let privacy = ScenePrivacyCoverController.install(for: scene)
        XCTAssertTrue(ScenePrivacyCoverController.install(for: scene) === privacy)
    }

    @MainActor
    func testConnectionCoversEveryNonActiveState() {
        XCTAssertFalse(ScenePrivacyCoverController.coversAtConnection(.foregroundActive))
        for state in [UIScene.ActivationState.foregroundInactive, .background, .unattached] {
            XCTAssertTrue(ScenePrivacyCoverController.coversAtConnection(state))
        }
    }

    func testPrivacyCoverIsInstalledAtSceneConnectionAlongsideExistingLockLifecycle() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let source = try String(contentsOf: root.appendingPathComponent("App/DossierMDApp.swift"), encoding: .utf8)
        let privacy = try String(contentsOf: root.appendingPathComponent("App/ScenePrivacyCover.swift"), encoding: .utf8)
        let delegates = try String(contentsOf: root.appendingPathComponent("App/AppSignals.swift"), encoding: .utf8)
        let appRoot = try String(contentsOf: root.appendingPathComponent("App/AppRoot.swift"), encoding: .utf8)
        let settings = try String(contentsOf: root.appendingPathComponent("Screens/SecurityScreen.swift"), encoding: .utf8)
        XCTAssertFalse(appRoot.contains("AppSwitcherCover"))
        XCTAssertFalse(settings.contains("ToggleRow(label: \"Hide in app switcher\""))
        XCTAssertTrue(settings.contains("DossierMD always hides app contents in the app switcher. This does not block screenshots."))
        let start = try XCTUnwrap(delegates.range(of: "func scene(_ scene: UIScene, willConnectTo"))
        let end = try XCTUnwrap(delegates.range(of: "func windowScene(", range: start.upperBound..<delegates.endIndex))
        let connect = String(delegates[start.lowerBound..<end.lowerBound])
        XCTAssertTrue(source.contains("@UIApplicationDelegateAdaptor(HubShortcutsAppDelegate.self)"))
        XCTAssertTrue(delegates.contains("configuration.delegateClass = HubShortcutsSceneDelegate.self"))
        XCTAssertTrue(delegates.contains("@MainActor final class HubShortcutsSceneDelegate"))
        XCTAssertTrue(connect.contains("ScenePrivacyCoverController.install(for: windowScene)"))
        XCTAssertEqual(delegates.components(separatedBy: "ScenePrivacyCoverController.install(for:").count, 2)
        XCTAssertFalse(source.contains(".background { ScenePrivacyCover() }"))
        XCTAssertFalse(privacy.contains("UIViewRepresentable"))
        XCTAssertFalse(privacy.contains("window?.windowScene"))
        XCTAssertTrue(privacy.contains("@MainActor\nfinal class ScenePrivacyCoverController"))
        XCTAssertTrue(privacy.contains("controllers[ObjectIdentifier(scene)]"))
        XCTAssertTrue(privacy.contains("if Self.coversAtConnection(scene.activationState) { showCover() }"))
        for name in ["willDeactivateNotification", "didEnterBackgroundNotification", "didActivateNotification", "didDisconnectNotification"] {
            XCTAssertTrue(privacy.contains("name: UIScene.\(name), object: scene"))
        }
        XCTAssertTrue(privacy.contains("NotificationCenter.default.removeObserver(self)"))
        XCTAssertTrue(privacy.contains("Self.controllers.removeValue(forKey: sceneID)"))
        // Nothing opens over a returning app until its lock is decided.
        let undecided = try XCTUnwrap(source.range(of: "AppFront.lockDecided = false"))
        let backgrounded = try XCTUnwrap(source.range(of: "vm.onAppBackgrounded()"))
        let foregrounded = try XCTUnwrap(source.range(of: "vm.onAppForegrounded()"))
        let decided = try XCTUnwrap(source.range(of: "AppFront.lockDecided = true"))
        XCTAssertLessThan(undecided.lowerBound, backgrounded.lowerBound)
        XCTAssertLessThan(foregrounded.lowerBound, decided.lowerBound)
        let data = try Data(contentsOf: root.appendingPathComponent("Info.plist"))
        let plist = try XCTUnwrap(PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any])
        let manifest = try XCTUnwrap(plist["UIApplicationSceneManifest"] as? [String: Any])
        XCTAssertEqual(manifest["UIApplicationSupportsMultipleScenes"] as? Bool, true)
        let project = try String(contentsOf: root.deletingLastPathComponent().appendingPathComponent("project.yml"), encoding: .utf8)
        XCTAssertTrue(project.contains("INFOPLIST_FILE: DossierMD/Info.plist"))
    }
}
