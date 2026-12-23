package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.AppGson
import com.dossiermd.data.Me
import com.google.gson.JsonParser
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

// TWIN: web/src/lib/familyDeparture.test.ts ↔ ios/DossierMDTests/FamilyDepartureCopyTests.swift,
// all on tests/fixtures/family_departure_v1.json.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class FamilyDepartureCopyTest {
    @get:Rule val compose = createComposeRule()

    @Test fun theCopyMatchesTheSharedFixture() {
        val copy = listOf("../tests/fixtures", "../../tests/fixtures").map { File(it, "family_departure_v1.json") }
            .first { it.exists() }.readText().let { JsonParser.parseString(it).asJsonObject }
        val shown = mapOf(
            "no_owner_warning" to noOwnerWarning("{family}"),
            "no_owner_left" to ErasureCopy.NO_OWNER_LEFT,
            "moved_out_title" to MOVED_OUT_TITLE,
            "moved_out_body" to MOVED_OUT_BODY,
            "move_out_unconfirmed_title" to MOVE_OUT_UNCONFIRMED_TITLE,
            "move_out_unconfirmed" to MOVE_OUT_UNCONFIRMED,
            "recovery_prompt_title" to RECOVERY_PROMPT_TITLE,
            "recovery_prompt_body" to RECOVERY_PROMPT_BODY,
            "recovery_prompt_action" to RECOVERY_PROMPT_ACTION,
        )
        assertEquals(copy.keySet(), shown.keys)
        for ((key, text) in shown) assertEquals(key, copy[key].asString, text)
    }

    @Test fun theOwnerOfAFamilyNobodyHoldsAPhraseForIsAskedToMakeOne() {
        val session = testSession()
        var opened = 0
        compose.renderScreen {
            RecoveryPhrasePromptCard(session.copy(me = session.me.copy(recovery_phrase_needed = listOf(FAMILY_ID)))) { opened++ }
        }
        compose.onNodeWithText(RECOVERY_PROMPT_BODY).assertExists()
        compose.onNodeWithText(RECOVERY_PROMPT_ACTION).performClick()
        assertEquals(1, opened)
    }

    @Test fun anotherFamilyOrAnOldSnapshotAsksForNothing() {
        val session = testSession()
        val old = AppGson.fromJson("""{"id":"u","email":"a@b.test","display_name":"A","units":[]}""", Me::class.java)
        assertNull(old.recovery_phrase_needed)
        compose.renderScreen {
            RecoveryPhrasePromptCard(session.copy(me = session.me.copy(recovery_phrase_needed = listOf("fam-2")))) {}
            RecoveryPhrasePromptCard(session) {}
        }
        compose.onNodeWithText(RECOVERY_PROMPT_TITLE).assertDoesNotExist()
    }
}
