package com.dossiermd.data

import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.*
import org.junit.Test
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/** TWIN: CreateReplayMatrixTests.swift. Real HTTP bytes, including nulls and non-ASCII. */
class CreateReplayMatrixTest {
    private val server = MockWebServer()
    private val api = Retrofit.Builder().baseUrl(server.url("/"))
        .addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
    private val frozen = """{ "member_id":"m", "notes":"café 🌱", "value2":null }"""
    private val key = "w2b-frozen-create"
    @After fun stop() = server.shutdown()

    private data class Adapter(val path: String, val method: String, val queue: Boolean,
        val call: suspend (ApiService, String, okhttp3.RequestBody) -> Any)
    private val adapters = listOf(
        Adapter("/families/f/members/p/hubs", "POST", false) { api, key, body -> api.createHub(familyId = "f", memberId = "p", body = body, idempotencyKey = key) },
        Adapter("/families/f/journal-entries", "PUT", true) { api, key, body -> api.upsertJournalEntry(familyId = "f", idempotencyKey = key, body = body).also { it.verifiedId() } },
        Adapter("/families/f/report-templates", "POST", false) { api, key, body -> api.createReportTemplate(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/report-schedules", "POST", false) { api, key, body -> api.createReportSchedule(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/lab-panels", "POST", false) { api, key, body -> api.createLabPanel(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/care-providers", "POST", false) { api, key, body -> api.createCareProvider(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/insurance-policies", "POST", false) { api, key, body -> api.createInsurancePolicy(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/insurance-claims", "POST", false) { api, key, body -> api.createInsuranceClaim(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/medical-expenses", "POST", false) { api, key, body -> api.createMedicalExpense(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/genetic-variants", "POST", false) { api, key, body -> api.createGeneticVariant(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/treatment-cycles", "POST", false) { api, key, body -> api.createTreatmentCycle(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/newborn-logs", "POST", true) { api, key, body -> api.createNewbornLog(familyId = "f", idempotencyKey = key, body = body).also { it.verifiedId() } },
        Adapter("/families/f/episodes", "POST", true) { api, key, body -> api.createEpisode(familyId = "f", idempotencyKey = key, body = body).also { it.verifiedId() } },
        Adapter("/families/f/members", "POST", false) { api, key, body -> api.createMember(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/relationships", "POST", false) { api, key, body -> api.createRelationship(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/measurements", "POST", true) { api, key, body -> api.createMeasurement(familyId = "f", idempotencyKey = key, body = body).also { it.verifiedId() } },
        Adapter("/families/f/events", "POST", false) { api, key, body -> api.createEvent(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/events/p/resolve", "POST", false) { api, key, body -> api.resolveEvent(familyId = "f", eventId = "p", body = body, idempotencyKey = key) },
        Adapter("/families/f/records", "POST", false) { api, key, body -> api.createRecord(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/doses", "POST", true) { api, key, body -> api.createDose(familyId = "f", idempotencyKey = key, body = body).also { it.verifiedId() } },
        Adapter("/families/f/daily-checkins", "POST", true) { api, key, body -> api.createCheckin(familyId = "f", idempotencyKey = key, body = body).also { it.verifiedId() } },
        Adapter("/families/p/stand-tests", "POST", true) { api, key, body -> api.createStandTest(f = "p", idempotencyKey = key, body = body).also { it.verifiedId() } },
        Adapter("/families/f/assessments", "POST", false) { api, key, body -> api.createAssessment(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/measurement-annotations", "POST", false) { api, key, body -> api.createAnnotation(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/sleep-entries", "POST", true) { api, key, body -> api.createSleep(familyId = "f", idempotencyKey = key, body = body).also { it.verifiedId() } },
        Adapter("/families/f/cycle-logs", "POST", true) { api, key, body -> api.logCycle(familyId = "f", idempotencyKey = key, body = body).also { it.verifiedId() } },
        Adapter("/families/f/intimacy-log", "POST", true) { api, key, body -> api.logIntimacy(familyId = "f", idempotencyKey = key, body = body).also { it.verifiedId() } },
        Adapter("/families/f/pregnancies", "POST", false) { api, key, body -> api.createPregnancy(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/pregnancy-logs", "POST", true) { api, key, body -> api.createPregnancyLog(familyId = "f", idempotencyKey = key, body = body).also { it.verifiedId() } },
        Adapter("/families/f/immunizations", "POST", false) { api, key, body -> api.createImmunization(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/food-entries", "POST", true) { api, key, body -> api.logFood(familyId = "f", idempotencyKey = key, body = body).also { it.verifiedId() } },
        Adapter("/families/f/food-catalog", "POST", false) { api, key, body -> api.createFood(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/food-entries/batch", "POST", false) { api, key, body -> api.logFoodBatch(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/meal-presets", "POST", false) { api, key, body -> api.createMealPreset(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/meal-presets/p/log", "POST", true) { api, key, body -> api.logMealPreset(familyId = "f", presetId = "p", idempotencyKey = key, body = body).also { it.verifiedId() } },
        Adapter("/families/f/exercise-catalog", "POST", false) { api, key, body -> api.createExercise(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/workout-sessions", "POST", true) { api, key, body -> api.logWorkout(familyId = "f", idempotencyKey = key, body = body).also { it.verifiedId() } },
        Adapter("/families/f/workout-routines", "POST", false) { api, key, body -> api.createRoutine(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/connections/p/copy-routine?family_id=f", "POST", false) { api, key, body -> api.copyRoutine(connectionId = "p", familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/workout-plans", "POST", false) { api, key, body -> api.createWorkoutPlan(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/supplements", "POST", false) { api, key, body -> api.addSupplement(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/supplements/p/log", "POST", true) { api, key, body -> api.logSupplement(familyId = "f", supplementId = "p", idempotencyKey = key, body = body).also { it.verifiedId() } },
        Adapter("/families/f/supplement-catalog", "POST", false) { api, key, body -> api.createSupplementCatalog(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/units/f/invitations", "POST", false) { api, key, body -> api.inviteMember(familyId = "f", body = body, idempotencyKey = key) },
        Adapter("/families/f/members/p/intake-submissions", "POST", false) { api, key, body -> api.submitIntake(familyId = "f", memberId = "p", body = body, idempotencyKey = key) },
        Adapter("/families/f/voice-intent/apply-batch", "POST", false) { api, key, body -> api.voiceIntentApplyBatch(familyId = "f", idempotencyKey = key, body = body) },
        Adapter("/families/f/voice-intent/apply", "POST", false) { api, key, body -> api.voiceIntentApply(familyId = "f", body = body, idempotencyKey = key) },
    )

    @Test fun frozenOverloadsSendExactUtf8AndKeysThroughExistingEndpoints() = runBlocking {
        for (adapter in adapters) {
            server.enqueue(MockResponse().setResponseCode(201).setBody("""{"id":"saved","idempotent_replay":true}"""))
            // Full-resource form decoders may refuse this deliberately minimal response.
            runCatching { adapter.call(api, key, frozen.toRequestBody("application/json; charset=utf-8".toMediaType())) }
            val sent = requireNotNull(server.takeRequest(5, java.util.concurrent.TimeUnit.SECONDS))
            assertEquals(adapter.path, sent.path); assertEquals(adapter.method, sent.method)
            assertEquals(key, sent.getHeader("Idempotency-Key")); assertEquals(frozen, sent.body.readUtf8())
        }
    }

    @Test fun everyQueueAdapterAcceptsIdOnlyReplayAndRejectsMalformedSuccess() = runBlocking {
        for (adapter in adapters.filter { it.queue }) {
            for (response in listOf("""{"id":"saved"}""", """{"id":"saved","idempotent_replay":true}""")) {
                server.enqueue(MockResponse().setResponseCode(201).setBody(response))
                adapter.call(api, key, frozen.toRequestBody("application/json".toMediaType()))
                assertEquals(adapter.path, server.takeRequest().path)
            }
            for (response in listOf("", "{}", "[]", "{", """{"id":4}""", """{"id":true}""", """{"id":" "}""",
                """{"id":"saved","idempotent_replay":"true"}""")) {
                server.enqueue(MockResponse().setResponseCode(201).setBody(response))
                assertTrue(adapter.path + " must reject an unconfirmed success", runCatching {
                    adapter.call(api, key, frozen.toRequestBody("application/json".toMediaType()))
                }.isFailure)
                server.takeRequest()
            }
        }
    }

    @Test fun aSyncedNightWorkoutOrCycleDayAcceptsTheIdOnlyReplay() = runBlocking {
        val creates = listOf<suspend () -> CreateReceipt>(
            { api.createSleep("f", key, SleepEntryCreate(member_id = "m", night_of = "2026-12-01")) },
            { api.logWorkout("f", WorkoutSessionCreate(member_id = "m", performed_on = "2026-12-01"), key) },
            { api.logCycle("f", key, CycleLogCreate(member_id = "m", logged_on = "2026-12-01")) },
        )
        for (create in creates) {
            server.enqueue(MockResponse().setResponseCode(201).setBody("""{"id":"saved","idempotent_replay":true}"""))
            assertEquals("saved", create().verifiedId())
        }
    }

    @Test fun multipartRetrySendsFrozenFieldsMetadataAndBinaryParts() = runBlocking {
        val bytes = byteArrayOf(1, 2, 3)
        val snapshot = com.dossiermd.ui.WriteSnapshot(
            com.dossiermd.ui.WriteOwner(null, "u", "f", "m", "documents"),
            """{"member_id":"m","document_type":"other","password":"fictional"}""", key, System.currentTimeMillis(),
            com.dossiermd.ui.WriteUpload(listOf(com.dossiermd.ui.WriteUploadPart(
                "file", "fictional.bin", "application/octet-stream", okio.ByteString.of(*bytes)))))
        bytes[0] = 99
        val wire = mutableListOf<List<String>>()
        repeat(2) { attempt ->
            server.enqueue(MockResponse().setResponseCode(if (attempt == 0) 503 else 201).setBody("[]"))
            val fields = com.google.gson.JsonParser.parseString(snapshot.bodyJson).asJsonObject
            val part = snapshot.upload!!.parts.single()
            runCatching { api.uploadDocument(snapshot.owner.familyId,
                fields["member_id"].asString.toRequestBody(), fields["document_type"].asString.toRequestBody(), null,
                fields["password"].asString.toRequestBody(), okhttp3.MultipartBody.Part.createFormData(
                    part.fieldName, part.filename, part.bytes.toByteArray().toRequestBody(part.contentType.toMediaType())), snapshot.key) }
            val request = requireNotNull(server.takeRequest(5, java.util.concurrent.TimeUnit.SECONDS))
            assertEquals(key, request.getHeader("Idempotency-Key")); assertEquals("/families/f/documents", request.path)
            val boundary = requireNotNull(request.getHeader("Content-Type")).substringAfter("boundary=")
            // ISO-8859-1 is a reversible byte mapping, including the binary payload. Only boundary framing is omitted.
            val parts = request.body.readByteArray().toString(Charsets.ISO_8859_1).split("--$boundary")
                .filter { it.startsWith("\r\nContent-Disposition:") }.map { it.removePrefix("\r\n").removeSuffix("\r\n") }
            assertEquals(4, parts.size)
            assertTrue(parts.last().contains("name=\"file\"; filename=\"fictional.bin\""))
            assertTrue(parts.last().contains("Content-Type: application/octet-stream"))
            assertTrue(parts.last().endsWith(byteArrayOf(1, 2, 3).toString(Charsets.ISO_8859_1)))
            wire.add(parts)
        }
        assertEquals(wire[0], wire[1])
    }

}
