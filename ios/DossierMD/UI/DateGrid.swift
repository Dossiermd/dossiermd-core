import SwiftUI

// Civil-date keyboard twin: web/src/lib/dateGrid.ts ↔ Android ui/DateGrid.kt.
func dateGridFallback(_ date: String, _ start: String, _ end: String) -> String { min(max(date, start), end) }
func dateGridMove(_ date: String, _ key: String, _ layout: String, _ visibleStart: String, _ visibleEnd: String, _ weekStartsOn: Int) -> String {
    guard let day = LocalDate.parse(date) else { return visibleStart }
    if key == "PageUp" || key == "PageDown" {
        let next = day.plusMonths(key == "PageUp" ? -1 : 1).description
        return layout == "month" ? next : dateGridFallback(next, visibleStart, visibleEnd)
    }
    let weekday = (day.dayOfWeek % 7 - weekStartsOn + 7) % 7
    let delta: Int
    switch key {
    case "ArrowLeft": delta = layout == "month" ? -1 : -7
    case "ArrowRight": delta = layout == "month" ? 1 : 7
    case "ArrowUp": delta = layout == "month" ? -7 : -1
    case "ArrowDown": delta = layout == "month" ? 7 : 1
    case "Home": delta = -weekday
    case "End": delta = 6 - weekday
    default: delta = 0
    }
    return dateGridFallback(day.plusDays(delta).description, visibleStart, visibleEnd)
}

/// Keyboard keys only; Tab and ordinary button activation keep their platform behavior.
struct DateGridKeys: ViewModifier {
    let move: (String) -> Void
    func body(content: Content) -> some View {
        content.onKeyPress(keys: [.leftArrow, .rightArrow, .upArrow, .downArrow, .home, .end, .pageUp, .pageDown]) { press in
            let key: String
            switch press.key {
            case .leftArrow: key = "ArrowLeft"
            case .rightArrow: key = "ArrowRight"
            case .upArrow: key = "ArrowUp"
            case .downArrow: key = "ArrowDown"
            case .home: key = "Home"
            case .end: key = "End"
            case .pageUp: key = "PageUp"
            case .pageDown: key = "PageDown"
            default: return .ignored
            }
            move(key)
            return .handled
        }
    }
}
