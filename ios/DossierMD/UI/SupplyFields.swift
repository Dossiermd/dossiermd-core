import SwiftUI

/*
 * The add/edit dialog's "Track supply" section
 * and the request it makes. Every quantity is the server's; this only collects settings.
 * TWIN: web components/SupplyFields.tsx ↔ Android ui/SupplyFields.kt — the rules, word for word:
 *  - A new item, or one not tracked when the dialog opened, sends `supply` only while the switch is
 *    on, and then with `on_hand` (required to start tracking).
 *  - A tracked item sends `supply: null` when switched off, nothing while the unit and every setting
 *    still hold the VALUE it opened with ("1.0" is "1"; text typed and put back is no change), and
 *    otherwise ALL five settings (the object replaces what is stored).
 *  - `on_hand` opens on the current amount and is sent only when its value changed and it is not
 *    blank — or when the unit changes, which clears an unchanged count and needs a new one (422
 *    `supply_count_required`). An unchanged count that isn't needed is never checked: the server's
 *    amount can exceed what a person may type (a count plus refills).
 *  - The unit follows the item's form (`defaultSupplyUnit`) until the person picks one.
 *  - Scheduled items show the warn-days field, as-needed items warn-left; the hidden threshold is
 *    sent as the editor opened it (stored, else the default), so a stray edit there never counts.
 *  - Each field's error is `supplyFormError` over that field alone, the others valid.
 *  - A draft host hides the section; its editors then neither check nor send supply.
 * The model above the `// MARK: - View` line is pure (Foundation only), so it runs without a view.
 */

private let SUPPLY_SETTINGS = ["per_dose", "pack_size", "warn_days", "warn_left"]
private let SUPPLY_FIELD_ORDER = ["on_hand"] + SUPPLY_SETTINGS
/// A new item's fields: one unit a dose, warn 7 days ahead; blanks take the server's defaults.
private let NEW_SUPPLY_FIELDS = SupplyFormFields(on_hand: "", per_dose: "1", pack_size: "", warn_days: "7", warn_left: "")
/// Values every check accepts, so one field can be checked on its own.
private let VALID_SUPPLY_FIELDS = SupplyFormFields(on_hand: "0", per_dose: "1", pack_size: "", warn_days: "0", warn_left: "")
/// The server's default warn-left when none is given: this many doses.
private let WARN_LEFT_DOSES = 5.0

fileprivate extension SupplyFormFields {
    subscript(key: String) -> String {
        switch key {
        case "on_hand": return on_hand
        case "per_dose": return per_dose
        case "pack_size": return pack_size
        case "warn_days": return warn_days
        case "warn_left": return warn_left
        default: preconditionFailure("Unknown supply field \(key)")
        }
    }

    func with(_ key: String, _ value: String) -> SupplyFormFields {
        var next = self
        switch key {
        case "on_hand": next.on_hand = value
        case "per_dose": next.per_dose = value
        case "pack_size": next.pack_size = value
        case "warn_days": next.warn_days = value
        case "warn_left": next.warn_left = value
        default: preconditionFailure("Unknown supply field \(key)")
        }
        return next
    }
}

/// The stored supply the editor opened on.
struct SupplyOpened: Hashable {
    let unit: String
    let fields: SupplyFormFields
}

struct SupplyDraft: Hashable {
    /// The "Track how much I have" switch.
    var track: Bool
    /// Nil: follow the item's form until the person picks a unit.
    var unit: String?
    var fields: SupplyFormFields
    /// The stored supply the editor opened on (a tracked item), else nil.
    var opened: SupplyOpened?
}

/// What the request does with supply: leave it out (unchanged / untracked), stop tracking (an
/// explicit JSON null), or send this object (web: undefined / null / object).
enum SupplyBody: Equatable {
    case Omit
    case Stop
    case Track(SupplyIn)

    /// The object to send, for `.Track` only (Kotlin `(body as? SupplyBody.Track)?.supply`).
    var tracked: SupplyIn? {
        if case let .Track(supply) = self { return supply }
        return nil
    }
}

private func decimal(_ n: Double?) -> String { n.map { formatDecimalInput($0) } ?? "" }

/// Kotlin's saturating `Double.toInt()`: truncates toward zero, NaN is 0, and an out-of-range value
/// clamps — Swift's `Int(_:)` traps there instead ("99999999999999999999" days). The bound is 2^63.
private func saturatingInt(_ x: Double) -> Int {
    if x.isNaN { return 0 }
    if x >= 9_223_372_036_854_775_808.0 { return Int.max }
    if x < -9_223_372_036_854_775_808.0 { return Int.min }
    return Int(x)
}

/// The section as it opens: on a tracked item's stored settings and current amount, else off.
func supplyDraft(_ supply: SupplyOut?) -> SupplyDraft {
    guard let supply else { return SupplyDraft(track: false, unit: nil, fields: NEW_SUPPLY_FIELDS, opened: nil) }
    let fields = SupplyFormFields(
        on_hand: decimal(supply.on_hand),
        per_dose: decimal(supply.per_dose),
        pack_size: decimal(supply.pack_size),
        warn_days: "\(supply.warn_days)",
        warn_left: decimal(supply.warn_left)
    )
    return SupplyDraft(track: true, unit: supply.unit, fields: fields, opened: SupplyOpened(unit: supply.unit, fields: fields))
}

private func unitOf(_ d: SupplyDraft, _ form: String?) -> String { d.unit ?? defaultSupplyUnit(form) }

/// A count is needed to start tracking, or when the unit changes.
private func needsCount(_ d: SupplyDraft, _ form: String?) -> Bool {
    guard let opened = d.opened else { return true }
    return !sameUtf16(unitOf(d, form), opened.unit)
}

/// Two field texts hold the same value: the same number, or (when either is no number) the same text.
private func sameValue(_ a: String, _ b: String) -> Bool {
    if let x = parseNumber(a), let y = parseNumber(b) { return x == y }
    return sameUtf16(a.jsTrim(), b.jsTrim())
}

/// The count's value differs from the one the editor opened on (always, for a new item).
private func countChanged(_ d: SupplyDraft) -> Bool {
    guard let opened = d.opened else { return true }
    return !sameValue(d.fields.on_hand, opened.fields.on_hand)
}

/// The fields as sent: the threshold the pattern hides keeps what the editor opened on.
private func sentFields(_ d: SupplyDraft, _ asNeeded: Bool) -> SupplyFormFields {
    let base = d.opened?.fields ?? NEW_SUPPLY_FIELDS
    var fields = d.fields
    if asNeeded { fields.warn_days = base.warn_days } else { fields.warn_left = base.warn_left }
    return fields
}

/// Each field's own problem while tracking is on (none while it is off), keyed by field name.
func supplyFieldErrors(_ d: SupplyDraft, form: String?, asNeeded: Bool) -> [String: String] {
    guard d.track else { return [:] }
    let fields = sentFields(d, asNeeded)
    let required = needsCount(d, form)
    var out: [String: String] = [:]
    for key in SUPPLY_FIELD_ORDER {
        // An unchanged count that isn't needed is not sent, so it is not checked either.
        if key == "on_hand" && !required && !countChanged(d) { continue }
        if let error = supplyFormError(VALID_SUPPLY_FIELDS.with(key, fields[key]), key == "on_hand" && required) {
            out[key] = error
        }
    }
    return out
}

/// Whether the section blocks Save. A hidden section (a draft host's editor) never does —
/// the caller does not ask then.
func supplyBlocksSave(_ d: SupplyDraft, form: String?, asNeeded: Bool) -> Bool {
    !supplyFieldErrors(d, form: form, asNeeded: asNeeded).isEmpty
}

private func optional(_ raw: String) -> Double? { raw.jsTrim().isEmpty ? nil : parseNumber(raw) }

/// The request's `supply`.
func supplyBody(_ d: SupplyDraft, form: String?, asNeeded: Bool) -> SupplyBody {
    guard d.track else { return d.opened != nil ? .Stop : .Omit }
    let unit = unitOf(d, form)
    let fields = sentFields(d, asNeeded)
    if let opened = d.opened, sameUtf16(unit, opened.unit), !countChanged(d),
       SUPPLY_SETTINGS.allSatisfy({ sameValue(fields[$0], opened.fields[$0]) }) {
        return .Omit
    }
    let count = (needsCount(d, form) || countChanged(d)) && !fields.on_hand.jsTrim().isEmpty
    return .Track(SupplyIn(
        unit: unit,
        per_dose: parseNumber(fields.per_dose) ?? 0,
        pack_size: optional(fields.pack_size),
        warn_days: saturatingInt(parseNumber(fields.warn_days) ?? 0),
        warn_left: optional(fields.warn_left),
        on_hand: count ? (parseNumber(fields.on_hand) ?? 0) : nil
    ))
}

/// The section after a unit pick: a new unit needs a new count, so an amount still holding the
/// value the editor opened on (in the old unit) is cleared; a changed amount stays.
func withSupplyUnit(_ d: SupplyDraft, _ next: String) -> SupplyDraft {
    var out = d
    out.unit = next
    if let opened = d.opened, !sameUtf16(next, opened.unit), !countChanged(d) { out.fields.on_hand = "" }
    return out
}

/// The warn-days label's number: what is typed when it is a whole number of days, else the opened value.
private func warnDaysShown(_ d: SupplyDraft) -> Int {
    if let n = parseNumber(d.fields.warn_days), n == n.rounded(.down), n >= 0, n <= 90 { return Int(n) }
    return saturatingInt(parseNumber((d.opened?.fields ?? NEW_SUPPLY_FIELDS).warn_days) ?? 0)
}

// MARK: - View

/// The collapsible section: switch, count, unit, per dose, refill size, the pattern's threshold.
/// Open by default only when the item is tracked.
struct SupplyFields: View {
    let value: SupplyDraft
    let onChange: (SupplyDraft) -> Void
    /// The item's form, which suggests the unit until one is picked.
    let form: String?
    let asNeeded: Bool
    var enabled: Bool = true
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    private func text(_ key: String) -> Binding<String> {
        Binding(
            get: { value.fields[key] },
            set: { raw in
                var next = value
                next.fields = value.fields.with(key, raw)
                onChange(next)
            }
        )
    }

    var body: some View {
        let errors = supplyFieldErrors(value, form: form, asNeeded: asNeeded)
        // A disclosure: VoiceOver hears whether it is open (ExpandSection's Expanded/Collapsed value).
        ExpandSection(SUPPLY_COPY.section_title, defaultOpen: value.track) {
            VStack(alignment: .leading, spacing: 8) {
                ToggleRow(label: SUPPLY_COPY.switch_label, checked: value.track, enabled: enabled) { track in
                    var next = value
                    next.track = track
                    onChange(next)
                }
                if value.track {
                    DecimalField(SUPPLY_COPY.field_on_hand, text: text("on_hand"), enabled: enabled,
                                 error: errors["on_hand"]) { _, _ in }
                    Text(SUPPLY_COPY.field_unit).font(.caption).foregroundStyle(Color.brandMutedFg)
                    ChipRow(options: SUPPLY_UNITS.map { ($0, unitLabel($0, 2)) }, selected: unitOf(value, form)) {
                        onChange(withSupplyUnit(value, $0))
                    }
                    .disabled(!enabled)
                    // Side by side as on web, stacked once large text would squeeze both labels.
                    let layout = dynamicTypeSize.isAccessibilitySize
                        ? AnyLayout(VStackLayout(alignment: .leading, spacing: 8))
                        : AnyLayout(HStackLayout(alignment: .top, spacing: 12))
                    layout {
                        DecimalField(SUPPLY_COPY.field_per_dose, text: text("per_dose"), enabled: enabled,
                                     error: errors["per_dose"], showHint: false) { _, _ in }
                        DecimalField(SUPPLY_COPY.field_pack_size, text: text("pack_size"), enabled: enabled,
                                     error: errors["pack_size"], showHint: false) { _, _ in }
                    }
                    if asNeeded {
                        // The server's default: five doses' worth.
                        let dose = parseNumber(value.fields.per_dose)
                        DecimalField(SUPPLY_COPY.field_warn_left, text: text("warn_left"),
                                     placeholder: dose.flatMap { $0 > 0 ? formatQuantity(WARN_LEFT_DOSES * $0) : nil } ?? "",
                                     enabled: enabled, error: errors["warn_left"], showHint: false) { _, _ in }
                    } else {
                        let problem = errors["warn_days"]
                        VStack(alignment: .leading, spacing: 4) {
                            Field(warnDaysLabel(warnDaysShown(value)), text: text("warn_days"), keyboard: .numberPad)
                                .accessibilityHint(problem ?? "")
                            if let problem {
                                Text(problem)
                                    .font(.caption)
                                    .foregroundStyle(Color.brandDestructive)
                                    .accessibilityHidden(true)
                            }
                        }
                        .disabled(!enabled)
                    }
                }
                MutedText(SUPPLY_COPY.settings_hint)
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.brandBorder, lineWidth: 1))
        }
    }
}
