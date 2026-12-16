package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk=[36],application=android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ConditionRecordSheetParityTest {
    @get:Rule val compose=createComposeRule()
    private lateinit var api:FakeApi
    private val base="families/$FAMILY_ID"
    private val path="$base/records/condition-1"
    private val record=RecordOut("condition-1","mem-1","condition",title="Essential hypertension",occurred_on="2020-01-01",ended_on="2025-06-01",code_system="icd10",code="I10",code_display="Essential hypertension")
    private var closed=false
    @Before fun setup(){api=FakeApi().on("$base/condition-catalog","""{"concepts":[{"label":"Essential hypertension","icd10":"I10","category":"Condition"}]}""")}
    @After fun cleanup(){api.stop()}
    private fun render(large:Boolean=false){
        val repo=api.repository()
        compose.renderScreen(widthDp=412,heightDp=892,theme=if(large)ThemeMode.DARK else ThemeMode.LIGHT,fontScale=if(large)2f else 1f){
            val write=rememberFormWrite(record.id)
            AddRecordDialog("mem-1",repo,FAMILY_ID,{closed=true},onSave={body->
                write.run("Save failed; retry.",write={repo.api.updateRecord(FAMILY_ID,record.id,body.toUpdateBody())},onSuccess={closed=true})
            },existing=record,preferredTaxonomy="icd10",busy=write.busy,error=write.error,onDelete={
                write.run("Delete failed; retry.",write={repo.api.deleteRecord(FAMILY_ID,record.id)},onSuccess={closed=true})
            },
                session = testSession(),
            )
        }
        compose.awaitText("Coded as ICD10 I10")
    }
    @Test fun conditionSheetKeepsResolvedDateAndCodingAcrossRejectedSave()=save(false)
    @Test fun conditionSheetDoubleTextKeepsBothFooterActionsPinned()=save(true)
    private fun save(large:Boolean){
        api.onMethod(path,"PATCH","{}",statusCode=503)
        render(large)
        val surface=compose.onNodeWithTag("editor-surface").getUnclippedBoundsInRoot()
        val root=compose.onNode(isDialog()).getUnclippedBoundsInRoot()
        if(!large) assertTrue(surface.top>(root.bottom-root.top)*.25f)
        compose.onNode(hasText("Condition") and hasSetTextAction()).assertExists()
        compose.onNodeWithText("Diagnosed").assertExists()
        compose.onNodeWithText("Resolved (optional)").assertExists()
        compose.onNode(hasText("Delete") and hasAnyAncestor(hasTestTag("editor-footer"))).assertIsDisplayed()
        compose.captureDialog(if(large)"condition-record-sheet-dark-large" else "condition-record-sheet-light")
        val footer=compose.onNodeWithTag("editor-footer").getUnclippedBoundsInRoot()
        compose.onNodeWithText("Notes (optional)").performScrollTo().performTextInput("Retained clinical context")
        assertEquals(footer,compose.onNodeWithTag("editor-footer").getUnclippedBoundsInRoot())
        compose.onNodeWithText("Save").performClick()
        compose.awaitText("Save failed; retry.")
        assertFalse(closed)
        compose.onNodeWithText("Notes (optional)").assertTextContains("Retained clinical context")
        api.onMethod(path,"PATCH",Gson().toJson(record),statusCode=200)
        compose.onNodeWithText("Save").performClick()
        compose.waitUntil{closed}
        val bodies=api.requestBodies.filter{it.first=="PATCH"&&it.second==path}.map{it.third}
        assertEquals(2,bodies.size);assertEquals(bodies.first(),bodies.last())
        val body=com.google.gson.JsonParser.parseString(bodies.last()).asJsonObject
        assertEquals("2020-01-01",body["occurred_on"].asString)
        assertEquals("2025-06-01",body["ended_on"].asString)
        // The unchanged coded term is preserved by omitting the triad; the date names its precision.
        assertFalse(body.has("code"))
        assertEquals("day",body["date_precision"].asString)
    }
    @Test fun pinnedDeleteRequiresConfirmationAndRetriesOnlySameRecord(){
        api.onMethod(path,"DELETE","{}",statusCode=503,bodyDelayMs=1000)
        render()
        compose.onNodeWithText("Delete").performClick()
        assertTrue(api.requests.none{it.startsWith("DELETE ")})
        compose.onNodeWithText("Tap again to delete").performClick()
        compose.onNodeWithText("Tap again to delete").assertIsNotEnabled()
        compose.onNodeWithText("Save").assertIsNotEnabled()
        compose.awaitText("Delete failed; retry.")
        assertFalse(closed)
        compose.onNodeWithText("Tap again to delete").assertIsDisplayed().assertIsEnabled()
        compose.captureDialog("condition-record-sheet-delete-retry")
        api.onMethod(path,"DELETE","",statusCode=204,bodyDelayMs=0)
        compose.onNodeWithText("Tap again to delete").performClick()
        compose.waitUntil{closed}
        assertEquals(listOf("DELETE $path","DELETE $path"),api.requests.filter{it.startsWith("DELETE ")})
    }
    // The full editor names every date key on every type, so a blank end is an explicit null.
    @Test fun clearingConditionResolutionSendsNullOnEveryType(){
        fun body(type:String):com.google.gson.JsonObject {
            val buffer=okio.Buffer()
            RecordCreate("mem-1",type,"Record").toUpdateBody().writeTo(buffer)
            return com.google.gson.JsonParser.parseString(buffer.readUtf8()).asJsonObject
        }
        assertTrue(body("condition")["ended_on"].isJsonNull)
        assertTrue(body("medication")["ended_on"].isJsonNull)
        assertTrue(body("allergy")["ended_on"].isJsonNull)
    }

}
