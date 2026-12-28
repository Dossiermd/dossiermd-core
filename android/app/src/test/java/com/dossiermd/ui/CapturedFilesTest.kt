package com.dossiermd.ui

import android.net.Uri
import androidx.activity.compose.LocalActivityResultRegistryOwner
import androidx.activity.result.ActivityResultRegistry
import androidx.activity.result.ActivityResultRegistryOwner
import androidx.activity.result.contract.ActivityResultContract
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.core.app.ActivityOptionsCompat
import androidx.core.content.FileProvider
import com.dossiermd.data.MemberDto
import com.google.gson.JsonParser
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.concurrent.CopyOnWriteArrayList
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.util.ReflectionHelpers

/** A photo a form no longer needs goes, on the phone and on the server. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class CapturedFilesTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val context = RuntimeEnvironment.getApplication()
    private val base = "families/$FAMILY_ID"
    private val deleted = CopyOnWriteArrayList<String>()
    private val estimated = CopyOnWriteArrayList<String>()
    private var uploads = 0
    private var deleteStatus = 204
    private var estimateStatus = 200
    private val estimateErrors = mapOf(404 to "meal photo not found", 409 to "ai_photo_consent_required",
        422 to "image_unreadable", 503 to "photo estimation is unavailable")

    private var open by mutableStateOf(true)
    private var photoId by mutableStateOf<String?>(null)
    private val sentPhotoId = mutableStateOf<String?>(null)

    @Before fun setup() {
        OfflineState.markOnline()
        forgetCacheDirectory()
        api = FakeApi()
        api.onMethodResponse("$base/meal-photos", "POST") {
            json("""{"id":"photo-${++uploads}","member_id":"mem-1","logged_on":"2026-10-16","meal":"breakfast"}""", 201)
        }
        for (id in 1..2) api.onMethodResponse("$base/meal-photos/photo-$id", "DELETE") {
            deleted.add("photo-$id")
            MockResponse().setResponseCode(deleteStatus)
        }
        api.onMethodResponse("$base/food-estimate", "POST") { request ->
            estimated.add(request.body.readUtf8())
            if (estimateStatus != 200) json("""{"detail":"${estimateErrors[estimateStatus]}"}""", estimateStatus) else
            json("""{"items":[{"name":"Fictional porridge","serving_unit":"g","quantity":1,"nutrients":{"calories":320},"source":"photo_estimate","confidence":0.8}],"ai_disclosure":"Check these fictional estimates."}""")
        }
    }
    @After fun cleanup() { api.stop(); OfflineState.markOnline(); forgetCacheDirectory() }

    /** FileProvider keeps the cache directory of the first test in the process; each test has its own. */
    private fun forgetCacheDirectory() =
        ReflectionHelpers.getStaticField<MutableMap<*, *>>(FileProvider::class.java, "sCache").clear()

    private fun json(body: String, status: Int = 200) =
        MockResponse().setResponseCode(status).setHeader("Content-Type", "application/json").setBody(body)

    private fun photosOnDisk() = File(context.cacheDir, "docs").list().orEmpty().toList()

    private val jpeg = ByteArrayOutputStream().use {
        android.graphics.Bitmap.createBitmap(2, 2, android.graphics.Bitmap.Config.ARGB_8888)
            .compress(android.graphics.Bitmap.CompressFormat.JPEG, 95, it)
        it.toByteArray()
    }

    /** The camera writes a photo and answers [taken]; the file picker answers with a picture of its own. */
    private inner class Phone(var taken: Boolean = true) : ActivityResultRegistryOwner {
        override val activityResultRegistry = object : ActivityResultRegistry() {
            override fun <I, O> onLaunch(requestCode: Int, contract: ActivityResultContract<I, O>, input: I, options: ActivityOptionsCompat?) {
                when (contract) {
                    is ActivityResultContracts.RequestPermission -> dispatchResult(requestCode, true)
                    is ActivityResultContracts.TakePicture -> {
                        context.contentResolver.openOutputStream(input as Uri)!!.use { it.write(jpeg) }
                        dispatchResult(requestCode, taken)
                    }
                    else -> dispatchResult(requestCode, Uri.fromFile(File(context.cacheDir, "picked.jpg").apply { writeBytes(jpeg) }))
                }
            }
        }
    }

    private fun await(condition: () -> Boolean) = compose.waitUntil(20_000) {
        org.robolectric.Shadows.shadowOf(android.os.Looper.getMainLooper()).idle()
        condition()
    }

    private fun showEstimate(phone: Phone = Phone()) {
        val repo = api.repository(client = okhttp3.OkHttpClient.Builder().retryOnConnectionFailure(false).build())
        compose.renderScreen(heightDp = 1200) {
            CompositionLocalProvider(LocalActivityResultRegistryOwner provides phone) {
                if (open) EstimateTab(repo, FAMILY_ID, "mem-1", "2026-10-16", "breakfast", null, true, photoId,
                    { photoId = it }, { photoId = null }, {}, sentPhotoId = sentPhotoId)
            }
        }
    }

    private fun showUpload(phone: Phone, onUpload: suspend () -> UploadOutcome) = compose.renderScreen(heightDp = 1200) {
        CompositionLocalProvider(LocalActivityResultRegistryOwner provides phone) {
            if (open) UploadDocumentDialog(listOf(MemberDto("mem-1", "Robert Ellison")), "mem-1",
                initialRoute = DocumentUploadRoute.PHOTO, onDismiss = { open = false }, onUpload = { onUpload() })
        }
    }

    /** The server takes a description or a photo, so a typed text must not make the photo's estimate fail. */
    @Test fun anEstimateWithAPhotoSendsOnlyThePhoto() {
        photoId = "photo-1"
        showEstimate()
        compose.onNode(hasText("Describe your meal", substring = false) and hasSetTextAction()).performTextReplacement("Fictional porridge")
        compose.onNodeWithText("Estimate", substring = false).performClick()
        await { estimated.size == 1 }

        val body = JsonParser.parseString(estimated.single()).asJsonObject
        assertEquals("photo-1", body["meal_photo_id"].asString)
        assertTrue("the text must not go along", body["description"]?.isJsonNull ?: true)
    }

    /** The person is asked to describe the meal, so the photo must not win over what they type next. */
    @Test fun aPhotoThatCannotBeEstimatedMakesWayForTheText() {
        photoId = "photo-1"
        estimateStatus = 422
        showEstimate()
        compose.onNodeWithText("Estimate", substring = false).performClick()
        await { photoId == null && deleted.size == 1 }

        compose.onNode(hasText("Describe your meal", substring = false) and hasSetTextAction()).performTextReplacement("Fictional porridge")
        compose.onNodeWithText("Estimate", substring = false).performClick()
        await { estimated.size == 2 }
        val body = JsonParser.parseString(estimated.last()).asJsonObject
        assertEquals("Fictional porridge", body["description"].asString)
        assertTrue(body["meal_photo_id"]?.isJsonNull ?: true)
    }

    private fun describe(text: String) = compose
        .onNode(hasText("Describe your meal", substring = false) and hasSetTextAction()).performTextReplacement(text)

    /** Taps Estimate and returns what was sent. */
    private fun estimate(): com.google.gson.JsonObject {
        val before = estimated.size
        compose.onNodeWithText("Estimate", substring = false).performClick()
        await { estimated.size == before + 1 }
        compose.settleFakeApi()
        return JsonParser.parseString(estimated.last()).asJsonObject
    }

    private fun assertSentText(sent: com.google.gson.JsonObject) {
        assertEquals("Fictional porridge", sent["description"].asString)
        assertTrue(sent["meal_photo_id"]?.isJsonNull ?: true)
    }

    /** The AI service may only be busy, so the photo stays for another try. A description, typed before or
     *  after, is the other way on. */
    @Test fun aFailedEstimateKeepsThePhotoButUsesTheText() {
        photoId = "photo-1"
        estimateStatus = 503
        showEstimate()
        estimate()
        assertEquals("photo-1", estimate()["meal_photo_id"].asString)

        describe("Fictional porridge")
        assertSentText(estimate())
        assertSentText(estimate())
        assertEquals("photo-1", photoId)
        assertEquals(emptyList<String>(), deleted.toList())
    }

    /** The server's clean-up took it, so a meal saved with it would be refused. */
    @Test fun aPhotoNoLongerOnTheServerIsDropped() {
        photoId = "photo-1"
        estimateStatus = 404
        showEstimate()
        estimate()
        await { photoId == null }
    }

    @Test fun refusingToSendThePhotoLeavesTheText() {
        photoId = "photo-1"
        estimateStatus = 409
        showEstimate()
        describe("Fictional porridge")
        assertEquals("photo-1", estimate()["meal_photo_id"].asString)
        compose.onNodeWithText("Not now").performClick()
        assertSentText(estimate())
    }

    @Test fun startingOverDropsThePhotoAsWell() {
        photoId = "photo-1"
        showEstimate()
        compose.onNodeWithText("Estimate", substring = false).performClick()
        compose.awaitText("Start over")
        compose.onNodeWithText("Start over").performClick()
        await { photoId == null && deleted.size == 1 }
    }

    @Test fun aMealPhotoLeavesThePhoneOnceReadAndTheServerWhenReplacedOrRemoved() {
        showEstimate()
        compose.onNodeWithText("Photograph the plate").performClick()
        await { photoId == "photo-1" }
        assertEquals(emptyList<String>(), photosOnDisk())
        assertEquals(emptyList<String>(), deleted.toList())

        compose.onNodeWithText("Photograph the plate").performClick()
        await { photoId == "photo-2" && deleted.size == 1 }

        // A refused delete still takes the photo off the form.
        deleteStatus = 500
        compose.onNodeWithText("Remove photo").performClick()
        await { photoId == null && deleted.size == 2 }
        assertEquals(listOf("photo-1", "photo-2"), deleted.toList())
    }

    @Test fun closingTheFormRightAfterRemoveStillDeletesThePhoto() {
        photoId = "photo-1"
        showEstimate()
        compose.mainClock.autoAdvance = false
        compose.onNodeWithText("Remove photo").performClick()
        open = false
        compose.mainClock.autoAdvance = true
        await { deleted.size == 1 }
    }

    /** 409: an earlier send of this meal may have been saved, so its photo must not go. */
    @Test fun aPhotoOfAMealThatMayBeSavedIsNotDeleted() {
        api.onMethodResponse("$base/food-entries/batch", "POST") { json("""{"detail":"Fictional conflict"}""", 409) }
        photoId = "photo-1"
        showEstimate()
        compose.onNodeWithText("Estimate", substring = false).performClick()
        compose.awaitText("Save 1 item(s)")
        compose.onNodeWithText("Save 1 item(s)").performClick()
        compose.awaitText("Start a new entry")
        compose.onNodeWithText("Start a new entry").performClick()
        compose.onNodeWithText("Start new entry", substring = false).performClick()
        // Another tab and back: the form starts empty, but still shows the photo.
        compose.runOnIdle { open = false }
        compose.waitForIdle()
        compose.runOnIdle { open = true }
        compose.onNodeWithText("Remove photo").performClick()
        await { photoId == null }
        compose.settleFakeApi()
        assertEquals(emptyList<String>(), deleted.toList())
    }

    @Test fun aCancelledCameraLeavesNoFile() {
        showEstimate(Phone(taken = false))
        compose.onNodeWithText("Photograph the plate").performClick()
        await { photosOnDisk().isEmpty() }
        assertEquals(0, uploads)
    }

    /** The scanner itself is Google's; its library leaves the PDF in this directory. */
    @Test fun aScanGoesWithTheForm() {
        val scan = File(LocalPhi.cacheDir(context, "mlkit_docscan_ui_client"), "1.pdf").apply { writeText("PHI") }
        val captured = CapturedFiles(context).apply { addScan(Uri.fromFile(scan)) }
        captured.deleteAllBut(Uri.fromFile(scan))
        assertTrue(scan.exists())
        captured.deleteAllBut(null)
        assertTrue(!scan.exists())
    }

    /** A corrected try, such as one with a password, reads the photo again. */
    @Test fun aDocumentPhotoStaysForAnotherTryAndGoesAfterTheUpload() {
        var tries = 0
        showUpload(Phone()) {
            if (tries++ == 0) UploadOutcome.Failed("Fictional refusal") else UploadOutcome.Success(1)
        }
        compose.onNodeWithText("Continue to camera").performClick()
        compose.awaitText("Ready to upload: Photo")
        compose.onNodeWithText("Upload").performClick()
        await { tries == 1 }
        compose.awaitText("Fictional refusal")
        assertEquals(1, photosOnDisk().size)

        compose.onNodeWithText("Upload").performClick()
        await { tries == 2 && !open }
        compose.waitForIdle()
        assertEquals(emptyList<String>(), photosOnDisk())
    }

    @Test fun aReplacedOrAbandonedDocumentPhotoGoes() {
        val phone = Phone()
        showUpload(phone) { error("nothing is uploaded") }
        compose.onNodeWithText("Continue to camera").performClick()
        compose.awaitText("Ready to upload: Photo")
        val first = photosOnDisk().single()

        // A cancelled second photo keeps the first one.
        phone.taken = false
        compose.onNodeWithText("Choose another").performClick()
        compose.waitForIdle()
        assertEquals(listOf(first), photosOnDisk())

        phone.taken = true
        compose.onNodeWithText("Choose another").performClick()
        compose.waitForIdle()
        assertTrue(photosOnDisk().single() != first)

        compose.onNodeWithText("Cancel").performClick()
        compose.waitForIdle()
        assertEquals(emptyList<String>(), photosOnDisk())
    }
}
