package com.dossiermd

import com.dossiermd.data.LibreLinkUpClient
import com.dossiermd.data.LibreLinkUpException
import com.dossiermd.data.NOT_FOLLOWING
import com.dossiermd.data.PATIENT_AMBIGUOUS
import com.dossiermd.data.PATIENT_GONE
import com.dossiermd.data.selectPatient
import java.security.MessageDigest
import java.time.Instant
import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test

/**
 * Wire-level tests for the on-device LibreLinkUp client, driving the REAL OkHttp client against a
 * MockWebServer standing in for api.libreview.io. Covers the full handshake the backend Python
 * connector (`app/services/libreview.py`) implements — login, version-920 retry, regional
 * redirect, account-id header, connections shape variants, empty-follower guidance, graph parse —
 * which the backend's own tests skip (they monkeypatch fetch_glucose wholesale).
 */
class LibreLinkUpClientTest {
    private lateinit var server: MockWebServer
    private val regionsSeen = mutableListOf<String?>()

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        regionsSeen.clear()
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    // Point every region at the one MockWebServer, recording which regions were requested.
    private fun client() = LibreLinkUpClient(baseUrlFor = { region ->
        regionsSeen.add(region)
        server.url("/")
    })

    private fun json(body: String) = MockResponse().setBody(body)

    private fun sha256Hex(s: String): String =
        MessageDigest.getInstance("SHA-256").digest(s.toByteArray()).joinToString("") { "%02x".format(it) }

    private val loginOk =
        """{"data":{"authTicket":{"token":"tok-abc"},"user":{"id":"user-123"}}}"""
    private val connectionsList = """{"data":[{"patientId":"pat-1"}]}"""
    private val graphBody = """
        {"data":{"graphData":[
          {"FactoryTimestamp":"3/1/2024 9:00:00 AM","ValueInMgPerDl":90},
          {"FactoryTimestamp":"3/1/2024 9:15:00 AM","ValueInMgPerDl":95}
        ],"connection":{"glucoseMeasurement":
          {"FactoryTimestamp":"3/1/2024 9:30:00 AM","ValueInMgPerDl":100}}}}
    """.trimIndent()

    @Test
    fun full_happy_path_parses_readings_and_sets_headers() = runTest {
        server.enqueue(json(loginOk))
        server.enqueue(json(connectionsList))
        server.enqueue(json(graphBody))

        val pull = client().fetchGlucose("cgm@example.com", "s3cret", region = null)

        // graphData (2) + current (1) — all three parsed, in mg/dL.
        assertEquals(3, pull.readings.size)
        assertEquals(listOf(90.0, 95.0, 100.0), pull.readings.map { it.valueMgdl })
        assertEquals(Instant.parse("2024-03-01T09:00:00Z"), pull.readings[0].measuredAt)
        assertNull(pull.region) // no redirect, input region was null

        val login = server.takeRequest()
        assertEquals("/llu/auth/login", login.path)
        assertEquals("POST", login.method)
        assertEquals("llu.android", login.getHeader("product"))
        // Login carries NO bearer / account-id (those come after auth).
        assertNull(login.getHeader("authorization"))
        assertNull(login.getHeader("account-id"))

        val connections = server.takeRequest()
        assertEquals("/llu/connections", connections.path)
        assertEquals("Bearer tok-abc", connections.getHeader("authorization"))
        // account-id = sha256 of the RAW user-id string, lowercase hex.
        assertEquals(sha256Hex("user-123"), connections.getHeader("account-id"))

        val graph = server.takeRequest()
        assertEquals("/llu/connections/pat-1/graph", graph.path)
    }

    @Test
    fun regional_redirect_is_followed_once() = runTest {
        server.enqueue(json("""{"data":{"redirect":true,"region":"eu"}}"""))
        server.enqueue(json(loginOk))
        server.enqueue(json(connectionsList))
        server.enqueue(json(graphBody))

        val pull = client().fetchGlucose("cgm@example.com", "s3cret", region = null)

        assertEquals(3, pull.readings.size)
        assertEquals("eu", pull.region)
        assertEquals(4, server.requestCount) // login, login(eu), connections, graph
        assertEquals(listOf(null, "eu"), regionsSeen) // re-resolved the host for the new region
    }

    @Test
    fun version_920_retry_on_login() = runTest {
        server.enqueue(json("""{"status":920,"data":{"minimumVersion":"4.99.0"}}"""))
        server.enqueue(json(loginOk))
        server.enqueue(json(connectionsList))
        server.enqueue(json(graphBody))

        val pull = client().fetchGlucose("cgm@example.com", "s3cret", region = null)
        assertEquals(3, pull.readings.size)

        server.takeRequest() // first login (rejected as too old)
        val retry = server.takeRequest()
        assertEquals("/llu/auth/login", retry.path)
        assertEquals("4.99.0", retry.getHeader("version"))
    }

    @Test
    fun version_920_retry_on_connections() = runTest {
        server.enqueue(json(loginOk))
        server.enqueue(json("""{"status":920,"data":{"minimumVersion":"4.99.0"}}"""))
        server.enqueue(json(connectionsList))
        server.enqueue(json(graphBody))

        val pull = client().fetchGlucose("cgm@example.com", "s3cret", region = null)
        assertEquals(3, pull.readings.size)

        server.takeRequest() // login
        server.takeRequest() // connections (rejected)
        val retry = server.takeRequest()
        assertEquals("/llu/connections", retry.path)
        assertEquals("4.99.0", retry.getHeader("version"))
    }

    @Test
    fun empty_connections_raises_follower_guidance() = runTest {
        server.enqueue(json(loginOk))
        server.enqueue(json("""{"data":[]}"""))

        try {
            client().fetchGlucose("cgm@example.com", "s3cret", region = null)
            fail("expected LibreLinkUpException")
        } catch (e: LibreLinkUpException) {
            assertTrue(e.message!!.contains("isn't following any Libre patient"))
        }
    }

    @Test
    fun single_object_connections_is_accepted() = runTest {
        server.enqueue(json(loginOk))
        server.enqueue(json("""{"data":{"patientId":"pat-9"}}"""))
        server.enqueue(json(graphBody))

        val pull = client().fetchGlucose("cgm@example.com", "s3cret", region = null)
        assertEquals(3, pull.readings.size)

        server.takeRequest() // login
        server.takeRequest() // connections
        assertEquals("/llu/connections/pat-9/graph", server.takeRequest().path)
    }

    @Test
    fun null_glucose_values_are_skipped() = runTest {
        server.enqueue(json(loginOk))
        server.enqueue(json(connectionsList))
        server.enqueue(
            json(
                """
                {"data":{"graphData":[
                  {"FactoryTimestamp":"3/1/2024 9:00:00 AM","ValueInMgPerDl":90},
                  {"FactoryTimestamp":"3/1/2024 9:15:00 AM","ValueInMgPerDl":null}
                ],"connection":{"glucoseMeasurement":
                  {"FactoryTimestamp":"3/1/2024 9:30:00 AM","ValueInMgPerDl":100}}}}
                """.trimIndent(),
            ),
        )
        val pull = client().fetchGlucose("cgm@example.com", "s3cret", region = null)
        // The null-value point (a sensor gap) is dropped, not fatal — 90 and 100 survive.
        assertEquals(listOf(90.0, 100.0), pull.readings.map { it.valueMgdl })
    }

    @Test
    fun bad_login_raises() = runTest {
        server.enqueue(json("""{"data":{}}""")) // no authTicket / user
        try {
            client().fetchGlucose("cgm@example.com", "wrong", region = null)
            fail("expected LibreLinkUpException")
        } catch (e: LibreLinkUpException) {
            assertTrue(e.message!!.contains("login failed"))
        }
    }

    @Test
    fun server_error_raises_unavailable() = runTest {
        server.enqueue(MockResponse().setResponseCode(503))
        try {
            client().fetchGlucose("cgm@example.com", "s3cret", region = null)
            fail("expected LibreLinkUpException")
        } catch (e: LibreLinkUpException) {
            assertTrue(e.message!!.contains("unavailable"))
        }
    }

    @Test
    fun region_is_url_guarded_before_any_request() = runTest {
        // A bad region must be refused locally (SSRF guard) — the client is constructed with the
        // production resolver so hostForRegion runs; no request should reach the server.
        try {
            LibreLinkUpClient().fetchGlucose("a@example.com", "p", region = "eu.attacker.com")
            fail("expected LibreLinkUpException")
        } catch (_: LibreLinkUpException) {
            // expected
        }
        assertEquals(0, server.requestCount)
    }

    // --- Which followed patient a connection imports ----------------
    // A LibreLinkUp account lists EVERY patient it follows; taking the first one filed one
    // child's glucose under the other child. Twins: tests/test_integrations_libreview.py and
    // ios/DossierMDTests/LibreLinkUpClientTests.swift.

    private val twoPatients = """{"data":[{"patientId":"pat-b"},{"patientId":"pat-a"}]}"""

    @Test
    fun the_only_followed_patient_is_imported_and_reported_for_pinning() = runTest {
        server.enqueue(json(loginOk))
        server.enqueue(json(connectionsList))
        server.enqueue(json(graphBody))

        val pull = client().fetchGlucose("cgm@example.com", "s3cret", region = null)
        assertEquals("pat-1", pull.patientId)
    }

    @Test
    fun an_account_following_two_patients_is_refused_without_a_pin() = runTest {
        server.enqueue(json(loginOk))
        server.enqueue(json(twoPatients))

        try {
            client().fetchGlucose("parent@example.com", "s3cret", region = null)
            fail("expected LibreLinkUpException")
        } catch (e: LibreLinkUpException) {
            assertEquals(PATIENT_AMBIGUOUS, e.message)
        }
        // Login + connections only: no patient's graph was read.
        assertEquals(2, server.requestCount)
    }

    @Test
    fun the_pinned_patient_is_imported_whatever_the_list_order() = runTest {
        server.enqueue(json(loginOk))
        server.enqueue(json(twoPatients))
        server.enqueue(json(graphBody))

        val pull = client().fetchGlucose("parent@example.com", "s3cret", region = null, patientId = "pat-a")
        assertEquals("pat-a", pull.patientId)

        server.takeRequest() // login
        server.takeRequest() // connections
        assertEquals("/llu/connections/pat-a/graph", server.takeRequest().path)
    }

    @Test
    fun a_pinned_patient_no_longer_followed_is_refused() = runTest {
        server.enqueue(json(loginOk))
        server.enqueue(json("""{"data":[{"patientId":"pat-b"}]}"""))

        try {
            client().fetchGlucose("parent@example.com", "s3cret", region = null, patientId = "pat-a")
            fail("expected LibreLinkUpException")
        } catch (e: LibreLinkUpException) {
            assertEquals(PATIENT_GONE, e.message)
        }
        assertEquals(2, server.requestCount)
    }

    @Test
    fun selectPatient_matches_the_server_rule() {
        assertEquals("pat-1", selectPatient(listOf("pat-1"), null))
        assertEquals("pat-b", selectPatient(listOf("pat-a", "pat-b"), "pat-b"))
        listOf(
            Triple(listOf("pat-a", "pat-b"), null, PATIENT_AMBIGUOUS),
            Triple(listOf("pat-other"), "pat-1", PATIENT_GONE),
            Triple(listOf("", " "), null, NOT_FOLLOWING),
        ).forEach { (ids, pinned, message) ->
            try {
                selectPatient(ids, pinned)
                fail("expected LibreLinkUpException for $ids / $pinned")
            } catch (e: LibreLinkUpException) {
                assertEquals(message, e.message)
            }
        }
    }
}
