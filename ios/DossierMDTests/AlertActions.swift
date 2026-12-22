import UIKit

/// An alert or confirmation dialog's action view does not answer `accessibilityActivate()` in a
/// unit-test host, so tests choose an action the way UIKit does: dismiss, then run its handler.
@MainActor enum AlertActions {
    private typealias Handler = @convention(block) (UIAlertAction) -> Void

    /// The topmost alert controller in any window of the app's scenes.
    static func presentedAlert() -> UIAlertController? {
        let windows = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.flatMap(\.windows)
        for window in windows {
            var controller = window.rootViewController
            while let next = controller?.presentedViewController { controller = next }
            if let alert = controller as? UIAlertController, !alert.isBeingDismissed { return alert }
        }
        return nil
    }

    /// Chooses the enabled action titled `title` in the presented alert; false when there is none.
    static func choose(_ title: String) -> Bool {
        guard let alert = presentedAlert(),
              let action = alert.actions.first(where: { $0.title == title && $0.isEnabled }) else { return false }
        let handler = (action.value(forKey: "handler") as AnyObject?).map { unsafeBitCast($0, to: Handler.self) }
        alert.dismiss(animated: false) { handler?(action) }
        return true
    }
}
