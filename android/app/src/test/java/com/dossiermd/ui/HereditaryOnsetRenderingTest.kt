package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import com.dossiermd.data.FamilyHistoryEntry
import com.dossiermd.data.HereditaryRiskItem
import com.dossiermd.data.HereditaryRiskOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.RecordOut
import com.dossiermd.data.TreeResponse
import com.google.gson.Gson
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** The PRODUCTION rows — report, person risk and both family-history adapters — render the
 *  same three wire values, so one dropped field reduces an expected count. Twin: iOS
 *  `FamilyHistoryOnsetRenderingTests.swift`. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class HereditaryOnsetRenderingTest {
    @get:Rule val compose = createComposeRule()

    private fun render(vectors: List<Triple<String?, String?, String>>) {
        val gson = Gson()
        val member = gson.fromJson("""{"id":"mem-local","display_name":"Tom"}""", MemberDto::class.java)
        val tree = gson.fromJson(
            """{"root_member_id":"mem-self","nodes":[{"id":"mem-local","display_name":"Tom","degree":1}],"edges":[]}""",
            TreeResponse::class.java,
        )
        // A null age/precision means the key is OMITTED from the wire (an old payload).
        fun onset(age: String?, precision: String?) = listOfNotNull(
            age?.let { "\"onset_age_years\":$it" }, precision?.let { "\"onset_age_precision\":\"$it\"" },
        ).joinToString("") { ",$it" }
        compose.renderScreen {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                vectors.forEachIndexed { i, (age, precision, _) ->
                    val wire = """{"title":"Synthetic condition","relative_id":"mem-local"${onset(age, precision)}}"""
                    ReportHereditaryRow(gson.fromJson(wire, HereditaryRiskItem::class.java))
                    HereditaryRiskRow(gson.fromJson(wire, HereditaryRiskOut::class.java))
                    val record = gson.fromJson(
                        """{"id":"local-$i","member_id":"mem-local","record_type":"condition","title":"Local $i","is_hereditary":true${onset(age, precision)}}""",
                        RecordOut::class.java,
                    )
                    val shared = gson.fromJson(
                        """{"shared_id":"share-$i","owner_family_id":"other","source_member_id":"mem-shared","source_member_name":"Other relative","record_type":"condition","title":"Shared $i","degree":1${onset(age, precision)}}""",
                        FamilyHistoryEntry::class.java,
                    )
                    HereditaryDetailBody(hereditaryRows("family", listOf(shared), listOf(record), listOf(member), tree))
                }
            }
        }
    }

    @Test fun actualRowsRenderEveryOnsetPrecision() {
        val vectors = listOf(
            Triple("42", "years", "Onset at age 42"),
            Triple("42", "approximate", "Onset around age 42"),
            Triple("null", "unknown", "Onset age unknown"),
        )
        render(vectors)
        vectors.forEach { (_, _, expected) ->
            compose.onAllNodesWithText(expected, substring = true, useUnmergedTree = true).assertCountEquals(4)
        }
    }

    @Test fun omittedOnsetFieldsReadUnknownOnEveryRow() {
        render(listOf(Triple(null, null, "Onset age unknown")))
        compose.onAllNodesWithText("Onset age unknown", substring = true, useUnmergedTree = true).assertCountEquals(4)
    }
}
