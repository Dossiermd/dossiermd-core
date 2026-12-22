import SwiftUI

// DIY hubs — iOS-local, PURE state and presentation helpers (unit-tested in
// DossierMDTests/HubStateTests.swift; no views in here). TWIN, name for name: Android
// ui/HubState.kt. The cross-client twins are in UI/Hubs.swift; this file holds platform layout
// (grid packing), navigation, editor state, realtime, and the tile copy shared with Android.

// MARK: - editor state

/// Server limit (app/schemas/hubs.py MAX_TILES).
let HUB_MAX_TILES = 24

/// An in-progress layout edit. `version` is the layout version the edit started from — sent back on
/// save for optimistic concurrency (a stale one answers 409).
struct HubDraft: Equatable {
    var hubId: String
    var version: Int
    var title: String
    var defaultWindow: HubWindow
    var tiles: [HubTile]
    var recordId: String?
    var position: Int?
}

enum HubEdit {
    case Add(HubTile)
    case Replace(HubTile)
    case Remove(String)
    case MoveUp(String)
    case MoveDown(String)
    /// tileId, width, height
    case Resize(String, String, String)
    case Retitle(String)
    case SetWindow(HubWindow)
    /// "Start from a template": replace every tile with the template's.
    case ReplaceAll([HubTile])
}

func draftFrom(_ hub: HubOut) -> HubDraft {
    HubDraft(
        hubId: hub.id,
        version: hub.version,
        title: hub.title,
        defaultWindow: hub.default_window,
        tiles: hub.tiles,
        recordId: hub.record_id,
        position: hub.position
    )
}

func applyHubEdit(_ d: HubDraft, _ e: HubEdit) -> HubDraft {
    var n = d
    switch e {
    case .Add(let tile):
        if d.tiles.count >= HUB_MAX_TILES || d.tiles.contains(where: { $0.id == tile.id }) { return d }
        n.tiles.append(tile)
    case .Replace(let tile):
        n.tiles = d.tiles.map { $0.id == tile.id ? tile : $0 }
    case .Remove(let tileId):
        n.tiles = d.tiles.filter { $0.id != tileId }
    case .MoveUp(let tileId):
        return moveTile(d, tileId, -1)
    case .MoveDown(let tileId):
        return moveTile(d, tileId, 1)
    case .Resize(let tileId, let width, let height):
        n.tiles = d.tiles.map { t in
            guard t.id == tileId else { return t }
            var c = t
            c.width = width
            c.height = height
            return c
        }
    case .Retitle(let title):
        n.title = title
    case .SetWindow(let window):
        n.defaultWindow = window
    case .ReplaceAll(let tiles):
        n.tiles = Array(tiles.prefix(HUB_MAX_TILES))
    }
    return n
}

private func moveTile(_ d: HubDraft, _ tileId: String, _ delta: Int) -> HubDraft {
    guard let i = d.tiles.firstIndex(where: { $0.id == tileId }) else { return d }
    let j = i + delta
    guard d.tiles.indices.contains(j) else { return d }
    var n = d
    n.tiles.swapAt(i, j)
    return n
}

func canMoveUp(_ d: HubDraft, _ tileId: String) -> Bool {
    (d.tiles.firstIndex { $0.id == tileId } ?? -1) > 0
}

func canMoveDown(_ d: HubDraft, _ tileId: String) -> Bool {
    guard let i = d.tiles.firstIndex(where: { $0.id == tileId }) else { return false }
    return i < d.tiles.count - 1
}

/// `<kind>-<n>` with the smallest free n — matches the server's `^[A-Za-z0-9_-]+$`, ≤ 40 chars.
func newTileId(_ kind: String, _ existing: [String]) -> String {
    let stem = kind.replacingOccurrences(of: "_", with: "-")
    let taken = Set(existing)
    var n = 1
    while taken.contains("\(stem)-\(n)") { n += 1 }
    return "\(stem)-\(n)"
}

extension HubDraft {
    func toUpdate() -> HubUpdate {
        HubUpdate(
            version: version,
            title: title,
            default_window: defaultWindow,
            tiles: tiles,
            record_id: recordId,
            position: position
        )
    }
}

func hubDraftDirty(_ d: HubDraft, _ original: HubOut) -> Bool {
    d.title != original.title || d.defaultWindow != original.default_window || d.tiles != original.tiles
}

/// "Keep mine" after a 409: MY tiles and title, re-based onto the version the server now holds, so
/// the re-PUT is accepted.
func keepMine(_ mine: HubDraft, _ theirs: HubOut) -> HubDraft {
    var n = mine
    n.hubId = theirs.id
    n.version = theirs.version
    return n
}

// MARK: - windows

/// The contract's presets — exactly the timeRange twin keys (app/schemas/hubs.py WindowPreset).
let HUB_WINDOW_PRESETS: Set<String> = ["7d", "14d", "30d", "90d", "1y", "all"]

/// The shared TimeRangeChips selection as the contract's window object.
func hubWindowOf(_ sel: TimeRangeSel) -> HubWindow {
    if sel.preset == "custom", sel.start != nil, sel.end != nil {
        let b = rangeBounds(sel)
        if let s = b.start { return HubWindow(start: s, end: b.end) }
    }
    return HubWindow(preset: HUB_WINDOW_PRESETS.contains(sel.preset) ? sel.preset : "90d")
}

func rangeSelOf(_ w: HubWindow?) -> TimeRangeSel {
    if let p = w?.preset { return TimeRangeSel(preset: p) }
    if let s = w?.start, let e = w?.end { return TimeRangeSel(preset: "custom", start: s, end: e) }
    return TimeRangeSel(preset: "90d")
}

/// The report link's `window_days` for a hub share: nil when the chosen window IS the hub's
/// default (the server resolves it, All included); otherwise the window's days clamped to the
/// link's 7…365 bound (ReportShareCreate.window_days) — a non-default "All" shares the last year.
func shareWindowDays(_ sel: TimeRangeSel, _ hubDefault: HubWindow, today: String = isoDate()) -> Int? {
    if hubWindowOf(sel) == hubDefault { return nil }
    var days = 365
    if let d = rangeDays(sel) {
        days = Int(d)
    } else if sel.preset == "custom" {
        let b = rangeBounds(sel, today: today)
        if let s = b.start, let sd = LocalDate.parse(s), let ed = LocalDate.parse(b.end) {
            days = ed.toEpochDay - sd.toEpochDay + 1
        }
    }
    return min(max(days, 7), 365)
}

/// "in the last 30 days" / the hub default window's own phrase — what the share dialog promises.
func shareWindowPhrase(_ days: Int?, _ hubDefault: HubWindow) -> String {
    if let days { return "in the last \(days) days" }
    return windowPhrase(rangeSelOf(hubDefault))
}

// MARK: - grid packing (platform layout, not a twin)

struct HubCell: Equatable {
    let tile: HubTile
    let span: Int
}

/// Tiles packed greedily into rows, in order: a tile that doesn't fit the current row starts a new
/// one. Phone = one tile per row (all full width).
func hubRows(_ tiles: [HubTile], _ breakpoint: String) -> [[HubCell]] {
    var rows: [[HubCell]] = []
    var used = 0
    for t in tiles {
        let c = hubColumns(t.width, breakpoint)
        if rows.isEmpty || used + c.span > c.columns {
            rows.append([])
            used = 0
        }
        rows[rows.count - 1].append(HubCell(tile: t, span: c.span))
        used += c.span
    }
    return rows
}

// MARK: - navigation

/// The list is `hubs`, one hub is `hubs/{hubId}`.
let HUB_ROUTE_PREFIX = "hubs/"

/// java.net.URLEncoder's unreserved set — so the encoded route is byte-identical with Android's.
private let HUB_ROUTE_SAFE = CharacterSet(
    charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._*"
)

/// The nav route for one hub. A virtual id (`r:<record>:<n>`) carries colons, so it is
/// percent-encoded; RouteBuilder decodes the path argument back (`removingPercentEncoding`).
func hubRoute(_ hubId: String, checkin: Bool = false) -> String {
    let encoded = hubId.addingPercentEncoding(withAllowedCharacters: HUB_ROUTE_SAFE) ?? hubId
    return HUB_ROUTE_PREFIX + encoded + (checkin ? "?do=checkin" : "")
}

/// The hub an old `condition/<recordId>` deep link (record rows, check-in reminders) means: the
/// record's first hub by position, preferring a visible one.
func hubForRecord(_ hubs: [HubSummaryOut], _ recordId: String) -> HubSummaryOut? {
    hubs.filter { $0.record_id == recordId }
        .sorted { ($0.hidden ? 1 : 0, $0.position) < ($1.hidden ? 1 : 0, $1.position) }
        .first
}

/// The IANA zone the resolver groups days in: the account zone, else the device zone when it is a
/// region id (an offset id like "GMT+01:00" would 422) — nil lets the server use its default.
func hubTz(_ accountTz: String?, _ deviceZone: String) -> String? {
    if let a = accountTz, !a.trimmingCharacters(in: .whitespaces).isEmpty { return a }
    return deviceZone.contains("/") ? deviceZone : nil
}

// MARK: - realtime

enum HubRefreshKind {
    case LAYOUT
    case DATA
}

/// A hub row changed, or a condition record did (which adds/removes a virtual hub) — A12.
let HUB_LAYOUT_RESOURCES: Set<String> = ["hubs", "records"]

/// Anything a tile reads (the hub-data list, incl. `metric-ranges` for bands).
let HUB_DATA_RESOURCES: Set<String> = [
    "measurements", "supplements", "lab-panels", "sleep", "journal", "doses", "episodes",
    "assessments", "nutrition", "workouts", "checkins", "stand-tests", "events",
    "measurement-annotations", "metric-ranges",
]

func hubRefreshFor(_ resource: String) -> HubRefreshKind? {
    if HUB_LAYOUT_RESOURCES.contains(resource) { return .LAYOUT }
    if HUB_DATA_RESOURCES.contains(resource) { return .DATA }
    return nil
}

/// Realtime-triggered hub-data re-fetches are coalesced over this window.
let HUB_REFRESH_DEBOUNCE_MS: Int64 = 2_000

/// Trailing debounce: `fire` runs once, `delayMs` after the LAST `poke()` — a CGM stream posting a
/// reading a minute must not re-resolve a hub per event burst. Main-actor bound (MainShell's SSE
/// handler already hops to the main actor), so no lock is needed.
@MainActor
final class HubRefreshCoalescer {
    private let delayMs: Int64
    private let fire: @MainActor () -> Void
    private var pending: Task<Void, Never>?

    init(delayMs: Int64 = HUB_REFRESH_DEBOUNCE_MS, fire: @escaping @MainActor () -> Void) {
        self.delayMs = delayMs
        self.fire = fire
    }

    func poke() {
        pending?.cancel()
        let wait = UInt64(delayMs) * 1_000_000
        pending = Task { @MainActor [fire] in
            try? await Task.sleep(nanoseconds: wait)
            if Task.isCancelled { return }
            fire()
        }
    }
}

/// Bumped by the realtime stream (App/MainShell.swift) and after hub writes; hub screens fold these
/// counters into their load ids (same pattern as SupplementsRefresh). A layout change also bumps
/// `data` — new tiles need new numbers. TWIN: android `object HubsRefresh`.
@MainActor
final class HubsRefresh: ObservableObject {
    static let shared = HubsRefresh()

    @Published private(set) var layout = 0
    @Published private(set) var data = 0

    private lazy var dataCoalescer = HubRefreshCoalescer { [weak self] in self?.data += 1 }

    /// Immediate — after this device's own writes.
    func bump(_ kind: HubRefreshKind) {
        if kind == .LAYOUT { layout += 1 }
        data += 1
    }

    /// From the realtime stream: a layout change is immediate; data changes are coalesced over
    /// HUB_REFRESH_DEBOUNCE_MS.
    func request(_ kind: HubRefreshKind) {
        if kind == .LAYOUT { bump(.LAYOUT) } else { dataCoalescer.poke() }
    }
}

// MARK: - flags & onboarding

/// The shared operator rule makes an absent `hub_builder` flag OFF.
func hubBuilderOn(_ session: Session) -> Bool { session.operatorFlag("hub_builder") }

/// The flag lookup hub screens pass to `tileKindAvailable`: `hub_builder` fails closed, every other
/// key keeps `Session.flag`'s usual rule.
func hubFlags(_ session: Session) -> (String) -> Bool {
    { key in key == "hub_builder" ? hubBuilderOn(session) : session.flag(key) }
}

/// The hubs onboarding key — byte-identical with web/Android. iOS has no keys registry
/// (screens use the literals with `Session.onboarding`), so this constant is its one definition.
let HUBS_ONBOARDING_KEY = "hubs"

// MARK: - list rows, creation, actions

func tileCountLabel(_ n: Int) -> String { "\(n) tile\(n == 1 ? "" : "s")" }

func hubSubtitle(_ h: HubSummaryOut) -> String {
    let kind: String? = h.is_virtual ? "From a template" : (h.customized ? "Customized" : nil)
    return ([tileCountLabel(h.tile_count)] + [kind].compactMap { $0 }).joined(separator: " · ")
}

/// The POST body for "New hub", or nil while it can't be created (a blank hub needs a title).
func newHubCreate(_ title: String, _ templateKey: String?, _ recordId: String?) -> HubCreate? {
    let t = title.trimmingCharacters(in: .whitespacesAndNewlines)
    if let templateKey {
        var c = HubCreate(mode: "template")
        c.template_key = templateKey
        c.record_id = recordId
        c.title = t.isEmpty ? nil : t
        return c
    }
    guard !t.isEmpty else { return nil }
    var c = HubCreate(mode: "blank")
    c.title = t
    c.record_id = recordId
    return c
}

/// The "Condition panels" kinds — rendered in-app by the existing self-fetching views (the
/// resolver answers `status = "client"` for them).
let RICH_TILE_KINDS: Set<String> = Set(TILE_KIND_GROUPS.last?.kinds ?? [])

/// Kinds whose iOS renderer fetches its own data — only the condition panels. A `lab_trend`
/// renders the resolver's dated, unit-normalised `series`.
let SELF_FETCHING_KINDS: Set<String> = RICH_TILE_KINDS

/// Panels whose view already draws its own titled card — the tile frame must not wrap it again.
func hubTileOwnsCard(_ kind: String) -> Bool {
    ["glucose", "insulin", "carbs", "triggers", "stand_test"].contains(kind)
}

/// May this kind be ADDED here? Follows the feature flags of the screen each kind comes from;
/// analysis kinds need `hub_builder`. Callers pass `hubFlags` so it fails closed.
func tileKindAvailable(_ kind: String, _ flag: (String) -> Bool) -> Bool {
    // TWIN: web HubRichTile.TILE_KIND_FLAG ↔ Android HubState.tileKindAvailable.
    switch kind {
    case "documents": return flag("documents")
    case "lab_trend": return flag("labs")
    case "sleep": return flag("sleep")
    case "mood": return flag("journal")
    case "adherence": return flag("supplements") || flag("medications")
    case "medications": return flag("medications")
    case "carbs": return flag("nutrition")
    case "triggers", "stand_test": return flag("trigger_finder")
    case "episodes": return flag("episodes")
    case "assessment": return flag("assessments")
    case "screening": return flag("screening")
    default: return ANALYSIS_KINDS.contains(kind) ? flag("hub_builder") : true
    }
}

/// May this kind be SHOWN? Viewing an analysis tile is never gated beyond condition_hubs.
func tileKindVisible(_ kind: String, _ flag: (String) -> Bool) -> Bool {
    ANALYSIS_KINDS.contains(kind) || tileKindAvailable(kind, flag)
}

/// Which hub-level actions apply: a virtual or template hub can be hidden; a customised row
/// can be reverted only when DELETE restores its virtual template. Any saved row without a
/// restorable template can be deleted. A virtual hub can only be hidden — DELETE answers 409
/// `hub_is_virtual`.
func hubActions(_ hub: HubOut) -> Set<String> {
    let templated = hub.is_virtual || hub.template_key != nil
    var out: Set<String> = []
    if templated { out.insert("hide") }
    if !hub.is_virtual && hub.customized && hub.template_restorable { out.insert("revert") }
    if !hub.is_virtual && !hub.template_restorable { out.insert("delete") }
    return out
}

/// Revert is guarded at write time. TWIN: Android HubState.kt revertHub.
/// A 409 keeps the hub and reloads its actions; the screen's write path shows the error.
func revertHub(_ api: ApiService, _ familyId: String, _ hubId: String, onConflict: @MainActor () -> Void) async throws {
    do {
        try await api.deleteHub(familyId, hubId, revert: true)
    } catch let failure as ApiError {
        if failure.status == 409 { await onConflict() }
        throw failure
    }
}

/// What the live preview depends on: tile content, not order or size — so Move up/down and the Size
/// menu don't re-run the resolver.
func previewKey(_ tiles: [HubTile]) -> [HubTile] {
    tiles.map { t -> HubTile in
        var c = t
        c.width = nil
        c.height = nil
        return c
    }
    .sorted { $0.id < $1.id }
}

// MARK: - series refs

/// app/schemas/hubs.py DOMAIN_FIELDS' first entry per domain — the server's implicit `field`.
let DOMAIN_DEFAULT_FIELD: [String: String?] = [
    "measurement": "value",
    "lab": nil,
    "supplement": "intakes",
    "dose": "amount",
    "sleep": "duration",
    "mood": "mood",
    "nutrition": nil,
    "exercise": "active_minutes",
    "episode": "count",
    "checkin": nil,
    "assessment": "score",
]

func normalizedRef(_ r: SeriesRef) -> SeriesRef {
    var c = r
    if c.field == nil { c.field = DOMAIN_DEFAULT_FIELD[r.domain] ?? nil }
    return c
}

func sameRef(_ a: SeriesRef, _ b: SeriesRef) -> Bool { normalizedRef(a) == normalizedRef(b) }

/// `list` with `item` removed (first occurrence) when present, else appended.
func toggledIn<T: Equatable>(_ list: [T], _ item: T) -> [T] {
    var l = list
    if let i = l.firstIndex(of: item) { l.remove(at: i) } else { l.append(item) }
    return l
}

// MARK: - editor defaults

private func sizedTile(_ kind: String, _ id: String, _ width: String, _ height: String) -> HubTile {
    var t = HubTile(id: id, kind: kind)
    t.width = width
    t.height = height
    return t
}

/// A new tile of `kind` carrying ONLY its own kind's fields — the server's per-kind
/// `extra="forbid"` rejects a field that belongs to another kind.
func defaultTile(_ kind: String, _ id: String) -> HubTile {
    switch kind {
    case "stat":
        var t = sizedTile(kind, id, "quarter", "short")
        t.stat = "latest"
        t.compare = "none"
        return t
    case "chart":
        var t = sizedTile(kind, id, "full", "tall")
        t.regimen = false
        t.annotations = true
        return t
    case "adherence", "medications":
        var t = sizedTile(kind, id, "half", "tall")
        t.supplement_ids = []
        return t
    case "appointments":
        var t = sizedTile(kind, id, "half", "short")
        t.days_ahead = 30
        return t
    case "note":
        var t = sizedTile(kind, id, "half", "short")
        t.text = ""
        return t
    case "overlay":
        var t = sizedTile(kind, id, "full", "tall")
        t.series = []
        t.markers = []
        return t
    case "correlation":
        var t = sizedTile(kind, id, "half", "tall")
        t.lag_days = 0
        return t
    case "compare":
        var t = sizedTile(kind, id, "full", "short")
        t.refs = []
        t.stat = "mean"
        t.mode = "previous_period"
        return t
    case "episodes":
        var t = sizedTile(kind, id, "half", "short")
        t.kinds = []
        return t
    case "screening":
        var t = sizedTile(kind, id, "half", "short")
        t.keys = []
        return t
    case "glucose", "insulin", "carbs", "triggers", "stand_test":
        return sizedTile(kind, id, "full", "tall")
    default:
        return sizedTile(kind, id, "half", "short")
    }
}

/// Switch a compare tile's mode, clearing the fields the other modes use.
func withCompareMode(_ t: HubTile, _ mode: String) -> HubTile {
    var c = t
    switch mode {
    case "custom":
        c.mode = mode
        c.supplement_id = nil
        c.edge = nil
        c.days = nil
    case "regimen_change":
        c.mode = mode
        c.a = nil
        c.b = nil
        c.edge = t.edge ?? "start"
        c.days = t.days ?? 30
    default:
        c.mode = "previous_period"
        c.a = nil
        c.b = nil
        c.supplement_id = nil
        c.edge = nil
        c.days = nil
    }
    return c
}

/// Series the picker may offer for `kind` — the rest are shown greyed out.
func seriesAllowed(_ kind: String, _ stat: String?, _ s: HubSeriesOut) -> Bool {
    switch kind {
    case "chart": return s.ref.domain == "measurement"
    case "lab_trend": return s.ref.domain == "lab"
    case "stat", "compare": return stat != "in_range_pct" || s.ref.domain == "measurement"
    case "overlay", "correlation": return true
    default: return false
    }
}

/// "12 readings · kg" / "1 day · h" — the picker's second line.
func seriesMeta(_ s: HubSeriesOut) -> String {
    let noun = s.native_grain == "day" ? "day" : "reading"
    let count = "\(s.count) \(noun)\(s.count == 1 ? "" : "s")"
    guard let unit = s.unit, !unit.trimmingCharacters(in: .whitespaces).isEmpty else { return count }
    return "\(count) · \(unit)"
}

private func windowIncomplete(_ w: HubWindow?) -> Bool { w?.start == nil || w?.end == nil }

private func windowReversed(_ w: HubWindow?) -> Bool {
    guard let s = w?.start, let e = w?.end else { return false }
    return s > e
}

/// Why "Add tile" is disabled, or nil when the tile is valid (mirrors the server validators).
func tileConfigProblem(_ t: HubTile) -> String? {
    switch t.kind {
    case "stat":
        guard let ref = t.ref else { return "Choose a series." }
        return t.stat == "in_range_pct" && ref.domain != "measurement" ? "% in range needs a measurement." : nil
    case "chart":
        guard let ref = t.ref else { return "Choose a series." }
        return ref.domain != "measurement" ? "Charts show one measurement — choose a measurement." : nil
    case "lab_trend":
        return (t.analyte ?? "").trimmingCharacters(in: .whitespaces).isEmpty ? "Choose a lab test." : nil
    case "note":
        return (t.text ?? "").count > 2000 ? "Notes can be up to 2000 characters." : nil
    case "overlay":
        let n = (t.series ?? []).count
        if n == 0 { return "Choose at least one series." }
        return n > 4 ? "An overlay holds up to 4 series." : nil
    case "correlation":
        guard let x = t.x, let y = t.y else { return "Choose two series." }
        return sameRef(x, y) ? "Choose two different series." : nil
    case "compare":
        let n = (t.refs ?? []).count
        if n == 0 { return "Choose at least one series." }
        if n > 4 { return "Compare up to 4 series." }
        if t.stat == "in_range_pct" && (t.refs ?? []).contains(where: { $0.domain != "measurement" }) { return "% in range needs measurements." }
        if t.mode == "custom" && (windowIncomplete(t.a) || windowIncomplete(t.b)) { return "Choose both periods." }
        if t.mode == "custom" && (windowReversed(t.a) || windowReversed(t.b)) {
            return "Each period needs a start on or before its end."
        }
        if t.mode == "regimen_change" && (t.supplement_id == nil || t.edge == nil || t.days == nil) {
            return "Choose the medication change to compare around."
        }
        return nil
    case "triggers":
        return (t.pack ?? "").trimmingCharacters(in: .whitespaces).isEmpty ? "Choose a condition pack." : nil
    case "assessment":
        return (t.questionnaire_key ?? "").trimmingCharacters(in: .whitespaces).isEmpty ? "Choose a questionnaire." : nil
    default:
        return nil
    }
}

private func nonEmptyJoined(_ parts: [String], _ sep: String) -> String? {
    parts.isEmpty ? nil : parts.joined(separator: sep)
}

/// A title for a new tile from what it shows (nil = the kind label is title enough).
func suggestedTitle(_ t: HubTile, _ labelOf: (SeriesRef) -> String?) -> String? {
    switch t.kind {
    case "stat", "chart":
        return t.ref.flatMap(labelOf)
    case "lab_trend":
        return t.analyte.flatMap { labelOf(SeriesRef(domain: "lab", key: $0)) }
    case "correlation":
        guard let x = t.x.flatMap(labelOf), let y = t.y.flatMap(labelOf) else { return nil }
        return "\(x) vs \(y)"
    case "overlay":
        return nonEmptyJoined((t.series ?? []).compactMap { labelOf($0.ref) }, " · ")
    case "compare":
        return nonEmptyJoined((t.refs ?? []).compactMap(labelOf), " · ")
    default:
        return nil
    }
}

func finalizeTile(_ t: HubTile, _ labelOf: (SeriesRef) -> String?) -> HubTile {
    guard (t.title ?? "").trimmingCharacters(in: .whitespaces).isEmpty else { return t }
    var c = t
    c.title = suggestedTitle(t, labelOf)
    return c
}

/// What a tile is called on screen: the user's title, else what the data says, else the kind.
func defaultTileTitle(_ t: HubTile, _ result: TileResult?) -> String {
    if let title = t.title, !title.trimmingCharacters(in: .whitespaces).isEmpty { return title }
    var fromResult: String?
    switch t.kind {
    case "stat":
        fromResult = result?.stat?.label.flatMap { $0.trimmingCharacters(in: .whitespaces).isEmpty ? nil : $0 } // A7
    case "chart", "overlay", "lab_trend":
        fromResult = nonEmptyJoined((result?.series?.series ?? []).map(\.label), " · ")
    case "correlation":
        fromResult = result?.correlation.map { "\($0.x_label) vs \($0.y_label)" }
    case "compare":
        fromResult = nonEmptyJoined((result?.compare?.rows ?? []).map(\.label), " · ")
    default:
        fromResult = nil
    }
    if let fromResult { return fromResult }
    if let ref = t.ref, ref.domain == "measurement" { return seriesLabel(ref.key) }
    return tileKindLabel(t.kind)
}

/// The status line a tile frame shows INSTEAD of its content, or nil to render the content. A data
/// tile whose hub-data read failed says so — it is never drawn as an empty tile; tiles that fetch
/// their own data (and notes) never wait on hub-data.
func tileFrameMessage(_ kind: String, _ result: TileResult?, _ dataFailed: Bool, dataLoading: Bool = true) -> String? {
    // TWIN: Android HubState.tileFrameMessage, web HubTileView.staticPresentation.
    // Python resolve_adherence's successful empty payload needs the no-schedule body.
    if kind == "adherence", let result, result.status == "empty" {
        return result.supplements != nil && result.intakes != nil ? nil : tileStatusMessage("unavailable", nil, nil)
    }
    if let result { return tileStatusMessage(result.status, result.reason, result.detail) }
    if SELF_FETCHING_KINDS.contains(kind) || kind == "note" { return nil }
    return (dataFailed || !dataLoading) ? tileStatusMessage("unavailable", nil, nil) : nil
}

// MARK: - editor choices (value → HubCopy label)

let STAT_OPTIONS: [(String, String)] = [
    ("latest", HubCopy.STAT_LATEST),
    ("mean", HubCopy.STAT_MEAN),
    ("min", HubCopy.STAT_MIN),
    ("max", HubCopy.STAT_MAX),
    ("count", HubCopy.STAT_COUNT),
    ("in_range_pct", HubCopy.STAT_IN_RANGE),
]
let STAT_LABELS: [String: String] = Dictionary(uniqueKeysWithValues: STAT_OPTIONS)
let COMPARE_STAT_OPTIONS: [(String, String)] = STAT_OPTIONS.filter { $0.0 != "latest" }
let COMPARE_MODE_OPTIONS: [(String, String)] = [
    ("previous_period", HubCopy.COMPARE_PREVIOUS),
    ("custom", HubCopy.COMPARE_CUSTOM),
    ("regimen_change", HubCopy.COMPARE_REGIMEN),
]
let LAG_OPTIONS: [(String, String)] = [("0", HubCopy.LAG_SAME_DAY), ("1", HubCopy.LAG_NEXT_DAY)]
let OVERLAY_MARKER_OPTIONS: [(String, String)] = [
    ("episodes", HubCopy.MARKER_EPISODES),
    ("regimen_changes", HubCopy.MARKER_REGIMEN),
    ("annotations", HubCopy.MARKER_NOTES),
]

/// The Size menu: width and height are chosen separately (the other dimension is kept).
let HUB_WIDTH_OPTIONS: [(String, String)] = [
    ("quarter", HubCopy.WIDTH_QUARTER),
    ("half", HubCopy.WIDTH_HALF),
    ("full", HubCopy.WIDTH_FULL),
]
let HUB_HEIGHT_OPTIONS: [(String, String)] = [("short", HubCopy.HEIGHT_SHORT), ("tall", HubCopy.HEIGHT_TALL)]

/// One muted line per series the resolver left out in-app (e.g. a private journal) —
/// `"{label}: {tileStatusMessage("forbidden"|"unavailable", reason)}"`.
func omittedLine(_ o: OmittedSeries) -> String {
    let status = (o.reason == "journal_private" || o.reason == "private_item") ? "forbidden" : "unavailable"
    return "\(o.label): \(tileStatusMessage(status, o.reason, nil) ?? "")"
}

// MARK: - figure text

private func unitSuffix(_ stat: String, _ unit: String?) -> String {
    switch stat {
    case "in_range_pct": return "%"
    case "count": return ""
    default:
        guard let unit, !unit.trimmingCharacters(in: .whitespaces).isEmpty else { return "" }
        return " \(unit)"
    }
}

// ↔ web StatTile/CompareBars ↔ Android ui/HubState.kt. Counts/percentages keep hub formatting.
private func hubStatNumber(_ v: Double, _ stat: String, _ unit: String?, _ ref: SeriesRef?, _ locale: String?) -> String {
    if let ref, ref.domain == "lab", stat != "count", stat != "in_range_pct" {
        return formatLabValue(ref.key, v, unit, locale: locale)
    }
    return hubNumber(v)
}

/// The big figure of a Number tile ("82 kg", "120/80 mmHg", "76.5%", "14", "—").
func statValueText(_ s: StatData, _ ref: SeriesRef? = nil, locale: String? = nil) -> String {
    guard let v = s.value else { return "—" }
    if s.stat == "count" { return String(Int64(v.rounded())) }
    let format = { (value: Double) in hubStatNumber(value, s.stat, s.unit, ref, locale) }
    let body: String
    if let v2 = s.value2, s.stat != "in_range_pct" {
        body = "\(format(v))/\(format(v2))"
    } else {
        body = format(v)
    }
    return body + unitSuffix(s.stat, s.unit)
}

/// The "vs previous period" line: the server's delta, or the withheld copy when either side has
/// fewer than SPARSE_READINGS; nil when no comparison was asked for.
func statDeltaText(_ s: StatData, _ ref: SeriesRef? = nil, locale: String? = nil) -> String? {
    guard let prevN = s.previous_n else { return nil }
    guard let d = s.delta else {
        return tileStatusMessage(
            "insufficient", "not_enough_readings", TileDetail(have: min(s.n, prevN), need: sparseReadings)
        )
    }
    let unit: String
    switch s.stat {
    case "in_range_pct": unit = " points"
    case "count": unit = ""
    default: unit = s.unit.flatMap { $0.trimmingCharacters(in: .whitespaces).isEmpty ? nil : " \($0)" } ?? ""
    }
    return "\(d > 0 ? "+" : "")\(hubStatNumber(d, s.stat, s.unit, ref, locale))\(unit) vs previous period"
}

func inRangeLabel(_ v: String) -> String { rangeVerdictText(v) }

func compareCellText(_ value: Double?, _ unit: String?, _ stat: String, _ n: Int, _ ref: SeriesRef? = nil, locale: String? = nil) -> String {
    let v = value.map { stat == "count" ? String(Int64($0.rounded())) : hubStatNumber($0, stat, unit, ref, locale) + unitSuffix(stat, unit) } ?? "—"
    return "\(v) · n = \(n)"
}

func compareDeltaText(_ row: CompareRow, _ stat: String, locale: String? = nil) -> String {
    guard let d = row.delta, !row.withheld else {
        return tileStatusMessage(
            "insufficient", "not_enough_readings", TileDetail(have: min(row.a_n, row.b_n), need: sparseReadings)
        ) ?? "Not enough data yet."
    }
    return "Change: \(d > 0 ? "+" : "")\(hubStatNumber(d, stat, row.unit, row.ref, locale))\(unitSuffix(stat, row.unit))"
}

/// VoiceOver uses the same values as the visible compare row. ↔ Android compareRowDescription.
func compareRowDescription(_ row: CompareRow, _ stat: String, locale: String? = nil) -> String {
    "\(row.label): \(HubCopy.BEFORE.lowercased()) \(compareCellText(row.a, row.unit, stat, row.a_n, row.ref, locale: locale)), " +
        "\(HubCopy.AFTER.lowercased()) \(compareCellText(row.b, row.unit, stat, row.b_n, row.ref, locale: locale))"
}

/// The value-axis title under a compare chart.
func compareAxisTitle(_ stat: String) -> String { "\(STAT_LABELS[stat] ?? stat) per period" }

/// (what, why) pairs for the share dialog's "Left out of the shared view" list.
func shareDrops(_ preview: HubSharePreviewOut, _ tiles: [HubTile]) -> [(String, String)] {
    preview.dropped.map { d in
        let name = d.series_label
            ?? d.tile_title
            ?? tiles.first { $0.id == d.tile_id }.map { defaultTileTitle($0, nil) }
            ?? "A tile"
        return (name, d.reason == "journal" ? HubCopy.DROP_JOURNAL : HubCopy.DROP_PRIVATE)
    }
}

// MARK: - errors

/// A hub write that failed: offline copy on a transport failure (layout edits are never queued),
/// else the server's reason.
func hubWriteError(_ e: Error) -> String {
    if e is URLError { return HubCopy.OFFLINE }
    if let api = e as? ApiError { return httpDetail(api) ?? "That didn't save — try again." }
    return "That didn't save — try again."
}

func hubReadError(_ e: Error?) -> String {
    if let api = e as? ApiError, api.status == 404 { return "This hub no longer exists." }
    return "Couldn't load this hub. Nothing has been lost."
}

/// Exact saved local dates, rather than a relative preset evaluated on reopening. TWIN P6.
func hubSnapshotRange(_ data: HubDataOut) -> TimeRangeSel {
    let dates = hubWindowDates(data.window, data.tz)
    return TimeRangeSel(preset: "custom", start: dates.start, end: dates.end)
}
