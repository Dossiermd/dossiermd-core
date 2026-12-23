package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.DocumentOut
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.GraphicsMode
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36],application=android.app.Application::class)
class DocumentFilenameLayoutTest {
    @get:Rule val compose=createComposeRule()
    private lateinit var api:FakeApi
    private val name="2026-05-28-follow-up-consultation-with-specialist-on-tuesday-26-may-2026-7082db2f-3fe8-4946-8300-736da6ef3511.pdf"
    @Before fun setup(){api=FakeApi()}
    @After fun teardown(){api.stop()}
    private fun layout():TextLayoutResult {
        val results=mutableListOf<TextLayoutResult>()
        compose.onNodeWithText(name, useUnmergedTree = true).fetchSemanticsNode().config[SemanticsActions.GetTextLayoutResult].action!!(results)
        return results.single()
    }
    @Test fun normalFilenameUsesTwoLinesAndKeepsFullAccessibleLabel(){
        var opened=false
        val repo=api.repository()
        compose.renderScreen { DocumentRow(repo,FAMILY_ID,DocumentOut("d1","mem-1",filename=name,content_type="application/pdf",document_type="letter", scan_status = "clean"),onOpenDetails={opened=true}) }
        Assert.assertEquals(2,layout().lineCount)
        Assert.assertTrue(layout().isLineEllipsized(1))
        compose.onNodeWithText(name).performClick();Assert.assertTrue(opened)
    }
    @Test fun enlargedFilenameWrapsWithoutEllipsis(){
        val repo=api.repository()
        compose.renderScreen(fontScale=2f) { DocumentRow(repo,FAMILY_ID,DocumentOut("d1","mem-1",filename=name,content_type="application/pdf",document_type="letter", scan_status = "clean")) }
        val result=layout()
        Assert.assertTrue(result.lineCount>2)
        Assert.assertFalse((0 until result.lineCount).any(result::isLineEllipsized))
    }
    @Test fun extractionPickerUsesSameFilenameRule(){
        val path="families/$FAMILY_ID/documents"
        api.on(path,"""[{"id":"d1","member_id":"mem-1","filename":"$name","document_type":"letter","content_type":"application/pdf","exclude_from_processing":false}]""")
        val repo=api.repository()
        compose.renderScreen { ParseDocumentScreen(repo,testSession()) }
        compose.awaitText(name)
        Assert.assertEquals(2,layout().lineCount)
    }
}
