package com.dossiermd.data

import com.google.gson.Gson
import org.junit.Assert.*
import org.junit.Test

// Twin: ios/DossierMDTests/PlanSummaryModelsTests.swift.
class PlanSummaryModelsTest {
    @Test fun oldUsageDoesNotInventAPlan() {
        val usage = Gson().fromJson(
            """{"members_used":1,"storage_used_bytes":0,"preferred_taxonomy":"none"}""",
            UsageOut::class.java,
        )
        assertNull(usage.plan_summary)
        assertNull(usage.member_seats)
        assertNull(usage.user_seats)
        assertNull(usage.storage_quota_bytes)
        assertEquals(0L, usage.storage_used_bytes)
    }

    @Test fun modernSummaryPreservesLabelsOrderAndRealLimits() {
        for (mode in listOf("early_access", "self_hosted", "billing")) {
            val usage = Gson().fromJson(
                """{
                    "members_used":3,"member_seats":0,"users_used":2,"user_seats":1,
                    "storage_used_bytes":4294967296,"storage_quota_bytes":1024,
                    "preferred_taxonomy":"none","billing_enabled":${mode == "billing"},
                    "plan_summary":{
                        "mode":"$mode","display_name":"Server plan label",
                        "included_features":[
                            {"key":"measurements","label":"Measurements"},
                            {"key":"labs","label":"Lab results"}
                        ],
                        "excluded_features":[
                            {"key":"caregiver","label":"Caregiver overview — Not included in this plan"}
                        ],
                        "upgrade_available":false,"manage_available":true
                    }
                }""",
                UsageOut::class.java,
            )
            val summary = requireNotNull(usage.plan_summary)
            assertEquals(mode, summary.mode)
            assertEquals("Server plan label", summary.display_name)
            assertEquals(listOf("measurements", "labs"), summary.included_features.map { it.key })
            assertEquals(listOf("Measurements", "Lab results"), summary.included_features.map { it.label })
            assertEquals("Caregiver overview — Not included in this plan", summary.excluded_features.single().label)
            assertFalse(summary.upgrade_available)
            assertTrue(summary.manage_available)
            assertEquals(3, usage.members_used)
            assertEquals(0, usage.member_seats)
            assertEquals(2, usage.users_used)
            assertEquals(1, usage.user_seats)
            assertEquals(4294967296L, usage.storage_used_bytes)
            assertEquals(1024L, usage.storage_quota_bytes)
        }
    }

    @Test fun unknownOrMissingModeDoesNotInventRecognizedPresentation() {
        for (modeField in listOf(""""mode":"future_mode",""", """"mode":null,""", "")) {
            val usage = Gson().fromJson(
                """{"members_used":1,"member_seats":null,"storage_used_bytes":0,
                    "storage_quota_bytes":null,"plan_summary":{$modeField
                    "display_name":"Future plan","included_features":[],"excluded_features":[]}}""",
                UsageOut::class.java,
            )
            val summary = requireNotNull(usage.plan_summary)
            assertEquals(if (modeField.contains("future_mode")) "future_mode" else null, summary.mode)
            assertFalse(summary.upgrade_available)
            assertFalse(summary.manage_available)
            assertNull(usage.member_seats)
            assertNull(usage.storage_quota_bytes)
        }
        val usage = Gson().fromJson("""{"plan_summary":null}""", UsageOut::class.java)
        assertNull(usage.plan_summary)
    }
}
