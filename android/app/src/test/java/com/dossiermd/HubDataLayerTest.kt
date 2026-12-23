package com.dossiermd

import com.dossiermd.data.AppGson
import com.dossiermd.data.ConditionPackCatalog
import com.dossiermd.data.ConditionPackDef
import com.dossiermd.data.offline.VaultRefreshGuard
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import com.dossiermd.data.ApiService
import com.dossiermd.data.HubDataOut
import com.dossiermd.data.HubDataRequest
import com.dossiermd.data.HubOut
import com.dossiermd.data.HubSaveResult
import com.dossiermd.data.HubShareResult
import com.dossiermd.data.HubSummaryOut
import com.dossiermd.data.HubTile
import com.dossiermd.data.HubUpdate
import com.dossiermd.data.HubWindow
import com.dossiermd.data.Me
import com.dossiermd.data.MemberDto
import com.dossiermd.data.MoodPoint
import com.dossiermd.data.ReportLinkOut
import com.dossiermd.data.ResolvedWindow
import com.dossiermd.data.Session
import com.dossiermd.data.TileResult
import com.dossiermd.data.mintHubShare
import com.dossiermd.data.offline.OfflineFallbackApi
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.offline.VaultSync
import com.dossiermd.data.saveHubLayout
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.draftFrom
import com.dossiermd.ui.keepMine
import com.dossiermd.ui.toUpdate
import com.google.gson.Gson
import java.io.IOException
import java.net.URLDecoder
import java.util.concurrent.TimeUnit
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import retrofit2.HttpException
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/** Hub reads through the ONE offline fallback, the vault, and the online-only writes. */
class HubDataLayerTest {
    @get:Rule val tmp = TemporaryFolder()
    private val gson = Gson()
    private val virtualId = "r:rec:0"

    private fun vault() = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        .also { it.setActiveScope("u1", "f1") }

    private fun api(server: MockWebServer): ApiService = Retrofit.Builder().baseUrl(server.url("/"))
        .client(OkHttpClient.Builder().retryOnConnectionFailure(false).callTimeout(1, TimeUnit.SECONDS).build())
        .addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)

    private fun json(value: Any) = MockResponse().setBody(gson.toJson(value)).addHeader("Content-Type", "application/json")

    private val window = ResolvedWindow(start = "2026-06-30T00:00:00Z", end = "2026-09-28T00:00:00Z", preset = "90d")

    private fun data(tileId: String = "t1") = HubDataOut(
        window = window,
        tz = "Europe/London",
        generated_at = "2026-09-28T09:00:00Z",
        tiles = listOf(TileResult(tile_id = tileId, kind = "note", status = "ok", window = window)),
    )

    private fun hub(version: Int) = HubOut(
        id = virtualId,
        member_id = "m1",
        title = "Diabetes",
        version = version,
        default_window = HubWindow(preset = "90d"),
        tiles = listOf(HubTile(id = "n1", kind = "note", text = "hi")), inherited_private = false,
    )

    private val byHubId = HubDataRequest(hub_id = virtualId, window = HubWindow(preset = "90d"))

    @After
    fun resetBanner() = OfflineState.markOnline()

    @Test
    fun a_live_hub_data_read_is_written_through_and_served_offline() = runBlocking {
        val v = vault()
        val server = MockWebServer().apply { start() }
        server.enqueue(json(data()))
        val fallback = OfflineFallbackApi(api(server), v, CoroutineScope(Dispatchers.Unconfined))
        assertEquals("t1", fallback.hubData("f1", "m1", byHubId).tiles.single().tile_id)
        assertNotNull(v.read("u1", "f1", VaultDatasets.hubData(virtualId, "90d")))
        server.shutdown()
        assertEquals("t1", fallback.hubData("f1", "m1", byHubId).tiles.single().tile_id)
        assertTrue(OfflineState.offline)
        val year = byHubId.copy(window = HubWindow(preset = "1y"))
        assertTrue(runCatching { fallback.hubData("f1", "m1", year) }.exceptionOrNull() is IOException)
        assertEquals("t1", fallback.hubData("f1", "m1", byHubId).tiles.single().tile_id)
    }

    @Test
    fun different_preset_windows_keep_separate_snapshots() = runBlocking {
        val v = vault()
        val server = MockWebServer().apply { start() }
        val yearWindow = ResolvedWindow(start = "2025-09-28T00:00:00Z", end = window.end, preset = "1y")
        val yearData = data("year").copy(window = yearWindow, tiles = listOf(TileResult(tile_id = "year", kind = "note", status = "ok", window = yearWindow)))
        server.enqueue(json(data()))
        server.enqueue(json(yearData))
        val fallback = OfflineFallbackApi(api(server), v, CoroutineScope(Dispatchers.Unconfined))
        val year = byHubId.copy(window = HubWindow(preset = "1y"))
        fallback.hubData("f1", "m1", byHubId)
        fallback.hubData("f1", "m1", year)
        server.shutdown()
        assertEquals(data(), fallback.hubData("f1", "m1", byHubId))
        assertEquals(yearData, fallback.hubData("f1", "m1", year))
    }

    @Test
    fun a_custom_window_is_never_vaulted_or_served_from_another_window() = runBlocking {
        val v = vault()
        val server = MockWebServer().apply { start() }
        val customWindow = ResolvedWindow(start = "2026-09-01T00:00:00Z", end = "2026-09-14T23:59:59Z")
        val custom = byHubId.copy(window = HubWindow(start = customWindow.start, end = customWindow.end))
        server.enqueue(json(data("custom").copy(window = customWindow, tiles = emptyList())))
        server.enqueue(json(data()))
        val fallback = OfflineFallbackApi(api(server), v, CoroutineScope(Dispatchers.Unconfined))
        assertEquals(customWindow, fallback.hubData("f1", "m1", custom).window)
        assertTrue(tmp.root.walkTopDown().none { it.name.startsWith("hub_data_") })
        fallback.hubData("f1", "m1", byHubId)
        server.shutdown()
        assertEquals("t1", fallback.hubData("f1", "m1", byHubId).tiles.single().tile_id)
        assertTrue(runCatching { fallback.hubData("f1", "m1", custom) }.exceptionOrNull() is IOException)
    }

    @Test
    fun a_legacy_single_window_snapshot_is_never_served_offline() = runBlocking {
        val v = vault()
        v.write("u1", "f1", "hub_data_r_rec_0", gson.toJson(data()))
        val server = MockWebServer().apply { start() }
        val fallback = OfflineFallbackApi(api(server), v)
        server.shutdown()
        OfflineState.markOffline(System.currentTimeMillis())
        assertTrue(runCatching { fallback.hubData("f1", "m1", byHubId) }.exceptionOrNull() is IOException)
    }

    @Test
    fun a_draft_preview_is_never_vaulted() = runBlocking {
        val v = vault()
        val server = MockWebServer().apply { start() }
        server.enqueue(json(data()))
        val fallback = OfflineFallbackApi(api(server), v, CoroutineScope(Dispatchers.Unconfined))
        val draft = HubDataRequest(tiles = listOf(HubTile(id = "n1", kind = "note", text = "x")))
        fallback.hubData("f1", "m1", draft)
        assertTrue(tmp.root.walkTopDown().none { it.name.startsWith("hub_data_") })
        server.shutdown()
        assertTrue(runCatching { fallback.hubData("f1", "m1", draft) }.exceptionOrNull() is IOException)
    }

    @Test
    fun an_http_error_is_never_masked_by_the_vault() = runBlocking {
        val v = vault()
        val server = MockWebServer().apply { start() }
        server.enqueue(json(data()))
        server.enqueue(MockResponse().setResponseCode(422).setBody("{\"detail\":\"bad\"}"))
        val fallback = OfflineFallbackApi(api(server), v, CoroutineScope(Dispatchers.Unconfined))
        fallback.hubData("f1", "m1", byHubId)
        val second = runCatching { fallback.hubData("f1", "m1", byHubId) }.exceptionOrNull()
        assertTrue(second is HttpException)
        server.shutdown()
    }

    // TWIN: HubDataLayerTests.swift; web useHubs.test.tsx scope quarantine vectors.
    @Test
    fun denial_quarantines_all_windows_until_fresh_authorized_success() = runBlocking {
        for (status in listOf(401, 403)) {
            OfflineState.markOnline()
            val v = vault()
            val server = MockWebServer().apply { start() }
            val thirty = byHubId.copy(window = HubWindow(preset = "30d"))
            val year = byHubId.copy(window = HubWindow(preset = "1y"))
            val first = OfflineFallbackApi(api(server), v, CoroutineScope(Dispatchers.Unconfined))
            server.enqueue(json(data("old30")))
            assertEquals("old30", first.hubData("f1", "m1", thirty).tiles.single().tile_id)
            server.enqueue(json(data("oldYear")))
            first.hubData("f1", "m1", year)
            val other = thirty.copy(hub_id = "other-hub")
            server.enqueue(json(data("otherPerson")))
            first.hubData("f1", "m2", other)
            server.enqueue(json(mapOf("detail" to "denied")).setResponseCode(status))
            assertEquals(status, (runCatching { first.hubData("f1", "m1", byHubId) }.exceptionOrNull() as HttpException).code())
            // A new API instance (or reopened screen) must retain the quarantine.
            val second = OfflineFallbackApi(api(server), v, CoroutineScope(Dispatchers.Unconfined))
            repeat(2) {
                OfflineState.markOnline()
                server.enqueue(json(mapOf("detail" to "unavailable")).setResponseCode(503))
                assertEquals(status, (runCatching { second.hubData("f1", "m1", thirty) }.exceptionOrNull() as HttpException).code())
            }
            server.enqueue(json(mapOf("detail" to "unavailable")).setResponseCode(503))
            assertEquals("otherPerson", second.hubData("f1", "m2", other).tiles.single().tile_id)
            OfflineState.markOnline()
            server.enqueue(json(data("fresh30")))
            assertEquals("fresh30", second.hubData("f1", "m1", thirty).tiles.single().tile_id)
            server.enqueue(json(mapOf("detail" to "unavailable")).setResponseCode(503))
            assertEquals("fresh30", second.hubData("f1", "m1", thirty).tiles.single().tile_id)
            // Scope recovery does not authorize any other pre-denial snapshot.
            OfflineState.markOnline()
            server.enqueue(json(mapOf("detail" to "unavailable")).setResponseCode(503))
            assertTrue(runCatching { second.hubData("f1", "m1", year) }.isFailure)
            server.shutdown()
        }
    }

    // TWIN: HubDataLayerTests.test_a_failed_denial_marker_write_keeps_recreated_api_reads_denied.
    @Test
    fun a_failed_denial_marker_write_keeps_recreated_api_reads_denied() = runBlocking {
        val v = vault()
        val server = MockWebServer().apply { start() }
        val thirty = byHubId.copy(window = HubWindow(preset = "30d"))
        val first = OfflineFallbackApi(api(server), v, CoroutineScope(Dispatchers.Unconfined))
        server.enqueue(json(data("old30")))
        first.hubData("f1", "m1", thirty)
        // Atomic publication cannot write over a directory; snapshots remain readable.
        val blocked = java.io.File(tmp.root, "u1/f1/${VaultDatasets.hubAccess("m1")}.bin.tmp")
        assertTrue(blocked.mkdir())
        server.enqueue(json(mapOf("detail" to "denied")).setResponseCode(403))
        assertEquals(403, (runCatching { first.hubData("f1", "m1", byHubId) }.exceptionOrNull() as HttpException).code())
        assertEquals(403, v.hubAccessStates.value[listOf("u1", "f1", "m1")]?.denied)
        assertFalse(v.hasActiveSnapshot(VaultDatasets.hubAccess("m1")))
        val deniedEpoch = v.hubAccessStates.value[listOf("u1", "f1", "m1")]!!.epoch
        val second = OfflineFallbackApi(api(server), v, CoroutineScope(Dispatchers.Unconfined))
        server.enqueue(json(mapOf("detail" to "unavailable")).setResponseCode(503))
        assertEquals(403, (runCatching { second.hubData("f1", "m1", thirty) }.exceptionOrNull() as HttpException).code())

        // A fresh authorized response survives failure of BOTH snapshot and marker writes.
        val dataset = VaultDatasets.hubData(virtualId, "30d")
        val blockedSnapshot = java.io.File(tmp.root, "u1/f1/$dataset.bin.tmp")
        assertTrue(blockedSnapshot.mkdir())
        server.enqueue(json(data("fresh30")))
        val recovered = second.hubDataRead("f1", "m1", thirty)
        assertEquals("fresh30", recovered.first.tiles.single().tile_id)
        assertEquals(deniedEpoch, recovered.second)
        assertNull(v.hubAccessStates.value[listOf("u1", "f1", "m1")]?.denied)
        assertEquals(emptySet<String>(), v.hubAccessStates.value[listOf("u1", "f1", "m1")]?.authorized)
        assertEquals("old30", gson.fromJson(v.read("u1", "f1", dataset)!!.first, HubDataOut::class.java).tiles.single().tile_id)
        server.enqueue(json(mapOf("detail" to "unavailable")).setResponseCode(503))
        assertEquals(503, (runCatching { second.hubData("f1", "m1", thirty) }.exceptionOrNull() as HttpException).code())

        // A saved snapshot alone is insufficient while its authorization marker cannot persist.
        assertTrue(blockedSnapshot.delete())
        server.enqueue(json(data("unmarked30")))
        assertEquals("unmarked30", second.hubData("f1", "m1", thirty).tiles.single().tile_id)
        assertEquals("unmarked30", gson.fromJson(v.read("u1", "f1", dataset)!!.first, HubDataOut::class.java).tiles.single().tile_id)
        assertFalse(v.hasActiveSnapshot(VaultDatasets.hubAccess("m1")))
        assertEquals(emptySet<String>(), v.hubAccessStates.value[listOf("u1", "f1", "m1")]?.authorized)
        val third = OfflineFallbackApi(api(server), v, CoroutineScope(Dispatchers.Unconfined))
        server.enqueue(json(mapOf("detail" to "unavailable")).setResponseCode(503))
        assertEquals(503, (runCatching { third.hubData("f1", "m1", thirty) }.exceptionOrNull() as HttpException).code())

        // Only a fresh read with both durable writes makes this window available offline.
        assertTrue(blocked.delete())
        server.enqueue(json(data("saved30")))
        assertEquals("saved30", third.hubData("f1", "m1", thirty).tiles.single().tile_id)
        val reopened = OfflineFallbackApi(api(server), vault(), CoroutineScope(Dispatchers.Unconfined))
        server.enqueue(json(mapOf("detail" to "unavailable")).setResponseCode(503))
        assertEquals("saved30", reopened.hubData("f1", "m1", thirty).tiles.single().tile_id)
        server.shutdown()
    }

    @Test
    fun a_pre_denial_success_cannot_publish_after_scope_recovery() = runBlocking {
        val v = vault()
        val server = MockWebServer().apply { start() }
        val entered = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val raw = api(server)
        val delayed = object : ApiService by raw {
            override suspend fun hubData(familyId: String, memberId: String, body: HubDataRequest): HubDataOut {
                if (body.window?.preset == "1y") {
                    entered.complete(Unit)
                    release.await()
                    return data("staleYear")
                }
                return raw.hubData(familyId, memberId, body)
            }
        }
        val publication = VaultRefreshGuard()
        val fallback = OfflineFallbackApi(delayed, v, CoroutineScope(Dispatchers.Unconfined), publication = { publication })
        val late = async { runCatching { fallback.hubData("f1", "m1", byHubId.copy(window = HubWindow(preset = "1y"))) } }
        entered.await()
        server.enqueue(json(mapOf("detail" to "denied")).setResponseCode(403))
        assertTrue(runCatching { fallback.hubData("f1", "m1", byHubId) }.isFailure)
        server.enqueue(json(data("fresh30")))
        fallback.hubData("f1", "m1", byHubId.copy(window = HubWindow(preset = "30d")))
        publication.cancel()
        release.complete(Unit)
        assertTrue(late.await().exceptionOrNull() is kotlinx.coroutines.CancellationException)
        assertNull(v.read("u1", "f1", VaultDatasets.hubData(virtualId, "1y")))
        assertEquals("fresh30", gson.fromJson(v.read("u1", "f1", VaultDatasets.hubData(virtualId, "30d"))!!.first, HubDataOut::class.java).tiles.single().tile_id)
        server.shutdown()
    }

    @Test
    fun an_oversized_hub_data_response_is_not_vaulted() = runBlocking {
        val v = vault()
        val server = MockWebServer().apply { start() }
        val big = data().copy(
            tiles = listOf(
                TileResult(
                    tile_id = "m",
                    kind = "mood",
                    status = "ok",
                    window = window,
                    mood_points = List(20_000) { MoodPoint(entry_date = "2026-01-01", mood = 3, tags = listOf("walk")) },
                ),
            ),
        )
        server.enqueue(json(big))
        val fallback = OfflineFallbackApi(api(server), v, CoroutineScope(Dispatchers.Unconfined))
        assertEquals(20_000, fallback.hubData("f1", "m1", byHubId).tiles.single().mood_points!!.size)
        assertNull(v.read("u1", "f1", VaultDatasets.hubData(virtualId, "90d")))
        server.shutdown()
    }

    @Test
    fun a_virtual_hub_id_reaches_the_server_as_one_path_segment() = runBlocking {
        val server = MockWebServer().apply { start() }
        server.enqueue(json(hub(1)))
        api(server).hub("f1", virtualId)
        val path = server.takeRequest().path!!
        assertEquals("/families/f1/hubs/$virtualId", URLDecoder.decode(path, "UTF-8"))
        server.shutdown()
    }

    @Test
    fun the_hub_list_and_layout_fall_back_to_the_vault() = runBlocking {
        val v = vault()
        v.write("u1", "f1", VaultDatasets.hubList("m1"), gson.toJson(listOf(HubSummaryOut(id = virtualId, member_id = "m1", title = "Diabetes", inherited_private = false))))
        v.write("u1", "f1", VaultDatasets.hubLayout(virtualId), gson.toJson(hub(4)))
        val server = MockWebServer().apply { start() }
        val down = api(server)
        server.shutdown()
        val fallback = OfflineFallbackApi(down, v)
        assertEquals(virtualId, fallback.memberHubs("f1", "m1").single().id)
        assertEquals(4, fallback.hub("f1", virtualId).version)
    }

    @Test
    fun vault_sync_stores_each_persons_hub_list_and_visible_layouts() = runBlocking {
        val v = vault()
        val server = MockWebServer().apply { start() }
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse =
                when (URLDecoder.decode(request.path!!.substringBefore('?'), "UTF-8")) {
                    "/families/f1/members" -> json(listOf(MemberDto(id = "m1", display_name = "Ann", is_self = true)))
                    "/families/f1/members/m1/hubs" -> json(
                        listOf(
                            HubSummaryOut(id = virtualId, member_id = "m1", title = "Diabetes", is_virtual = true, inherited_private = false),
                            HubSummaryOut(id = "h-hidden", member_id = "m1", title = "Old", hidden = true, inherited_private = false),
                        ),
                    )
                    "/families/f1/hubs/$virtualId" -> json(hub(1))
                    else -> MockResponse().setResponseCode(404)
                }
        }
        val session = Session(me = Me(id = "u1", email = "a@example.com", display_name = "A", units = emptyList()), activeFamilyId = "f1", selfMemberId = "m1", featureFlags = mapOf("condition_hubs" to true), flagResolution = com.dossiermd.data.FlagResolution.RESOLVED)
        VaultSync.refresh(api(server), v, session)
        assertNotNull(v.read("u1", "f1", VaultDatasets.hubList("m1")))
        assertNotNull(v.read("u1", "f1", VaultDatasets.hubLayout(virtualId)))
        assertNull(v.read("u1", "f1", VaultDatasets.hubLayout("h-hidden")))
        server.shutdown()
    }

    @Test
    fun a_409_on_save_returns_theirs_from_a_fresh_read() = runBlocking {
        val server = MockWebServer().apply { start() }
        server.enqueue(MockResponse().setResponseCode(409).setBody("{\"detail\":\"hub_version_conflict\"}"))
        server.enqueue(json(hub(5)))
        val update = HubUpdate(version = 3, title = "Diabetes", default_window = HubWindow(preset = "90d"), tiles = emptyList())
        assertEquals(HubSaveResult.Conflict(hub(5)), saveHubLayout(api(server), "f1", virtualId, update))
        server.shutdown()
    }

    @Test
    fun keep_mine_re_puts_my_tiles_on_the_fresh_version() = runBlocking {
        val server = MockWebServer().apply { start() }
        val mine = draftFrom(hub(3)).copy(tiles = listOf(HubTile(id = "mine", kind = "note", text = "mine")))
        server.enqueue(MockResponse().setResponseCode(409).setBody("{}"))
        server.enqueue(json(hub(5)))
        server.enqueue(json(hub(6)))
        val api = api(server)
        val conflict = saveHubLayout(api, "f1", virtualId, mine.toUpdate()) as HubSaveResult.Conflict
        val saved = saveHubLayout(api, "f1", virtualId, keepMine(mine, conflict.theirs).toUpdate())
        assertTrue(saved is HubSaveResult.Saved)
        server.takeRequest() // first PUT
        server.takeRequest() // the re-read
        val rePut = gson.fromJson(server.takeRequest().body.readUtf8(), HubUpdate::class.java)
        assertEquals(5, rePut.version)
        assertEquals(listOf("mine"), rePut.tiles.map { it.id })
        server.shutdown()
    }

    @Test
    fun saving_offline_is_reported_not_queued() = runBlocking {
        val server = MockWebServer().apply { start() }
        val down = api(server)
        server.shutdown()
        val update = HubUpdate(version = 1, title = "T", default_window = HubWindow(preset = "90d"), tiles = emptyList())
        assertEquals(HubSaveResult.Offline, saveHubLayout(down, "f1", virtualId, update))
    }

    @Test
    fun a_hub_share_link_carries_hub_ref_and_window_and_a_private_condition_is_blocked() = runBlocking {
        val server = MockWebServer().apply { start() }
        server.enqueue(json(ReportLinkOut(id = "l1", url = "https://x/r/t", expires_at = "2026-10-12T00:00:00Z", created_at = "2026-09-28T00:00:00Z")))
        server.enqueue(MockResponse().setResponseCode(409).setBody("{\"detail\":\"hub_private_condition\"}"))
        val api = api(server)
        val created = mintHubShare(api, "f1", "m1", virtualId, 90, 14, true, null, reviewToken = "fixture-review")
        assertTrue(created is HubShareResult.Created)
        val body = server.takeRequest().body.readUtf8()
        assertTrue(body, body.contains("\"hub_ref\":\"$virtualId\""))
        assertTrue(body, body.contains("\"window_days\":90"))
        // Hub links send sections = [] (the server makes them hub-only).
        assertTrue(body, body.contains("\"sections\":[]"))
        // window_days null = the hub's own default window — omitted from the body.
        assertEquals(HubShareResult.Blocked, mintHubShare(api, "f1", "m1", virtualId, null, 14, true, null, reviewToken = "fixture-review"))
        val defaultWindow = server.takeRequest().body.readUtf8()
        assertTrue(defaultWindow, !defaultWindow.contains("window_days"))
        server.shutdown()
    }
    @Test
    fun a_late_response_cannot_resurrect_a_wiped_or_switched_vault() = runBlocking {
        for (switchFamily in listOf(false, true)) coroutineScope {
            OfflineState.markOnline()
            val v = vault()
            val server = MockWebServer().apply { start() }
            val entered = CompletableDeferred<Unit>()
            val release = CompletableDeferred<Unit>()
            val delayed = object : ApiService by api(server) {
                override suspend fun hubData(familyId: String, memberId: String, body: HubDataRequest): HubDataOut {
                    entered.complete(Unit)
                    release.await()
                    return data()
                }
            }
            val fallback = OfflineFallbackApi(delayed, v, CoroutineScope(Dispatchers.Unconfined))
            val pending = async { fallback.hubData("f1", "m1", byHubId) }
            entered.await()
            if (switchFamily) v.setActiveScope("u1", "f2") else v.wipe("u1")
            // Even a subsequent login in the SAME family may not adopt the old request.
            v.setActiveScope("u1", "f1")
            release.complete(Unit)
            pending.await()
            assertNull(v.read("u1", "f1", VaultDatasets.hubData(virtualId, "90d")))
            server.shutdown()
        }
    }

    @Test
    fun a_retired_repository_publication_cannot_write_a_live_response() = runBlocking {
        val v = vault()
        val server = MockWebServer().apply { start() }
        server.enqueue(json(data()))
        val epoch = VaultRefreshGuard().also { it.cancel() }
        val fallback = OfflineFallbackApi(api(server), v, CoroutineScope(Dispatchers.Unconfined), publication = { epoch })
        fallback.hubData("f1", "m1", byHubId)
        assertNull(v.read("u1", "f1", VaultDatasets.hubData(virtualId, "90d")))
        server.shutdown()
    }

    @Test
    fun unreachable_writes_are_offline_but_validation_and_auth_still_throw() = runBlocking {
        val server = MockWebServer().apply { start() }
        val service = api(server)
        val update = HubUpdate(version = 1, title = "T", default_window = HubWindow(preset = "90d"), tiles = emptyList())
        server.enqueue(MockResponse().setResponseCode(503).setHeader("Content-Type", "text/html").setBody("Down"))
        assertEquals(HubSaveResult.Offline, saveHubLayout(service, "f1", virtualId, update))
        server.enqueue(MockResponse().setResponseCode(503).setHeader("Content-Type", "text/html").setBody("Down"))
        assertEquals(HubShareResult.Offline, mintHubShare(service, "f1", "m1", virtualId, null, 14, true, null, reviewToken = "fixture-review"))
        for (code in listOf(401, 403, 422)) {
            server.enqueue(MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody("{\"detail\":\"denied\"}"))
            assertTrue(runCatching { saveHubLayout(service, "f1", virtualId, update) }.exceptionOrNull() is HttpException)
        }
        server.shutdown()
    }

    /** Withdrawn 404/410, exact recovery 503 and exact busy 503 stay typed HTTP failures
     *  with their body and Retry-After intact — never Blocked, never Offline. */
    @Test
    fun hub_writes_preserve_report_refusals_as_typed_http_failures() = runBlocking {
        val server = MockWebServer().apply { start() }
        val service = api(server)
        val update = HubUpdate(version = 1, title = "T", default_window = HubWindow(preset = "90d"), tiles = emptyList())
        fun refusal(status: Int, code: String?) = MockResponse().setResponseCode(status)
            .setHeader("Content-Type", "application/json").setHeader("Retry-After", "7")
            .setBody(if (code == null) "{\"detail\":\"This report is unavailable.\"}" else "{\"detail\":{\"code\":\"$code\",\"message\":\"x\"}}")
        val cases = listOf(404 to null, 410 to null, 503 to "restore_replay_pending", 503 to "restore_gate_busy")
        for ((status, code) in cases) {
            server.enqueue(refusal(status, code))
            val minted = runCatching { mintHubShare(service, "f1", "m1", virtualId, null, 14, true, null, reviewToken = "fixture-review") }.exceptionOrNull()
            assertTrue("mint $status", minted is HttpException && minted.code() == status)
            val refused = com.dossiermd.ui.reportRefusal(minted!!)
            assertEquals(com.dossiermd.ui.reportAvailabilityMessage(status, code, false), refused?.message)
            assertEquals(if (code == null) null else 7L, refused?.retryAfterSeconds)
            // The body survives for a later reader (the error was only peeked).
            assertEquals(code ?: "This report is unavailable.", com.dossiermd.data.errorDetailCode(minted as HttpException))
        }
        for ((status, code) in cases.drop(2)) {
            server.enqueue(refusal(status, code))
            val saved = runCatching { saveHubLayout(service, "f1", virtualId, update) }.exceptionOrNull()
            assertTrue("save $status", saved is HttpException && saved.code() == status)
            // The conflict re-read keeps the same exact refusal, too.
            server.enqueue(MockResponse().setResponseCode(409).setBody("{\"detail\":\"hub_version_conflict\"}"))
            server.enqueue(refusal(status, code))
            val reread = runCatching { saveHubLayout(service, "f1", virtualId, update) }.exceptionOrNull()
            assertTrue("re-read $status", reread is HttpException && reread.code() == status)
        }
        // Controls: a different JSON 503 code and an HTML 503 stay Offline; a private 409 is Blocked.
        server.enqueue(MockResponse().setResponseCode(503).setHeader("Content-Type", "application/json").setBody("{\"detail\":{\"code\":\"other\"}}"))
        assertEquals(HubShareResult.Offline, mintHubShare(service, "f1", "m1", virtualId, null, 14, true, null, reviewToken = "fixture-review"))
        server.enqueue(MockResponse().setResponseCode(503).setHeader("Content-Type", "text/html").setBody("Down"))
        assertEquals(HubShareResult.Offline, mintHubShare(service, "f1", "m1", virtualId, null, 14, true, null, reviewToken = "fixture-review"))
        server.enqueue(MockResponse().setResponseCode(409).setHeader("Content-Type", "application/json").setBody("{\"detail\":{\"code\":\"private_source\"}}"))
        assertEquals(HubShareResult.Blocked, mintHubShare(service, "f1", "m1", virtualId, null, 14, true, null, reviewToken = "fixture-review"))
        server.shutdown()
    }
    @Test
    fun a_live_pack_catalog_is_vaulted_for_cold_offline_attack_capture() = runBlocking {
        val v = vault()
        val server = MockWebServer().apply { start() }
        val catalog = ConditionPackCatalog(packs = listOf(ConditionPackDef("pots", "POTS", symptom_kinds = listOf("pots_flare"))))
        server.enqueue(json(catalog))
        val fallback = OfflineFallbackApi(api(server), v, CoroutineScope(Dispatchers.Unconfined))
        fallback.conditionPackCatalog("f1")
        server.shutdown()
        assertEquals(listOf("pots_flare"), fallback.conditionPackCatalog("f1").packs.single().symptom_kinds)
    }
    @Test
    fun an_online_visit_saves_the_list_and_layout_without_a_vault_sweep() = runBlocking {
        val v = vault()
        val server = MockWebServer().apply { start() }
        val list = listOf(HubSummaryOut(id = virtualId, member_id = "m1", title = "Diabetes", inherited_private = false))
        server.enqueue(json(list))
        server.enqueue(json(hub(4)))
        val fallback = OfflineFallbackApi(api(server), v, CoroutineScope(Dispatchers.Unconfined))
        assertEquals(list, fallback.memberHubs("f1", "m1"))
        assertEquals(hub(4), fallback.hub("f1", virtualId))
        assertNotNull(v.read("u1", "f1", VaultDatasets.hubList("m1")))
        assertNotNull(v.read("u1", "f1", VaultDatasets.hubLayout(virtualId)))
        server.shutdown()
        OfflineState.markOffline(System.currentTimeMillis())
        assertEquals(list, fallback.memberHubs("f1", "m1"))
        assertEquals(hub(4), fallback.hub("f1", virtualId))
    }


    // --- The hub mint needs a current review receipt --------------------------

    private fun conflict(detail: String) = MockResponse().setResponseCode(409)
        .setHeader("Content-Type", "application/json").setBody("{\"detail\":$detail}")

    @Test fun hub409CodesRemainDistinctAndNeverRetry() = runBlocking {
        val server = MockWebServer().apply { start() }
        try {
            val service = api(server)
            for ((detail, expected) in listOf(
                "{\"code\":\"report_review_required\"}" to HubShareResult.ReviewRequired,
                "{\"code\":\"report_changed\"}" to HubShareResult.ReportChanged,
                "\"hub_private_condition\"" to HubShareResult.Blocked,
            )) {
                val before = server.requestCount
                server.enqueue(conflict(detail))
                assertEquals(expected, mintHubShare(service, "f1", "m1", virtualId, null, 14, true, null,
                    reviewToken = "fixture-review"))
                val request = server.takeRequest(1, TimeUnit.SECONDS)!!
                val body = gson.fromJson(request.body.readUtf8(), Map::class.java)
                assertEquals("fixture-review", body["review_token"])
                assertEquals(emptyList<String>(), body["sections"])
                assertEquals(virtualId, body["hub_ref"])
                assertEquals(before + 1, server.requestCount)
            }
            val before = server.requestCount
            assertEquals(HubShareResult.ReviewRequired,
                mintHubShare(service, "f1", "m1", virtualId, null, 14, true, null, reviewToken = null))
            assertEquals(before, server.requestCount)
        } finally {
            server.shutdown()
        }
    }

    /** Every `hub_results` vector of tests/fixtures/report_review_v1.json; "error" propagates. */
    @Test fun hub409FixtureVectorsMapExactlyAndUnknownPropagates() = runBlocking {
        val fixture = com.google.gson.JsonParser.parseString(
            requireNotNull(javaClass.classLoader?.getResource("report_review_v1.json")).readText(),
        ).asJsonObject
        val server = MockWebServer().apply { start() }
        try {
            val service = api(server)
            for (vector in fixture.getAsJsonArray("hub_results").map { it.asJsonObject }) {
                server.enqueue(MockResponse().setResponseCode(vector["status"].asInt)
                    .setHeader("Content-Type", "application/json").setBody("{\"detail\":${vector["detail"]}}"))
                val result = runCatching {
                    mintHubShare(service, "f1", "m1", virtualId, null, 14, true, null, reviewToken = "fixture-review")
                }
                when (val expected = vector["result"].asString) {
                    "error" -> {
                        val error = result.exceptionOrNull()
                        assertTrue("$vector", error is HttpException && error.code() == 409)
                    }
                    else -> assertEquals("$vector", expected, result.getOrThrow()::class.simpleName)
                }
            }
            assertEquals(fixture.getAsJsonArray("hub_results").size(), server.requestCount)
        } finally {
            server.shutdown()
        }
    }

    @Test fun hubReviewRequiredIsNotPrivateCondition() = runBlocking {
        val server = MockWebServer().apply { start() }
        try {
            server.enqueue(conflict("{\"code\":\"report_review_required\",\"message\":\"x\"}"))
            val result = mintHubShare(api(server), "f1", "m1", virtualId, null, 14, true, null, reviewToken = "fixture-review")
            assertEquals(HubShareResult.ReviewRequired, result)
            assertFalse(result == HubShareResult.Blocked)
        } finally { server.shutdown() }
    }

    @Test fun hubChangedReportIsNotPrivateCondition() = runBlocking {
        val server = MockWebServer().apply { start() }
        try {
            server.enqueue(conflict("{\"code\":\"report_changed\",\"message\":\"x\"}"))
            val result = mintHubShare(api(server), "f1", "m1", virtualId, null, 14, true, null, reviewToken = "fixture-review")
            assertEquals(HubShareResult.ReportChanged, result)
            assertFalse(result == HubShareResult.Blocked)
        } finally { server.shutdown() }
    }

    @Test fun hubPrivateConditionRemainsBlocked() = runBlocking {
        val server = MockWebServer().apply { start() }
        try {
            val service = api(server)
            server.enqueue(conflict("{\"code\":\"private_source\",\"message\":\"x\"}"))
            assertEquals(HubShareResult.Blocked, mintHubShare(service, "f1", "m1", virtualId, null, 14, true, null, reviewToken = "fixture-review"))
            server.enqueue(conflict("\"hub_private_condition\""))
            assertEquals(HubShareResult.Blocked, mintHubShare(service, "f1", "m1", virtualId, null, 14, true, null, reviewToken = "fixture-review"))
        } finally { server.shutdown() }
    }

    @Test fun hubMissingReceiptWritesNothing() = runBlocking {
        val server = MockWebServer().apply { start() }
        try {
            val service = api(server)
            for (token in listOf(null, "", "   ")) {
                assertEquals(HubShareResult.ReviewRequired,
                    mintHubShare(service, "f1", "m1", virtualId, 90, 14, true, null, reviewToken = token))
            }
            assertEquals(0, server.requestCount)
        } finally { server.shutdown() }
    }

    @Test fun hubReceiptPreservesOnlyHubScope() = runBlocking {
        val server = MockWebServer().apply { start() }
        try {
            server.enqueue(json(ReportLinkOut(id = "l1", url = "https://x/r/t", expires_at = "2026-10-12T00:00:00Z", created_at = "2026-09-28T00:00:00Z")))
            val created = mintHubShare(api(server), "f1", "m1", virtualId, 90, 21, true, null, reviewToken = "fixture-review")
            assertTrue(created is HubShareResult.Created)
            val request = server.takeRequest(1, TimeUnit.SECONDS)!!
            assertEquals("/families/f1/members/m1/report-links", request.path)
            val body = com.google.gson.JsonParser.parseString(request.body.readUtf8()).asJsonObject
            assertEquals(
                setOf("sections", "condition_ids", "expires_in_days", "password_protect", "window_days", "hub_ref", "review_token"),
                body.keySet(),
            )
            assertEquals(0, body.getAsJsonArray("sections").size())
            assertEquals(0, body.getAsJsonArray("condition_ids").size())
            assertEquals(virtualId, body["hub_ref"].asString)
            assertEquals(90, body["window_days"].asInt)
            assertEquals(21, body["expires_in_days"].asInt)
            assertEquals("fixture-review", body["review_token"].asString)
            assertEquals(1, server.requestCount)
        } finally { server.shutdown() }
    }

    private fun hubPreview(token: String = "fixture-review") = com.dossiermd.data.ReportPreviewOut(
        report = gson.fromJson("""{"member_name":"Fixture","generated_at":"x","expires_at":"y","sections":[]}""",
            com.dossiermd.data.ReportOut::class.java),
        review_token = token,
        review_expires_at = "2026-11-11T12:10:00Z",
    )

    private fun hubScope(owner: String = "1|u1", windowDays: Int? = 90) = com.dossiermd.ui.ReviewScope(
        owner, "f1", "m1", emptyList(), windowDays, emptySet(), virtualId, 14, "GB|auto|auto|Europe/London",
    )

    @Test fun hubPartialRendererCannotMint() {
        assertFalse(com.dossiermd.ui.NATIVE_RENDERER_COMPLETE)
        val scope = hubScope()
        var state = com.dossiermd.ui.startReview(com.dossiermd.ui.ReportReviewState(), scope)
        state = com.dossiermd.ui.applyPreview(state, scope, state.generation, hubPreview())
        state = com.dossiermd.ui.continueReview(state)
        assertEquals(com.dossiermd.ui.ReviewPhase.DELIVERY, state.phase)
        assertEquals("fixture-review", com.dossiermd.ui.currentReviewToken(state))
        // A valid hub-only receipt still cannot finish on the partial native renderer.
        assertFalse(com.dossiermd.ui.canFinishReview(state, com.dossiermd.ui.NATIVE_RENDERER_COMPLETE))
        assertTrue(com.dossiermd.ui.canFinishReview(state, true))
    }

    @Test fun hubScopeOrOwnerChangeClearsReview() {
        var owner = "1|u1"
        var sent = 0
        val model = com.dossiermd.ui.ReportReviewModel(CoroutineScope(Dispatchers.Unconfined), { owner }) { _, request ->
            sent++
            assertEquals(emptyList<String>(), request.sections)
            assertEquals(virtualId, request.hub_ref)
            hubPreview()
        }
        model.start(hubScope())
        model.proceed()
        assertEquals("fixture-review", model.token)
        // Window change → receipt gone.
        model.scopeChanged(hubScope(windowDays = 30))
        assertNull(model.token)
        assertEquals(com.dossiermd.ui.ReviewPhase.SELECTION, model.state.phase)
        // Re-review, then the session owner changes before the answer is applied.
        model.start(hubScope(windowDays = 30))
        assertEquals("fixture-review", model.token)
        model.scopeChanged(hubScope(owner = "2|u1", windowDays = 30))
        assertNull(model.token)
        // A preview whose owner is gone by the time it answers never lands.
        owner = "3|u2"
        model.start(hubScope(owner = "2|u1", windowDays = 30))
        assertNull(model.state.preview)
        assertNull(model.token)
        assertEquals(com.dossiermd.ui.ReviewPhase.SELECTION, model.state.phase)
        assertEquals(3, sent)
    }
}
