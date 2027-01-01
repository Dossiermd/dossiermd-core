package com.dossiermd.ui

import com.dossiermd.data.*
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.test.StandardTestDispatcher
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** Twin: iOS ReportScheduleSessionTests. Retiring before dispatch must write nothing. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class NativeSecurityQueueTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()

    private fun queuedWrite(kind: String) {
        val server = FakeApi()
        try {
            val base = server.repository()
            var calls = 0
            val schedule = ReportScheduleOut("s", "t", "mem-1", "Report", "recipient@example.test", "monthly",
                next_run_at = "2026-10-12", created_at = "2026-10-12")
            val api = object : ApiService by base.rawApi {
                override suspend fun createReportSchedule(familyId: String, body: ReportScheduleCreate, idempotencyKey: String?, stepUpToken: String?): ReportScheduleOut {
                    calls++
                    return schedule
                }
                override suspend fun updateReportSchedule(familyId: String, scheduleId: String, body: ReportScheduleUpdate): ReportScheduleOut {
                    calls++
                    return schedule
                }
                override suspend fun createApiToken(body: ApiTokenCreate): ApiTokenOut {
                    calls++
                    return ApiTokenOut("key", "Dashboard", FAMILY_ID, last_four = "1234", token = "shown-once", created_at = "2026-10-12")
                }
            }
            val repo = DossierMDRepository(api, base.tokens, base.health)
            val dispatcher = StandardTestDispatcher()
            val scope = CoroutineScope(dispatcher)
            if (kind == "key") {
                val writes = ApiKeyCreateWrites(scope)
                val credentials = ApiKeyCreateCredentials().also { it.password = "password" }
                writes.open()
                writes.create(repo, ApiTokenCreate("Dashboard", "password"), credentials) { false }
                writes.clear()
                dispatcher.scheduler.runCurrent()
                assertEquals("", credentials.password)
            } else {
                val writes = ReportScheduleWrites(scope)
                if (kind == "create") {
                    writes.open(ReportTemplateOut("t", "mem-1", "Report", created_at = "2026-10-12"))
                    writes.email = "recipient@example.test"
                    writes.create(repo, FAMILY_ID)
                } else writes.replace(repo, FAMILY_ID, schedule)
                writes.clear()
                dispatcher.scheduler.runCurrent()
            }
            assertEquals("A retired holder must not dispatch a queued $kind", 0, calls)
        } finally { server.stop() }
    }

    @Test fun queuedReportCreateIsRefusedAfterRetirement() = queuedWrite("create")
    @Test fun queuedReportReplacementIsRefusedAfterRetirement() = queuedWrite("replace")
    @Test fun queuedApiKeyCreateIsRefusedAfterRetirement() = queuedWrite("key")

    /** Closing keeps what was typed for the template; discarding doesn't. */
    @Test fun aDiscardedScheduleForgetsItsRecipient() {
        val writes = ReportScheduleWrites(CoroutineScope(StandardTestDispatcher()))
        val template = ReportTemplateOut("t", "mem-1", "Report", created_at = "2026-10-12")
        writes.open(template)
        writes.email = "typo@example.test"
        writes.dismissCreate()
        writes.open(template)
        assertEquals("typo@example.test", writes.email)
        writes.discardCreate()
        writes.dismissCreate()
        writes.open(template)
        assertEquals("", writes.email)
    }
}
