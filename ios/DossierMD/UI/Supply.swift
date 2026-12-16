import Foundation

// Medication supply copy twin.
// Twins: web web/src/lib/supply.ts ↔ Android ui/Supply.kt — same names, and ALL THREE suites read the
// one fixture tests/fixtures/medication_supply_v1.json for every string and vector (SupplyTests.swift
// here). The server computes every quantity, status and date (app/services/supply.py); clients only
// FORMAT. Pure: Foundation only — no SwiftUI, no network, no live clock, no device locale.
//
// Rules the twins must mirror exactly:
//  - formatQuantity: round the DOUBLE x * 100 half away from zero (`.toNearestOrAwayFromZero`, which
//    agrees with JS Math.round / java.lang.Math.round for every quantity ≥ 0) to an integer n; then
//    write n as integer part, ".", two digits, trim trailing zeros, then a bare ".". Never
//    `description` / `String(describing:)` of a Double, never NumberFormatter, never a locale: the
//    separator is always ".". (1.005 -> "1" because the double 1.005 * 100 is 100.4999…; 2.675 ->
//    "2.68"; 99999.995 -> "100000".)
//  - runningLow: the id tie-break is ORDINAL — UTF-16 code units, `Array(a.utf16)` compared
//    lexicographically ("B" sorts before "a") — never Swift's String `<` or a locale collation.
//  - Text that must match the way JS / Kotlin match it (the unit and form tables) is compared by
//    code unit (`sameUtf16`): Swift `==` compares by canonical equivalence and can differ.
//  - Trimming (defaultSupplyUnit, supplyAlertTitle) uses ECMAScript whitespace (`jsTrim`, the
//    canonical `trimLikeJs`), as web String.trim() does, and lowercasing is locale-independent.

/// The slice of [SupplyOut] the card line reads (web `SupplyLineInput`).
struct SupplyLineInput: Hashable {
    let status: String
    let on_hand: Double?
    let unit: String
    let as_needed: Bool
    let days_left: Int?
    let beyond_horizon: Bool
}

extension SupplyOut {
    /// This supply as the card line reads it. The server always sends `beyond_horizon`; a payload
    /// without one decodes false (`@DefaultFalse`).
    func lineInput() -> SupplyLineInput {
        SupplyLineInput(status: status, on_hand: on_hand, unit: unit, as_needed: as_needed,
                        days_left: days_left, beyond_horizon: beyond_horizon)
    }
}

/// The supply editor's fields as typed (strings, so a half-typed number can be refused).
struct SupplyFormFields: Hashable {
    var on_hand: String
    var per_dose: String
    var pack_size: String
    var warn_days: String
    var warn_left: String
}

/// Unit ids in picker order.
let SUPPLY_UNITS: [String] = [
    "tablet", "capsule", "softgel", "gummy", "ml", "drop", "puff", "patch", "injection", "sachet", "scoop", "dose",
]

/// Singular / plural label per unit ("ml" is invariant).
private let UNIT_LABELS: [String: (String, String)] = [
    "tablet": ("tablet", "tablets"),
    "capsule": ("capsule", "capsules"),
    "softgel": ("softgel", "softgels"),
    "gummy": ("gummy", "gummies"),
    "ml": ("ml", "ml"),
    "drop": ("drop", "drops"),
    "puff": ("puff", "puffs"),
    "patch": ("patch", "patches"),
    "injection": ("injection", "injections"),
    "sachet": ("sachet", "sachets"),
    "scoop": ("scoop", "scoops"),
    "dose": ("dose", "doses"),
]

/// Every user-visible string, verbatim from the fixture's `copy`; `{n}` / `{date}` are filled by the
/// caller. The property names ARE the fixture keys (SupplyTests encodes this table and compares it
/// with the fixture key for key), so keep them snake_case and add a key here when the fixture gains one.
struct SupplyCopy: Encodable {
    let section_title = "Track supply"
    let switch_label = "Track how much I have"
    let settings_hint = "Doses you log for this item count against your supply."
    let field_on_hand = "How many do you have now?"
    let field_unit = "Unit"
    let field_per_dose = "Each dose uses"
    let field_pack_size = "A refill adds"
    let field_warn_days = "Warn me {n} days before it runs out"
    let field_warn_left = "Warn me when this many or fewer are left"
    let action_refill = "Refilled"
    let action_count = "Count…"
    let action_history = "Supply history"
    let refill_title = "Record a refill"
    let refill_field = "Amount added"
    let refill_button = "Add to supply"
    let count_title = "Update your count"
    let count_field = "How many do you have now?"
    let count_button = "Save count"
    let history_title = "Supply history"
    let history_note = "A count resets your supply, so entries before it can't change it."
    let history_empty = "No supply changes yet."
    let running_low_heading = "Running low"
    let archive_prefix = "At export ({date}): "
    let err_on_hand_required = "Enter how many you have now."
    let err_quantity = "Enter a number from 0 to 100000."
    let err_refill = "Enter an amount more than 0 and up to 100000."
    let err_per_dose = "Each dose must use more than 0 and up to 1000."
    let err_pack_size = "A refill must add more than 0 and up to 100000."
    let err_warn_days = "Use a whole number of days from 0 to 90."
    let err_warn_left = "Enter a number from 0 to 100000."
    let os_title_low = "Supply running low"
    let os_title_out = "Supply ran out"
    let os_body = "Open DossierMD to see it."
}

let SUPPLY_COPY = SupplyCopy()

// Card-line pieces that are not in the fixture's `copy` table.
private let LINE_SEP = " · "
private let LINE_LOW = "Running low"
private let LINE_OUT = "Out of supply · refill or update the count"
private let LINE_NEEDS_COUNT = "Supply unknown · count what you have"
private let LINE_BEYOND_HORIZON = "enough for over a year"
private let LINE_ENOUGH = "enough to finish the course"
private let LINE_PAUSED = "paused"
private let WARN_ON_RUN_OUT = "Warn me when it runs out"

private let FORM_UNITS: [String: String] = [
    "tablet": "tablet", "pill": "tablet", "caplet": "tablet",
    "capsule": "capsule",
    "softgel": "softgel",
    "gummy": "gummy",
    "liquid": "ml", "syrup": "ml", "solution": "ml", "suspension": "ml",
    "drops": "drop",
    "inhaler": "puff", "spray": "puff",
    "patch": "patch",
    "injection": "injection", "pen": "injection",
    "powder": "scoop",
    "sachet": "sachet",
]

extension String {
    /// ECMAScript `String.prototype.trim` (web) through the canonical `trimLikeJs` — not Foundation's
    /// `.whitespacesAndNewlines`. TWIN: Android ui/Supply.kt `String.jsTrim()`.
    func jsTrim() -> String { trimLikeJs(self) }
}

/// Code-unit equality, as JS `===` and Kotlin `==` compare strings (Swift `==` compares by
/// canonical equivalence: "\u{212A}" == "K").
func sameUtf16(_ a: String, _ b: String) -> Bool { a.utf16.elementsEqual(b.utf16) }

/// [table]'s value for exactly [key], code unit for code unit (never a canonically-equivalent key).
private func lookup<V>(_ table: [String: V], _ key: String) -> V? {
    table.first { sameUtf16($0.key, key) }?.value
}

/// The unit a new item's form suggests (case-insensitive on the trimmed form); anything else is `dose`.
func defaultSupplyUnit(_ form: String?) -> String {
    lookup(FORM_UNITS, (form ?? "").jsTrim().lowercased()) ?? "dose"
}

/// At most 2 decimals, half-up on the double `x * 100`, trailing zeros dropped, always ".".
func formatQuantity(_ x: Double) -> String {
    let scaled = (x * 100).rounded(.toNearestOrAwayFromZero)
    // Int64 traps on NaN or overflow; quantities are bounded server-side, so this is only a guard.
    guard scaled.isFinite else { return "0" }
    let clamped = min(max(scaled, -9.0e18), 9.0e18)
    let n = Int64(clamped)
    if n < 0 { return "-" + hundredths(-n) }
    return hundredths(n)
}

private func hundredths(_ n: Int64) -> String {
    let whole = n / 100
    let cents = Int(n % 100)
    if cents == 0 { return "\(whole)" }
    var digits = cents < 10 ? "0\(cents)" : "\(cents)"
    while digits.hasSuffix("0") { digits.removeLast() }
    return "\(whole).\(digits)"
}

/// Singular only when `qty == 1`; an unknown unit reads "dose(s)".
func unitLabel(_ unit: String, _ qty: Double) -> String {
    let labels = lookup(UNIT_LABELS, unit) ?? ("dose", "doses")
    return qty == 1.0 ? labels.0 : labels.1
}

private func amount(_ qty: Double, _ unit: String) -> String { "\(formatQuantity(qty)) \(unitLabel(unit, qty))" }

/// The supply card's one line. [enoughUntil] is the caller's already-formatted date (account
/// formatters); only an `ok` supply that is not as-needed and not beyond the horizon uses it, and
/// `out` is never dated whatever the server sent.
func supplyLine(_ s: SupplyLineInput, _ enoughUntil: String?) -> String {
    if sameUtf16(s.status, "needs_count") { return LINE_NEEDS_COUNT }
    guard let onHand = s.on_hand else { return LINE_NEEDS_COUNT }
    if sameUtf16(s.status, "out") { return LINE_OUT }
    let left = "\(amount(onHand, s.unit)) left"
    if sameUtf16(s.status, "low") {
        guard !s.as_needed, let days = s.days_left else { return "\(LINE_LOW)\(LINE_SEP)\(left)" }
        if days <= 0 { return "\(LINE_LOW)\(LINE_SEP)runs out today" }
        return "\(LINE_LOW)\(LINE_SEP)about \(days) \(days == 1 ? "day" : "days") left"
    }
    if sameUtf16(s.status, "enough") { return "\(left)\(LINE_SEP)\(LINE_ENOUGH)" }
    if sameUtf16(s.status, "paused") { return "\(left)\(LINE_SEP)\(LINE_PAUSED)" }
    if s.beyond_horizon { return "\(left)\(LINE_SEP)\(LINE_BEYOND_HORIZON)" }
    if !s.as_needed, let enoughUntil, !enoughUntil.isEmpty { return "\(left)\(LINE_SEP)enough until \(enoughUntil)" }
    return left
}

/// [supplyLine] over the server's [SupplyOut].
func supplyLine(_ s: SupplyOut, _ enoughUntil: String?) -> String { supplyLine(s.lineInput(), enoughUntil) }

/// The refill / count dialog's description: the item and what is counted, "Metformin · tablets".
func stockDialogDescription(_ name: String, _ unit: String) -> String { "\(name)\(LINE_SEP)\(unitLabel(unit, 2))" }

/// A Home "Running low" row: "{name} · {card line}". Only low and out items are listed, and their
/// lines never carry a date.
func runningLowRowLabel(_ name: String, _ s: SupplyLineInput) -> String { "\(name)\(LINE_SEP)\(supplyLine(s, nil))" }

/// "Last refilled {date}", else "Counted {date}", else nil. Dates arrive preformatted.
func supplyHistoryCaption(_ lastRefill: String?, _ counted: String?) -> String? {
    if let lastRefill, !lastRefill.isEmpty { return "Last refilled \(lastRefill)" }
    if let counted, !counted.isEmpty { return "Counted \(counted)" }
    return nil
}

/// One supply-history row, in the row's OWN unit. An unknown future kind reads its amount
/// (Android's choice: web's switch has no default).
func stockEventLine(_ kind: String, _ quantity: Double, _ unit: String) -> String {
    let q = amount(quantity, unit)
    if sameUtf16(kind, "refill") { return "Refilled +\(q)" }
    if sameUtf16(kind, "count") { return "Counted \(q)" }
    if sameUtf16(kind, "dose_size") { return "Each dose uses \(q)" }
    if sameUtf16(kind, "rebase") { return "Carried over\(LINE_SEP)\(q) on hand" }
    return q
}

/// The accessible name of a history row's remove button (`kind` is "refill" or "count").
func removeStockEventLabel(_ kind: String, _ quantity: Double, _ unit: String, _ date: String) -> String {
    "Remove \(kind) of \(amount(quantity, unit)) on \(date)"
}

/// The in-app alert row title. Never dated: an alert is a standing state, not an event.
func supplyAlertTitle(_ kind: String, _ name: String?) -> String {
    let trimmed = (name ?? "").jsTrim()
    let who = trimmed.isEmpty ? "A medication" : trimmed
    return "\(who) \(sameUtf16(kind, "supply_low") ? "is running low" : "has run out")"
}

/// The OS-notification title: names no item and no date, so nothing about the regimen sits on a lock screen.
func supplyOsTitle(_ kind: String) -> String {
    sameUtf16(kind, "supply_low") ? SUPPLY_COPY.os_title_low : SUPPLY_COPY.os_title_out
}

/// The warn-days field label: 0 reads "Warn me when it runs out".
func warnDaysLabel(_ n: Int) -> String {
    if n == 0 { return WARN_ON_RUN_OUT }
    let days = n == 1 ? "1 day" : "\(n) days"
    return SUPPLY_COPY.field_warn_days.replacingOccurrences(of: "{n} days", with: days, options: .literal)
}

private let MAX_QUANTITY = 100000.0
private let MAX_PER_DOSE = 1000.0
private let MAX_WARN_DAYS = 90.0

private func blank(_ raw: String) -> Bool { raw.jsTrim().isEmpty }

/// A number in [0, max], or nil when it is not one.
private func inRange(_ raw: String, _ max: Double) -> Double? {
    guard let n = parseNumber(raw), n >= 0, n <= max else { return nil }
    return n
}

/// A number in (0, max], or nil.
private func positiveUpTo(_ raw: String, _ max: Double) -> Double? {
    guard let n = parseNumber(raw), n > 0, n <= max else { return nil }
    return n
}

/// The first problem in the supply editor, in field order (on hand, per dose, pack size, warn days,
/// warn left), else nil. [requireOnHand] is true when the save sends a count (tracking starts or the
/// unit changes). A blank pack size or warn-left is allowed: the server defaults them.
func supplyFormError(_ f: SupplyFormFields, _ requireOnHand: Bool) -> String? {
    if blank(f.on_hand) {
        if requireOnHand { return SUPPLY_COPY.err_on_hand_required }
    } else if inRange(f.on_hand, MAX_QUANTITY) == nil {
        return SUPPLY_COPY.err_quantity
    }
    if positiveUpTo(f.per_dose, MAX_PER_DOSE) == nil { return SUPPLY_COPY.err_per_dose }
    if !blank(f.pack_size) && positiveUpTo(f.pack_size, MAX_QUANTITY) == nil { return SUPPLY_COPY.err_pack_size }
    let days = blank(f.warn_days) ? nil : inRange(f.warn_days, MAX_WARN_DAYS)
    guard let days, days == days.rounded(.down) else { return SUPPLY_COPY.err_warn_days }
    if !blank(f.warn_left) && inRange(f.warn_left, MAX_QUANTITY) == nil { return SUPPLY_COPY.err_warn_left }
    return nil
}

/// The refill / count dialog's amount check. A count may be 0; a refill must add something.
func stockQuantityError(_ kind: String, _ raw: String) -> String? {
    if sameUtf16(kind, "refill") {
        return positiveUpTo(raw, MAX_QUANTITY) == nil ? SUPPLY_COPY.err_refill : nil
    }
    return inRange(raw, MAX_QUANTITY) == nil ? SUPPLY_COPY.err_quantity : nil
}

/// nil last, as web's `+Infinity` (two nils tie). Generic, so days compare as integers (no float cast).
private func nullsLast<T: Comparable>(_ a: T?, _ b: T?) -> Int {
    switch (a, b) {
    case (nil, nil): return 0
    case (nil, _): return 1
    case (_, nil): return -1
    case let (x?, y?): return x < y ? -1 : (x > y ? 1 : 0)
    }
}

/// Ordinal (UTF-16 code unit) order, as JS `<` and Kotlin `compareTo` order strings.
private func ordinalCompare(_ a: String, _ b: String) -> Int {
    let x = Array(a.utf16), y = Array(b.utf16)
    if x.elementsEqual(y) { return 0 }
    return x.lexicographicallyPrecedes(y) ? -1 : 1
}

private func isLowOrOut(_ s: SupplementOut) -> Bool {
    guard let status = s.supply?.status else { return false }
    return sameUtf16(status, "low") || sameUtf16(status, "out")
}

/// The "Running low" list: status low or out only; out first, then fewest days left (unknown last),
/// then least on hand (unknown last), then id (ordinal). Returns a new array; ties that remain keep
/// their input order (web's sort is stable; Swift's is not guaranteed to be).
func runningLow(_ items: [SupplementOut]) -> [SupplementOut] {
    let kept = items.enumerated().filter { isLowOrOut($0.element) }
    return kept.sorted { left, right in
        let a = left.element, b = right.element
        let sa = a.supply!, sb = b.supply!
        let out = (sameUtf16(sb.status, "out") ? 1 : 0) - (sameUtf16(sa.status, "out") ? 1 : 0)
        if out != 0 { return out < 0 }
        let d = nullsLast(sa.days_left, sb.days_left)
        if d != 0 { return d < 0 }
        let h = nullsLast(sa.on_hand, sb.on_hand)
        if h != 0 { return h < 0 }
        let id = ordinalCompare(a.id, b.id)
        if id != 0 { return id < 0 }
        return left.offset < right.offset
    }.map(\.element)
}

/// The Home "Running low" rows: [runningLow] order, each labelled [runningLowRowLabel] (web `runningLowRows`).
func runningLowRows(_ items: [SupplementOut]) -> [(SupplementOut, String)] {
    runningLow(items).map { ($0, runningLowRowLabel($0.name, $0.supply!.lineInput())) }
}
