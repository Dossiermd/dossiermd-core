package com.dossiermd.data

import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.*
import org.junit.Test
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/** TWIN: iOS FoodBatchCreateResultTests; web api.test.ts food batch acknowledgement. */
class FoodBatchCreateResultTest {
    private val row = """{"id":"food-1","member_id":"m-batch","logged_on":"2026-10-16","meal":"lunch","name":"Fictional oats","nutrients":{"calories":100}}"""
    private fun decode(json: String): FoodBatchCreateResult =
        requireNotNull(Gson().fromJson(json, FoodBatchCreateResult::class.java)).verifiedFor("m-batch")

    @Test fun `created rows and replay acknowledgement are distinct`() {
        val created = decode("[$row]") as FoodBatchCreateResult.Created
        assertEquals("food-1", created.entries.single().id)
        assertEquals(100.0, created.entries.single().nutrients.calories, 0.0)
        assertEquals(FoodBatchCreateResult.Replayed("m-batch"), decode("""{"id":"m-batch","idempotent_replay":true}"""))
    }

    @Test fun `malformed or wrong member replies are never acknowledged`() {
        val bad = listOf("", "null", "{}", "[]", "[null]", "[{}]", "[$row,{}]",
            "[${row.replace("m-batch", "wrong")}]", "[${row.replace("\"food-1\"", "42")}]",
            """{"id":"m-batch"}""", """{"id":"m-batch","idempotent_replay":false}""",
            """{"id":"m-batch","idempotent_replay":"true"}""",
            """{"id":" ","idempotent_replay":true}""", """{"id":42,"idempotent_replay":true}""",
            """{"id":"wrong","idempotent_replay":true}""")
        for (json in bad) assertTrue("Accepted $json", runCatching { decode(json) }.isFailure)
        val malformedFields = listOf("\"quantity\":\"1\"", "\"quantity\":null", "\"serving_unit\":2", "\"source\":false",
            "\"brand\":1", "\"confidence\":\"0.5\"", "\"meal_photo_id\":true")
        for (field in malformedFields) {
            val json = "[${row.dropLast(1)},$field}]"
            assertTrue("Accepted $json", runCatching { decode(json) }.isFailure)
        }
        assertTrue(runCatching { decode("[${row.replace("100", "\"oops\"") }]") }.isFailure)

    }

    @Test fun `real Retrofit sends optional key and decodes both responses`() = runBlocking {
        val server = MockWebServer()
        try {
            val api = Retrofit.Builder().baseUrl(server.url("/"))
                .addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
            val body = FoodEntryBatch("m-batch", "2026-10-16", "lunch", entries = listOf(FoodEntryItem("Fictional oats", nutrients = Nutrients(calories = 100.0))))
            server.enqueue(MockResponse().setResponseCode(201).setBody("[$row]"))
            assertTrue(api.logFoodBatch("f-batch", body).verifiedFor(body.member_id) is FoodBatchCreateResult.Created)
            assertNull(server.takeRequest().getHeader("Idempotency-Key"))
            server.enqueue(MockResponse().setResponseCode(200).setBody("""{"id":"m-batch","idempotent_replay":true}"""))
            assertEquals(FoodBatchCreateResult.Replayed("m-batch"), api.logFoodBatch("f-batch", body, "w2b-batch-key").verifiedFor(body.member_id))
            val sent = server.takeRequest()
            assertEquals("w2b-batch-key", sent.getHeader("Idempotency-Key"))
            assertEquals("/families/f-batch/food-entries/batch", sent.path)
            assertEquals(Gson().toJson(body), sent.body.readUtf8())
        } finally { server.shutdown() }
    }
}
