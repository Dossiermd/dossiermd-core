package com.dossiermd.ui

import android.content.ActivityNotFoundException
import android.content.ContextWrapper
import android.content.Intent
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.DocumentOut
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36],application=android.app.Application::class)
class DocumentHealthLaunchFailureTest {
    @get:Rule val compose=createComposeRule()
    private lateinit var api:FakeApi
    @Before fun setup(){api=FakeApi()}
    @After fun teardown(){api.stop()}
    @Test fun dicomExternalFailureKeepsViewerAndRetries(){ externalFailure("scan.dcm","application/dicom","  Download slice") }
    @Test fun cdaExternalFailureKeepsViewerAndRetries(){ externalFailure("record.cdax","application/x-cdax","Save or share original") }
    private fun externalFailure(name:String,type:String,retryLabel:String){
        val doc=DocumentOut("d1","mem-1",filename=name,content_type=type,document_type="imaging", scan_status = "clean")
        api.onBytes("families/$FAMILY_ID/documents/d1/content","unsupported file".toByteArray())
        var attempts=0
        var fails=true
        val repo=api.repository()
        compose.renderScreen { DocumentRow(repo,FAMILY_ID,doc,openExternally={
            attempts++
            if(fails) throw java.io.IOException("Viewer unavailable")
        }) }
        compose.onNodeWithText(name).performClick()
        compose.awaitText(UNSUPPORTED_PREVIEW_COPY)
        Assert.assertEquals(0, attempts)
        compose.onNodeWithText(retryLabel).performClick()
        compose.awaitText("Viewer unavailable")
        compose.onNodeWithText(retryLabel).assertExists()
        Assert.assertEquals(1,attempts)
        compose.captureDialog(if(type=="application/dicom") "dicom-external-open-error" else "cda-external-open-error")
        fails=false
        compose.onNodeWithText(retryLabel).performClick()
        compose.waitUntil(20_000){compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty()}
        Assert.assertEquals(2,attempts)
    }
    @Test fun cdaFetchFailureDoesNotPretendUnsupportedAndCanRetry(){
        val doc=DocumentOut("d1","mem-1",filename="record.xml",content_type="application/xml",document_type="other", scan_status = "clean")
        val path="families/$FAMILY_ID/documents/d1/content"
        api.on(path,"{}",503)
        var fallback=0
        val repo=api.repository()
        compose.renderScreen { CdaViewer(repo,FAMILY_ID,doc,{},{fallback++}) }
        compose.awaitText("Couldn't load this document.")
        Assert.assertEquals(0,fallback)
        api.onBytes(path,"unsupported file".toByteArray())
        compose.onNodeWithText("Retry").performClick()
        compose.awaitText(UNSUPPORTED_PREVIEW_COPY)
        Assert.assertEquals(0,fallback)
        compose.onNodeWithText("Save or share original").performClick()
        Assert.assertEquals(1,fallback)
    }
    @Test fun missingHealthSettingsActivityShowsErrorAndRetryClearsIt(){
        var fails=true
        var attempts=0
        val context=object:ContextWrapper(RuntimeEnvironment.getApplication()){
            override fun startActivity(intent:Intent){attempts++;if(fails)throw ActivityNotFoundException("Disabled app")}
        }
        val vm=testViewModel(api.repository())
        compose.renderScreen {
            CompositionLocalProvider(LocalContext provides context){HealthConnectSourcesCard(vm)}
        }
        compose.onNodeWithText("Manage in Health Connect").performClick()
        compose.awaitText("Couldn't open the health app or its settings.")
        fails=false
        compose.onNodeWithText("Manage in Health Connect").performClick()
        compose.onNodeWithText("Couldn't open the health app or its settings.",substring=true).assertDoesNotExist()
        Assert.assertEquals(2,attempts)
    }

    @Test fun careContactMissingAppSurfacesFailureAndRetries() {
        val base="families/$FAMILY_ID"
        api.on("$base/members","[]").on("$base/records","[]")
            .on("$base/care-providers", """[{"id":"p1","name":"Dr Arora","specialty":"General practice","phone":"020 1234 5678","email":"clinic@example.com","record_ids":[]}]""")
        var fails=true
        val actions=mutableListOf<String?>()
        val context=object:ContextWrapper(RuntimeEnvironment.getApplication()) {
            override fun startActivity(intent:Intent) {
                actions.add(intent.action)
                if(fails) throw ActivityNotFoundException("No contact app")
            }
        }
        val repo=api.repository()
        compose.renderScreen { CompositionLocalProvider(LocalContext provides context) { CareTeamScreen(repo,testSession()) } }
        compose.awaitText("Dr Arora")
        compose.onNodeWithText("Dr Arora").performClick()
        compose.onNode(SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.Text, listOf(androidx.compose.ui.text.AnnotatedString("020 1234 5678"))) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Couldn't open the phone or email app.")
        fails=false
        compose.onNode(SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.Text, listOf(androidx.compose.ui.text.AnnotatedString("020 1234 5678"))) and hasClickAction()).performScrollTo().performClick()
        compose.onNodeWithText("Couldn't open the phone or email app.",substring=true).assertDoesNotExist()
        compose.onNodeWithText("clinic@example.com").performScrollTo().performClick()
        Assert.assertEquals(listOf(Intent.ACTION_DIAL,Intent.ACTION_DIAL,Intent.ACTION_SENDTO),actions)
    }
    @Test fun originalFileOpenFailureLeavesReviewIntactAndCanRetry() {
        val path="families/$FAMILY_ID/documents"
        val doc="""{"id":"d1","member_id":"mem-1","filename":"Summary.pdf","content_type":"application/pdf","scan_status":"clean","document_type":"letter","exclude_from_processing":false,"linked_record_ids":[]}"""
        api.on(path,"[$doc]").on("$path/d1",doc)
            .on("$path/d1/extract", """{"member_id":"mem-1","candidates":[]}""")
            .on("$path/d1/content","{}",503)
        var backs=0
        val repo=api.repository()
        compose.renderScreen { ParseDocumentScreen(repo,testSession(),"d1",{backs++}) }
        // "View original document" now lives in the header's overflow menu.
        compose.waitUntil(20_000){compose.onAllNodesWithContentDescription("Document actions").fetchSemanticsNodes().isNotEmpty()}
        fun openMenuAndViewOriginal() {
            compose.onNodeWithContentDescription("Document actions").performClick()
            compose.onNodeWithText("View original document").performClick()
        }
        openMenuAndViewOriginal()
        compose.awaitText("Preview unavailable. Try again, or try opening the original document below.")
        compose.onNodeWithText("What we read off it").assertExists()
        Assert.assertEquals(0,backs)
        compose.onNodeWithText("Retry preview").performClick()
        compose.waitUntil(20_000){api.requests.count{it=="GET $path/d1/content"}==2}
        compose.awaitText("Preview unavailable. Try again, or try opening the original document below.")
        Assert.assertEquals(1,api.requests.count{it=="POST $path/d1/extract"})
        Assert.assertEquals(0,backs)
    }
}
