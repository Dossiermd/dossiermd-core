package com.dossiermd

import com.dossiermd.data.HubDataOut
import com.dossiermd.ui.hubSnapshotRange
import com.dossiermd.ui.CORRELATION_CAPTION
import com.dossiermd.ui.help.Block
import com.dossiermd.ui.help.HelpRoutes
import com.dossiermd.ui.help.helpArticle
import com.dossiermd.data.HubOut
import com.dossiermd.data.HubTile
import com.dossiermd.data.HubWindow
import com.dossiermd.ui.HUB_MAX_TILES
import com.dossiermd.ui.HubEdit
import com.dossiermd.ui.applyHubEdit
import com.dossiermd.ui.canMoveDown
import com.dossiermd.ui.canMoveUp
import com.dossiermd.ui.draftFrom
import com.dossiermd.ui.hubDraftDirty
import com.dossiermd.ui.keepMine
import com.dossiermd.ui.newTileId
import com.dossiermd.ui.toUpdate
import com.dossiermd.data.HubCreate
import com.dossiermd.data.HubSummaryOut
import com.dossiermd.data.Me
import com.dossiermd.data.Session
import com.dossiermd.ui.HUBS_ONBOARDING_KEY
import com.dossiermd.ui.HubRefreshCoalescer
import com.dossiermd.ui.HubRefreshKind
import com.dossiermd.ui.HubsRefresh
import com.dossiermd.ui.TimeRangeSel
import com.dossiermd.ui.hubActions
import com.dossiermd.ui.hubBuilderOn
import com.dossiermd.ui.hubFlags
import com.dossiermd.ui.shareWindowPhrase
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runTest
import com.dossiermd.ui.hubForRecord
import com.dossiermd.ui.hubRefreshFor
import com.dossiermd.ui.hubRoute
import com.dossiermd.ui.hubRows
import com.dossiermd.ui.hubSubtitle
import com.dossiermd.ui.hubTileOwnsCard
import com.dossiermd.ui.hubTz
import com.dossiermd.ui.hubWindowOf
import com.dossiermd.ui.newHubCreate
import com.dossiermd.ui.previewKey
import com.dossiermd.ui.rangeSelOf
import com.dossiermd.ui.shareWindowDays
import com.dossiermd.ui.tileKindAvailable
import com.dossiermd.ui.tileKindVisible
import java.net.URLDecoder
import java.time.LocalDate
import com.dossiermd.data.CompareRow
import com.dossiermd.data.DroppedItem
import com.dossiermd.data.HubSeriesOut
import com.dossiermd.data.HubSharePreviewOut
import com.dossiermd.data.OverlaySeries
import com.dossiermd.data.ResolvedWindow
import com.dossiermd.data.SeriesRef
import com.dossiermd.data.StatData
import com.dossiermd.data.TileResult
import com.dossiermd.data.OmittedSeries
import com.dossiermd.data.SeriesData
import com.dossiermd.data.SeriesPayload
import com.dossiermd.ui.HUB_HEIGHT_OPTIONS
import com.dossiermd.ui.HUB_WIDTH_OPTIONS
import com.dossiermd.ui.STAT_LABELS
import com.dossiermd.ui.omittedLine
import com.dossiermd.ui.HubCopy
import com.dossiermd.ui.TILE_KIND_LABELS
import com.dossiermd.ui.compareAxisTitle
import com.dossiermd.ui.compareCellText
import com.dossiermd.ui.compareDeltaText
import com.dossiermd.ui.defaultTile
import com.dossiermd.ui.defaultTileTitle
import com.dossiermd.ui.finalizeTile
import com.dossiermd.ui.hubReadError
import com.dossiermd.ui.hubWriteError
import com.dossiermd.ui.inRangeLabel
import com.dossiermd.ui.sameRef
import com.dossiermd.ui.seriesAllowed
import com.dossiermd.ui.seriesMeta
import com.dossiermd.ui.shareDrops
import com.dossiermd.ui.statDeltaText
import com.dossiermd.ui.statValueText
import com.dossiermd.ui.tileConfigProblem
import com.dossiermd.ui.tileFrameMessage
import com.dossiermd.ui.toggledIn
import com.dossiermd.ui.withCompareMode
import com.google.gson.Gson
import com.google.gson.JsonParser
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import retrofit2.HttpException
import retrofit2.Response
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Pure Android hub helpers (ui/HubState.kt). No Compose, no network. */
class HubStateTest {
    // ↔ web HubTileView.test.tsx ↔ iOS HubStateTests.swift.
    @Test fun lab_stat_and_compare_text_preserve_detectable_values_and_accessible_names() {
        val ref = SeriesRef("lab", "psa")
        val s = StatData(stat = "latest", value = 0.004, unit = "ng/mL", n = 5, previous_n = 5, delta = 0.002)
        val result = com.dossiermd.data.TileResult(tile_id = "s", kind = "stat", status = "ok",
            window = ResolvedWindow("2026-09-01", "2026-09-30"), stat = s)
        for ((locale, v, d) in listOf(Triple("en-GB", "0.004", "0.002"), Triple("de-DE", "0,004", "0,002"))) {
            assertEquals("$v ng/mL", statValueText(s, ref, locale))
            assertEquals("Latest PSA: $v ng/mL", com.dossiermd.ui.tileDescription("stat", "Latest PSA", result, ref, locale))
            assertEquals("+$d ng/mL vs previous period", statDeltaText(s, ref, locale))
            val row = CompareRow(ref = ref, label = "PSA", unit = "ng/mL", a = 0.004, b = 0.002, a_n = 5, b_n = 5, delta = -0.002)
            assertEquals("$v ng/mL · n = 5", compareCellText(row.a, row.unit, "mean", row.a_n, row.ref, locale))
            assertEquals("Change: -$d ng/mL", com.dossiermd.ui.compareDeltaText(row, "mean", locale))
            assertEquals("PSA: before $v ng/mL · n = 5, after $d ng/mL · n = 5", com.dossiermd.ui.compareRowDescription(row, "mean", locale))
        }
        val hba1c = SeriesRef("lab", "hba1c")
        assertEquals("7.8 % · n = 5", compareCellText(7.8229801445694935, "%", "mean", 5, hba1c, "en-GB"))
        assertEquals("0.0 % vs previous period", statDeltaText(s.copy(delta = 0.0, unit = "%"), hba1c, "en-GB"))
        assertEquals("7.8 %", statValueText(s.copy(value = 7.8229801445694935, unit = "%"), hba1c, "en-GB"))
        assertEquals("63 mmol/mol", statValueText(s.copy(value = 62.5, unit = "mmol/mol"), hba1c, "en-GB"))
        assertEquals("1.01 mmol/L", statValueText(s.copy(value = 1.005, unit = "mmol/L"), SeriesRef("lab", "ldl"), "en-GB"))
        // Counts and percentages are statistics, not lab concentrations; units cannot identify analytes.
        assertEquals("14", statValueText(s.copy(stat = "count", value = 14.0), ref, "en-GB"))
        assertEquals("76.5%", statValueText(s.copy(stat = "in_range_pct", value = 76.49), ref, "en-GB"))
        assertEquals("0 ng/mL", statValueText(s, SeriesRef("measurement", "psa"), "en-GB"))
    }

    @Test fun resolved_window_dates_use_the_response_zone_across_midnight_and_dst() {
        val january = ResolvedWindow("2025-12-31T23:00:00Z", "2026-01-31T22:59:59.999999Z")
        assertEquals(LocalDate.parse("2026-01-01") to LocalDate.parse("2026-01-31"),
            com.dossiermd.ui.hubWindowDates(january, "Europe/Zurich"))
        val march = ResolvedWindow("2026-03-01T05:00:00Z", "2026-04-01T03:59:59.999999Z")
        assertEquals(LocalDate.parse("2026-03-01") to LocalDate.parse("2026-03-31"),
            com.dossiermd.ui.hubWindowDates(march, "America/New_York"))
        assertEquals(TimeRangeSel("custom", "2026-01-01", "2026-01-31"),
            hubSnapshotRange(HubDataOut(january, "Europe/Zurich", "2026-02-01T12:00:00Z", emptyList())))
        assertEquals("Before · ${com.dossiermd.ui.fmtShortDate("2026-01-01")}–${com.dossiermd.ui.fmtShortDate("2026-01-31")}",
            com.dossiermd.ui.compareWindowLabel("Before", january, "Europe/Zurich"))
    }
    private fun note(id: String) = HubTile(id = id, kind = "note", text = id)

    private fun hub(tiles: List<HubTile>, version: Int = 3) = HubOut(
        id = "h1",
        member_id = "m1",
        title = "My hub",
        version = version,
        default_window = HubWindow(preset = "90d"),
        tiles = tiles, inherited_private = false,
    )

    // --- editor reducer --------------------------------------------------------------------

    @Test
    fun adding_appends_in_order_and_ignores_a_duplicate_id() {
        val d = draftFrom(hub(listOf(note("a"))))
        val added = applyHubEdit(d, HubEdit.Add(note("b")))
        assertEquals(listOf("a", "b"), added.tiles.map { it.id })
        assertEquals(added, applyHubEdit(added, HubEdit.Add(note("a"))))
    }

    @Test
    fun adding_past_the_24_tile_limit_is_a_no_op() {
        val full = draftFrom(hub((1..HUB_MAX_TILES).map { note("t$it") }))
        assertEquals(full, applyHubEdit(full, HubEdit.Add(note("extra"))))
        val replaced = applyHubEdit(full, HubEdit.ReplaceAll((1..30).map { note("r$it") }))
        assertEquals(HUB_MAX_TILES, replaced.tiles.size)
    }

    @Test
    fun move_up_and_down_swap_neighbours_and_stop_at_the_ends() {
        val d = draftFrom(hub(listOf(note("a"), note("b"), note("c"))))
        assertEquals(listOf("b", "a", "c"), applyHubEdit(d, HubEdit.MoveUp("b")).tiles.map { it.id })
        assertEquals(listOf("a", "c", "b"), applyHubEdit(d, HubEdit.MoveDown("b")).tiles.map { it.id })
        assertEquals(d, applyHubEdit(d, HubEdit.MoveUp("a")))
        assertEquals(d, applyHubEdit(d, HubEdit.MoveDown("c")))
        assertEquals(d, applyHubEdit(d, HubEdit.MoveUp("missing")))
        assertFalse(canMoveUp(d, "a"))
        assertTrue(canMoveUp(d, "b"))
        assertTrue(canMoveDown(d, "b"))
        assertFalse(canMoveDown(d, "c"))
        assertFalse(canMoveDown(d, "missing"))
    }

    @Test
    fun resize_replace_and_remove_touch_only_their_tile() {
        val d = draftFrom(hub(listOf(note("a"), note("b"))))
        val resized = applyHubEdit(d, HubEdit.Resize("b", "full", "tall"))
        assertEquals("full", resized.tiles[1].width)
        assertEquals("tall", resized.tiles[1].height)
        assertNull(resized.tiles[0].width)
        val replaced = applyHubEdit(d, HubEdit.Replace(HubTile(id = "a", kind = "note", text = "new")))
        assertEquals("new", replaced.tiles[0].text)
        assertEquals(listOf("a"), applyHubEdit(d, HubEdit.Remove("b")).tiles.map { it.id })
    }

    @Test
    fun new_tile_ids_are_unique_and_match_the_server_pattern() {
        val first = newTileId("lab_trend", emptyList())
        assertEquals("lab-trend-1", first)
        assertEquals("lab-trend-2", newTileId("lab_trend", listOf("lab-trend-1")))
        assertEquals("stat-3", newTileId("stat", listOf("stat-1", "stat-2")))
        val pattern = Regex("^[A-Za-z0-9_-]+$")
        for (kind in listOf("stat", "stand_test", "correlation")) {
            val id = newTileId(kind, emptyList())
            assertTrue(id, pattern.matches(id) && id.length <= 40)
        }
    }

    @Test
    fun keep_mine_rebases_my_tiles_onto_the_servers_version() {
        val mine = applyHubEdit(draftFrom(hub(listOf(note("a")), version = 3)), HubEdit.Add(note("b")))
        val theirs = hub(listOf(note("z")), version = 7)
        val rebased = keepMine(mine, theirs)
        assertEquals(7, rebased.version)
        assertEquals(listOf("a", "b"), rebased.tiles.map { it.id })
        assertEquals(7, rebased.toUpdate().version)
    }

    @Test
    fun the_update_body_carries_the_draft() {
        val d = applyHubEdit(draftFrom(hub(listOf(note("a")))), HubEdit.Retitle("Renamed"))
        val u = d.toUpdate()
        assertEquals(3, u.version)
        assertEquals("Renamed", u.title)
        assertEquals(HubWindow(preset = "90d"), u.default_window)
        assertEquals(listOf("a"), u.tiles.map { it.id })
    }

    @Test
    fun dirty_only_when_something_changed() {
        val h = hub(listOf(note("a")))
        assertFalse(hubDraftDirty(draftFrom(h), h))
        assertTrue(hubDraftDirty(applyHubEdit(draftFrom(h), HubEdit.Retitle("x")), h))
        assertTrue(hubDraftDirty(applyHubEdit(draftFrom(h), HubEdit.SetWindow(HubWindow(preset = "30d"))), h))
        assertTrue(hubDraftDirty(applyHubEdit(draftFrom(h), HubEdit.Remove("a")), h))
    }
    // --- layout / window / navigation / realtime -------------------------------------------

    private fun sized(id: String, width: String) = HubTile(id = id, kind = "note", width = width)

    @Test
    fun rows_pack_in_order_and_never_exceed_the_columns() {
        val tiles = listOf(sized("a", "quarter"), sized("b", "half"), sized("c", "quarter"), sized("d", "full"), sized("e", "half"))
        assertEquals(
            listOf(listOf("a" to 1, "b" to 2, "c" to 1), listOf("d" to 4), listOf("e" to 2)),
            hubRows(tiles, "desktop").map { r -> r.map { it.tile.id to it.span } },
        )
        assertEquals(
            listOf(listOf("a", "b"), listOf("c"), listOf("d"), listOf("e")),
            hubRows(tiles, "tablet").map { r -> r.map { it.tile.id } },
        )
        assertEquals(listOf("a", "b", "c", "d", "e"), hubRows(tiles, "phone").map { it.single().tile.id })
    }

    @Test
    fun windows_round_trip_between_the_chips_and_the_contract() {
        assertEquals(HubWindow(preset = "30d"), hubWindowOf(TimeRangeSel(preset = "30d")))
        assertEquals(
            HubWindow(start = "2026-01-01", end = "2026-02-01"),
            hubWindowOf(TimeRangeSel(preset = "custom", start = "2026-02-01", end = "2026-01-01")),
        )
        assertEquals(HubWindow(preset = "90d"), hubWindowOf(TimeRangeSel(preset = "custom")))
        assertEquals(TimeRangeSel(preset = "1y"), rangeSelOf(HubWindow(preset = "1y")))
        assertEquals(
            TimeRangeSel(preset = "custom", start = "2026-01-01", end = "2026-02-01"),
            rangeSelOf(HubWindow(start = "2026-01-01", end = "2026-02-01")),
        )
        assertEquals(TimeRangeSel(preset = "90d"), rangeSelOf(null))
    }

    @Test
    fun share_window_days_use_null_for_the_hubs_own_default_window() {
        val today = LocalDate.parse("2026-09-28")
        val ninety = HubWindow(preset = "90d")
        // Null = the hub's default window (incl. All) — the server resolves it.
        assertNull(shareWindowDays(TimeRangeSel(preset = "90d"), ninety, today))
        assertNull(shareWindowDays(TimeRangeSel(preset = "all"), HubWindow(preset = "all"), today))
        // Any other window is sent as days, inside the report link's 7…365 bound.
        assertEquals(7, shareWindowDays(TimeRangeSel(preset = "7d"), ninety, today))
        assertEquals(365, shareWindowDays(TimeRangeSel(preset = "1y"), ninety, today))
        assertEquals(365, shareWindowDays(TimeRangeSel(preset = "all"), ninety, today))
        assertEquals(7, shareWindowDays(TimeRangeSel("custom", "2026-01-01", "2026-01-03"), ninety, today))
        assertEquals(365, shareWindowDays(TimeRangeSel("custom", "2024-01-01", "2026-01-01"), ninety, today))
        assertEquals(31, shareWindowDays(TimeRangeSel("custom", "2026-01-01", "2026-01-31"), ninety, today))
        assertEquals("in the last 30 days", shareWindowPhrase(30, ninety))
        assertEquals("in the last 90 days", shareWindowPhrase(null, ninety))
        assertEquals("on record", shareWindowPhrase(null, HubWindow(preset = "all")))
    }

    @Test
    fun hub_routes_encode_virtual_ids() {
        // Mobile nav routes are `hubs` (list) and `hubs/{hubId}`.
        val virtual = "r:6f1c2b3a-0000-4000-8000-000000000001:0"
        val route = hubRoute(virtual)
        assertEquals("hubs/r%3A6f1c2b3a-0000-4000-8000-000000000001%3A0", route)
        assertEquals(virtual, URLDecoder.decode(route.removePrefix("hubs/"), "UTF-8"))
        assertEquals("$route?do=checkin", hubRoute(virtual, checkin = true))
        val uuid = "6f1c2b3a-0000-4000-8000-000000000002"
        assertEquals("hubs/$uuid", hubRoute(uuid))
    }

    @Test
    fun a_condition_record_redirects_to_its_first_visible_hub() {
        val hubs = listOf(
            HubSummaryOut(id = "r:rec:1", member_id = "m1", record_id = "rec", title = "B", position = 2, is_virtual = true, inherited_private = false),
            HubSummaryOut(id = "hidden", member_id = "m1", record_id = "rec", title = "H", position = 0, hidden = true, inherited_private = false),
            HubSummaryOut(id = "r:rec:0", member_id = "m1", record_id = "rec", title = "A", position = 1, is_virtual = true, inherited_private = false),
            HubSummaryOut(id = "other", member_id = "m1", record_id = "zzz", title = "O", position = 0, inherited_private = false),
        )
        assertEquals("r:rec:0", hubForRecord(hubs, "rec")?.id)
        assertEquals("hidden", hubForRecord(hubs.filter { it.hidden || it.record_id != "rec" }, "rec")?.id)
        assertNull(hubForRecord(hubs, "none"))
    }

    @Test
    fun realtime_resources_map_to_the_right_refresh() {
        assertEquals(HubRefreshKind.LAYOUT, hubRefreshFor("hubs"))
        assertEquals(HubRefreshKind.LAYOUT, hubRefreshFor("records"))
        for (r in listOf(
            "measurements", "supplements", "lab-panels", "sleep", "journal", "doses", "episodes",
            "assessments", "nutrition", "workouts", "checkins", "stand-tests", "events",
            "measurement-annotations", "metric-ranges",
        )) {
            assertEquals(r, HubRefreshKind.DATA, hubRefreshFor(r))
        }
        assertNull(hubRefreshFor("notifications"))
        val layout = HubsRefresh.layout
        val data = HubsRefresh.data
        HubsRefresh.bump(HubRefreshKind.DATA)
        assertEquals(layout, HubsRefresh.layout)
        assertEquals(data + 1, HubsRefresh.data)
        HubsRefresh.bump(HubRefreshKind.LAYOUT)
        assertEquals(layout + 1, HubsRefresh.layout)
        assertEquals(data + 2, HubsRefresh.data)
    }

    @Test
    fun realtime_bursts_coalesce_into_one_data_refresh() = runTest {
        // A CGM stream must not re-resolve a hub per reading — 2000 ms after the LAST event.
        var fired = 0
        val coalescer = HubRefreshCoalescer(this) { fired++ }
        repeat(10) {
            coalescer.poke()
            advanceTimeBy(500)
        }
        assertEquals(0, fired)
        advanceTimeBy(2_001)
        assertEquals(1, fired)
    }

    private fun sessionWith(flags: Map<String, Boolean>) = Session(
        me = Me(id = "u1", email = "a@example.com", display_name = "A", units = emptyList()),
        activeFamilyId = "f1",
        selfMemberId = null,
        featureFlags = flags,
        flagResolution = com.dossiermd.data.FlagResolution.RESOLVED,
    )

    @Test
    fun hub_builder_fails_closed() {
        // Builder and ordinary flags both require resolved explicit true.
        assertFalse(hubBuilderOn(sessionWith(emptyMap())))
        assertFalse(hubBuilderOn(sessionWith(mapOf("hub_builder" to false))))
        assertTrue(hubBuilderOn(sessionWith(mapOf("hub_builder" to true))))
        for (state in listOf(com.dossiermd.data.FlagResolution.PENDING, com.dossiermd.data.FlagResolution.ERROR)) {
            val unresolved = sessionWith(mapOf("hub_builder" to true, "labs" to true)).copy(flagResolution = state)
            assertFalse(hubBuilderOn(unresolved))
            assertFalse(tileKindAvailable("overlay", hubFlags(unresolved)))
            assertFalse(hubFlags(unresolved)("labs"))
        }
        // Explicit labs enablement does not grant builder analysis kinds.
        assertFalse(hubFlags(sessionWith(emptyMap()))("labs"))
        val flags = hubFlags(sessionWith(mapOf("labs" to true)))
        assertFalse(flags("hub_builder"))
        assertTrue(flags("labs"))
        assertFalse(hubFlags(sessionWith(emptyMap()))("labs"))
        assertFalse(tileKindAvailable("overlay", flags))
        assertTrue(tileKindAvailable("overlay", hubFlags(sessionWith(mapOf("hub_builder" to true)))))
        // The onboarding key, byte-identical with web/iOS.
        assertEquals("hubs", HUBS_ONBOARDING_KEY)
    }

    @Test
    fun the_resolver_timezone_is_the_account_zone_else_an_iana_device_zone() {
        assertEquals("Europe/Paris", hubTz("Europe/Paris", "America/New_York"))
        assertEquals("America/New_York", hubTz(null, "America/New_York"))
        assertEquals("America/New_York", hubTz("  ", "America/New_York"))
        assertNull(hubTz(null, "GMT+01:00"))
        assertNull(hubTz(null, "UTC"))
    }

    @Test
    fun hub_rows_describe_themselves() {
        assertEquals("1 tile · From a template", hubSubtitle(HubSummaryOut(id = "a", member_id = "m", title = "A", tile_count = 1, is_virtual = true, inherited_private = false)))
        assertEquals("3 tiles · Customized", hubSubtitle(HubSummaryOut(id = "b", member_id = "m", title = "B", tile_count = 3, customized = true, inherited_private = false)))
        assertEquals("0 tiles", hubSubtitle(HubSummaryOut(id = "c", member_id = "m", title = "C", inherited_private = false)))
    }

    @Test
    fun a_new_hub_needs_a_title_or_a_template() {
        assertNull(newHubCreate("  ", null, null))
        assertEquals(HubCreate(mode = "blank", title = "My energy"), newHubCreate("  My energy ", null, null))
        assertEquals(
            HubCreate(mode = "template", template_key = "diabetes", record_id = "rec1"),
            newHubCreate("", "diabetes", "rec1"),
        )
        assertEquals(
            HubCreate(mode = "template", template_key = "diabetes", title = "Mine"),
            newHubCreate("Mine", "diabetes", null),
        )
    }

    @Test
    fun rich_panels_bring_their_own_card() {
        for (k in listOf("glucose", "insulin", "carbs", "triggers", "stand_test")) assertTrue(k, hubTileOwnsCard(k))
        for (k in listOf("stat", "episodes", "medications", "note")) assertFalse(k, hubTileOwnsCard(k))
    }

    @Test
    fun tile_kinds_follow_their_feature_flags_and_viewing_analysis_is_never_gated() {
        val off = setOf("labs", "hub_builder", "trigger_finder", "documents")
        val flag: (String) -> Boolean = { it !in off }
        assertFalse(tileKindAvailable("lab_trend", flag))
        assertFalse(tileKindAvailable("overlay", flag))
        assertFalse(tileKindAvailable("triggers", flag))
        assertTrue(tileKindAvailable("stat", flag))
        assertTrue(tileKindAvailable("adherence", flag))
        assertTrue(tileKindVisible("overlay", flag))
        assertFalse(tileKindVisible("lab_trend", flag))
        assertFalse(tileKindAvailable("documents", flag))
        assertFalse(tileKindVisible("documents", flag))
        assertTrue(tileKindVisible("documents") { true })
        // A lab trend renders the resolver's series — only the condition panels fetch their own.
        assertFalse("lab_trend" in com.dossiermd.ui.SELF_FETCHING_KINDS)
    }

    @Test
    fun revert_sends_the_guard_and_conflict_keeps_the_hub_and_requests_reload() = kotlinx.coroutines.runBlocking {
        val hub = HubOut("h1", "m1", title = "Mine", customized = true,
            template_key = "asthma", template_restorable = true, default_window = HubWindow(preset = "90d"), inherited_private = false)
        var reloads = 0
        var revertFlag: Boolean? = null
        var reject = false
        val api = java.lang.reflect.Proxy.newProxyInstance(
            com.dossiermd.data.ApiService::class.java.classLoader,
            arrayOf(com.dossiermd.data.ApiService::class.java),
        ) { _, method, args ->
            when (method.name) {
                "deleteHub" -> {
                    revertFlag = args[2] as Boolean
                    if (reject) throw retrofit2.HttpException(retrofit2.Response.error<Unit>(409,
                        """{"detail":{"code":"hub_not_restorable","message":"You can delete it instead."}}"""
                            .toResponseBody("application/json".toMediaType())))
                    Unit
                }
                "hub" -> hub
                else -> error("Unexpected API call: ${method.name}")
            }
        } as com.dossiermd.data.ApiService
        com.dossiermd.ui.revertHub(api, "f1", hub.id) { reloads++ }
        assertEquals(true, revertFlag)
        assertEquals(0, reloads)
        reject = true
        try {
            com.dossiermd.ui.revertHub(api, "f1", hub.id) { reloads++ }
            org.junit.Assert.fail("a stale Revert must not succeed")
        } catch (e: retrofit2.HttpException) {
            assertEquals(409, e.code())
            assertEquals("You can delete it instead.", com.dossiermd.ui.friendlyWriteError(e, "fallback"))
        }
        assertEquals(true, revertFlag)
        assertEquals(1, reloads)
        assertEquals(hub, api.hub("f1", hub.id))
    }

    @Test
    fun hub_actions_depend_on_template_restorability() {
        val virtual = hub(emptyList()).copy(is_virtual = true, template_key = "diabetes", record_id = "rec")
        assertEquals(setOf("hide"), hubActions(virtual))
        val customised = hub(emptyList()).copy(customized = true, template_key = "diabetes", record_id = "rec", template_restorable = true)
        assertEquals(setOf("hide", "revert"), hubActions(customised))
        val ended = customised.copy(template_restorable = false)
        assertEquals(setOf("hide", "delete"), hubActions(ended))
        assertEquals(setOf("hide", "delete"), hubActions(ended.copy(record_id = null)))
        val copied = customised.copy(template_key = null, template_restorable = false)
        assertEquals(setOf("delete"), hubActions(copied))
        assertEquals(setOf("hide"), hubActions(customised.copy(customized = false)))
        assertEquals(setOf("delete"), hubActions(hub(emptyList())))
    }

    @Test
    fun hub_contract_additions_decode_and_default_for_older_servers() {
        val gson = Gson()
        val summaryJson = """{"id":"h1","member_id":"m1","title":"My hub"}"""
        val layoutJson = """{"id":"h1","member_id":"m1","title":"My hub","default_window":{"preset":"90d"}}"""
        assertFalse(gson.fromJson(summaryJson, HubSummaryOut::class.java).template_restorable)
        assertFalse(gson.fromJson(layoutJson, HubOut::class.java).template_restorable)
        assertTrue(gson.fromJson(summaryJson.dropLast(1) + ""","template_restorable":true}""", HubSummaryOut::class.java).template_restorable)
        assertTrue(gson.fromJson(layoutJson.dropLast(1) + ""","template_restorable":true}""", HubOut::class.java).template_restorable)
        assertEquals(emptyList<HubTile>(), gson.fromJson("{}", HubSharePreviewOut::class.java).tiles)
        val preview = gson.fromJson("""{"tiles":[{"id":"n1","kind":"note","text":"Shared"}]}""", HubSharePreviewOut::class.java)
        assertEquals(listOf(HubTile(id = "n1", kind = "note", text = "Shared")), preview.tiles)
    }

    @Test
    fun moving_or_resizing_does_not_change_the_preview_key() {
        val a = HubTile(id = "a", kind = "note", text = "x")
        val b = HubTile(id = "b", kind = "note", text = "y")
        val key = previewKey(listOf(a, b))
        assertEquals(key, previewKey(listOf(b, a)))
        assertEquals(key, previewKey(listOf(a.copy(width = "full", height = "tall"), b)))
        assertFalse(key == previewKey(listOf(a.copy(text = "changed"), b)))
    }
    // --- tile config, titles and figure text ------------------------------------------------

    private val weight = SeriesRef(domain = "measurement", key = "weight")
    private val mood = SeriesRef(domain = "mood", key = "journal")

    /** app/schemas/hubs.py — every field each Tile config model declares beyond the common ones. */
    private val kindFields: Map<String, Set<String>> = mapOf(
        "stat" to setOf("ref", "stat", "compare"),
        "chart" to setOf("ref", "regimen", "annotations"),
        "adherence" to setOf("supplement_ids", "item_kind"),
        "lab_trend" to setOf("analyte"),
        "sleep" to emptySet(),
        "mood" to emptySet(),
        "appointments" to setOf("days_ahead"),
        "note" to setOf("text"),
        "overlay" to setOf("series", "markers"),
        "correlation" to setOf("x", "y", "lag_days"),
        "compare" to setOf("refs", "stat", "mode", "a", "b", "supplement_id", "edge", "days"),
        "glucose" to emptySet(),
        "insulin" to emptySet(),
        "carbs" to emptySet(),
        "triggers" to setOf("pack"),
        "stand_test" to emptySet(),
        "episodes" to setOf("kinds"),
        "assessment" to setOf("questionnaire_key"),
        "documents" to emptySet(),
        "screening" to setOf("keys"),
        "medications" to setOf("supplement_ids"),
    )
    private val commonFields = setOf("id", "kind", "width", "height", "title", "window")

    private fun keysOf(t: HubTile): Set<String> = JsonParser.parseString(Gson().toJson(t)).asJsonObject.keySet()

    @Test
    fun default_tiles_never_carry_a_field_from_another_kind() {
        assertEquals(TILE_KIND_LABELS.keys, kindFields.keys)
        for (kind in TILE_KIND_LABELS.keys) {
            val t = defaultTile(kind, "$kind-1")
            val extra = keysOf(t) - commonFields - kindFields.getValue(kind)
            assertTrue("$kind carries $extra", extra.isEmpty())
            val finalized = finalizeTile(t) { "Label" }
            assertTrue(kind, (keysOf(finalized) - commonFields - kindFields.getValue(kind)).isEmpty())
        }
    }

    @Test
    fun compare_mode_changes_clear_the_other_modes_fields() {
        val base = defaultTile("compare", "c").copy(refs = listOf(weight))
        val regimen = withCompareMode(base, "regimen_change").copy(supplement_id = "s1")
        assertEquals("start", regimen.edge)
        assertEquals(30, regimen.days)
        val custom = withCompareMode(regimen, "custom")
        assertNull(custom.supplement_id)
        assertNull(custom.edge)
        assertNull(custom.days)
        val back = withCompareMode(custom.copy(a = HubWindow(start = "2026-01-01", end = "2026-01-31")), "previous_period")
        assertNull(back.a)
        assertEquals("previous_period", back.mode)
        assertTrue((keysOf(back) - commonFields - kindFields.getValue("compare")).isEmpty())
    }

    @Test
    fun refs_compare_after_defaulting_their_field() {
        assertTrue(sameRef(weight, weight.copy(field = "value")))
        assertFalse(sameRef(weight, weight.copy(field = "value2")))
        assertTrue(sameRef(SeriesRef("lab", "hba1c"), SeriesRef("lab", "hba1c", null)))
        assertEquals(listOf("a", "c"), toggledIn(listOf("a", "b", "c"), "b"))
        assertEquals(listOf("a", "b"), toggledIn(listOf("a"), "b"))
    }

    @Test
    fun the_editor_greys_out_impossible_series() {
        val m = HubSeriesOut(ref = weight, label = "Weight", unit = "kg", native_grain = "reading", count = 12)
        val lab = HubSeriesOut(ref = SeriesRef("lab", "hba1c"), label = "HbA1c", unit = "%", native_grain = "reading", count = 3)
        val sleep = HubSeriesOut(ref = SeriesRef("sleep", "night"), label = "Sleep", unit = "h", native_grain = "day", count = 1)
        assertTrue(seriesAllowed("chart", null, m))
        assertFalse(seriesAllowed("chart", null, lab))
        assertTrue(seriesAllowed("lab_trend", null, lab))
        assertFalse(seriesAllowed("lab_trend", null, m))
        assertFalse(seriesAllowed("stat", "in_range_pct", sleep))
        assertTrue(seriesAllowed("stat", "mean", sleep))
        assertEquals("12 readings · kg", seriesMeta(m))
        assertEquals("1 day · h", seriesMeta(sleep))
    }

    @Test
    fun config_problems_block_add_until_the_tile_is_valid() {
        assertEquals("Choose a series.", tileConfigProblem(defaultTile("stat", "s")))
        assertNull(tileConfigProblem(defaultTile("stat", "s").copy(ref = weight)))
        assertEquals("Choose a series.", tileConfigProblem(defaultTile("chart", "c")))
        assertEquals(
            "Charts show one measurement — choose a measurement.",
            tileConfigProblem(defaultTile("chart", "c").copy(ref = mood)),
        )
        assertEquals("Choose two different series.", tileConfigProblem(defaultTile("correlation", "c").copy(x = weight, y = weight.copy(field = "value"))))
        assertNull(tileConfigProblem(defaultTile("correlation", "c").copy(x = weight, y = mood)))
        assertEquals("Choose at least one series.", tileConfigProblem(defaultTile("overlay", "o")))
        assertEquals(
            "An overlay holds up to 4 series.",
            tileConfigProblem(defaultTile("overlay", "o").copy(series = List(5) { OverlaySeries(weight) })),
        )
        val custom = withCompareMode(defaultTile("compare", "c").copy(refs = listOf(weight)), "custom")
        assertEquals("Choose both periods.", tileConfigProblem(custom))
        assertEquals(
            "Each period needs a start on or before its end.",
            tileConfigProblem(custom.copy(a = HubWindow(start = "2026-02-01", end = "2026-01-01"), b = HubWindow(start = "2026-03-01", end = "2026-03-31"))),
        )
        assertEquals("Choose a condition pack.", tileConfigProblem(defaultTile("triggers", "t")))
        assertEquals("Notes can be up to 2000 characters.", tileConfigProblem(defaultTile("note", "n").copy(text = "x".repeat(2001))))
        assertNull(tileConfigProblem(defaultTile("glucose", "g")))
    }

    @Test
    fun new_tiles_get_a_title_from_their_series() {
        val labels = mapOf(weight to "Weight", mood to "Mood")
        val labelOf: (SeriesRef) -> String? = { r -> labels.entries.firstOrNull { sameRef(it.key, r) }?.value }
        assertEquals("Weight", finalizeTile(defaultTile("stat", "s").copy(ref = weight), labelOf).title)
        assertEquals("Weight vs Mood", finalizeTile(defaultTile("correlation", "c").copy(x = weight, y = mood), labelOf).title)
        assertEquals("Weight · Mood", finalizeTile(defaultTile("overlay", "o").copy(series = listOf(OverlaySeries(weight), OverlaySeries(mood))), labelOf).title)
        assertEquals("Mine", finalizeTile(defaultTile("stat", "s").copy(ref = weight, title = "Mine"), labelOf).title)
        assertNull(finalizeTile(defaultTile("sleep", "z"), labelOf).title)
    }

    private val win = ResolvedWindow(start = "2026-06-30T00:00:00Z", end = "2026-09-28T00:00:00Z")

    private fun result(kind: String, status: String, reason: String? = null) =
        TileResult(tile_id = "t", kind = kind, status = status, reason = reason, window = win)

    @Test
    fun a_completed_snapshot_missing_a_new_layout_tile_is_unavailable() {
        assertEquals("This tile couldn't be loaded.", tileFrameMessage("chart", null, false, dataLoading = false))
        assertNull(tileFrameMessage("chart", null, false, dataLoading = true))
        assertNull(tileFrameMessage("note", null, false, dataLoading = false))
        assertNull(tileFrameMessage("glucose", null, false, dataLoading = false))
    }

    @Test
    fun empty_adherence_payload_reaches_the_no_schedule_body_without_masking_denial() {
        val empty = result("adherence", "empty").copy(supplements = emptyList(), intakes = emptyList())
        assertNull(tileFrameMessage("adherence", empty, false))
        assertEquals("You don't have access to this.", tileFrameMessage("adherence", empty.copy(status = "forbidden"), false))
        assertEquals("This tile couldn't be loaded.", tileFrameMessage("adherence", empty.copy(supplements = null), false))
        assertEquals("This tile couldn't be loaded.", tileFrameMessage("adherence", empty.copy(intakes = null), false))
    }

    @Test
    fun a_failed_hub_data_read_never_renders_as_an_empty_tile() {
        // No result + the read FAILED: say so, never an empty tile.
        assertEquals("This tile couldn't be loaded.", tileFrameMessage("stat", null, dataFailed = true))
        // No result yet, still loading: the renderer shows its spinner.
        assertNull(tileFrameMessage("stat", null, dataFailed = false))
        // Self-fetching panels never wait on hub-data.
        assertNull(tileFrameMessage("glucose", null, dataFailed = true))
        // A lab trend renders the resolver's series, so it IS a data tile.
        assertEquals("This tile couldn't be loaded.", tileFrameMessage("lab_trend", null, dataFailed = true))
        assertNull(tileFrameMessage("note", null, dataFailed = true))
        assertNull(tileFrameMessage("stat", result("stat", "ok"), dataFailed = false))
        assertEquals("This journal is private.", tileFrameMessage("mood", result("mood", "forbidden", "journal_private"), false))
    }

    @Test
    fun default_titles_prefer_the_users_then_the_data_then_the_kind() {
        assertEquals("Mine", defaultTileTitle(HubTile(id = "a", kind = "stat", title = "Mine", ref = weight), null))
        assertEquals("Weight", defaultTileTitle(HubTile(id = "a", kind = "stat", ref = weight), null))
        assertEquals("Sleep", defaultTileTitle(HubTile(id = "a", kind = "sleep"), null))
        assertEquals("Trigger finder", defaultTileTitle(HubTile(id = "a", kind = "triggers", pack = "migraine"), null))
        // A Number tile is titled by the resolver's series label.
        val statResult = result("stat", "ok").copy(stat = StatData(stat = "mean", label = "Fasting glucose"))
        assertEquals("Fasting glucose", defaultTileTitle(HubTile(id = "a", kind = "stat", ref = weight), statResult))
        // A lab trend is titled by its series.
        val labResult = result("lab_trend", "ok").copy(
            series = SeriesData(series = listOf(SeriesPayload(ref = SeriesRef("lab", "hba1c"), label = "HbA1c", grain = "raw"))),
        )
        assertEquals("HbA1c", defaultTileTitle(HubTile(id = "a", kind = "lab_trend", analyte = "hba1c"), labResult))
    }

    @Test
    fun omitted_series_are_named_with_the_t2_copy() {
        // One muted line per series left out in-app — never a silent gap.
        assertEquals("Mood: This journal is private.", omittedLine(OmittedSeries("Mood", "journal_private")))
        assertEquals("Birth control: Hidden because it's marked private.", omittedLine(OmittedSeries("Birth control", "private_item")))
        assertEquals(
            "Weight: Something this tile uses no longer exists.",
            omittedLine(OmittedSeries("Weight", "reference_missing")),
        )
    }

    @Test
    fun stat_figures_read_like_the_accessible_name() {
        assertEquals("82 kg", statValueText(StatData(stat = "latest", value = 82.0, unit = "kg")))
        assertEquals("120/80 mmHg", statValueText(StatData(stat = "latest", value = 120.0, value2 = 80.0, unit = "mmHg")))
        assertEquals("76.5%", statValueText(StatData(stat = "in_range_pct", value = 76.49, unit = "mmol/L")))
        assertEquals("14", statValueText(StatData(stat = "count", value = 14.0)))
        assertEquals("—", statValueText(StatData(stat = "mean")))
        assertEquals("+1.5 kg vs previous period", statDeltaText(StatData(stat = "mean", value = 82.0, unit = "kg", n = 9, previous = 80.5, previous_n = 7, delta = 1.5)))
        assertEquals("-2 kg vs previous period", statDeltaText(StatData(stat = "mean", value = 80.0, unit = "kg", n = 9, previous_n = 7, delta = -2.0)))
        assertEquals("+5 points vs previous period", statDeltaText(StatData(stat = "in_range_pct", value = 70.0, n = 20, previous_n = 20, delta = 5.0)))
        // Withheld below SPARSE_READINGS on either side — the T2 copy, never a fake delta.
        assertEquals(
            "Not enough readings to compare yet — 3 of 5.",
            statDeltaText(StatData(stat = "mean", value = 80.0, n = 3, previous_n = 8)),
        )
        // No comparison requested.
        assertNull(statDeltaText(StatData(stat = "mean", value = 80.0, n = 3)))
        assertEquals("Above your range", inRangeLabel("high"))
        assertEquals("Within your range", inRangeLabel("normal"))
        assertEquals("Below your range", inRangeLabel("low"))
    }

    @Test
    fun compare_rows_state_n_and_withhold_thin_deltas() {
        assertEquals("82.4 kg · n = 14", compareCellText(82.43, "kg", "mean", 14))
        assertEquals("— · n = 0", compareCellText(null, "kg", "mean", 0))
        assertEquals("64% · n = 30", compareCellText(64.0, "mmol/L", "in_range_pct", 30))
        val row = CompareRow(ref = weight, label = "Weight", unit = "kg", a = 84.0, a_n = 10, b = 82.0, b_n = 12, delta = -2.0)
        assertEquals("Change: -2 kg", compareDeltaText(row, "mean"))
        val thin = row.copy(b_n = 2, delta = null, withheld = true)
        assertEquals("Not enough readings to compare yet — 2 of 5.", compareDeltaText(thin, "mean"))
        assertEquals("Average per period", compareAxisTitle("mean"))
    }

    @Test
    fun the_share_preview_names_what_is_left_out() {
        val tiles = listOf(HubTile(id = "m", kind = "mood", title = "Mood"), HubTile(id = "o", kind = "overlay"))
        val preview = HubSharePreviewOut(
            included = listOf("o"),
            dropped = listOf(
                DroppedItem(tile_id = "m", reason = "journal"),
                DroppedItem(tile_id = "o", series_label = "Birth control", reason = "private_item"),
                // The server's own title wins over our fallback (DroppedItem.tile_title).
                DroppedItem(tile_id = "gone", tile_title = "Old overlay", reason = "private_item"),
            ),
        )
        assertEquals(
            listOf(
                "Mood" to HubCopy.DROP_JOURNAL,
                "Birth control" to HubCopy.DROP_PRIVATE,
                "Old overlay" to HubCopy.DROP_PRIVATE,
            ),
            shareDrops(preview, tiles),
        )
    }

    @Test
    fun write_failures_read_as_offline_or_the_servers_reason() {
        assertEquals(HubCopy.OFFLINE, hubWriteError(java.io.IOException("down")))
        val http = HttpException(
            Response.error<Any>(422, "{\"detail\":\"Too many tiles\"}".toResponseBody("application/json".toMediaType())),
        )
        assertEquals("Too many tiles", hubWriteError(http))
        assertEquals("That didn't save — try again.", hubWriteError(IllegalStateException()))
        val gone = HttpException(Response.error<Any>(404, "{}".toResponseBody("application/json".toMediaType())))
        assertEquals("This hub no longer exists.", hubReadError(gone))
        assertEquals("Couldn't load this hub — pull again later.", hubReadError(java.io.IOException()))
        // Size menu + stat labels come from HubCopy.
        assertEquals(listOf(HubCopy.WIDTH_QUARTER, HubCopy.WIDTH_HALF, HubCopy.WIDTH_FULL), HUB_WIDTH_OPTIONS.map { it.second })
        assertEquals(listOf(HubCopy.HEIGHT_SHORT, HubCopy.HEIGHT_TALL), HUB_HEIGHT_OPTIONS.map { it.second })
        assertEquals(HubCopy.STAT_IN_RANGE, STAT_LABELS["in_range_pct"])
    }
    // --- help center ------------------------------------------------------------------------

    @Test
    fun the_three_hub_help_articles_exist_with_the_shared_titles() {
        val titles = mapOf(
            "build-your-own-hub" to "Build your own hub",
            "reading-a-correlation" to "Reading a correlation",
            "sharing-a-hub" to "Sharing a hub with your clinician",
        )
        for ((slug, title) in titles) assertEquals(slug, title, helpArticle(slug)?.title)
        // Wellness posture: the correlation article leads its caveat with the tile's own caption.
        val callouts = helpArticle("reading-a-correlation")!!.body.filterIsInstance<Block.Callout>()
        assertTrue(callouts.any { it.text.startsWith(CORRELATION_CAPTION) })
        // Their actions open a real route; none carries an appRoute (the pinned appRoute map in
        // TwinLogicTest stays as it is — see the P6 report).
        assertEquals("hubs", HelpRoutes.HUBS)
        for (slug in titles.keys) assertNull(slug, helpArticle(slug)!!.appRoute)
    }
    @Test
    fun changing_to_percent_in_range_cannot_save_a_non_measurement_series() {
        val mood = SeriesRef("mood", "mood")
        assertEquals("% in range needs a measurement.", tileConfigProblem(defaultTile("stat", "s").copy(ref = mood, stat = "in_range_pct")))
        assertEquals("% in range needs measurements.", tileConfigProblem(defaultTile("compare", "c").copy(refs = listOf(mood), stat = "in_range_pct")))
    }
    @Test
    fun reopening_a_snapshot_uses_its_exact_local_dates_not_todays_relative_preset() {
        val saved = HubDataOut(
            window = ResolvedWindow("2025-09-27T23:00:00Z", "2026-09-27T22:59:59.999999Z", preset = "1y"),
            tz = "Europe/London", generated_at = "2026-09-28T10:00:00Z", tiles = emptyList(),
        )
        assertEquals(TimeRangeSel("custom", "2025-09-28", "2026-09-27"), hubSnapshotRange(saved))
        // The resolver's end is inclusive, including an end exactly at local midnight.
        assertEquals("2026-09-28", hubSnapshotRange(saved.copy(window = saved.window.copy(end = "2026-09-27T23:00:00Z"))).end)
    }
}
