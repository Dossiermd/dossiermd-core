import SwiftUI

// Port of android ui/LabsScreen.kt — keep in lockstep (see ios/PORTING.md).
//
// Dedicated Lab results screen (mirrors the web LabsPage): the active person's panels —
// chosen with the top-bar person switcher (ActivePerson), like every person-scoped
// screen — with panel-type / abnormal-only filters, the per-analyte trend explorer and
// "Add lab panel" (the trend endpoint is per-person). The panel row,
// trend section and add dialog here are the canonical lab components, shared with the
// person screen's Lab results section.

// Twin: Android ui/LabsScreen.kt AddLabPanelDialog.labNumber; invalid nonblank fields block Save.
func labNumber(_ raw: String) -> Double? {
    guard let value = parseNumber(raw), value.isFinite else { return nil }
    return value
}

// Twin: Android ui/PersistedLabPanelDialog.kt labPanelWriteError and FormWriteState's deadline copy.
func labPanelWriteError(_ error: Error, _ fallback: String) -> String {
    if error is CancellationError || (error as? URLError)?.code == .timedOut { return UNCONFIRMED_WRITE_MESSAGE }
    if isAppLocked(error) { return APP_LOCKED_WRITE_MESSAGE }
    if OfflinePolicy.isTransportFailure(error) { return OFFLINE_WRITE_MESSAGE }
    if let api = error as? ApiError, OfflinePolicy.isApiRejection(api, statusCodes: Set(400...499)) {
        guard let detail = serverDetail(api.body) else { return fallback }
        // A list of refused fields is named here; any other refusal reads as it does everywhere.
        return api.detail == nil ? detail : friendlyWriteError(error, fallback)
    }
    return fallback
}

struct LabsScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var preselectMemberId: String? = nil

    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var catalog: LoadState<LabCatalog> = .loading
    @State private var panels: LoadState<[LabPanelOut]> = .loading
    /// Where the paged panel history stopped; "Load more" advances it.
    @State private var panelsMore = HistoryContinuationState()

    @ObservedObject private var activePerson = ActivePerson.shared
    @State private var panelType = ""
    @State private var abnormalOnly = false
    @State private var refresh = 0
    @State private var labLifetime = UUID()
    @StateObject private var actions = ActionWrites()
    @State private var addOpen = false
    @State private var editPanel: LabPanelOut? = nil
    @State private var confirmDelete: LabPanelOut? = nil
    @Environment(\.currentFeatureSession) private var currentSession

    init(repo: DossierMDRepository, session: Session, preselectMemberId: String? = nil) {
        self.repo = repo
        self.session = session
        self.preselectMemberId = preselectMemberId
    }

    var body: some View {
        let fid = session.activeFamilyId
        let labTicket = labLifetime
        let editable = canEdit(session) // read-only viewers get no write affordances
        let memberList = members.value ?? []
        let cat = catalog.value
        // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
        // "" only while there is no person to show yet.
        let memberId = preselectMemberId ?? activePerson.memberId ?? session.selfMemberId
            ?? memberList.first?.id ?? ""

        ScreenColumn("Lab results") {
            if editable && !memberId.isEmpty {
                Button {
                    addOpen = true
                } label: {
                    Text("Add lab panel").frame(maxWidth: .infinity)
                }
                .buttonStyle(.brandProminent)
            }

            ListState(
                state: panels,
                empty: memberId.isEmpty ? "Add a person first." : "No test results yet for this person.",
                onRetry: { refresh += 1 }
            ) { list in
                let observed: [String] = {
                    var keys: [String] = []
                    for p in list where !keys.contains(p.panel_type) { keys.append(p.panel_type) }
                    return keys
                }()
                FlowLayout(spacing: 8) {
                    if observed.count > 1 {
                        MenuPicker(
                            label: "Panel type",
                            showLabel: false,
                            options: [("", "All panel types")] + observed.map { ($0, panelTypeLabel($0, cat)) },
                            selected: panelType
                        ) { panelType = $0 }
                    }
                    Chip(label: "Abnormal only", selected: abnormalOnly) { abnormalOnly.toggle() }
                }

                SectionCard {
                    let shown = list
                        .filter { panelType.isEmpty || $0.panel_type == panelType }
                        .filter { p in !abnormalOnly || p.results.contains { isAbnormalFlag($0.flag) } }
                        .sorted { $0.collected_on > $1.collected_on }
                    if shown.isEmpty {
                        MutedText("No panels match these filters.")
                    } else {
                        ForEach(shown) { p in
                            LabPanelRow(
                                panel: p,
                                explanationRepo: repo, explanationSession: session,
                                catalog: cat,
                                memberName: nil,
                                // Gated on the catalog: the dialog hydrates ONCE, so
                                // opening before the analytes have loaded would turn
                                // every known analyte into a free-text custom row.
                                onEdit: editable && cat != nil ? { editPanel = p } : nil,
                                onDelete: editable ? { confirmDelete = p } : nil
                            )
                        }
                    }
                    HistoryContinuation(rows: $panels, state: $panelsMore, idOf: { $0.id }) { cursor in
                        try await repo.api.labPanelHistory(fid, memberId: memberId, cursor: cursor)
                    }
                }
                if !memberId.isEmpty, list.contains(where: { !$0.results.isEmpty }) {
                    SectionCard {
                        // Per-analyte trend across the selected person's panels.
                        LabTrendSection(
                            repo: repo,
                            familyId: fid,
                            session: session,
                            memberId: memberId,
                            panels: list,
                            catalog: cat,
                            refresh: refresh
                        )
                    }
                }
                MedicalDisclaimer(LAB_DISCLAIMER)
            }
        }
        .actionWriteErrors(actions)
        .consumeQuickAdd("lab") { if editable && !memberId.isEmpty { addOpen = true } }
        .loadTask(id: fid, session: session, flags: ["labs"], into: $members) { try await repo.api.members(fid) }
        .loadTask(id: fid, session: session, flags: ["labs"], into: $catalog) { try await repo.api.labCatalog(fid) }
        .loadTask(id: "\(fid)|\(memberId)|\(refresh)", session: session, flags: ["labs"], into: $panels) {
            // Never the household-wide list: with no person yet there is nothing to show.
            if memberId.isEmpty { return [LabPanelOut]() }
            let window = try await repo.api.labPanelHistory(fid, memberId: memberId)
            await MainActor.run { if !Task.isCancelled { panelsMore = HistoryContinuationState(window) } }
            return window.items
        }
        .onChange(of: "\(session.featureReadKey(["labs"]))|\(memberId)") { _, _ in
            labLifetime = UUID()
            addOpen = false; editPanel = nil; confirmDelete = nil
        }
        .onDisappear { labLifetime = UUID() }
        .background {
            AddLabPanelDialog(repo: repo, familyId: fid, isPresented: $addOpen, 
                memberId: memberId,
                catalog: cat,
                onDismiss: { addOpen = false },
                onSave: { create, createKey in
                    // A throw keeps the form open with its rows, for a retry under the same key.
                    try session.assertCurrentRead(["labs"], currentSession: currentSession)
                    guard session.canEdit, labTicket == labLifetime else { throw CancellationError() }
                    _ = try await repo.api.createLabPanel(fid, idempotencyKey: createKey, bodyJson: formWriteBody(create))
                    try formWriteCheckCurrent(repo)
                    try session.assertCurrentRead(["labs"], currentSession: currentSession)
                    guard labTicket == labLifetime else { throw CancellationError() }
                    addOpen = false
                    refresh += 1
                }
            )
            .id("\(session.featureReadKey(["labs"]))|\(memberId)")
        }
        .sheet(item: $editPanel, onDismiss: { labLifetime = UUID() }) { p in
            AddLabPanelDialog(repo: repo, familyId: fid, 
                memberId: p.member_id,
                catalog: cat,
                onDismiss: { editPanel = nil },
                // Edit mode saves through onUpdate (PATCH); the create callback is never reached.
                onSave: { _, _ in },
                panel: p,
                onUpdate: { update in
                    // A throw keeps the edit open with its reason instead of closing as if saved.
                    try session.assertCurrentWrite(["labs"], currentSession: currentSession)
                    guard labTicket == labLifetime, editPanel?.id == p.id else { throw CancellationError() }
                    _ = try await repo.api.updateLabPanel(fid, p.id, update)
                    try session.assertCurrentRead(["labs"], currentSession: currentSession)
                    guard labTicket == labLifetime, editPanel?.id == p.id else { throw CancellationError() }
                    editPanel = nil
                    refresh += 1
                }
            )
        }
        .alert(
            "Delete “\(confirmDelete?.panel_name ?? "")”?",
            isPresented: Binding(get: { confirmDelete != nil }, set: { if !$0 { confirmDelete = nil } }),
            presenting: confirmDelete
        ) { p in
            Button("Delete", role: .destructive) {
                actions.run("panel|\(p.id)", "Could not delete this panel. Try again.", deleting: true) {
                    try await repo.api.deleteLabPanel(fid, p.id)
                } onDone: { refresh += 1 }
            }
            Button("Cancel", role: .cancel) {}
        } message: { _ in
            Text("This removes the panel and all its results. This can't be undone.")
        }
    }

    private func panelTypeLabel(_ key: String, _ cat: LabCatalog?) -> String {
        cat?.panels.first { $0.key == key }?.label ?? humanizeAnalyte(key)
    }
}

// --- shared lab components (canonical home; also used by the person screen) ----

/// Abnormal = anything the server flagged other than normal/indeterminate (web `isAbnormal` twin).
func isAbnormalFlag(_ flag: String) -> Bool { flag != "normal" && flag != "indeterminate" }

/// A custom analyte has no catalog entry, so its key IS its label — but a raw slug
/// (`hep_c_ab`) must never reach the screen or an accessible name. TWIN: web
/// `humanizeAnalyte` in `web/src/lib/labs.ts`, Android `humanizeAnalyte`.
func humanizeAnalyte(_ key: String) -> String {
    let s = key.replacingOccurrences(of: "_", with: " ")
    guard let first = s.first else { return s }
    return String(first).uppercased() + s.dropFirst()
}

struct LabPanelRow: View {
    let panel: LabPanelOut
    var explanationRepo: DossierMDRepository? = nil
    var explanationSession: Session? = nil
    var catalog: LabCatalog? = nil
    var memberName: String? = nil
    var onEdit: (() -> Void)? = nil
    var onDelete: (() -> Void)? = nil
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        let labelOf = analyteLabeler(catalog)
        let abnormal = panel.results.filter { isAbnormalFlag($0.flag) }.count
        VStack(spacing: 0) {
            if let explanationRepo { RecordExplanationButton(repo: explanationRepo, session: explanationSession, source: SourceRef(id: panel.id, kind: .lab_panel)) }
            VStack(alignment: .leading, spacing: 4) {
                HStack {
                    Text(panel.panel_name)
                        .font(.body)
                        .fontWeight(.medium)
                    if panel.fasting { MutedText("· Fasting") }
                    if onEdit != nil || onDelete != nil { Spacer(minLength: 0) }
                    if let onEdit {
                        Button(action: onEdit) {
                            Image(systemName: "pencil")
                                .foregroundStyle(Color.brandMutedFg)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Edit panel")
                    }
                    if let onDelete {
                        Button(action: onDelete) {
                            Image(systemName: "trash")
                                .foregroundStyle(Color.brandMutedFg)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Remove panel")
                    }
                }
                MutedText(
                    [
                        memberName,
                        panel.collected_on,
                        panel.lab_name,
                        abnormal > 0 ? "\(abnormal) abnormal" : nil,
                    ].compactMap { $0 }.joined(separator: " · ")
                )
                ForEach(panel.results) { res in
                    let value = Text(labValue(res))
                        .font(.subheadline)
                        .fontWeight(res.flag == "normal" ? .regular : .semibold)
                    let tag = labFlagTone(res.flag).map {
                        Pill(text: flagLabel(res.flag), tone: $0, foreground: Color.brandForeground)
                    }
                    if typeSize.isAccessibilitySize {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(labelOf(res.analyte)).font(.subheadline)
                            value
                            tag
                        }
                        .padding(.top, 4)
                    } else {
                        HStack(spacing: 8) {
                            Text(labelOf(res.analyte)).font(.subheadline)
                            Spacer(minLength: 0)
                            value
                            tag
                        }
                        .padding(.top, 4)
                    }
                }
                if let notes = panel.notes, !notes.isEmpty { MutedText(notes) }
            }
            .padding(.vertical, 8)
            .frame(maxWidth: .infinity, alignment: .leading)
            Divider().overlay(Color.brandBorder)
        }
    }
}

/// Map an analyte key to its friendly catalog label (else humanise the key).
private func analyteLabeler(_ catalog: LabCatalog?) -> (String) -> String {
    let byKey = Dictionary(
        (catalog?.analytes ?? []).map { ($0.key, $0.label) },
        uniquingKeysWith: { _, b in b }
    )
    return { key in byKey[key] ?? humanizeAnalyte(key) }
}

// TWIN: Android LabsScreen.kt labValueText / LabPanelDetail.kt labResultNumber.
func labValue(_ res: LabResultOut, _ locale: String? = nil) -> String {
    let v = res.value.map { formatLabValue(res.analyte, $0, res.unit, locale: locale) } ?? res.value_text ?? "—"
    let unit = res.unit.map { " \($0)" } ?? ""
    return "\(v)\(unit)"
}

/// The tag's tone, or nil for a result that needs no tag. TWIN: Android LabsScreen.kt `labFlagTone`.
private func labFlagTone(_ flag: String) -> Tone? {
    switch flag {
    case "critical", "critical_low", "critical_high": return .CLAY
    case "high", "low", "abnormal": return .OCHRE
    default: return nil
    }
}

// MARK: - Unit conversion (trend charts)
//
// TWIN: Python app/services/lab_units.py ↔ web/src/lib/labs.ts ↔ Android ui/LabsScreen.kt
// ↔ iOS Screens/LabsScreen.swift (normaliser / table / canonicalUnit / convertLabValue). The factors are clinically critical — keep them
// byte-identical, never re-derive them.
//
// A trend must never plot two units on one axis: HbA1c recorded as 6.2 % then 42 mmol/mol drew
// a steeply RISING line on an axis labelled "%", when 42 mmol/mol IS 6.0 % — an improvement
// rendered as a sixfold deterioration. Only conversions that actually occur between real lab
// report conventions are listed; an unknown unit is NEVER coerced (the point is excluded and
// the exclusion is stated).

/// One analyte's canonical unit + the converters INTO it, keyed by the other unit.
private struct LabUnitTable {
    let canonical: String
    let from: [String: (Double) -> Double]
}

/// `divisor` converts the non-canonical unit INTO the canonical one by division.
private func mgdl(_ divisor: Double) -> (Double) -> Double {
    return { v in v / divisor }
}

/// IFCC (mmol/mol) -> DCCT/NGSP (%).
private let ifccToPercent: (Double) -> Double = { v in v / 10.929 + 2.15 }

private let LAB_UNIT_CONVERSIONS: [String: LabUnitTable] = [
    "hba1c": LabUnitTable(canonical: "%", from: ["mmol/mol": ifccToPercent]),
    // Lipids: mg/dL -> mmol/L
    "total_cholesterol": LabUnitTable(canonical: "mmol/L", from: ["mg/dl": mgdl(38.67)]),
    "ldl": LabUnitTable(canonical: "mmol/L", from: ["mg/dl": mgdl(38.67)]),
    "hdl": LabUnitTable(canonical: "mmol/L", from: ["mg/dl": mgdl(38.67)]),
    "triglycerides": LabUnitTable(canonical: "mmol/L", from: ["mg/dl": mgdl(88.57)]),
    "glucose_fasting": LabUnitTable(canonical: "mmol/L", from: ["mg/dl": mgdl(18.016)]),
    "glucose_random": LabUnitTable(canonical: "mmol/L", from: ["mg/dl": mgdl(18.016)]),
    "creatinine": LabUnitTable(canonical: "µmol/L", from: ["mg/dl": mgdl(1 / 88.4)]),
    "bilirubin": LabUnitTable(canonical: "µmol/L", from: ["mg/dl": mgdl(1 / 17.1)]),
    "calcium": LabUnitTable(canonical: "mmol/L", from: ["mg/dl": mgdl(4.0)]),
    "hemoglobin": LabUnitTable(canonical: "g/L", from: ["g/dl": mgdl(0.1)]),
]

/// Lookup only: Unicode whitespace and recognised micro prefixes, never dimensions or U/L.
func normaliseLabUnit(_ unit: String?) -> String {
    let whitespace = CharacterSet.whitespacesAndNewlines.union(CharacterSet(charactersIn: "\u{001c}\u{001d}\u{001e}\u{001f}\u{0085}\u{feff}"))
    let token = (unit ?? "").lowercased().unicodeScalars.filter { !whitespace.contains($0) }
    return String(String.UnicodeScalarView(token))
        .replacingOccurrences(of: "μ", with: "µ")
        .replacingOccurrences(of: "(^|/)u(?=(?:mol|g|iu|l)(?:$|[/·^]))", with: "$1µ", options: .regularExpression)
}

/// The unit an analyte's trend should be plotted in — the catalog's canonical unit when we
/// know how to convert into it, else whichever unit the series already agrees on.
func canonicalUnit(_ analyte: String, _ units: [String?]) -> String? {
    if let table = LAB_UNIT_CONVERSIONS[analyte] { return table.canonical }
    var present: [String] = []
    for u in units {
        let n = normaliseLabUnit(u)
        if !n.isEmpty && !present.contains(n) { present.append(n) }
    }
    guard present.count == 1 else { return nil }
    for u in units where normaliseLabUnit(u) == present[0] { return u }
    return nil
}

struct LabTrendSeries {
    let unit: String?
    let newest: LabTrendPoint?
    let points: [(point: LabTrendPoint, value: Double)]
    let converted: Int
    let excluded: Int
}

/// TWIN: web/src/lib/labs.ts ↔ Android ui/LabsScreen.kt.
/// Order by date, plain-text panel ID, then input analyte position (sort a copy).
/// Without a conversion table the newest numeric unit wins;
/// even a unitless axis must exclude points carrying another unit.
func labTrendSeries(_ analyte: String, _ series: [LabTrendPoint]) -> LabTrendSeries {
    let numeric = series.enumerated().filter { $0.element.value != nil }.sorted { a, b in
        if a.element.collected_on != b.element.collected_on { return a.element.collected_on < b.element.collected_on }
        if a.element.panel_id != b.element.panel_id { return a.element.panel_id < b.element.panel_id }
        return a.offset < b.offset
    }.map { $0.element }
    let newest = numeric.last
    let newestUnit = newest?.unit
    let unit = canonicalUnit(analyte, []) ?? (normaliseLabUnit(newestUnit).isEmpty ? nil : newestUnit)
    var points: [(point: LabTrendPoint, value: Double)] = []
    var converted = 0
    var excluded = 0
    for point in numeric {
        guard let raw = point.value else { continue }
        let value = normaliseLabUnit(unit).isEmpty && !normaliseLabUnit(point.unit).isEmpty
            ? nil : convertLabValue(analyte, raw, point.unit, unit)
        guard let value else { excluded += 1; continue }
        if value != raw { converted += 1 }
        points.append((point, value))
    }
    return LabTrendSeries(unit: unit, newest: newest, points: points, converted: converted, excluded: excluded)
}

/// Convert one value into `target`. `nil` = we don't know how, so the caller must EXCLUDE the
/// point rather than plot a number in the wrong unit.
func convertLabValue(_ analyte: String, _ value: Double, _ from: String?, _ target: String?) -> Double? {
    let f = normaliseLabUnit(from)
    let t = normaliseLabUnit(target)
    if t.isEmpty || f == t { return value }
    if f.isEmpty { return nil } // unit-less point in a united series — can't vouch for it
    guard let table = LAB_UNIT_CONVERSIONS[analyte] else { return nil }
    if normaliseLabUnit(table.canonical) != t { return nil }
    return table.from.first { normaliseLabUnit($0.key) == f }.map { $0.value(value) }
}

// TWIN: Python app/services/lab_units.py (conversion only) ↔ web/src/lib/labs.ts
// ↔ Android ui/LabsScreen.kt ↔ iOS Screens/LabsScreen.swift. The backend never rounds.
/// Presentation only; unknown analytes/units retain precision after clearing binary noise.
func formatLabValue(_ analyte: String, _ value: Double?, _ unit: String?, locale: String? = nil) -> String {
    guard let value, value.isFinite else { return "—" }
    let token = normaliseLabUnit(unit)
    let table = LAB_UNIT_CONVERSIONS[analyte]
    let recognised = table.map {
        normaliseLabUnit($0.canonical) == token || $0.from.keys.contains { normaliseLabUnit($0) == token }
    } ?? false
    let fixed = recognised && analyte == "hba1c"
    let decimals = fixed ? (token == "%" ? 1 : 0) : (recognised ? 2 : 10)
    guard var decimal = Decimal(string: String(value), locale: Locale(identifier: "en_US_POSIX")) else { return "—" }
    var rounded = Decimal()
    NSDecimalRound(&rounded, &decimal, decimals, .plain)
    let numberLocale: Locale
    if let locale {
        // Foundation accepts malformed identifiers; validate explicit BCP-47 tags first.
        let tagPattern = "^[A-Za-z]{2,8}(?:-[A-Za-z]{4})?(?:-(?:[A-Za-z]{2}|[0-9]{3}))?"
            + "(?:-(?:[A-Za-z0-9]{5,8}|[0-9][A-Za-z0-9]{3}))*"
            + "(?:-[0-9A-WY-Za-wy-z](?:-[A-Za-z0-9]{2,8})+)*(?:-[xX](?:-[A-Za-z0-9]{1,8})+)?$"
        let valid = locale.range(of: tagPattern, options: .regularExpression) != nil
        numberLocale = Locale(identifier: valid ? locale : "en-GB")
    } else {
        numberLocale = .current
    }
    let formatter = NumberFormatter()
    formatter.locale = numberLocale
    formatter.numberStyle = .decimal
    formatter.usesGroupingSeparator = false
    formatter.minimumFractionDigits = fixed ? decimals : 0
    formatter.maximumFractionDigits = decimals
    formatter.roundingMode = .halfUp
    return formatter.string(from: NSDecimalNumber(decimal: rounded == 0 ? Decimal(0) : rounded)) ?? "—"
}

/// A catalogue range stated in `unit`, or nil when it cannot be stated there: the unit is blank,
/// or neither side converts. Each side converts only the way `convertLabValue` does; a side that
/// doesn't is nil. The review seed feeds it to `seedRange`, and a row whose range is still
/// suggested re-derives it through this on every unit change (`LabRow.withUnit`).
/// TWIN: web/src/lib/labs.ts ↔ Android ui/LabsScreen.kt `suggestedRangeIn`; vectors
/// `suggested_range_in` in tests/fixtures/lab_reference_ranges_v1.json.
func suggestedRangeIn(_ analyte: String, _ catalogLow: Double?, _ catalogHigh: Double?, _ catalogUnit: String?, _ unit: String?) -> LabRangeBounds? {
    if normaliseLabUnit(unit).isEmpty { return nil }
    let low = catalogLow.flatMap { convertLabValue(analyte, $0, catalogUnit, unit) }
    let high = catalogHigh.flatMap { convertLabValue(analyte, $0, catalogUnit, unit) }
    if low == nil && high == nil { return nil }
    return LabRangeBounds(low: low, high: high)
}

/// States what the chart did to the numbers, or nil when it did nothing. Silent conversion is
/// how the mixed-unit bug hid for so long, so both the conversion AND any excluded point are
/// said out loud. TWIN: Python app/services/lab_units.py (conversion only) ↔ web/src/lib/labs.ts
/// ↔ Android ui/LabsScreen.kt ↔ iOS Screens/LabsScreen.swift (client note copy).
func unitNote(_ converted: Int, _ excluded: Int, _ unit: String?) -> String? {
    if converted == 0 && excluded == 0 { return nil }
    var parts: [String] = []
    if converted > 0 {
        parts.append("\(converted) result\(converted == 1 ? "" : "s") converted to \(unit ?? "")")
    }
    if excluded > 0 {
        let verb = excluded == 1 ? "is" : "are"
        parts.append("\(excluded) result\(excluded == 1 ? "" : "s") in another unit \(verb) not shown")
    }
    return parts.joined(separator: " · ") + "."
}

// MARK: - Each result with its own range on the trend
//
// A trend used to
// shade the NEWEST result's range across every result, so one lab's range judged another lab's
// results. Now a shared band is drawn only when every plotted result carries the same range;
// otherwise each result is drawn with its own.
// TWIN: web/src/lib/labs.ts ↔ Android ui/LabsScreen.kt ↔ iOS Screens/LabsScreen.swift
// (`LabPointRange`, `labTrendPointRanges`, `labTrendRanges` and the copy below); vectors
// `trend_ranges` and strings `copy` in tests/fixtures/lab_reference_ranges_v1.json.

let RANGES_DIFFER_NOTE =
    "These results have different reference ranges, so each one is shown with its own."
/// Appended to the chart's text alternative whenever a per-result range is drawn, and shown as
/// the visible caption when per-result ranges do not differ (no other note explains them).
let PER_POINT_RANGES_SPOKEN = "Each result is shown with its own reference range."
let REFERENCE_BAND_LABEL = "reference range"
/// A shared band built from our suggestion is never captioned as the report's range.
let SUGGESTED_BAND_LABEL = "suggested range"
let SOME_SUGGESTED_NOTE = "These include suggested ranges, which were not printed on a report."

/// One plotted result's range in the axis unit. `suggested` = the result's `ref_source` is
/// `"suggested"`; a missing source (an older result) is not.
struct LabPointRange: Equatable {
    let low: Double?
    let high: Double?
    let suggested: Bool
}

/// A range's bounds (Android uses a `Pair`); a band's are both set.
struct LabRangeBounds: Equatable {
    let low: Double?
    let high: Double?
}

/// What a trend draws: one `band` when every plotted result shares one two-sided range, else
/// `perPoint` (each result's own bounds, or nil for a result without a range, in plot order).
/// `differ` = two plotted results disagree; `suggested` = a result with a range is suggested.
struct LabTrendRanges: Equatable {
    let band: LabRangeBounds?
    let perPoint: [LabRangeBounds?]?
    let differ: Bool
    let suggested: Bool
}

/// Each PLOTTED point's own range, converted into the plot unit exactly like its value. A bound
/// that cannot be converted — or one carrying a unit on a unitless axis — is nil, so it draws
/// nothing rather than a range in the wrong unit.
func labTrendPointRanges(_ analyte: String, _ plot: LabTrendSeries) -> [LabPointRange] {
    let axisless = normaliseLabUnit(plot.unit).isEmpty
    return plot.points.map { entry in
        let point = entry.point
        func bound(_ v: Double?) -> Double? {
            guard let v, !(axisless && !normaliseLabUnit(point.unit).isEmpty) else { return nil }
            return convertLabValue(analyte, v, point.unit, plot.unit)
        }
        return LabPointRange(low: bound(point.ref_low), high: bound(point.ref_high), suggested: point.ref_source == "suggested")
    }
}

/// Conversion noise is not a different range.
private func sameBound(_ a: Double?, _ b: Double?) -> Bool {
    guard let a, let b else { return a == nil && b == nil }
    return abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))
}

private func hasBound(_ r: LabPointRange) -> Bool { r.low != nil || r.high != nil }

/// A range's identity is (low, high, suggested): a suggested range is never "the same" as a
/// printed or typed one, even with the same numbers. A point without a range has no source.
private func sameRange(_ a: LabPointRange, _ b: LabPointRange) -> Bool {
    sameBound(a.low, b.low) && sameBound(a.high, b.high)
        && (hasBound(a) && a.suggested) == (hasBound(b) && b.suggested)
}

func labTrendRanges(_ ranges: [LabPointRange]) -> LabTrendRanges {
    guard let first = ranges.first, ranges.contains(where: hasBound) else {
        return LabTrendRanges(band: nil, perPoint: nil, differ: false, suggested: false)
    }
    let suggested = ranges.contains { hasBound($0) && $0.suggested }
    let differ = ranges.contains { !sameRange($0, first) }
    if !differ, let low = first.low, let high = first.high {
        return LabTrendRanges(band: LabRangeBounds(low: low, high: high), perPoint: nil, differ: differ, suggested: suggested)
    }
    return LabTrendRanges(
        band: nil,
        perPoint: ranges.map { hasBound($0) ? LabRangeBounds(low: $0.low, high: $0.high) : nil },
        differ: differ,
        suggested: suggested
    )
}

/// One analyte trend as the shared chart receives it: the plotted points (value over time, keyed
/// by the RESULT id — one panel can hold the analyte twice on one date, so the panel id cannot
/// tell two results apart), what the trend draws, and each point's own range keyed by that SAME
/// id (empty when one band is drawn). TWIN: Android `labTrendChart`, web `LabTrendBox`.
struct LabTrendChart {
    let points: [MeasurementOut]
    let ranges: LabTrendRanges
    let pointRanges: [String: LabPointRange]
}

func labTrendChart(_ analyte: String, memberId: String, _ plot: LabTrendSeries) -> LabTrendChart {
    let points = plot.points.map { entry in
        MeasurementOut(
            id: entry.point.id,
            member_id: memberId,
            metric_type: analyte,
            unit: plot.unit,
            measured_at: civilNoonIso(entry.point.collected_on),
            value: entry.value
        )
    }
    let pointRanges = labTrendPointRanges(analyte, plot)
    let ranges = labTrendRanges(pointRanges)
    // Last wins on a repeated id, as Android's `associate` and web's `Object.fromEntries` do.
    let keyed: [String: LabPointRange] = ranges.perPoint == nil ? [:]
        : Dictionary(zip(points.map { $0.id }, pointRanges), uniquingKeysWith: { _, last in last })
    return LabTrendChart(points: points, ranges: ranges, pointRanges: keyed)
}

/// Per-analyte trend across panels: an analyte picker (the analytes actually present
/// in this person's panels) + a line chart, reusing the shared MeasurementChart.
struct LabTrendSection: View {
    let repo: DossierMDRepository
    let familyId: String
    let session: Session
    let memberId: String
    let panels: [LabPanelOut]
    var catalog: LabCatalog? = nil
    /// When set (condition hub), restrict the analyte chips to this condition's relevant ones.
    var restrictTo: [String]? = nil
    /// The parent screen's reload counter — folded into the trend fetch so adding/deleting a
    /// panel (which bumps it) re-runs the analyte trend, not just the panel list + chips.
    var refresh: Int = 0

    @State private var selected: String? = nil
    /// Lab tests are often months apart, so the trend starts on every result.
    @State private var range = TimeRangeSel(preset: "all")
    @State private var trend: LoadState<[LabTrendPoint]> = .loading
    /// Where the paged trend stopped; older results load on request.
    @State private var trendMore = HistoryContinuationState()

    init(
        repo: DossierMDRepository,
        familyId: String,
        session: Session,
        memberId: String,
        panels: [LabPanelOut],
        catalog: LabCatalog? = nil,
        restrictTo: [String]? = nil,
        refresh: Int = 0
    ) {
        self.repo = repo
        self.familyId = familyId
        self.session = session
        self.memberId = memberId
        self.panels = panels
        self.catalog = catalog
        self.restrictTo = restrictTo
        self.refresh = refresh
    }

    var body: some View {
        let labelOf = analyteLabeler(catalog)
        let present: [String] = {
            var keys: [String] = []
            for p in panels {
                for r in p.results where !keys.contains(r.analyte) { keys.append(r.analyte) }
            }
            if let restrictTo { keys = keys.filter { restrictTo.contains($0) } }
            return keys
        }()
        if session.flag("labs"), !present.isEmpty {
            let active = selected.flatMap { present.contains($0) ? $0 : nil } ?? present[0]
            VStack(spacing: 0) {
                VStack(alignment: .leading, spacing: 8) {
                    MutedText("Trend")
                    // Adapt the analyte's points into the shape MeasurementChart renders (value
                    // over time). A series may span units — a lab switching HbA1c from % (DCCT)
                    // to mmol/mol (IFCC) is the common real case — so normalise into ONE
                    // canonical unit, name it on the axis, and EXCLUDE (never coerce) a point we
                    // can't convert, saying so underneath.
                    // Merged pages are re-sorted oldest → newest.
                    let series = labTrendSeries(active, sortTrendPoints(trend.value ?? []))
                    // Each plotted result's OWN range, converted alongside its value (a range left
                    // in the source unit is worse than none). One shared range is a band; otherwise
                    // each result is drawn with its own, so one report's range never judges another
                    // report's result. Ranges are keyed by the same result id
                    // the chart point carries.
                    let chart = labTrendChart(active, memberId: memberId, series)
                    let ranges = chart.ranges
                    FlowLayout(spacing: 8) {
                        MenuPicker(
                            label: "Result",
                            showLabel: false,
                            options: present.map { ($0, labelOf($0)) },
                            selected: active
                        ) { selected = $0 }
                        if chart.points.count >= 2 { RangeMenu(value: range) { range = $0 } }
                    }
                    if chart.points.count < 2 {
                        MutedText("Add another \(labelOf(active)) result to see a trend.")
                    } else {
                        MeasurementChart(
                            points: chart.points,
                            range: range,
                            refLow: ranges.band?.low,
                            refHigh: ranges.band?.high,
                            refLabel: ranges.suggested ? SUGGESTED_BAND_LABEL : REFERENCE_BAND_LABEL,
                            pointRanges: chart.pointRanges,
                            yLabel: series.unit.map { "\(labelOf(active)) (\($0))" } ?? labelOf(active),
                            formatValue: { formatLabValue(active, $0, series.unit) },
                            trendCaption: true,
                            dateOnly: true
                        )
                    }
                    if let note = unitNote(series.converted, series.excluded, series.unit) {
                        MutedText(note)
                    }
                    // Whiskers always carry a caption: why they differ, or (one shared one-sided
                    // range) simply what they are. TWIN: web LabTrendBox / Android LabTrendSection.
                    if chart.points.count >= 2, ranges.perPoint != nil {
                        MutedText(ranges.differ ? RANGES_DIFFER_NOTE : PER_POINT_RANGES_SPOKEN)
                        if ranges.suggested {
                            MutedText(SOME_SUGGESTED_NOTE)
                        }
                    }
                    HistoryContinuation(rows: $trend, state: $trendMore, idOf: { $0.id }) { [repo, familyId, memberId] cursor in
                        try await repo.api.analyteTrendHistory(familyId, memberId: memberId, analyte: active, cursor: cursor)
                    }
                }
                .padding(.vertical, 4)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .loadTask(id: "\(familyId)|\(memberId)|\(active)|\(refresh)", session: session, flags: ["labs"], into: $trend) {
                guard familyId == session.activeFamilyId else { throw CancellationError() }
                let window = try await repo.api.analyteTrendHistory(familyId, memberId: memberId, analyte: active)
                await MainActor.run { if !Task.isCancelled { trendMore = HistoryContinuationState(window) } }
                return window.items
            }
        }
    }
}

// --- add lab panel (write) -------------------------------------------------

/// One editable analyte row in the add-panel form.
private struct LabRow {
    var key: String
    var label: String
    /// A "text" row is a qualitative result — Positive/Negative/REACTIVE — which has no number
    /// and is compared to an expected TEXT rather than a numeric range.
    var kind: String = "number"
    /// The numeric value as typed, or (for a text row) the text result itself.
    var value: String = ""
    var unit: String = ""
    var refLow: String = ""
    var refHigh: String = ""
    var refText: String = ""
    /// Carried purely so editing round-trips it: there is no notes input on a row, and a save
    /// replaces the panel's results wholesale, so a field not held here is deleted.
    var notes: String = ""
    var loinc: String? = nil
    var custom: Bool = false
    /// For a CUSTOM row loaded from an existing panel: the analyte key it came in with. The row
    /// displays a humanised version of that key, and humanise->slug is not the identity for every
    /// key the API accepts (`a__b` shows as "A  b" and would re-slug to `a_b`), so re-deriving the
    /// key on save could rename the analyte — forking its trend — without the user touching it.
    var originalAnalyte: String = ""
    /// Where the range came from ("report" | "user" | "suggested"), or nil — never inferred for an
    /// old result. Any edit to a range field makes it "user". TWIN: Android LabRow.refSource.
    var refSource: String? = nil
    /// The "Flag on the report" choice; nil = Not marked. Sent as `flag`.
    var reportFlag: String? = nil
    /// A review row only: the report prints a range or flag the parser couldn't read.
    var rangeUnread = false

    /// A number row has a range when either bound parses; a text row when it has an expected text.
    var hasRange: Bool {
        if kind == "text" { return !refText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
        return labNumber(refLow) != nil || labNumber(refHigh) != nil
    }

    /// A typed range is the person's own; an edit that changes nothing keeps the source.
    /// TWIN: Android LabRow.withRange.
    func withRange(low: String? = nil, high: String? = nil, text: String? = nil) -> LabRow {
        let nextLow = low ?? refLow, nextHigh = high ?? refHigh, nextText = text ?? refText
        if nextLow == refLow && nextHigh == refHigh && nextText == refText { return self }
        var next = self
        next.refLow = nextLow; next.refHigh = nextHigh; next.refText = nextText
        next.refSource = "user"
        next.rangeUnread = false
        return next
    }

    /// A suggestion holds only in a unit it can be stated in: while the range is still ours, a unit
    /// edit re-derives it from the row's catalogue entry (`suggestedRangeIn`); in a unit it can't be
    /// stated in, its bounds are blanked but the row stays suggested — it is sent as no range (the
    /// source goes out only with a range, `hasRange`), and returning to a unit it can be stated in
    /// restores it. A printed or typed range is the person's and stays as entered.
    /// TWIN: web AddLabPanelDialog `withUnit` ↔ Android LabRow.withUnit.
    func withUnit(_ unit: String, _ known: AnalyteCatalogEntry?) -> LabRow {
        var next = self
        next.unit = unit
        if refSource != "suggested" || kind == "text" { return next }
        let range = known.flatMap { suggestedRangeIn(key, $0.ref_low, $0.ref_high, $0.unit, unit) }
        next.refLow = range?.low.map { formatDecimalInput($0) } ?? ""
        next.refHigh = range?.high.map { formatDecimalInput($0) } ?? ""
        return next
    }
}

func slugAnalyte(_ s: String) -> String {
    s.trimmingCharacters(in: .whitespaces)
        .lowercased()
        .replacingOccurrences(of: "[^a-z0-9]+", with: "_", options: .regularExpression)
        .trimmingCharacters(in: CharacterSet(charactersIn: "_"))
}

// MARK: - Flag derivation
//
// TWIN: `web/src/lib/labs.ts` (autoFlag / computeQualitativeFlag / rowFlag),
// Android `ui/LabsScreen.kt`, and `app/services/lab.py`. Keep the token set and the ordering
// byte-identical. Shared vectors: tests/fixtures/lab_reference_ranges_v1.json (`row_flag`).
//
// These exist ONLY for the live preview while the user types, before anything is saved. A
// STORED flag is never re-derived on a client: the server resolves it on read (it holds the
// user-override channel — the report's own flag) and every surface renders that.

/// Tokens a qualitative reference uses to mean "nothing found".
private let qualitativeNegative: Set<String> = [
    "negative", "non reactive", "nonreactive", "not reactive", "not detected",
    "none detected", "no growth", "absent", "nil", "none", "normal",
]

private func normQualitative(_ s: String) -> String {
    s.lowercased()
        .replacingOccurrences(of: "[^a-z0-9]+", with: " ", options: .regularExpression)
        .trimmingCharacters(in: .whitespaces)
}

/// After normalisation "<0.5" reads "0 5" — a numeric pair belongs in value/ref_low/ref_high.
private func isNumericToken(_ s: String) -> Bool {
    s.range(of: "^\\d+( \\d+)*$", options: .regularExpression) != nil
}

/// Flag a text result against a text reference. A REACTIVE serology against "Non-reactive" has
/// no numeric value at all, so it must never fall through to `normal`; anything not safely
/// decidable is `indeterminate`.
func computeQualitativeFlag(_ valueText: String?, _ refText: String?) -> String {
    guard let valueText, let refText, !valueText.isEmpty, !refText.isEmpty else {
        return "indeterminate"
    }
    let v = normQualitative(valueText)
    let r = normQualitative(refText)
    if v.isEmpty || r.isEmpty { return "indeterminate" }
    if isNumericToken(v) || isNumericToken(r) { return "indeterminate" }
    if v == r { return "normal" }
    if qualitativeNegative.contains(r) {
        return qualitativeNegative.contains(v) ? "normal" : "abnormal"
    }
    return "indeterminate"
}

/// The flag a result carries when the report gave none: the value against THIS result's own range
/// (No catalogue thresholds, so it never says critical). No range, no verdict.
func autoFlag(
    _ value: Double?,
    _ refLow: Double?,
    _ refHigh: Double?,
    valueText: String? = nil,
    refText: String? = nil
) -> String {
    guard let value else { return computeQualitativeFlag(valueText, refText) }
    if refLow == nil && refHigh == nil { return "indeterminate" }
    if let refLow, value < refLow { return "low" }
    if let refHigh, value > refHigh { return "high" }
    return "normal"
}

/// The flag a row shows: the report's own when recorded, else the range comparison.
func rowFlag(
    _ reportFlag: String?,
    _ value: Double?,
    _ refLow: Double?,
    _ refHigh: Double?,
    _ valueText: String?,
    _ refText: String?
) -> String {
    reportFlag ?? autoFlag(value, refLow, refHigh, valueText: valueText, refText: refText)
}

// MARK: - Reference-range sources and the report's own flag
//
// TWIN: web/src/lib/labs.ts ↔ Android ui/LabsScreen.kt. Strings are byte-identical to the `copy`
// block of tests/fixtures/lab_reference_ranges_v1.json.

let SUGGESTED_SUFFIX = " (suggested)"
let REPORT_FLAG_LABEL = "Flag on the report"
let REPORT_FLAG_NOT_MARKED = "Not marked"
/// Under an empty collection date: a report's date we don't know is never filled with today.
let COLLECTION_DATE_NEEDED = "Add the date these results were collected."

let LAB_DIALOG_INTRO =
    "Pick a panel to pre-fill analytes and units with suggested reference ranges. Change each range to match the report."
let LAB_DISCLAIMER =
    "Flags compare each value with the reference range recorded for that result, or repeat the flag the report gives. "
    + "They are not a diagnosis, and your clinician's reading takes precedence."

/// The report-flag choices after a leading "Not marked" (= nil), labelled by `flagLabel`.
let REPORT_FLAG_OPTIONS: [String] = ["low", "high", "critical_low", "critical_high", "abnormal"]

/// On a review row whose range or flag the parser couldn't read, until the person edits either.
let RANGE_UNREAD_NOTE = "We couldn't read this line in full. Check the value, unit, range and flag against the report."

/// " (suggested)" after a suggested range; a report's, a typed or an unknown source shows nothing.
func refSourceSuffix(_ source: String?) -> String {
    source == "suggested" ? SUGGESTED_SUFFIX : ""
}

/// A review seed's source: a printed bound makes it the report's; a catalogue fallback that filled
/// a bound is suggested; nothing filled has no source.
func seedRefSource(_ printedLow: Double?, _ printedHigh: Double?, _ filledLow: Double?, _ filledHigh: Double?) -> String? {
    if printedLow != nil || printedHigh != nil { return "report" }
    if filledLow != nil || filledHigh != nil { return "suggested" }
    return nil
}

/// A reviewed result's range and its source.
struct SeedRange: Equatable {
    let low: Double?
    let high: Double?
    let source: String?
}

/// A parsed report's printed bounds win WHOLE: if either side was printed the other stays empty
/// (an ALT printed "< 41" must not borrow the catalogue's 7 and save as 7–41 "from the report").
/// Only when nothing was printed does the catalogue range — already converted into the report's
/// unit by the caller — fill both sides, as a suggestion. TWIN: web labs.ts ↔ Android LabsScreen.kt.
func seedRange(_ printedLow: Double?, _ printedHigh: Double?, _ catalogLow: Double?, _ catalogHigh: Double?) -> SeedRange {
    if printedLow != nil || printedHigh != nil {
        return SeedRange(low: printedLow, high: printedHigh, source: "report")
    }
    return SeedRange(low: catalogLow, high: catalogHigh, source: seedRefSource(nil, nil, catalogLow, catalogHigh))
}

/// A derived flag as the preview chip shows it (web FLAG_LABEL).
func flagLabel(_ flag: String) -> String {
    switch flag {
    case "indeterminate": return "—"
    case "critical_low": return "Critical low"
    case "critical_high": return "Critical high"
    default: return flag.prefix(1).uppercased() + flag.dropFirst()
    }
}

/// The preview chip's text (mirrors web previewFlag): the range comparison, as `flagLabel` says it.
/// Delegates to `autoFlag` so the preview and the saved badge can never disagree again.
func previewFlag(
    _ value: Double?,
    _ refLow: Double?,
    _ refHigh: Double?
) -> String {
    flagLabel(autoFlag(value, refLow, refHigh))
}

/// Prefill from a lab-report OCR extraction (ParseDocumentScreen) — the dialog opens seeded
/// with these analytes + the source document link, for review-then-save. TWIN: web LabPanelSeed.
struct LabPanelSeed {
    let panelType: String
    let panelName: String?
    let collectedOn: String?
    let documentId: String?
    let results: [ExtractedLabResult]

    init(
        panelType: String,
        panelName: String?,
        collectedOn: String?,
        documentId: String?,
        results: [ExtractedLabResult]
    ) {
        self.panelType = panelType
        self.panelName = panelName
        self.collectedOn = collectedOn
        self.documentId = documentId
        self.results = results
    }
}

/**
 Record a lab panel — pick a template (pre-fills analyte rows with units + reference
 ranges), edit/add/remove rows, set fasting/lab/notes. Mirrors the web AddLabPanelDialog;
 abnormal values preview live. Only rows with a value are sent.
 */
struct AddLabPanelDialog: View {
    let repo: DossierMDRepository?
    let familyId: String
    let isPresented: Binding<Bool>?
    @ObservedObject private var offline = OfflineState.shared
    @State private var leaving = false
    private var writeOwner: WriteOwner {
        if let repo { return formWriteOwner(repo, familyId, memberId, "lab-panels") }
        return WriteOwner(epoch: nil, userId: "", familyId: familyId, subjectId: memberId, endpoint: "lab-panels")
    }
    let memberId: String
    let catalog: LabCatalog?
    let onDismiss: () -> Void
    /// Saves under this form's create key and closes the sheet itself on success. A throw keeps
    /// the sheet open as typed, with the reason, and the retry re-sends the same key.
    let onSave: @MainActor (LabPanelCreate, _ createKey: String) async throws -> Void
    var seed: LabPanelSeed? = nil
    /// When set, the dialog EDITS this panel instead of creating one: prefilled from it and
    /// saved through `onUpdate` (PATCH, no key). It closes the sheet itself on success; a throw
    /// keeps the edit open with its reason. TWIN: the web dialog's `panel` prop.
    var panel: LabPanelOut? = nil
    var onUpdate: (@MainActor (LabPanelUpdate) async throws -> Void)? = nil

    @State private var panelType: String
    @State private var panelName: String
    @State private var collectedOn: String
    @State private var fasting: Bool
    @State private var keepPrivate: Bool
    // A new panel's "Keep private" shows the unit's "Private by default"; a shown "on" is
    // sent, and an "off" nobody chose is left out so the server applies that same setting.
    // TWIN: web AddLabPanelDialog / Android AddLabPanelDialog (`privacyTouched`).
    @State private var privacyTouched = false
    @State private var defaultPrivate: Bool?
    @State private var labName: String
    @State private var notes: String
    @State private var rows: [LabRow] = []
    // The create key, busy guard and last error live in the session's CreateSubmitStore (a person
    // switch hides an unresolved panel, returning restores it). An edit
    // keeps its own row (the panel id), never the create's.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var submitRow: String { panel?.id ?? "" }
    private var submit: CreateSubmit {
        get { submitStore[writeOwner, row: submitRow] }
        nonmutating set { submitStore[writeOwner, row: submitRow] = newValue }
    }
    @Environment(\.currentFeatureSession) private var currentFeatureSession

    init(
        repo: DossierMDRepository? = nil, familyId: String = "", isPresented: Binding<Bool>? = nil,
        memberId: String,
        catalog: LabCatalog?,
        onDismiss: @escaping () -> Void,
        onSave: @escaping @MainActor (LabPanelCreate, _ createKey: String) async throws -> Void,
        seed: LabPanelSeed? = nil,
        panel: LabPanelOut? = nil,
        onUpdate: (@MainActor (LabPanelUpdate) async throws -> Void)? = nil
    ) {
        self.repo = repo; self.familyId = familyId; self.isPresented = isPresented
        self.memberId = memberId
        self.catalog = catalog
        self.onDismiss = onDismiss
        self.onSave = onSave
        self.seed = seed
        self.panel = panel
        self.onUpdate = onUpdate
        let panelTemplates = catalog?.panels ?? []
        let firstPanel = panelTemplates.first { $0.key == "lipid" } ?? panelTemplates.first
        // Bound before the ?? chains purely for readability: a four-term chain of optionals is
        // hard to read and slow for the type-checker. (Optional chaining FLATTENS in Swift —
        // `seed?.panelName` on a `String?` field is `String?`, not `String??` — so this is a
        // style choice, not a necessity.)
        let seedPanelName: String? = seed?.panelName
        let seedCollectedOn: String? = seed?.collectedOn
        let seedTemplateLabel: String? = panelTemplates.first { $0.key == seed?.panelType }?.label
        self._panelType = State(initialValue: panel?.panel_type ?? seed?.panelType ?? firstPanel?.key ?? "custom")
        self._panelName = State(
            initialValue: panel?.panel_name
                ?? seedPanelName
                ?? seedTemplateLabel
                ?? firstPanel?.label
                ?? "Test panel"
        )
        // A report whose date nobody knows is asked for, never dated today.
        self._collectedOn = State(initialValue: panel?.collected_on ?? (seed == nil ? today() : seedCollectedOn ?? ""))
        self._fasting = State(initialValue: panel?.fasting ?? false)
        self._keepPrivate = State(initialValue: panel?.exclude_from_processing ?? false)
        self._labName = State(initialValue: panel?.lab_name ?? "")
        self._notes = State(initialValue: panel?.notes ?? "")
    }

    private var analyteMap: [String: AnalyteCatalogEntry] {
        Dictionary(
            (catalog?.analytes ?? []).map { ($0.key, $0) },
            uniquingKeysWith: { _, b in b }
        )
    }

    private var panelTemplates: [PanelCatalogEntry] { catalog?.panels ?? [] }

    private func rowsFor(_ panelKey: String) -> [LabRow] {
        let map = analyteMap
        let keys = panelTemplates.first { $0.key == panelKey }?.analytes ?? []
        if keys.isEmpty { return [LabRow(key: "", label: "", custom: true)] }
        return keys.map { k in
            let a = map[k]
            return LabRow(
                key: k,
                label: a?.label ?? k,
                unit: a?.unit ?? "",
                refLow: (a?.ref_low).map { formatDecimalInput($0) } ?? "",
                refHigh: (a?.ref_high).map { formatDecimalInput($0) } ?? "",
                loinc: a?.loinc,
                custom: false,
                // The template's range is our suggestion until the person changes it.
                refSource: seedRefSource(nil, nil, a?.ref_low, a?.ref_high)
            )
        }
    }

    /// Seed once the catalog arrives (rows depend on the templates) — from the edited panel,
    /// else from the OCR seed if present. Port of the Kotlin `LaunchedEffect(catalog)`.
    private func seedRows() {
        if !rows.isEmpty { return }
        if let panel {
            // Editing: capture EVERY field of every result, including value_text/ref_text/notes.
            // A save replaces the panel's results wholesale, so a field not read in here is
            // deleted on save — that is exactly how web destroyed qualitative results.
            let map = analyteMap
            rows = panel.results.map { r in
                let a = map[r.analyte]
                let isText = r.value == nil && r.value_text != nil
                return LabRow(
                    key: a != nil ? r.analyte : "",
                    label: a?.label ?? humanizeAnalyte(r.analyte),
                    kind: isText ? "text" : "number",
                    value: isText ? (r.value_text ?? "") : (r.value.map { formatDecimalInput($0) } ?? ""),
                    unit: r.unit ?? "",
                    refLow: r.ref_low.map { formatDecimalInput($0) } ?? "",
                    refHigh: r.ref_high.map { formatDecimalInput($0) } ?? "",
                    refText: r.ref_text ?? "",
                    notes: r.notes ?? "",
                    loinc: a?.loinc,
                    custom: a == nil,
                    originalAnalyte: r.analyte,
                    // What was recorded comes back as it was: an edit replaces the results.
                    refSource: r.ref_source,
                    reportFlag: r.report_flag.flatMap { REPORT_FLAG_OPTIONS.contains($0) ? $0 : nil }
                )
            }
        } else if let seed, !seed.results.isEmpty {
            let map = analyteMap
            rows = seed.results.map { r in
                let a = map[r.analyte]
                // Printed bounds win whole; the catalogue (converted) fills only an unprinted range.
                let reported = r.unit ?? a?.unit
                // A report range we couldn't read stays blank: ours could call the value normal against it.
                let suggested = r.range_unread == true
                    ? nil : a.flatMap { suggestedRangeIn(r.analyte, $0.ref_low, $0.ref_high, $0.unit, reported) }
                let range = seedRange(r.ref_low, r.ref_high, suggested?.low, suggested?.high)
                // A result printed only as a limit ("< 0.5") stays text, with its printed range
                // and no suggested one. TWIN: web AddLabPanelDialog ↔ Android LabsScreen.
                if let limit = r.value_text {
                    return LabRow(
                        key: a != nil ? r.analyte : "",
                        label: a?.label ?? (r.analyte_label.isEmpty ? r.analyte : r.analyte_label),
                        kind: "text",
                        value: [limit, r.unit ?? ""].filter { !$0.isEmpty }.joined(separator: " "),
                        refText: r.ref_text ?? "",
                        loinc: a?.loinc,
                        custom: a == nil,
                        refSource: r.ref_text == nil ? nil : "report",
                        reportFlag: r.report_flag.flatMap { REPORT_FLAG_OPTIONS.contains($0) ? $0 : nil },
                        rangeUnread: r.range_unread == true
                    )
                }
                return LabRow(
                    key: a != nil ? r.analyte : "",
                    label: a?.label ?? (r.analyte_label.isEmpty ? r.analyte : r.analyte_label),
                    value: r.value.map { formatDecimalInput($0) } ?? "",
                    unit: r.unit ?? a?.unit ?? "",
                    refLow: range.low.map { formatDecimalInput($0, keepDecimalZero: true) } ?? "",
                    refHigh: range.high.map { formatDecimalInput($0, keepDecimalZero: true) } ?? "",
                    loinc: a?.loinc,
                    custom: a == nil,
                    refSource: range.source,
                    reportFlag: r.report_flag.flatMap { REPORT_FLAG_OPTIONS.contains($0) ? $0 : nil },
                    rangeUnread: r.range_unread == true
                )
            }
        } else if catalog != nil {
            rows = rowsFor(panelType)
        } else {
            rows = [LabRow(key: "", label: "", custom: true)]
        }
    }

    private func onPanelChange(_ key: String) {
        panelType = key
        panelName = panelTemplates.first { $0.key == key }?.label ?? panelName
        rows = rowsFor(key)
    }

    private var editing: Bool { panel != nil && onUpdate != nil }

    /// The analyte a row saves as. A custom row keeps the key it ARRIVED with unless its name was
    /// actually edited, so re-saving an untouched panel can never rename the analyte (which would
    /// fork its trend into a second series).
    private func analyteOf(_ r: LabRow) -> String {
        if !r.custom { return r.key }
        let renamed = r.label != humanizeAnalyte(r.originalAnalyte)
        return !r.originalAnalyte.isEmpty && !renamed ? r.originalAnalyte : slugAnalyte(r.label)
    }

    /// Sendable = has a value (a number, or any text for a qualitative row) and resolves to a real
    /// analyte key. A custom name that slugs to nothing used to be sent as the literal analyte
    /// "custom", which bucketed unrelated rows from every panel into one trend series.
    private func sendable(_ r: LabRow) -> Bool {
        let hasValue = r.kind == "text" ? blankToNil(r.value) != nil : labNumber(r.value) != nil
        return hasValue && !analyteOf(r).isEmpty
    }

    // TWIN: web AddLabPanelDialog.valid / Android AddLabPanelDialog.valid.
    private var valid: Bool {
        !collectedOn.isEmpty && rows.contains { sendable($0) } && !rows.contains { row in
            row.kind == "number" && [row.value, row.refLow, row.refHigh].contains {
                !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && labNumber($0) == nil
            }
        }
    }

    private func save() {
        guard currentFeatureSession()?.featureFlagsError != true, valid, !submit.editsLocked else { return }
        let results: [LabResultIn] = rows.filter { sendable($0) }.map { r -> LabResultIn in
            let rowNotes = blankToNil(r.notes)
            // Always send what the row holds (an edit replaces results): the report's flag, and
            // the range's source only while the row has a range. TWIN: Android AddLabPanelDialog.
            let refSource = r.hasRange ? r.refSource : nil
            if r.kind == "text" {
                return LabResultIn(
                    analyte: analyteOf(r),
                    value_text: r.value.trimmingCharacters(in: .whitespacesAndNewlines),
                    ref_text: blankToNil(r.refText),
                    flag: r.reportFlag,
                    notes: rowNotes,
                    ref_source: refSource
                )
            }
            return LabResultIn(
                analyte: analyteOf(r),
                value: labNumber(r.value),
                unit: blankToNil(r.unit),
                ref_low: labNumber(r.refLow),
                ref_high: labNumber(r.refHigh),
                flag: r.reportFlag,
                notes: rowNotes,
                ref_source: refSource
            )
        }
        let failure = "Could not save results. Try again."
        if editing, let onUpdate {
            // Send the seeded or explicitly changed Keep private value on every edit.
            let update = LabPanelUpdate(
                panel_type: panelType,
                panel_name: blankToNil(panelName) ?? "Test panel",
                collected_on: collectedOn,
                fasting: fasting,
                lab_name: blankToNil(labName),
                notes: blankToNil(notes),
                exclude_from_processing: keepPrivate,
                results: results,
                clear: ["lab_name", "notes"]
            )
            guard let createKey = submit.begin() else { return }
            let owner = writeOwner, row = submitRow, attempt = submit.attempt
            Task { @MainActor in
                let message = await runFormWrite(key: createKey, failure: failure,
                    failureMessage: { labPanelWriteError($0, $1) }) { _ in try await onUpdate(update) }
                // A send hidden by a person switch is ignored (canonical rule): no stale error.
                submitStore.settle(owner, row: row, attempt: attempt, error: message)
            }
        } else {
            let create = LabPanelCreate(
                member_id: memberId,
                panel_type: panelType,
                panel_name: blankToNil(panelName) ?? "Test panel",
                collected_on: collectedOn,
                fasting: fasting,
                document_id: seed?.documentId,
                lab_name: blankToNil(labName),
                notes: blankToNil(notes),
                exclude_from_processing: keepPrivate || privacyTouched ? keepPrivate : nil,
                results: results
            )
            do { dispatch(try formWriteSnapshot(create, owner: writeOwner, submit: submit)) }
            catch { submit.end(formWriteFailureMessage(error, "Could not prepare these results.")) }
        }
    }

    private func blankToNil(_ s: String) -> String? {
        let t = s.trimmingCharacters(in: .whitespacesAndNewlines)
        return t.isEmpty ? nil : t
    }


    private func dispatch(_ proposal: WriteSnapshot) {
        guard !offline.offline, repo.map({ formWriteCurrent(proposal, repo: $0) }) ?? true,
              let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen, failure: "Could not save results. Try again.",
                failureMessage: { labPanelWriteError($0, $1) }) { snapshot in
                let body = try JSONDecoder().decode(LabPanelCreate.self, from: Data(snapshot.bodyJson.utf8))
                try await onSave(body, snapshot.key)
                return .SYNCED
            }
            guard repo.map({ formWriteCurrent(frozen, repo: $0) }) ?? true,
                  submitStore.settle(frozen, attempt: attempt, result) else { return }
            if result.outcome == .SYNCED { resetCreateFields() }
        }
    }
    /// A restored attempt (its person shown again) reopens on exactly what was sent.
    private func reseed(from snapshot: WriteSnapshot) {
        guard let sent = try? snapshot.decoded(LabPanelCreate.self) else { return }
        panelType = sent.panel_type; panelName = sent.panel_name; collectedOn = sent.collected_on
        fasting = sent.fasting
        keepPrivate = sent.exclude_from_processing ?? defaultPrivate ?? false
        privacyTouched = sent.exclude_from_processing != nil
        labName = sent.lab_name ?? ""; notes = sent.notes ?? ""
        let map = analyteMap
        rows = sent.results.map { r in
            let a = map[r.analyte]
            let isText = r.value == nil && r.value_text != nil
            return LabRow(
                key: a != nil ? r.analyte : "",
                label: a?.label ?? humanizeAnalyte(r.analyte),
                kind: isText ? "text" : "number",
                value: isText ? (r.value_text ?? "") : (r.value.map { formatDecimalInput($0) } ?? ""),
                unit: r.unit ?? "",
                refLow: r.ref_low.map { formatDecimalInput($0) } ?? "",
                refHigh: r.ref_high.map { formatDecimalInput($0) } ?? "",
                refText: r.ref_text ?? "",
                notes: r.notes ?? "",
                loinc: a?.loinc,
                custom: a == nil,
                originalAnalyte: r.analyte,
                refSource: r.ref_source,
                reportFlag: r.flag.flatMap { REPORT_FLAG_OPTIONS.contains($0) ? $0 : nil }
            )
        }
    }
    // TWIN: Android PersistedLabPanelDialog clears its CreateFormMemory on ACK;
    // web AddLabPanelDialog resets its fields on ACK. Failed attempts retain every field.
    private func resetCreateFields() {
        let firstPanel = panelTemplates.first { $0.key == "lipid" } ?? panelTemplates.first
        panelType = seed?.panelType ?? firstPanel?.key ?? "custom"
        panelName = seed?.panelName ?? panelTemplates.first { $0.key == seed?.panelType }?.label ?? firstPanel?.label ?? "Test panel"
        collectedOn = seed == nil ? today() : seed?.collectedOn ?? ""
        fasting = false
        keepPrivate = defaultPrivate ?? false
        privacyTouched = false
        labName = ""
        notes = ""
        rows = []
        seedRows()
    }
    private func close() {
        guard !submit.saving else { return }
        if submit.snapshot != nil { leaving = true } else { onDismiss() }
    }
    private var recovery: some View {
        FormActionMessage(error: submit.error, blockedReason: networkFormBlockReason(offline: offline.offline),
            onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
            failureRevision: submit.failureRevision,
            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil).padding(.horizontal, 16)
    }
    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        MutedText(LAB_DIALOG_INTRO)
                        if !panelTemplates.isEmpty {
                            MutedText("Panel")
                            ChipRow(
                                options: panelTemplates.map { ($0.key, $0.label) },
                                selected: panelType
                            ) { onPanelChange($0) }
                        }
                        Field("Panel name", text: $panelName)
                        DateField("Collected on", value: collectedOn) { collectedOn = $0 }
                        if collectedOn.isEmpty { MutedText(COLLECTION_DATE_NEEDED) }

                        ForEach(Array(rows.enumerated()), id: \.offset) { i, r in
                            LabRowEditor(
                                row: r,
                                catalogEntry: r.key.isEmpty ? nil : analyteMap[r.key],
                                onChange: { edit in if rows.indices.contains(i) { rows[i] = edit(rows[i]) } },
                                onRemove: { rows.remove(at: i) }
                            )
                        }
                        HStack(spacing: 8) {
                            Button("Add analyte") {
                                rows.append(LabRow(key: "", label: "", custom: true))
                            }
                            // Qualitative results (Positive/Negative/REACTIVE) have no number
                            // and no numeric range. Without this they could only be created
                            // through the API — and the panel editor would delete any that
                            // already existed.
                            Button("Add text result") {
                                rows.append(LabRow(key: "", label: "", kind: "text", custom: true))
                            }
                        }

                        ToggleRow(label: "Fasting sample", checked: fasting) { fasting = $0 }
                        // Tier-2 lever. A private panel is excluded from physician reports
                        // and share links, /api/v1, the caregiver overview and the assistant,
                        // while staying fully visible here. TWIN: web + Android.
                        ToggleRow(label: "Keep private", checked: keepPrivate) { keepPrivate = $0; privacyTouched = true }
                        MutedText(
                            "Hidden from physician reports, share links, the assistant and "
                                + "the caregiver overview. Still visible to you here."
                        )
                        Field("Lab / provider (optional)", text: $labName)
                        MultilineField("Notes (optional)", text: $notes)
                    }
                    .padding(16)
                }
                .disabled(submit.editsLocked)
            }
            .background(Color.brandBackground)
            .safeAreaInset(edge: .top) {
                if let session = currentFeatureSession() { FeatureAvailabilityNotice(session: session) }
            }
            .navigationTitle(editing ? "Edit test results" : "Record test results")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: close).disabled(submit.saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(submit.saving ? "Saving…" : (editing ? "Save changes" : "Save results"), action: save)
                        .fontWeight(.semibold)
                        .disabled(!valid || submit.editsLocked || offline.offline || currentFeatureSession()?.featureFlagsError == true)
                }
            }
        }

        .safeAreaInset(edge: .bottom) { recovery }
        .leaveFormPrompt($leaving, onLeave: onDismiss)
        .interactiveDismissDisabled(submit.editsLocked)
        .formPresentation(isPresented)
        // A person switch hides the attempt (CreateSubmitStore); the shown person's own attempt, if
        // any, reseeds the form, else it starts afresh.
        .retainsCreateSubmit(owner: writeOwner, row: submitRow, onShow: { restored in
            if let restored { reseed(from: restored) } else { resetCreateFields() }
        }, onAppearRestored: { reseed(from: $0) })
        // Handled as posted when on main, not re-queued: the same post clears CreateSubmitStore,
        // which this form observes, and the re-render that follows resubscribed and dropped a
        // queued delivery (the form stayed open with the old entries).
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo?.tokens)) { _ in
            let close = { resetCreateFields(); isPresented?.wrappedValue = false }
            if Thread.isMainThread { close() } else { DispatchQueue.main.async(execute: close) }
        }
        .task(id: familyId) {
            guard !editing, let repo, !familyId.isEmpty else { return }
            let outcome = await boundedRead { [repo, familyId] in try await repo.api.usage(familyId).default_private }
            if case .cancelled = outcome { return }
            if case let .loaded(value) = outcome { defaultPrivate = value }
            keepPrivate = keepPrivateAfterSeed(outcome, current: keepPrivate, touched: privacyTouched)
        }
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(submit.editsLocked)
        .onChange(of: catalog, initial: true) { _, _ in seedRows() }
    }
}

/// A single analyte row: name (read-only for catalog rows, editable for custom),
/// value, unit, reference low/high, the report's own flag, a live flag preview, and a remove
/// action.
private struct LabRowEditor: View {
    let row: LabRow
    /// The row's catalogue entry, which a still-suggested range is re-stated from on a unit edit.
    let catalogEntry: AnalyteCatalogEntry?
    /// Applies an edit to the row as it is NOW: a field's binding can outlive the render it was
    /// made in, and writing back that render's whole row would undo a quicker edit to another field.
    let onChange: (@escaping (LabRow) -> LabRow) -> Void
    let onRemove: () -> Void

    private func bind(_ get: @escaping (LabRow) -> String, _ set: @escaping (inout LabRow, String) -> Void) -> Binding<String> {
        Binding(
            get: { get(row) },
            set: { text in
                onChange { current in
                    var r = current
                    set(&r, text)
                    return r
                }
            }
        )
    }

    /// The range fields: any change makes the range the person's own (`LabRow.withRange`).
    private func rangeBinding(_ get: @escaping (LabRow) -> String, _ edit: @escaping (LabRow, String) -> LabRow) -> Binding<String> {
        Binding(get: { get(row) }, set: { text in onChange { edit($0, text) } })
    }

    /// "Flag on the report": "" stands for Not marked (nil) so the menu needs no optional tags.
    private var reportFlagBinding: Binding<String> {
        Binding(get: { row.reportFlag ?? "" }, set: { choice in
            onChange { current in
                var r = current
                r.reportFlag = choice.isEmpty ? nil : choice
                r.rangeUnread = false
                return r
            }
        })
    }

    /// Per-row accessible name, so each row's chooser is distinguishable; an unnamed row reads
    /// "Analyte: Flag on the report". TWIN: web `${r.label || "Analyte"}: …` ↔ Android ReportFlagChoice.
    private var reportFlagAccessibilityLabel: String {
        "\(row.label.isEmpty ? "Analyte" : row.label): \(REPORT_FLAG_LABEL)"
    }

    var body: some View {
        // The chip previews the report's flag when one is chosen, else the range comparison
        // (TWIN: web previewFlag/rowFlag).
        let flag = flagLabel(row.kind == "text"
            ? rowFlag(row.reportFlag, nil, nil, nil, row.value, row.refText)
            : rowFlag(row.reportFlag, parseNumber(row.value), parseNumber(row.refLow), parseNumber(row.refHigh), nil, nil))
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                if row.custom {
                    Field("Analyte name", text: bind({ $0.label }, { $0.label = $1 }))
                } else {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(row.label).font(.subheadline)
                        if let loinc = row.loinc, !loinc.isEmpty {
                            Text("LOINC \(loinc)")
                                .font(.caption2)
                                .foregroundStyle(Color.brandMutedFg)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                // "Abnormal" is the qualitative row's whole point (a REACTIVE serology) — it must
                // not preview in the same neutral tint as "—".
                Text(flag)
                    .font(.caption)
                    .foregroundStyle(
                        ["Low", "High", "Abnormal", "Critical low", "Critical high"].contains(flag)
                            ? Color.brandDestructive
                            : Color.brandMutedFg
                    )
                Button("✕", action: onRemove)
                    .accessibilityLabel("Remove analyte")
            }
            if row.kind == "text" {
                // A qualitative result is text against an expected text ("REACTIVE" vs
                // "Non-reactive") — no unit, no numeric range to show.
                HStack(spacing: 8) {
                    Field("Result", text: bind({ $0.value }, { $0.value = $1 }))
                    Field("Expected", text: rangeBinding({ $0.refText }, { $0.withRange(text: $1) }))
                }
            } else {
                let valueError = !row.value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && labNumber(row.value) == nil
                    ? "Enter a number using a dot or comma." : nil
                let refLowError = !row.refLow.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && labNumber(row.refLow) == nil
                    ? "Enter a number using a dot or comma." : nil
                let refHighError = !row.refHigh.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && labNumber(row.refHigh) == nil
                    ? "Enter a number using a dot or comma." : nil
                HStack(spacing: 8) {
                    DecimalField("Value", text: bind({ $0.value }, { $0.value = $1 }),
                        error: valueError, showHint: false) { _, _ in }
                        .accessibilityHint(valueError.map { "\(DECIMAL_HINT) \($0)" } ?? DECIMAL_HINT)
                    Field("Unit", text: Binding(get: { row.unit }, set: { text in onChange { $0.withUnit(text, catalogEntry) } }))
                }
                HStack(spacing: 8) {
                    DecimalField("Ref. low", text: rangeBinding({ $0.refLow }, { $0.withRange(low: $1) }),
                        error: refLowError, showHint: false) { _, _ in }
                        .accessibilityHint(refLowError.map { "\(DECIMAL_HINT) \($0)" } ?? DECIMAL_HINT)
                    DecimalField("Ref. high", text: rangeBinding({ $0.refHigh }, { $0.withRange(high: $1) }),
                        error: refHighError, showHint: false) { _, _ in }
                        .accessibilityHint(refHighError.map { "\(DECIMAL_HINT) \($0)" } ?? DECIMAL_HINT)
                }
                // One visible hint per numeric row, associated with each field above.
                // Twins: web AddLabPanelDialog.tsx ↔ Android ui/LabsScreen.kt.
                Text(DECIMAL_HINT).font(.caption).foregroundStyle(Color.brandMutedFg).accessibilityHidden(true)
            }
            if row.rangeUnread {
                Text(RANGE_UNREAD_NOTE).font(.caption)
            }
            // TWIN: web AddLabPanelDialog's select ↔ Android ReportFlagChoice. A menu picker outside
            // a Form shows only its value, so the visible label is its own (hidden) text; VoiceOver
            // reads the per-row name and the picker's value.
            HStack(spacing: 8) {
                Text(REPORT_FLAG_LABEL)
                    .font(.caption)
                    .foregroundStyle(Color.brandMutedFg)
                    .accessibilityHidden(true)
                Spacer(minLength: 0)
                Picker(REPORT_FLAG_LABEL, selection: reportFlagBinding) {
                    Text(REPORT_FLAG_NOT_MARKED).tag("")
                    ForEach(REPORT_FLAG_OPTIONS, id: \.self) { option in
                        Text(flagLabel(option)).tag(option)
                    }
                }
                .pickerStyle(.menu)
                .labelsHidden()
                .accessibilityLabel(reportFlagAccessibilityLabel)
            }
            Divider().overlay(Color.brandBorder)
        }
        .padding(.vertical, 4)
    }
}
