import UIKit

/// The one accessibility walk for hosted SwiftUI views. SwiftUI may build a node each time it is
/// asked for one, so the walk keeps every node it has seen: a freed node's address can be given to
/// the next node, which a walk that only remembers identifiers would then skip as already visited.
@MainActor enum AccessibilityTree {
    static func nodes(_ root: NSObject) -> [NSObject] {
        var seen = Set<ObjectIdentifier>(), result: [NSObject] = []
        func walk(_ node: NSObject) {
            guard seen.insert(ObjectIdentifier(node)).inserted else { return }
            result.append(node)
            // A wheel lists thousands of repeated rows, which took a slow simulator minutes to walk.
            if node is UIPickerView { return }
            if let view = node as? UIView { view.subviews.forEach(walk) }
            node.accessibilityElements?.compactMap { $0 as? NSObject }.forEach(walk)
            let count = node.accessibilityElementCount()
            guard count > 0, count != NSNotFound else { return }
            for index in 0..<count {
                if let child = node.accessibilityElement(at: index) as? NSObject { walk(child) }
            }
        }
        walk(root)
        return result
    }

    static func labels(_ root: NSObject) -> [String] { nodes(root).compactMap(\.accessibilityLabel) }

    static func button(_ root: NSObject, _ label: String) -> NSObject? {
        nodes(root).first { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.button) }
    }

    /// Runs the main run loop until `condition` holds, for tests that are not async.
    @discardableResult
    static func settle(timeout: TimeInterval = 10, until condition: () -> Bool) -> Bool {
        let deadline = Date().addingTimeInterval(timeout)
        while !condition() {
            guard Date() < deadline else { return false }
            RunLoop.main.run(until: Date().addingTimeInterval(0.05))
        }
        return true
    }
}
