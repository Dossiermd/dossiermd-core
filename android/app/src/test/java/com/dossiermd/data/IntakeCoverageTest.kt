package com.dossiermd.data

import com.dossiermd.data.offline.IntakeCoverage
import org.junit.Assert.*
import org.junit.Test

class IntakeCoverageTest {
    @Test fun datesOutsideASavedWindowAreUnknownEvenWhenTheWindowHasNoDoses() {
        val coverage = IntakeCoverage("2026-09-09", "2026-10-08")
        assertFalse(coverage.contains("2026-09-08"))
        assertTrue(coverage.contains("2026-09-09"))
        assertTrue(coverage.contains("2026-10-08"))
        assertFalse(coverage.contains("2026-10-09"))
    }
    @Test fun cachedAndLiveEmptyAnswersBothCarryTheirActualCoverage() = kotlinx.coroutines.runBlocking {
        val dir = java.nio.file.Files.createTempDirectory("intake-coverage").toFile()
        try {
            val vault = com.dossiermd.data.offline.OfflineVault(dir) { javax.crypto.spec.SecretKeySpec(ByteArray(32), "AES") }
            vault.setActiveScope("user", "family")
            vault.write("user", "family", com.dossiermd.data.offline.VaultDatasets.SUPPLEMENT_INTAKES, "[]")
            val delegate = java.lang.reflect.Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, _, args ->
                @Suppress("UNCHECKED_CAST")
                (args!!.last() as kotlin.coroutines.Continuation<Any?>).resumeWith(Result.success(emptyList<SupplementIntakeOut>()))
                kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED
            } as ApiService
            val api = com.dossiermd.data.offline.OfflineFallbackApi(delegate, vault)
            com.dossiermd.ui.OfflineState.markOffline(null)
            val cached = api.supplementIntakesCovered("family")
            assertTrue(cached.rows.isEmpty())
            assertNotNull(cached.coverage)
            assertFalse(cached.coverage!!.contains("2020-01-01"))
            // A sweep taken during today cannot certify the rest of today's doses.
            assertFalse(cached.coverage!!.contains(java.time.LocalDate.now().toString()))
            com.dossiermd.ui.OfflineState.markOnline()
            assertNotNull(api.supplementIntakesCovered("family").coverage)
        } finally {
            com.dossiermd.ui.OfflineState.markOnline()
            dir.deleteRecursively()
        }
    }

    @Test fun liveDefaultWindowDoesNotCertifyOlderDaysEvenWhenOnline() = kotlinx.coroutines.runBlocking {
        val dir = java.nio.file.Files.createTempDirectory("intake-live-bounds").toFile()
        try {
            val vault = com.dossiermd.data.offline.OfflineVault(dir) { javax.crypto.spec.SecretKeySpec(ByteArray(32), "AES") }
            vault.setActiveScope("user", "family")
            val delegate = java.lang.reflect.Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, _, args ->
                @Suppress("UNCHECKED_CAST")
                (args!!.last() as kotlin.coroutines.Continuation<Any?>).resumeWith(Result.success(emptyList<SupplementIntakeOut>()))
                kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED
            } as ApiService
            com.dossiermd.ui.OfflineState.markOnline()
            val live = com.dossiermd.data.offline.OfflineFallbackApi(delegate, vault).supplementIntakesCovered("family")
            assertFalse(live.coverage?.contains(java.time.LocalDate.now().minusDays(500).toString()) != false)
        } finally { dir.deleteRecursively(); com.dossiermd.ui.OfflineState.markOnline() }
    }

    @Test fun persistedFetchBoundsSurviveTravelMidnightAndDst() = kotlinx.coroutines.runBlocking {
        val originalZone = java.util.TimeZone.getDefault()
        val dir = java.nio.file.Files.createTempDirectory("intake-calendar-bounds").toFile()
        try {
            val vault = com.dossiermd.data.offline.OfflineVault(dir) { javax.crypto.spec.SecretKeySpec(ByteArray(32), "AES") }
            vault.setActiveScope("user", "family")
            val delegate = java.lang.reflect.Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, _, _ -> error("offline read must not call network") } as ApiService
            val api = com.dossiermd.data.offline.OfflineFallbackApi(delegate, vault)
            com.dossiermd.ui.OfflineState.markOffline(null)
            // Fetch day / inclusive start / last complete day. Publication may be after midnight.
            for ((start, end, partial) in listOf(
                Triple("2026-09-08", "2026-10-07", "2026-10-08"),
                Triple("2026-09-07", "2026-10-06", "2026-10-07"),
                Triple("2026-02-06", "2026-03-07", "2026-03-08"))) {
                java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("America/Los_Angeles"))
                vault.write("user", "family", com.dossiermd.data.offline.VaultDatasets.SUPPLEMENT_INTAKES,
                    """{"rows":[],"coverage":{"start":"$start","end":"$end"}}""")
                val la = api.supplementIntakesCovered("family").coverage!!
                java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("Pacific/Kiritimati"))
                val traveled = api.supplementIntakesCovered("family").coverage!!
                assertEquals(la, traveled)
                assertTrue(traveled.contains(start)); assertTrue(traveled.contains(end))
                assertFalse(traveled.contains(partial))
                assertFalse(traveled.contains(java.time.LocalDate.parse(start).minusDays(1).toString()))
            }
        } finally { java.util.TimeZone.setDefault(originalZone); dir.deleteRecursively(); com.dossiermd.ui.OfflineState.markOnline() }
    }

    @Test fun fetchCalendarBoundsAreCapturedBeforeMidnightPublicationAndDst() = kotlinx.coroutines.runBlocking {
        val originalZone = java.util.TimeZone.getDefault()
        try {
            for (day in listOf("2026-10-08", "2026-03-08", "2026-11-01")) {
                java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("America/Los_Angeles"))
                var requested: Pair<String?, String?>? = null
                val delegate = java.lang.reflect.Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, _, args ->
                    requested = args!![3] as String? to args[4] as String?
                    java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("Pacific/Kiritimati"))
                    @Suppress("UNCHECKED_CAST")
                    (args.last() as kotlin.coroutines.Continuation<Any?>).resumeWith(Result.success(emptyList<SupplementIntakeOut>()))
                    kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED
                } as ApiService
                val date = java.time.LocalDate.parse(day)
                val fetched = com.dossiermd.data.offline.VaultSync.fetchIntakeSnapshot(delegate, "family", date)
                assertEquals(date.minusDays(30).toString() to day, requested)
                assertEquals(date.minusDays(30).toString(), fetched.coverage.start)
                assertEquals(date.minusDays(1).toString(), fetched.coverage.end)
                assertFalse(fetched.coverage.contains(day))
            }
        } finally { java.util.TimeZone.setDefault(originalZone) }
    }

    // --- Account-day (zoned) coverage. TWIN: iOS IntakeCoverageTests.swift. ---

    @Test fun accountDayUsesTimestampWithoutCertifyingLegacySnapshot() = kotlinx.coroutines.runBlocking {
        val dir = java.nio.file.Files.createTempDirectory("intake-account-day").toFile()
        try {
            val vault = com.dossiermd.data.offline.OfflineVault(dir) {
                javax.crypto.spec.SecretKeySpec(ByteArray(32), "AES")
            }
            vault.setActiveScope("user", "family")
            vault.write("user", "family", com.dossiermd.data.offline.VaultDatasets.SUPPLEMENT_INTAKES, """
                {"rows":[
                  {"id":"timed","supplement_id":"s","member_id":"m","taken_on":"2026-01-01","taken_at":"2026-10-16T09:00:00Z","source":"manual"},
                  {"id":"later","supplement_id":"s","member_id":"m","taken_on":"2026-10-16","taken_at":"2026-10-17T00:00:00Z","source":"manual"},
                  {"id":"civil","supplement_id":"s","member_id":"m","taken_on":"2026-10-16","taken_at":null,"source":"manual"}
                ],"coverage":{"start":"2026-01-01","end":"2026-10-16"}}
            """.trimIndent())
            val delegate = java.lang.reflect.Proxy.newProxyInstance(
                ApiService::class.java.classLoader, arrayOf(ApiService::class.java)
            ) { _, _, _ -> error("offline read must not call network") } as ApiService
            val api = com.dossiermd.data.offline.OfflineFallbackApi(delegate, vault)
            com.dossiermd.ui.OfflineState.markOffline(null)
            val zoned = api.supplementIntakesCovered("family", memberId = "m",
                start = "2026-10-16", end = "2026-10-16", dayTimezone = "Europe/London")
            assertEquals(listOf("timed", "civil"), zoned.rows.map { it.id })
            assertFalse(zoned.coverage?.contains("2026-10-16", "Europe/London") == true)
            val legacy = api.supplementIntakesCovered("family", memberId = "m",
                start = "2026-10-16", end = "2026-10-16")
            assertEquals(listOf("later", "civil"), legacy.rows.map { it.id })
            assertTrue(legacy.coverage!!.contains("2026-10-16"))
        } finally {
            com.dossiermd.ui.OfflineState.markOnline()
            dir.deleteRecursively()
        }
    }

    @Test fun accountDayCoverageRequiresExactBasisAndZone() {
        val zoned = IntakeCoverage("2026-10-16", "2026-10-16", com.dossiermd.data.offline.INTAKE_BASIS_ACCOUNT_DAY, "Europe/London")
        assertTrue(zoned.contains("2026-10-16", "Europe/London"))
        assertFalse(zoned.contains("2026-10-16", "Asia/Kathmandu"))
        assertFalse(zoned.contains("2026-10-16"))
        assertFalse(zoned.contains("2026-10-17", "Europe/London"))
        // Bounds-only, explicit taken_on and unknown bases never certify a zoned read.
        assertFalse(IntakeCoverage("2026-10-16", "2026-10-16").contains("2026-10-16", "Europe/London"))
        assertFalse(IntakeCoverage("2026-10-16", "2026-10-16", com.dossiermd.data.offline.INTAKE_BASIS_TAKEN_ON)
            .contains("2026-10-16", "Europe/London"))
        assertFalse(IntakeCoverage("2026-10-16", "2026-10-16", "future_basis", "Europe/London")
            .contains("2026-10-16", "Europe/London"))
        assertFalse(IntakeCoverage("2026-10-16", "2026-10-16", com.dossiermd.data.offline.INTAKE_BASIS_ACCOUNT_DAY, "Mars/Base")
            .contains("2026-10-16", "Mars/Base"))
        // Legacy metadata (no basis keys) decodes as taken_on coverage, never account-day.
        val decoded = com.dossiermd.data.offline.savedIntakeCoverage(
            """{"rows":[],"coverage":{"start":"2026-10-01","end":"2026-10-16"}}""", 0L)
        assertNull(decoded.basis)
        assertTrue(decoded.contains("2026-10-16"))
        assertFalse(decoded.contains("2026-10-16", "Europe/London"))
    }

    @Test fun anEmptyLegacySnapshotNeverCertifiesAnAccountDay() = kotlinx.coroutines.runBlocking {
        val dir = java.nio.file.Files.createTempDirectory("intake-account-day-empty").toFile()
        try {
            val vault = com.dossiermd.data.offline.OfflineVault(dir) { javax.crypto.spec.SecretKeySpec(ByteArray(32), "AES") }
            vault.setActiveScope("user", "family")
            // An October sweep that omitted a remote January taken_on row entirely.
            vault.write("user", "family", com.dossiermd.data.offline.VaultDatasets.SUPPLEMENT_INTAKES,
                """{"rows":[],"coverage":{"start":"2026-09-16","end":"2026-10-16","basis":"taken_on"}}""")
            val delegate = java.lang.reflect.Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, _, _ -> error("offline read must not call network") } as ApiService
            val api = com.dossiermd.data.offline.OfflineFallbackApi(delegate, vault)
            com.dossiermd.ui.OfflineState.markOffline(null)
            val zoned = api.supplementIntakesCovered("family", memberId = "m",
                start = "2026-10-16", end = "2026-10-16", dayTimezone = "Europe/London")
            assertTrue(zoned.rows.isEmpty())
            assertNull(zoned.coverage)
        } finally {
            com.dossiermd.ui.OfflineState.markOnline()
            dir.deleteRecursively()
        }
    }

    @Test fun liveZonedAnswerCertifiesOnlyItsZoneAndACappedAnswerNothing() = kotlinx.coroutines.runBlocking {
        val dir = java.nio.file.Files.createTempDirectory("intake-account-day-live").toFile()
        try {
            val vault = com.dossiermd.data.offline.OfflineVault(dir) { javax.crypto.spec.SecretKeySpec(ByteArray(32), "AES") }
            vault.setActiveScope("user", "family")
            val asked = mutableListOf<List<Any?>>()
            val delegate = java.lang.reflect.Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, _, args ->
                asked += args!!.dropLast(1)
                @Suppress("UNCHECKED_CAST")
                (args.last() as kotlin.coroutines.Continuation<Any?>).resumeWith(Result.success(emptyList<SupplementIntakeOut>()))
                kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED
            } as ApiService
            com.dossiermd.ui.OfflineState.markOnline()
            val api = com.dossiermd.data.offline.OfflineFallbackApi(delegate, vault)
            val live = api.supplementIntakesCovered("family", memberId = "m",
                start = "2026-10-16", end = "2026-10-16", dayTimezone = "Europe/London")
            assertEquals(listOf("family", null, "m", "2026-10-16", "2026-10-16", null, "Europe/London"), asked.last())
            assertTrue(live.coverage!!.contains("2026-10-16", "Europe/London"))
            assertFalse(live.coverage!!.contains("2026-10-16", "Asia/Kathmandu"))
            assertFalse(live.coverage!!.contains("2026-10-16"))
            val capped = api.supplementIntakesCovered("family", memberId = "m",
                start = "2026-10-16", end = "2026-10-16", limit = 1, dayTimezone = "Europe/London")
            assertNull(capped.coverage)
        } finally { dir.deleteRecursively(); com.dossiermd.ui.OfflineState.markOnline() }
    }

    @Test fun theSweepStaysTakenOnAndNeverSendsAZone() = kotlinx.coroutines.runBlocking {
        var zone: Any? = "unset"
        val delegate = java.lang.reflect.Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, _, args ->
            zone = args!![6]
            @Suppress("UNCHECKED_CAST")
            (args.last() as kotlin.coroutines.Continuation<Any?>).resumeWith(Result.success(emptyList<SupplementIntakeOut>()))
            kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED
        } as ApiService
        val day = java.time.LocalDate.parse("2026-10-16")
        val snapshot = com.dossiermd.data.offline.VaultSync.fetchIntakeSnapshot(delegate, "family", day)
        assertNull(zone)
        assertEquals(com.dossiermd.data.offline.INTAKE_BASIS_TAKEN_ON, snapshot.coverage.basis)
        assertNull(snapshot.coverage.day_timezone)
        val json = com.google.gson.Gson().toJson(snapshot)
        assertTrue(json, "\"basis\":\"taken_on\"" in json)
        // Today stays uncertified, zoned or not.
        assertFalse(snapshot.coverage.contains("2026-10-16"))
        assertFalse(snapshot.coverage.contains("2026-10-15", "Europe/London"))
    }
    // The repository's direct-live branch (no vault) is exercised through the mounted card in
    // NutrientInterpretationUiTest, which needs Robolectric for FakeApi.repository().
}
