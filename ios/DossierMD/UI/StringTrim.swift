import Foundation

// The one copy of the form helpers every screen used to declare privately. A file-private copy
// hides the name from every other file, so a screen without its own copy did not compile.
extension String {
    var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
    var isBlank: Bool { trimmed.isEmpty }
}
