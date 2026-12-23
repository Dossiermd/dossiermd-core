package com.dossiermd.data

import com.dossiermd.health.HealthConnectManager
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okio.ByteString.Companion.encodeUtf8
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * The repository's thin create wrappers hand a form's `Idempotency-Key` through to the wire.
 *
 * [CreateIdempotencyHeaderTest] pins the Retrofit mapping. This pins the layer above it: a screen
 * that calls `repo.createImmunization` / `repo.submitIntake` / `repo.uploadDocument` with its key,
 * over a wrapper that dropped it, would send an unkeyed create while the screen code looked right,
 * and the retry after a lost response would file a second vaccine, apply a whole health history
 * twice, or store (and OCR) the same document twice.
 *
 * Robolectric only because the repository takes a [TokenStore], which needs a Context.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class RepositoryCreateKeyTest {
    private val server = MockWebServer()
    private val key = "k-form-0123456789"

    private fun repo(): DossierMDRepository {
        val service = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(GsonConverterFactory.create(AppGson))
            .build()
            .create(ApiService::class.java)
        val ctx = RuntimeEnvironment.getApplication()
        return DossierMDRepository(service, TokenStore(ctx), HealthConnectManager(ctx))
    }

    @After fun stop() = server.shutdown()

    /** Runs [call] once with the key and once without; returns the two recorded headers. */
    private fun sent(path: String, answer: String = """{"id":"x","member_id":"m1","vaccine_code":"yf","status":"pending","source":"local","created_at":"2026-09-01T00:00:00Z"}""", call: suspend DossierMDRepository.(String?) -> Unit) {
        server.enqueue(MockResponse().setResponseCode(201).setBody(answer))
        server.enqueue(MockResponse().setResponseCode(201).setBody(answer))
        val repo = repo()
        runBlocking {
            repo.call(key)
            repo.call(null)
        }
        val keyed = server.takeRequest()
        val unkeyed = server.takeRequest()
        assertEquals(path, keyed.path)
        assertEquals("the repository must forward the form's key on $path", key, keyed.getHeader("Idempotency-Key"))
        assertNull("an unkeyed $path must send no Idempotency-Key", unkeyed.getHeader("Idempotency-Key"))
    }

    @Test fun createImmunizationForwardsTheKey() = sent("/families/fam-1/immunizations") {
        createImmunization("fam-1", ImmunizationCreate(member_id = "m1", vaccine_code = "yf"), idempotencyKey = it)
    }

    @Test fun submitIntakeForwardsTheKey() = sent("/families/fam-1/members/m1/intake-submissions") {
        submitIntake("fam-1", "m1", IntakeAnswers(), idempotencyKey = it)
    }

    @Test fun uploadDocumentForwardsTheKey() = sent("/families/fam-1/documents", answer = """[{"id":"x","member_id":"m1","filename":"letter.pdf","content_type":"application/pdf","document_type":"letter"}]""") {
        uploadDocument(
            "fam-1", "m1", "letter", "letter.pdf", "application/pdf", "%PDF".encodeUtf8(), null,
            idempotencyKey = it,
        )
    }

    @Test fun uploadDocumentSendsTheOptionalNameOnlyWhenGiven() {
        server.enqueue(MockResponse().setResponseCode(201).setBody("""[{"id":"x","member_id":"m1","filename":"letter.pdf","content_type":"application/pdf","document_type":"letter"}]"""))
        server.enqueue(MockResponse().setResponseCode(201).setBody("""[{"id":"x","member_id":"m1","filename":"letter.pdf","content_type":"application/pdf","document_type":"letter"}]"""))
        val repo = repo()
        runBlocking {
            repo.uploadDocument(
                "fam-1", "m1", "letter", "987hsdf98.pdf", "application/pdf", "%PDF".encodeUtf8(), null,
                displayName = "  Sleep test results ",
            )
            repo.uploadDocument("fam-1", "m1", "letter", "plain.pdf", "application/pdf", "%PDF".encodeUtf8(), null)
        }
        val named = server.takeRequest().body.readUtf8()
        val plain = server.takeRequest().body.readUtf8()
        assertEquals(true, named.contains("name=\"display_name\"") && named.contains("\r\n\r\nSleep test results\r\n"))
        assertEquals(false, plain.contains("display_name"))
    }
}
