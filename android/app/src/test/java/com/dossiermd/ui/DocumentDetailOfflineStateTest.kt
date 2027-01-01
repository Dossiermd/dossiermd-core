package com.dossiermd.ui

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.text.TextLayoutResult
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.IOException
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@Config(sdk=[36], application=android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class DocumentDetailOfflineStateTest {
    @get:Rule val compose=createComposeRule()
    private lateinit var api:FakeApi
    private val base="families/$FAMILY_ID"
    private val content="$base/documents/doc-offline/content"
    private val renders=AtomicInteger()
    // The preview checks the stored bytes' signature: a PDF must start "%PDF-".
    private val PDF_FIXTURE="%PDF-1.4 validated fixture payload"
    private val document="""{"id":"doc-offline","member_id":"mem-1","filename":"Discharge summary.pdf","content_type":"application/pdf","document_type":"discharge_summary","document_date":"2026-09-01","size_bytes":245760,"linked_record_ids":[],"exclude_from_processing":false,"scan_status":"clean"}"""
    @Before fun setup() {
        api=FakeApi().strict().on("$base/documents/doc-offline",document)
            .on("$base/members","""[{"id":"mem-1","display_name":"Robert Ellison"}]""")
            .on("$base/records","[]").on("$base/lab-panels","[]").on(content,PDF_FIXTURE)
        OfflineState.markOffline(null)
    }
    @After fun cleanup(){OfflineState.markOnline();api.stop()}
    // Host-side rendering seam: verify the downloaded private file before returning a page.
    // Native PdfRenderer output is a separate device check, not claimed by these captures.
    private fun renderer(file:java.io.File,page:Int,detail:Boolean):RenderedDocumentPage {
        if(file.readText()!=PDF_FIXTURE) throw IOException("Invalid PDF fixture")
        renders.incrementAndGet()
        val bitmap=Bitmap.createBitmap(360,300,Bitmap.Config.ARGB_8888)
        val canvas=Canvas(bitmap);canvas.drawColor(Color.WHITE)
        val paint=Paint().apply{color=Color.BLACK;textSize=22f}
        canvas.drawText("Retained document page ${page+1}",20f,60f,paint)
        return RenderedDocumentPage(bitmap,2)
    }
    private fun render(large:Boolean=false) {
        val repo=api.repository()
        compose.renderScreen(widthDp=412,heightDp=892,theme=if(large)ThemeMode.DARK else ThemeMode.LIGHT,fontScale=if(large)2f else 1f) {
            CompositionLocalProvider(LocalDocumentPageRenderer provides ::renderer) {
                DocumentDetailScreen(repo,testSession(),"doc-offline",{})
            }
        }
        compose.awaitText("Discharge summary")
        compose.onNodeWithText("Discharge summary.pdf").assertDoesNotExist()
        compose.onNodeWithContentDescription("Summary").assertExists()
        compose.awaitText("Robert")
        compose.onNodeWithText("Robert Ellison", substring = false).assertDoesNotExist()
    }
    private fun assertDocumentTitleGeometry(fontSize:Float,lineHeight:Float) {
        val layouts=mutableListOf<TextLayoutResult>()
        compose.onNodeWithText("Discharge summary", substring = false, useUnmergedTree = true)
            .fetchSemanticsNode().config[SemanticsActions.GetTextLayoutResult].action!!(layouts)
        val style=layouts.single().layoutInput.style
        assertTrue(style.fontSize.isSp)
        assertEquals(fontSize,style.fontSize.value,0f)
        assertTrue(style.lineHeight.isSp)
        assertEquals(lineHeight,style.lineHeight.value,0.001f)
    }
    private fun assertStrictReadOnly(contentRequests: Int, metadataRequests: Int = 1) {
        val expectedReads = mapOf(
            "$base/documents/doc-offline" to metadataRequests,
            "$base/members" to metadataRequests,
            "$base/records" to metadataRequests,
            content to contentRequests,
        )
        compose.waitUntil(timeoutMillis = 20_000) {
            expectedReads.all { (path, count) ->
                count == 0 || api.requestBodies.count { (method, requestPath, _) ->
                    method == "GET" && requestPath == path
                } >= count
            }
        }
        compose.waitForIdle()
        api.assertNoUnmatchedRequests()
        assertTrue(
            "Document detail title fixtures must remain read-only: ${api.requestBodies}",
            api.requestBodies.all { it.first == "GET" },
        )
        expectedReads.forEach { (path, count) ->
            assertEquals(
                "Unexpected GET count for $path: ${api.requestBodies}",
                count,
                api.requestBodies.count { (method, requestPath, _) ->
                    method == "GET" && requestPath == path
                },
            )
        }
    }
    @Test fun uncachedOfflineRouteCentersStateAndDoesNotFetch()=uncached(false)
    @Test fun uncachedOfflineDarkDoubleTextRetainsRecoveryReachability()=uncached(true)
    private fun uncached(large:Boolean) {
        render(large)
        compose.awaitText("Not available on this device")
        assertDocumentTitleGeometry(21f,26.25f)
        compose.onNodeWithText("Load when online").assertIsDisplayed()
        // Natural-case semantics text (the uppercase-semantics fix in `SectionLabel`).
        compose.onNodeWithText("In the record").assertDoesNotExist()
        compose.onNodeWithText("Manage document").assertDoesNotExist()
        compose.onNodeWithText("Open").assertDoesNotExist()
        compose.onNodeWithText("Share").assertDoesNotExist()
        val title=compose.onNodeWithText("Not available on this device").fetchSemanticsNode().boundsInRoot
        assertTrue("Unavailable state is centered in the route rather than a top card",title.top>250f)
        compose.capture(if(large)"document-detail-offline-dark-large" else "document-detail-offline-light")
        assertEquals(0,api.requests.count{it=="GET $content"})
        compose.onNodeWithText("Load when online").performClick()
        compose.onNodeWithText("Cancel waiting").performScrollTo().performClick()
        compose.runOnIdle{OfflineState.markOnline()}
        compose.awaitText("Load PDF preview")
        assertEquals(0,api.requests.count{it=="GET $content"})
        // Return online refreshes each mounted metadata read once, never the unrequested file.
        assertStrictReadOnly(contentRequests = 0, metadataRequests = 2)
    }
    @Test fun loadedPrivatePreviewRemainsVisibleOfflineWithoutRefetch() {
        OfflineState.markOnline();render()
        compose.awaitText("Load PDF preview")
        compose.onNodeWithContentDescription("Page 1 of 2").assertDoesNotExist()
        compose.onNodeWithText("Load PDF preview").performClick()
        compose.awaitText("Page 1 of 2")
        compose.onNodeWithContentDescription("Page 1 of 2").assertIsSelected()
        compose.onNodeWithContentDescription("Page 2 of 2").assertIsNotSelected()
        compose.onNodeWithText("Previous page").assertIsNotEnabled()
        compose.onNodeWithText("Next page").assertIsEnabled()
        compose.runOnIdle{OfflineState.markOffline(null)}
        compose.onNodeWithContentDescription("Document page 1").assertIsDisplayed()
        compose.onNodeWithText("Not available on this device").assertDoesNotExist()
        assertDocumentTitleGeometry(21f,26.25f)
        compose.capture("document-detail-cached-offline-light")
        compose.onNodeWithContentDescription("Page 2 of 2").performClick()
        compose.awaitText("Page 2 of 2")
        compose.onNodeWithContentDescription("Page 2 of 2").assertIsSelected()
        compose.onNodeWithContentDescription("Document page 2").assertExists()
        compose.onNodeWithText("Previous page").assertIsEnabled()
        compose.onNodeWithText("Next page").assertIsNotEnabled()
        assertEquals(1,api.requests.count{it=="GET $content"})
        assertEquals(2,renders.get())
        assertStrictReadOnly(contentRequests = 1)
    }
    @Test fun failedRenderDoesNotCountAsUsableOfflineCacheAndRetryKeepsOwner() {
        api.on(content,"corrupt payload")
        OfflineState.markOnline();render()
        compose.awaitText("Load PDF preview")
        compose.onNodeWithText("Load PDF preview").performClick()
        compose.awaitText("Preview unavailable")
        compose.runOnIdle{OfflineState.markOffline(null)}
        compose.awaitText("Not available on this device")
        api.on(content,PDF_FIXTURE)
        compose.onNodeWithText("Try now").performClick()
        compose.awaitText("Page 1 of 2")
        compose.onNodeWithText("Not available on this device").assertDoesNotExist()
        assertEquals(2,api.requests.count{it=="GET $content"})
        // The successful retry marks online, refreshing each mounted metadata read once.
        assertStrictReadOnly(contentRequests = 2, metadataRequests = 2)
    }
    @Test fun accountChangeCannotReusePriorPrivatePreview() {
        OfflineState.markOnline()
        val session=mutableStateOf(testSession())
        val repo=api.repository()
        compose.renderScreen {
            CompositionLocalProvider(LocalDocumentPageRenderer provides ::renderer) {
                DocumentDetailScreen(repo,session.value,"doc-offline",{})
            }
        }
        compose.awaitText("Load PDF preview")
        compose.onNodeWithText("Load PDF preview").performClick()
        compose.awaitText("Page 1 of 2")
        compose.runOnIdle{OfflineState.markOffline(null);session.value=session.value.copy(me=session.value.me.copy(id="new-account"))}
        compose.awaitText("Not available on this device")
        compose.onNodeWithContentDescription("Document page 1").assertDoesNotExist()
        assertEquals(1,api.requests.count{it=="GET $content"})
        assertStrictReadOnly(contentRequests = 1, metadataRequests = 2)
    }
}
