import XCTest
@testable import DossierMD

/// Pure iOS hub helpers (UI/HubState.swift). No views, no network.
/// TWIN: android HubStateTest.kt — same cases, same names (plus XCTest's `test_` prefix).
final class HubStateTests: XCTestCase {
    func decode<T: Decodable>(_ json: String) -> T {
        try! JSONDecoder().decode(T.self, from: Data(json.utf8))
    }

    func note(_ id: String) -> HubTile {
        var t = HubTile(id: id, kind: "note")
        t.text = id
        return t
    }

    /// A HubOut holding `tiles`; `extra` appends fields (`,"is_virtual":true` …).
    func hub(_ tiles: [HubTile], version: Int = 3, extra: String = "") -> HubOut {
        let tilesJson = String(data: try! JSONEncoder().encode(tiles), encoding: .utf8)!
        return decode(
            #"{"id":"h1","member_id":"m1","title":"My hub","version":\#(version),"# +
                #""default_window":{"preset":"90d"},"tiles":\#(tilesJson)\#(extra)}"#
        )
    }

    // --- editor reducer --------------------------------------------------------------------

    func test_a_completed_snapshot_missing_a_new_layout_tile_is_unavailable() {
        XCTAssertEqual("This tile couldn't be loaded.", tileFrameMessage("chart", nil, false, dataLoading: false))
        XCTAssertNil(tileFrameMessage("chart", nil, false, dataLoading: true))
        XCTAssertNil(tileFrameMessage("note", nil, false, dataLoading: false))
    }

    func test_adding_appends_in_order_and_ignores_a_duplicate_id() {
        let d = draftFrom(hub([note("a")]))
        let added = applyHubEdit(d, .Add(note("b")))
        XCTAssertEqual(["a", "b"], added.tiles.map(\.id))
        XCTAssertEqual(added, applyHubEdit(added, .Add(note("a"))))
    }

    func test_adding_past_the_24_tile_limit_is_a_no_op() {
        let full = draftFrom(hub((1 ... HUB_MAX_TILES).map { note("t\($0)") }))
        XCTAssertEqual(full, applyHubEdit(full, .Add(note("extra"))))
        let replaced = applyHubEdit(full, .ReplaceAll((1 ... 30).map { note("r\($0)") }))
        XCTAssertEqual(HUB_MAX_TILES, replaced.tiles.count)
    }

    func test_move_up_and_down_swap_neighbours_and_stop_at_the_ends() {
        let d = draftFrom(hub([note("a"), note("b"), note("c")]))
        XCTAssertEqual(["b", "a", "c"], applyHubEdit(d, .MoveUp("b")).tiles.map(\.id))
        XCTAssertEqual(["a", "c", "b"], applyHubEdit(d, .MoveDown("b")).tiles.map(\.id))
        XCTAssertEqual(d, applyHubEdit(d, .MoveUp("a")))
        XCTAssertEqual(d, applyHubEdit(d, .MoveDown("c")))
        XCTAssertEqual(d, applyHubEdit(d, .MoveUp("missing")))
        XCTAssertFalse(canMoveUp(d, "a"))
        XCTAssertTrue(canMoveUp(d, "b"))
        XCTAssertTrue(canMoveDown(d, "b"))
        XCTAssertFalse(canMoveDown(d, "c"))
        XCTAssertFalse(canMoveDown(d, "missing"))
    }

    func test_resize_replace_and_remove_touch_only_their_tile() {
        let d = draftFrom(hub([note("a"), note("b")]))
        let resized = applyHubEdit(d, .Resize("b", "full", "tall"))
        XCTAssertEqual("full", resized.tiles[1].width)
        XCTAssertEqual("tall", resized.tiles[1].height)
        XCTAssertNil(resized.tiles[0].width)
        var fresh = HubTile(id: "a", kind: "note")
        fresh.text = "new"
        XCTAssertEqual("new", applyHubEdit(d, .Replace(fresh)).tiles[0].text)
        XCTAssertEqual(["a"], applyHubEdit(d, .Remove("b")).tiles.map(\.id))
    }

    func test_new_tile_ids_are_unique_and_match_the_server_pattern() {
        XCTAssertEqual("lab-trend-1", newTileId("lab_trend", []))
        XCTAssertEqual("lab-trend-2", newTileId("lab_trend", ["lab-trend-1"]))
        XCTAssertEqual("stat-3", newTileId("stat", ["stat-1", "stat-2"]))
        let pattern = try! NSRegularExpression(pattern: "^[A-Za-z0-9_-]+$")
        for kind in ["stat", "stand_test", "correlation"] {
            let id = newTileId(kind, [])
            XCTAssertNotNil(pattern.firstMatch(in: id, range: NSRange(id.startIndex..., in: id)), id)
            XCTAssertLessThanOrEqual(id.count, 40)
        }
    }

    func test_keep_mine_rebases_my_tiles_onto_the_servers_version() {
        let mine = applyHubEdit(draftFrom(hub([note("a")], version: 3)), .Add(note("b")))
        let theirs = hub([note("z")], version: 7)
        let rebased = keepMine(mine, theirs)
        XCTAssertEqual(7, rebased.version)
        XCTAssertEqual(["a", "b"], rebased.tiles.map(\.id))
        XCTAssertEqual(7, rebased.toUpdate().version)
    }

    func test_the_update_body_carries_the_draft() {
        let u = applyHubEdit(draftFrom(hub([note("a")])), .Retitle("Renamed")).toUpdate()
        XCTAssertEqual(3, u.version)
        XCTAssertEqual("Renamed", u.title)
        XCTAssertEqual(HubWindow(preset: "90d"), u.default_window)
        XCTAssertEqual(["a"], u.tiles.map(\.id))
    }

    func test_dirty_only_when_something_changed() {
        let h = hub([note("a")])
        XCTAssertFalse(hubDraftDirty(draftFrom(h), h))
        XCTAssertTrue(hubDraftDirty(applyHubEdit(draftFrom(h), .Retitle("x")), h))
        XCTAssertTrue(hubDraftDirty(applyHubEdit(draftFrom(h), .SetWindow(HubWindow(preset: "30d"))), h))
        XCTAssertTrue(hubDraftDirty(applyHubEdit(draftFrom(h), .Remove("a")), h))
    }

    // --- layout / window / navigation / realtime -------------------------------------------

    func sized(_ id: String, _ width: String) -> HubTile {
        var t = HubTile(id: id, kind: "note")
        t.width = width
        return t
    }

    func summary(_ id: String, record: String? = nil, position: Int = 0, hidden: Bool = false,
                 virtual: Bool = false, customized: Bool = false, tiles: Int = 0) -> HubSummaryOut {
        let rec = record.map { #","record_id":"\#($0)""# } ?? ""
        return decode(
            #"{"id":"\#(id)","member_id":"m1","title":"T\#(id)","position":\#(position),"hidden":\#(hidden),"# +
                #""is_virtual":\#(virtual),"customized":\#(customized),"tile_count":\#(tiles)\#(rec)}"#
        )
    }

    func test_rows_pack_in_order_and_never_exceed_the_columns() {
        let tiles = [sized("a", "quarter"), sized("b", "half"), sized("c", "quarter"), sized("d", "full"), sized("e", "half")]
        XCTAssertEqual(
            [["a:1", "b:2", "c:1"], ["d:4"], ["e:2"]],
            hubRows(tiles, "desktop").map { $0.map { "\($0.tile.id):\($0.span)" } }
        )
        XCTAssertEqual([["a", "b"], ["c"], ["d"], ["e"]], hubRows(tiles, "tablet").map { $0.map(\.tile.id) })
        XCTAssertEqual(["a", "b", "c", "d", "e"], hubRows(tiles, "phone").map { $0.single.tile.id })
    }

    func test_windows_round_trip_between_the_chips_and_the_contract() {
        XCTAssertEqual(HubWindow(preset: "30d"), hubWindowOf(TimeRangeSel(preset: "30d")))
        XCTAssertEqual(
            HubWindow(start: "2026-01-01", end: "2026-02-01"),
            hubWindowOf(TimeRangeSel(preset: "custom", start: "2026-02-01", end: "2026-01-01"))
        )
        XCTAssertEqual(HubWindow(preset: "90d"), hubWindowOf(TimeRangeSel(preset: "custom")))
        XCTAssertEqual(TimeRangeSel(preset: "1y"), rangeSelOf(HubWindow(preset: "1y")))
        XCTAssertEqual(
            TimeRangeSel(preset: "custom", start: "2026-01-01", end: "2026-02-01"),
            rangeSelOf(HubWindow(start: "2026-01-01", end: "2026-02-01"))
        )
        XCTAssertEqual(TimeRangeSel(preset: "90d"), rangeSelOf(nil))
    }

    func test_share_window_days_use_null_for_the_hubs_own_default_window() {
        let today = "2026-09-28"
        let ninety = HubWindow(preset: "90d")
        // Nil = the hub's default window (incl. All) — the server resolves it.
        XCTAssertNil(shareWindowDays(TimeRangeSel(preset: "90d"), ninety, today: today))
        XCTAssertNil(shareWindowDays(TimeRangeSel(preset: "all"), HubWindow(preset: "all"), today: today))
        // Any other window is sent as days, inside the report link's 7…365 bound.
        XCTAssertEqual(7, shareWindowDays(TimeRangeSel(preset: "7d"), ninety, today: today))
        XCTAssertEqual(365, shareWindowDays(TimeRangeSel(preset: "1y"), ninety, today: today))
        XCTAssertEqual(365, shareWindowDays(TimeRangeSel(preset: "all"), ninety, today: today))
        XCTAssertEqual(7, shareWindowDays(TimeRangeSel(preset: "custom", start: "2026-01-01", end: "2026-01-03"), ninety, today: today))
        XCTAssertEqual(365, shareWindowDays(TimeRangeSel(preset: "custom", start: "2024-01-01", end: "2026-01-01"), ninety, today: today))
        XCTAssertEqual(31, shareWindowDays(TimeRangeSel(preset: "custom", start: "2026-01-01", end: "2026-01-31"), ninety, today: today))
        XCTAssertEqual("in the last 30 days", shareWindowPhrase(30, ninety))
        XCTAssertEqual("in the last 90 days", shareWindowPhrase(nil, ninety))
        XCTAssertEqual("on record", shareWindowPhrase(nil, HubWindow(preset: "all")))
    }

    func test_hub_routes_encode_virtual_ids() {
        // Mobile nav routes are `hubs` (list) and `hubs/{hubId}`.
        let virtual = "r:6f1c2b3a-0000-4000-8000-000000000001:0"
        let route = hubRoute(virtual)
        XCTAssertEqual("hubs/r%3A6f1c2b3a-0000-4000-8000-000000000001%3A0", route)
        XCTAssertEqual(virtual, String(route.dropFirst("hubs/".count)).removingPercentEncoding)
        // RouteBuilder reads it back through parseRoute + removingPercentEncoding.
        let parsed = parseRoute(hubRoute(virtual, checkin: true))
        XCTAssertEqual("hubs", parsed.base)
        XCTAssertEqual(virtual, parsed.args.first?.removingPercentEncoding)
        XCTAssertEqual("checkin", parsed.query["do"])
        let uuid = "6f1c2b3a-0000-4000-8000-000000000002"
        XCTAssertEqual("hubs/\(uuid)", hubRoute(uuid))
    }

    func test_a_condition_record_redirects_to_its_first_visible_hub() {
        let hubs = [
            summary("r:rec:1", record: "rec", position: 2, virtual: true),
            summary("hidden", record: "rec", position: 0, hidden: true),
            summary("r:rec:0", record: "rec", position: 1, virtual: true),
            summary("other", record: "zzz", position: 0),
        ]
        XCTAssertEqual("r:rec:0", hubForRecord(hubs, "rec")?.id)
        XCTAssertEqual("hidden", hubForRecord(hubs.filter { $0.hidden || $0.record_id != "rec" }, "rec")?.id)
        XCTAssertNil(hubForRecord(hubs, "none"))
    }

    @MainActor
    func test_realtime_resources_map_to_the_right_refresh() {
        XCTAssertEqual(.LAYOUT, hubRefreshFor("hubs"))
        XCTAssertEqual(.LAYOUT, hubRefreshFor("records"))
        for r in ["measurements", "supplements", "lab-panels", "sleep", "journal", "doses", "episodes",
                  "assessments", "nutrition", "workouts", "checkins", "stand-tests", "events",
                  "measurement-annotations", "metric-ranges"] {
            XCTAssertEqual(.DATA, hubRefreshFor(r), r)
        }
        XCTAssertNil(hubRefreshFor("notifications"))
        let layout = HubsRefresh.shared.layout
        let data = HubsRefresh.shared.data
        HubsRefresh.shared.bump(.DATA)
        XCTAssertEqual(layout, HubsRefresh.shared.layout)
        XCTAssertEqual(data + 1, HubsRefresh.shared.data)
        HubsRefresh.shared.bump(.LAYOUT)
        XCTAssertEqual(layout + 1, HubsRefresh.shared.layout)
        XCTAssertEqual(data + 2, HubsRefresh.shared.data)
    }

    @MainActor
    func test_realtime_bursts_coalesce_into_one_data_refresh() async throws {
        // A CGM stream must not re-resolve a hub per reading — once, after the LAST event.
        // (Real time, scaled down: 200 ms window, pokes every 50 ms.)
        var fired = 0
        let coalescer = HubRefreshCoalescer(delayMs: 200) { fired += 1 }
        for _ in 0 ..< 10 {
            coalescer.poke()
            try await Task.sleep(nanoseconds: 50_000_000)
        }
        XCTAssertEqual(0, fired)
        try await Task.sleep(nanoseconds: 600_000_000)
        XCTAssertEqual(1, fired)
        XCTAssertEqual(2_000, HUB_REFRESH_DEBOUNCE_MS)
    }

    func sessionWith(_ flags: [String: Bool]) -> Session {
        Session(me: decode(#"{"id":"u1","email":"a@example.com","display_name":"A"}"#),
                activeFamilyId: "f1", selfMemberId: nil, featureFlags: flags, flagResolution: .resolved)
    }

    func test_hub_builder_fails_closed() {
        // Builder and ordinary flags both require resolved explicit true.
        XCTAssertFalse(hubBuilderOn(sessionWith([:])))
        XCTAssertFalse(hubBuilderOn(sessionWith(["hub_builder": false])))
        XCTAssertTrue(hubBuilderOn(sessionWith(["hub_builder": true])))
        for state in [FlagResolution.pending, .error] {
            var unresolved = sessionWith(["hub_builder": true, "labs": true])
            unresolved.flagResolution = state
            XCTAssertFalse(hubBuilderOn(unresolved))
            XCTAssertFalse(tileKindAvailable("overlay", hubFlags(unresolved)))
            XCTAssertFalse(hubFlags(unresolved)("labs"))
        }
        // Explicit labs enablement does not grant builder analysis kinds.
        XCTAssertFalse(hubFlags(sessionWith([:]))("labs"))
        let flags = hubFlags(sessionWith(["labs": true]))
        XCTAssertFalse(flags("hub_builder"))
        XCTAssertTrue(flags("labs"))
        XCTAssertFalse(tileKindAvailable("overlay", flags))
        XCTAssertTrue(tileKindAvailable("overlay", hubFlags(sessionWith(["hub_builder": true]))))
        // The onboarding key, byte-identical with web/Android.
        XCTAssertEqual("hubs", HUBS_ONBOARDING_KEY)
    }

    func test_the_resolver_timezone_is_the_account_zone_else_an_iana_device_zone() {
        XCTAssertEqual("Europe/Paris", hubTz("Europe/Paris", "America/New_York"))
        XCTAssertEqual("America/New_York", hubTz(nil, "America/New_York"))
        XCTAssertEqual("America/New_York", hubTz("  ", "America/New_York"))
        XCTAssertNil(hubTz(nil, "GMT+01:00"))
        XCTAssertNil(hubTz(nil, "UTC"))
    }

    func test_hub_rows_describe_themselves() {
        XCTAssertEqual("1 tile · From a template", hubSubtitle(summary("a", virtual: true, tiles: 1)))
        XCTAssertEqual("3 tiles · Customized", hubSubtitle(summary("b", customized: true, tiles: 3)))
        XCTAssertEqual("0 tiles", hubSubtitle(summary("c")))
    }

    func test_a_new_hub_needs_a_title_or_a_template() {
        XCTAssertNil(newHubCreate("  ", nil, nil))
        XCTAssertEqual(decode(#"{"mode":"blank","title":"My energy"}"#) as HubCreate, newHubCreate("  My energy ", nil, nil))
        XCTAssertEqual(
            decode(#"{"mode":"template","template_key":"diabetes","record_id":"rec1"}"#) as HubCreate,
            newHubCreate("", "diabetes", "rec1")
        )
        XCTAssertEqual(
            decode(#"{"mode":"template","template_key":"diabetes","title":"Mine"}"#) as HubCreate,
            newHubCreate("Mine", "diabetes", nil)
        )
    }

    func test_rich_panels_bring_their_own_card() {
        for k in ["glucose", "insulin", "carbs", "triggers", "stand_test"] { XCTAssertTrue(hubTileOwnsCard(k), k) }
        for k in ["stat", "episodes", "medications", "note"] { XCTAssertFalse(hubTileOwnsCard(k), k) }
    }

    func test_tile_kinds_follow_their_feature_flags_and_viewing_analysis_is_never_gated() {
        let off: Set<String> = ["labs", "hub_builder", "trigger_finder", "documents"]
        let flag: (String) -> Bool = { !off.contains($0) }
        XCTAssertFalse(tileKindAvailable("lab_trend", flag))
        XCTAssertFalse(tileKindAvailable("overlay", flag))
        XCTAssertFalse(tileKindAvailable("triggers", flag))
        XCTAssertTrue(tileKindAvailable("stat", flag))
        XCTAssertTrue(tileKindAvailable("adherence", flag))
        XCTAssertTrue(tileKindVisible("overlay", flag))
        XCTAssertFalse(tileKindVisible("lab_trend", flag))
        XCTAssertFalse(tileKindAvailable("documents", flag))
        XCTAssertFalse(tileKindVisible("documents", flag))
        XCTAssertTrue(tileKindVisible("documents", { _ in true }))
        // A lab trend renders the resolver's series — only the condition panels fetch their own.
        XCTAssertFalse(SELF_FETCHING_KINDS.contains("lab_trend"))
    }

    @MainActor
    func test_revert_sends_the_guard_and_conflict_keeps_the_hub_and_requests_reload() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [HubRevertURLProtocol.self]
        let api = ApiService(tokens: TokenStore(), session: URLSession(configuration: config),
                             baseURL: { URL(string: "https://fixture.invalid/")! })
        var reloads = 0
        HubRevertURLProtocol.reject = false
        defer { HubRevertURLProtocol.reject = false }
        try await revertHub(api, "f1", "h1") { reloads += 1 }
        XCTAssertEqual("true", HubRevertURLProtocol.revertFlag)
        XCTAssertEqual(0, reloads)
        HubRevertURLProtocol.reject = true
        do {
            try await revertHub(api, "f1", "h1") { reloads += 1 }
            XCTFail("a stale Revert must not succeed")
        } catch let e as ApiError {
            XCTAssertEqual(409, e.status)
            XCTAssertEqual("You can delete it instead.", friendlyWriteError(e, "fallback"))
        }
        XCTAssertEqual("true", HubRevertURLProtocol.revertFlag)
        XCTAssertEqual(1, reloads)
        let retained = try await api.hub("f1", "h1")
        XCTAssertEqual("Mine", retained.title)
        XCTAssertEqual("h1", retained.id)
    }

    func test_hub_actions_depend_on_template_restorability() {
        let virtual = hub([], extra: #","is_virtual":true,"template_key":"diabetes","record_id":"rec""#)
        XCTAssertEqual(["hide"], hubActions(virtual))
        let customised = hub([], extra: #","customized":true,"template_key":"diabetes","record_id":"rec","template_restorable":true"#)
        XCTAssertEqual(["hide", "revert"], hubActions(customised))
        var ended = customised
        ended.template_restorable = false
        XCTAssertEqual(["hide", "delete"], hubActions(ended))
        ended.record_id = nil
        XCTAssertEqual(["hide", "delete"], hubActions(ended))
        var copied = customised
        copied.template_key = nil
        copied.template_restorable = false
        XCTAssertEqual(["delete"], hubActions(copied))
        var uncustomised = customised
        uncustomised.customized = false
        XCTAssertEqual(["hide"], hubActions(uncustomised))
        XCTAssertEqual(["delete"], hubActions(hub([])))
    }

    func test_hub_contract_additions_decode_and_default_for_older_servers() {
        let summaryJson = #"{"id":"h1","member_id":"m1","title":"My hub"}"#
        let layoutJson = #"{"id":"h1","member_id":"m1","title":"My hub","default_window":{"preset":"90d"}}"#
        let oldSummary: HubSummaryOut = decode(summaryJson)
        let oldLayout: HubOut = decode(layoutJson)
        XCTAssertFalse(oldSummary.template_restorable)
        XCTAssertFalse(oldLayout.template_restorable)
        let summary: HubSummaryOut = decode(String(summaryJson.dropLast()) + #","template_restorable":true}"#)
        let layout: HubOut = decode(String(layoutJson.dropLast()) + #","template_restorable":true}"#)
        XCTAssertTrue(summary.template_restorable)
        XCTAssertTrue(layout.template_restorable)
        let oldPreview: HubSharePreviewOut = decode("{}")
        XCTAssertEqual([], oldPreview.tiles)
        let preview: HubSharePreviewOut = decode(#"{"tiles":[{"id":"n1","kind":"note","text":"Shared"}]}"#)
        var note = HubTile(id: "n1", kind: "note")
        note.text = "Shared"
        XCTAssertEqual([note], preview.tiles)
    }

    func test_moving_or_resizing_does_not_change_the_preview_key() {
        var a = HubTile(id: "a", kind: "note")
        a.text = "x"
        var b = HubTile(id: "b", kind: "note")
        b.text = "y"
        let key = previewKey([a, b])
        XCTAssertEqual(key, previewKey([b, a]))
        var bigA = a
        bigA.width = "full"
        bigA.height = "tall"
        XCTAssertEqual(key, previewKey([bigA, b]))
        var changed = a
        changed.text = "changed"
        XCTAssertNotEqual(key, previewKey([changed, b]))
    }

    // --- tile config, titles and figure text ------------------------------------------------

    let weight = SeriesRef(domain: "measurement", key: "weight")
    let mood = SeriesRef(domain: "mood", key: "journal")

    /// app/schemas/hubs.py — every field each Tile config model declares beyond the common ones.
    let kindFields: [String: Set<String>] = [
        "stat": ["ref", "stat", "compare"],
        "chart": ["ref", "regimen", "annotations"],
        "adherence": ["supplement_ids", "item_kind"],
        "lab_trend": ["analyte"],
        "sleep": [],
        "mood": [],
        "appointments": ["days_ahead"],
        "note": ["text"],
        "overlay": ["series", "markers"],
        "correlation": ["x", "y", "lag_days"],
        "compare": ["refs", "stat", "mode", "a", "b", "supplement_id", "edge", "days"],
        "glucose": [],
        "insulin": [],
        "carbs": [],
        "triggers": ["pack"],
        "stand_test": [],
        "episodes": ["kinds"],
        "assessment": ["questionnaire_key"],
        "documents": [],
        "screening": ["keys"],
        "medications": ["supplement_ids"],
    ]
    let commonFields: Set<String> = ["id", "kind", "width", "height", "title", "window"]

    func keysOf(_ t: HubTile) -> Set<String> {
        let obj = try! JSONSerialization.jsonObject(with: JSONEncoder().encode(t)) as! [String: Any]
        return Set(obj.keys)
    }

    func test_default_tiles_never_carry_a_field_from_another_kind() {
        XCTAssertEqual(Set(TILE_KIND_LABELS.keys), Set(kindFields.keys))
        for kind in TILE_KIND_LABELS.keys {
            let t = defaultTile(kind, "\(kind)-1")
            let extra = keysOf(t).subtracting(commonFields).subtracting(kindFields[kind]!)
            XCTAssertTrue(extra.isEmpty, "\(kind) carries \(extra)")
            let finalized = finalizeTile(t) { _ in "Label" }
            XCTAssertTrue(keysOf(finalized).subtracting(commonFields).subtracting(kindFields[kind]!).isEmpty, kind)
        }
    }

    func test_compare_mode_changes_clear_the_other_modes_fields() {
        var base = defaultTile("compare", "c")
        base.refs = [weight]
        var regimen = withCompareMode(base, "regimen_change")
        regimen.supplement_id = "s1"
        XCTAssertEqual("start", regimen.edge)
        XCTAssertEqual(30, regimen.days)
        var custom = withCompareMode(regimen, "custom")
        XCTAssertNil(custom.supplement_id)
        XCTAssertNil(custom.edge)
        XCTAssertNil(custom.days)
        custom.a = HubWindow(start: "2026-01-01", end: "2026-01-31")
        let back = withCompareMode(custom, "previous_period")
        XCTAssertNil(back.a)
        XCTAssertEqual("previous_period", back.mode)
        XCTAssertTrue(keysOf(back).subtracting(commonFields).subtracting(kindFields["compare"]!).isEmpty)
    }

    func test_refs_compare_after_defaulting_their_field() {
        var withField = weight
        withField.field = "value"
        XCTAssertTrue(sameRef(weight, withField))
        withField.field = "value2"
        XCTAssertFalse(sameRef(weight, withField))
        XCTAssertTrue(sameRef(SeriesRef(domain: "lab", key: "hba1c"), SeriesRef(domain: "lab", key: "hba1c", field: nil)))
        XCTAssertEqual(["a", "c"], toggledIn(["a", "b", "c"], "b"))
        XCTAssertEqual(["a", "b"], toggledIn(["a"], "b"))
    }

    func test_the_editor_greys_out_impossible_series() {
        let m: HubSeriesOut = decode(#"{"ref":{"domain":"measurement","key":"weight"},"label":"Weight","unit":"kg","native_grain":"reading","count":12}"#)
        let lab: HubSeriesOut = decode(#"{"ref":{"domain":"lab","key":"hba1c"},"label":"HbA1c","unit":"%","native_grain":"reading","count":3}"#)
        let sleep: HubSeriesOut = decode(#"{"ref":{"domain":"sleep","key":"night"},"label":"Sleep","unit":"h","native_grain":"day","count":1}"#)
        XCTAssertTrue(seriesAllowed("chart", nil, m))
        XCTAssertFalse(seriesAllowed("chart", nil, lab))
        XCTAssertTrue(seriesAllowed("lab_trend", nil, lab))
        XCTAssertFalse(seriesAllowed("lab_trend", nil, m))
        XCTAssertFalse(seriesAllowed("stat", "in_range_pct", sleep))
        XCTAssertTrue(seriesAllowed("stat", "mean", sleep))
        XCTAssertEqual("12 readings · kg", seriesMeta(m))
        XCTAssertEqual("1 day · h", seriesMeta(sleep))
    }

    func test_config_problems_block_add_until_the_tile_is_valid() {
        XCTAssertEqual("Choose a series.", tileConfigProblem(defaultTile("stat", "s")))
        var stat = defaultTile("stat", "s")
        stat.ref = weight
        XCTAssertNil(tileConfigProblem(stat))
        XCTAssertEqual("Choose a series.", tileConfigProblem(defaultTile("chart", "c")))
        var chart = defaultTile("chart", "c")
        chart.ref = mood
        XCTAssertEqual("Charts show one measurement — choose a measurement.", tileConfigProblem(chart))
        var corr = defaultTile("correlation", "c")
        var weightValue = weight
        weightValue.field = "value"
        corr.x = weight
        corr.y = weightValue
        XCTAssertEqual("Choose two different series.", tileConfigProblem(corr))
        corr.y = mood
        XCTAssertNil(tileConfigProblem(corr))
        XCTAssertEqual("Choose at least one series.", tileConfigProblem(defaultTile("overlay", "o")))
        var overlay = defaultTile("overlay", "o")
        overlay.series = Array(repeating: OverlaySeries(ref: weight, axis: "left"), count: 5)
        XCTAssertEqual("An overlay holds up to 4 series.", tileConfigProblem(overlay))
        var cmp = defaultTile("compare", "c")
        cmp.refs = [weight]
        var custom = withCompareMode(cmp, "custom")
        XCTAssertEqual("Choose both periods.", tileConfigProblem(custom))
        custom.a = HubWindow(start: "2026-02-01", end: "2026-01-01")
        custom.b = HubWindow(start: "2026-03-01", end: "2026-03-31")
        XCTAssertEqual("Each period needs a start on or before its end.", tileConfigProblem(custom))
        XCTAssertEqual("Choose a condition pack.", tileConfigProblem(defaultTile("triggers", "t")))
        var longNote = defaultTile("note", "n")
        longNote.text = String(repeating: "x", count: 2001)
        XCTAssertEqual("Notes can be up to 2000 characters.", tileConfigProblem(longNote))
        XCTAssertNil(tileConfigProblem(defaultTile("glucose", "g")))
    }

    func test_new_tiles_get_a_title_from_their_series() {
        let labels: [(SeriesRef, String)] = [(weight, "Weight"), (mood, "Mood")]
        let labelOf: (SeriesRef) -> String? = { r in labels.first { sameRef($0.0, r) }?.1 }
        var stat = defaultTile("stat", "s")
        stat.ref = weight
        XCTAssertEqual("Weight", finalizeTile(stat, labelOf).title)
        var corr = defaultTile("correlation", "c")
        corr.x = weight
        corr.y = mood
        XCTAssertEqual("Weight vs Mood", finalizeTile(corr, labelOf).title)
        var overlay = defaultTile("overlay", "o")
        overlay.series = [OverlaySeries(ref: weight, axis: "left"), OverlaySeries(ref: mood, axis: "left")]
        XCTAssertEqual("Weight · Mood", finalizeTile(overlay, labelOf).title)
        stat.title = "Mine"
        XCTAssertEqual("Mine", finalizeTile(stat, labelOf).title)
        XCTAssertNil(finalizeTile(defaultTile("sleep", "z"), labelOf).title)
    }

    let win = #"{"start":"2026-06-30T00:00:00Z","end":"2026-09-28T00:00:00Z"}"#

    func result(_ kind: String, _ status: String, _ reason: String? = nil, fields: String = "") -> TileResult {
        let r = reason.map { #","reason":"\#($0)""# } ?? ""
        return decode(#"{"tile_id":"t","kind":"\#(kind)","status":"\#(status)""# + r + #","window":\#(win)\#(fields)}"#)
    }

    func test_empty_adherence_payload_reaches_the_no_schedule_body_without_masking_denial() {
        let fields = #","supplements":[],"intakes":[]"#
        XCTAssertNil(tileFrameMessage("adherence", result("adherence", "empty", fields: fields), false))
        XCTAssertEqual("You don't have access to this.", tileFrameMessage("adherence", result("adherence", "forbidden", fields: fields), false))
        XCTAssertEqual("This tile couldn't be loaded.", tileFrameMessage("adherence", result("adherence", "empty", fields: #","intakes":[]"#), false))
        XCTAssertEqual("This tile couldn't be loaded.", tileFrameMessage("adherence", result("adherence", "empty", fields: #","supplements":[]"#), false))
    }

    func test_a_failed_hub_data_read_never_renders_as_an_empty_tile() {
        // No result + the read FAILED: say so, never an empty tile.
        XCTAssertEqual("This tile couldn't be loaded.", tileFrameMessage("stat", nil, true))
        // No result yet, still loading: the renderer shows its spinner.
        XCTAssertNil(tileFrameMessage("stat", nil, false))
        // Self-fetching panels never wait on hub-data.
        XCTAssertNil(tileFrameMessage("glucose", nil, true))
        // A lab trend renders the resolver's series, so it IS a data tile.
        XCTAssertEqual("This tile couldn't be loaded.", tileFrameMessage("lab_trend", nil, true))
        XCTAssertNil(tileFrameMessage("note", nil, true))
        XCTAssertNil(tileFrameMessage("stat", result("stat", "ok"), false))
        XCTAssertEqual("This journal is private.", tileFrameMessage("mood", result("mood", "forbidden", "journal_private"), false))
    }

    func test_default_titles_prefer_the_users_then_the_data_then_the_kind() {
        var titled = HubTile(id: "a", kind: "stat")
        titled.title = "Mine"
        titled.ref = weight
        XCTAssertEqual("Mine", defaultTileTitle(titled, nil))
        var stat = HubTile(id: "a", kind: "stat")
        stat.ref = weight
        XCTAssertEqual("Weight", defaultTileTitle(stat, nil))
        XCTAssertEqual("Sleep", defaultTileTitle(HubTile(id: "a", kind: "sleep"), nil))
        var triggers = HubTile(id: "a", kind: "triggers")
        triggers.pack = "migraine"
        XCTAssertEqual("Trigger finder", defaultTileTitle(triggers, nil))
        // A Number tile is titled by the resolver's series label.
        let statResult = result("stat", "ok", fields: #","stat":{"stat":"mean","label":"Fasting glucose"}"#)
        XCTAssertEqual("Fasting glucose", defaultTileTitle(stat, statResult))
        // A lab trend is titled by its series.
        let labResult = result("lab_trend", "ok", fields: #","series":{"series":[{"ref":{"domain":"lab","key":"hba1c"},"label":"HbA1c","grain":"raw"}]}"#)
        var lab = HubTile(id: "a", kind: "lab_trend")
        lab.analyte = "hba1c"
        XCTAssertEqual("HbA1c", defaultTileTitle(lab, labResult))
    }

    func test_omitted_series_are_named_with_the_t2_copy() {
        // One muted line per series left out in-app — never a silent gap.
        XCTAssertEqual("Mood: This journal is private.", omittedLine(decode(#"{"label":"Mood","reason":"journal_private"}"#)))
        XCTAssertEqual(
            "Birth control: Hidden because it's marked private.",
            omittedLine(decode(#"{"label":"Birth control","reason":"private_item"}"#))
        )
        XCTAssertEqual(
            "Weight: Something this tile uses no longer exists.",
            omittedLine(decode(#"{"label":"Weight","reason":"reference_missing"}"#))
        )
    }

    // ↔ web HubTileView.test.tsx ↔ Android HubStateTest.kt. Swift authored only.
    func test_lab_stat_and_compare_text_preserve_detectable_values_and_accessible_names() {
        let ref = SeriesRef(domain: "lab", key: "psa")
        let s: StatData = decode(#"{"stat":"latest","value":0.004,"unit":"ng/mL","n":5,"previous_n":5,"delta":0.002}"#)
        let result = TileResult(tile_id: "s", kind: "stat", status: "ok", window: ResolvedWindow(start: "2026-09-01", end: "2026-09-30"), stat: s)
        for (locale, v, d) in [("en-GB", "0.004", "0.002"), ("de-DE", "0,004", "0,002")] {
            XCTAssertEqual("\(v) ng/mL", statValueText(s, ref, locale: locale))
            XCTAssertEqual("Latest PSA: \(v) ng/mL", tileDescription("stat", "Latest PSA", result, ref, locale: locale))
            XCTAssertEqual("+\(d) ng/mL vs previous period", statDeltaText(s, ref, locale: locale))
            let row = CompareRow(ref: ref, label: "PSA", unit: "ng/mL", a: 0.004, a_n: 5, b: 0.002, b_n: 5, delta: -0.002)
            XCTAssertEqual("\(v) ng/mL · n = 5", compareCellText(row.a, row.unit, "mean", row.a_n, row.ref, locale: locale))
            XCTAssertEqual("Change: -\(d) ng/mL", compareDeltaText(row, "mean", locale: locale))
            XCTAssertEqual("PSA: before \(v) ng/mL · n = 5, after \(d) ng/mL · n = 5", compareRowDescription(row, "mean", locale: locale))
        }
        let hba1c = SeriesRef(domain: "lab", key: "hba1c")
        XCTAssertEqual("7.8 % · n = 5", compareCellText(7.8229801445694935, "%", "mean", 5, hba1c, locale: "en-GB"))
        var zero = s; zero.delta = 0; zero.unit = "%"
        XCTAssertEqual("0.0 % vs previous period", statDeltaText(zero, hba1c, locale: "en-GB"))
        var known = s; known.value = 7.8229801445694935; known.unit = "%"
        XCTAssertEqual("7.8 %", statValueText(known, hba1c, locale: "en-GB"))
        known.value = 62.5; known.unit = "mmol/mol"
        XCTAssertEqual("63 mmol/mol", statValueText(known, hba1c, locale: "en-GB"))
        known.value = 1.005; known.unit = "mmol/L"
        XCTAssertEqual("1.01 mmol/L", statValueText(known, SeriesRef(domain: "lab", key: "ldl"), locale: "en-GB"))
        var count = s; count.stat = "count"; count.value = 14
        XCTAssertEqual("14", statValueText(count, ref, locale: "en-GB"))
        var percent = s; percent.stat = "in_range_pct"; percent.value = 76.49
        XCTAssertEqual("76.5%", statValueText(percent, ref, locale: "en-GB"))
        XCTAssertEqual("0 ng/mL", statValueText(s, SeriesRef(domain: "measurement", key: "psa"), locale: "en-GB"))
    }

    func test_stat_figures_read_like_the_accessible_name() {
        XCTAssertEqual("82 kg", statValueText(decode(#"{"stat":"latest","value":82.0,"unit":"kg"}"#)))
        XCTAssertEqual("120/80 mmHg", statValueText(decode(#"{"stat":"latest","value":120.0,"value2":80.0,"unit":"mmHg"}"#)))
        XCTAssertEqual("76.5%", statValueText(decode(#"{"stat":"in_range_pct","value":76.49,"unit":"mmol/L"}"#)))
        XCTAssertEqual("14", statValueText(decode(#"{"stat":"count","value":14.0}"#)))
        XCTAssertEqual("—", statValueText(decode(#"{"stat":"mean"}"#)))
        XCTAssertEqual(
            "+1.5 kg vs previous period",
            statDeltaText(decode(#"{"stat":"mean","value":82.0,"unit":"kg","n":9,"previous":80.5,"previous_n":7,"delta":1.5}"#))
        )
        XCTAssertEqual(
            "-2 kg vs previous period",
            statDeltaText(decode(#"{"stat":"mean","value":80.0,"unit":"kg","n":9,"previous_n":7,"delta":-2.0}"#))
        )
        XCTAssertEqual(
            "+5 points vs previous period",
            statDeltaText(decode(#"{"stat":"in_range_pct","value":70.0,"n":20,"previous_n":20,"delta":5.0}"#))
        )
        // Withheld below SPARSE_READINGS on either side — the T2 copy, never a fake delta.
        XCTAssertEqual(
            "Not enough readings to compare yet — 3 of 5.",
            statDeltaText(decode(#"{"stat":"mean","value":80.0,"n":3,"previous_n":8}"#))
        )
        // No comparison requested.
        XCTAssertNil(statDeltaText(decode(#"{"stat":"mean","value":80.0,"n":3}"#)))
        XCTAssertEqual("Above your range", inRangeLabel("high"))
        XCTAssertEqual("Within your range", inRangeLabel("normal"))
        XCTAssertEqual("Below your range", inRangeLabel("low"))
    }

    func test_compare_rows_state_n_and_withhold_thin_deltas() {
        XCTAssertEqual("82.4 kg · n = 14", compareCellText(82.43, "kg", "mean", 14))
        XCTAssertEqual("— · n = 0", compareCellText(nil, "kg", "mean", 0))
        XCTAssertEqual("64% · n = 30", compareCellText(64.0, "mmol/L", "in_range_pct", 30))
        let row: CompareRow = decode(#"{"ref":{"domain":"measurement","key":"weight"},"label":"Weight","unit":"kg","a":84.0,"a_n":10,"b":82.0,"b_n":12,"delta":-2.0}"#)
        XCTAssertEqual("Change: -2 kg", compareDeltaText(row, "mean"))
        let thin: CompareRow = decode(#"{"ref":{"domain":"measurement","key":"weight"},"label":"Weight","unit":"kg","a":84.0,"a_n":10,"b":82.0,"b_n":2,"withheld":true}"#)
        XCTAssertEqual("Not enough readings to compare yet — 2 of 5.", compareDeltaText(thin, "mean"))
        XCTAssertEqual("Average per period", compareAxisTitle("mean"))
    }

    func test_the_share_preview_names_what_is_left_out() {
        var moodTile = HubTile(id: "m", kind: "mood")
        moodTile.title = "Mood"
        let tiles = [moodTile, HubTile(id: "o", kind: "overlay")]
        let preview: HubSharePreviewOut = decode(
            #"{"included":["o"],"dropped":[{"tile_id":"m","reason":"journal"},"# +
                #"{"tile_id":"o","series_label":"Birth control","reason":"private_item"},"# +
                #"{"tile_id":"gone","tile_title":"Old overlay","reason":"private_item"}]}"#
        )
        // The server's own title wins over our fallback (DroppedItem.tile_title).
        XCTAssertEqual(
            ["Mood|\(HubCopy.DROP_JOURNAL)", "Birth control|\(HubCopy.DROP_PRIVATE)", "Old overlay|\(HubCopy.DROP_PRIVATE)"],
            shareDrops(preview, tiles).map { "\($0.0)|\($0.1)" }
        )
    }

    func test_write_failures_read_as_offline_or_the_servers_reason() {
        struct Boom: Error {}
        XCTAssertEqual(HubCopy.OFFLINE, hubWriteError(URLError(.notConnectedToInternet)))
        XCTAssertEqual("Too many tiles", hubWriteError(ApiError.http(status: 422, body: #"{"detail":"Too many tiles"}"#, contentType: nil, requestId: nil, retryAfterSeconds: nil)))
        XCTAssertEqual("That didn't save — try again.", hubWriteError(Boom()))
        XCTAssertEqual("This hub no longer exists.", hubReadError(ApiError.http(status: 404, body: "{}", contentType: nil, requestId: nil, retryAfterSeconds: nil)))
        XCTAssertEqual("Couldn't load this hub. Nothing has been lost.", hubReadError(URLError(.timedOut)))
        // Size menu + stat labels come from HubCopy.
        XCTAssertEqual([HubCopy.WIDTH_QUARTER, HubCopy.WIDTH_HALF, HubCopy.WIDTH_FULL], HUB_WIDTH_OPTIONS.map(\.1))
        XCTAssertEqual([HubCopy.HEIGHT_SHORT, HubCopy.HEIGHT_TALL], HUB_HEIGHT_OPTIONS.map(\.1))
        XCTAssertEqual(HubCopy.STAT_IN_RANGE, STAT_LABELS["in_range_pct"])
    }

    func test_changing_to_percent_in_range_cannot_save_a_non_measurement_series() {
        let mood = SeriesRef(domain: "mood", key: "mood")
        var stat = defaultTile("stat", "s"); stat.ref = mood; stat.stat = "in_range_pct"
        var compare = defaultTile("compare", "c"); compare.refs = [mood]; compare.stat = "in_range_pct"
        XCTAssertEqual("% in range needs a measurement.", tileConfigProblem(stat))
        XCTAssertEqual("% in range needs measurements.", tileConfigProblem(compare))
    }

    func test_reopening_a_snapshot_uses_its_exact_local_dates_not_todays_relative_preset() {
        var saved = HubDataOut(window: ResolvedWindow(start: "2025-09-27T23:00:00Z", end: "2026-09-27T22:59:59.999999Z", preset: "1y"), tz: "Europe/London", generated_at: "2026-09-28T10:00:00Z")
        XCTAssertEqual(TimeRangeSel(preset: "custom", start: "2025-09-28", end: "2026-09-27"), hubSnapshotRange(saved))
        saved.window.end = "2026-09-27T23:00:00Z"
        XCTAssertEqual("2026-09-28", hubSnapshotRange(saved).end)
    }

    func test_resolved_window_dates_use_the_response_zone_across_midnight_and_dst() {
        let january = ResolvedWindow(start: "2025-12-31T23:00:00Z", end: "2026-01-31T22:59:59.999999Z")
        let march = ResolvedWindow(start: "2026-03-01T05:00:00Z", end: "2026-04-01T03:59:59.999999Z")
        XCTAssertEqual("2026-01-01", hubWindowDates(january, "Europe/Zurich").start)
        XCTAssertEqual("2026-01-31", hubWindowDates(january, "Europe/Zurich").end)
        XCTAssertEqual("2026-03-01", hubWindowDates(march, "America/New_York").start)
        XCTAssertEqual("2026-03-31", hubWindowDates(march, "America/New_York").end)
        XCTAssertEqual("Before · \(fmtDate("2026-01-01"))–\(fmtDate("2026-01-31"))", compareWindowLabel("Before", january, "Europe/Zurich"))
    }

    func test_panel_request_bounds_use_the_response_zone_and_inclusive_end() {
        let dates = hubRequestBounds(TimeRangeSel(preset: "custom", start: "2026-03-01", end: "2026-03-31"), "America/New_York")
        XCTAssertEqual(hubInstantMs("2026-03-01T05:00:00Z"), dates.start.map(hubInstantMs))
        XCTAssertEqual(hubInstantMs("2026-04-01T03:59:59.999Z"), hubInstantMs(dates.end))
    }

    // --- help center ------------------------------------------------------------------------

    func test_the_three_hub_help_articles_exist_with_the_shared_titles() {
        let titles = [
            "build-your-own-hub": "Build your own hub",
            "reading-a-correlation": "Reading a correlation",
            "sharing-a-hub": "Sharing a hub with your clinician",
        ]
        for (slug, title) in titles { XCTAssertEqual(title, helpArticle(slug)?.title, slug) }
        // Wellness posture: the correlation article leads its caveat with the tile's own caption.
        let callouts: [String] = helpArticle("reading-a-correlation")!.body.compactMap {
            if case let .Callout(_, text) = $0 { return text }
            return nil
        }
        XCTAssertTrue(callouts.contains { $0.hasPrefix(CORRELATION_CAPTION) })
        XCTAssertEqual("hubs", HelpRoutes.HUBS)
        for slug in titles.keys { XCTAssertNil(helpArticle(slug)!.appRoute, slug) }
    }
}

private extension Array {
    /// Kotlin `single()`: the one element of a one-element list.
    var single: Element {
        precondition(count == 1, "expected exactly one element, got \(count)")
        return self[0]
    }
}


private final class HubRevertURLProtocol: URLProtocol {
    static var reject = false
    static var revertFlag: String?
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let deleting = request.httpMethod == "DELETE"
        if deleting {
            Self.revertFlag = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?
                .queryItems?.first { $0.name == "revert" }?.value
        }
        let status = deleting ? (Self.reject ? 409 : 204) : 200
        let body = deleting
            ? (Self.reject ? #"{"detail":{"code":"hub_not_restorable","message":"You can delete it instead."}}"# : "")
            : #"{"id":"h1","member_id":"m1","title":"Mine","version":1,"default_window":{"preset":"90d"},"tiles":[]}"#
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1",
                                       headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}
