package com.dossiermd.operator

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Test

/** The app and the web console name the same things alike. */
class ConsoleLabelsTest {
    private fun source(path: String) = File("../../$path").readText()

    private fun web(path: String, name: String): Map<String, String> {
        val block = source(path).substringAfter("const $name").substringAfter("= {").substringBefore("\n};")
        return Regex("""(?:"([^"]+)"|(\w+)):\s*"([^"]+)"""").findAll(block)
            .associate { it.groupValues[1] + it.groupValues[2] to it.groupValues[3] }
    }

    @Test fun theLabelsReadAsInTheWebConsole() {
        val labels = "admin/src/lib/secopsLabels.ts"
        listOf(
            Triple(labels, "SEVERITY_LABEL", SEVERITY_LABEL),
            Triple(labels, "STATE_LABEL", STATE_LABEL),
            Triple(labels, "SENSOR_LABEL", SENSOR_LABEL),
            Triple(labels, "SENSOR_NAME", SENSOR_NAME),
            Triple(labels, "POSTURE_LABEL", POSTURE_LABEL),
            Triple(labels, "DISPOSITION_LABEL", DISPOSITION_LABEL),
            Triple(labels, "ACTION_LABEL", ACTION_LABEL),
            Triple(labels, "CHECK_LABEL", CHECK_LABEL),
            Triple(labels, "DURATION_LABEL", DURATION_LABEL),
            Triple("admin/src/pages/security/AlertsTab.tsx", "CATEGORY_LABEL", CATEGORY_LABEL),
            Triple("admin/src/pages/security/AlertDrawer.tsx", "NOTIFY_COPY", NOTIFY_COPY),
            Triple("admin/src/pages/security/TransitionDialog.tsx", "BREACH_LABEL", BREACH_LABEL),
            Triple("admin/src/pages/security/EntityPanel.tsx", "CREDENTIAL_LABEL", CREDENTIAL_LABEL),
            Triple("admin/src/pages/security/BlockDialog.tsx", "LEVEL_LABEL", LEVEL_LABEL),
            Triple("admin/src/pages/security/MuteDialog.tsx", "MUTE_REASON_LABEL", MUTE_REASON_LABEL),
            Triple("admin/src/pages/security/DetectionTab.tsx", "MUTE_SCOPE_LABEL", MUTE_SCOPE_LABEL),
            Triple("admin/src/pages/security/DetectionTab.tsx", "FEED_LABEL", FEED_LABEL),
            Triple("admin/src/pages/security/ResponseTab.tsx", "HISTORY_LABEL", HISTORY_LABEL),
            Triple("admin/src/pages/security/ActivityTab.tsx", "ROUTE_LABEL", ROUTE_LABEL),
            Triple("admin/src/pages/security/ActivityTab.tsx", "PROBE_LABEL", PROBE_LABEL),
            Triple("admin/src/pages/security/SecureAccountDialog.tsx", "NOTICE_COPY", NOTICE_COPY),
            Triple("admin/src/components/OwnerlessFamilies.tsx", "BLOCKERS", BLOCKERS),
            Triple("admin/src/lib/integrations.ts", "CATEGORY_LABEL", INTEGRATION_CATEGORY),
            Triple("admin/src/pages/EmailInPage.tsx", "STATUS", INBOUND_STATUS),
            Triple("admin/src/pages/EmailInPage.tsx", "VIA", INBOUND_VIA),
            Triple("admin/src/pages/EmailInPage.tsx", "EMAIL_DROPS", EMAIL_DROPS),
            Triple("admin/src/pages/EmailInPage.tsx", "ATTACHMENT_DROPS", ATTACHMENT_DROPS),
            Triple("admin/src/pages/DataSourcesPage.tsx", "FOOD_LABELS", FOOD_LABELS),
            Triple("admin/src/pages/DataSourcesPage.tsx", "CODE_LABELS", CODE_LABELS),
            Triple("admin/src/pages/DataSourcesPage.tsx", "SUPPLEMENT_LABELS", SUPPLEMENT_LABELS),
        ).forEach { (path, name, app) -> assertEquals(name, web(path, name), app) }
    }

    @Test fun theRefusalsReadAsInTheWebConsoleExceptForThePasskey() {
        val reworded = setOf("operator_step_up_required", "target_mismatch")
        assertEquals(web("admin/src/lib/secopsLabels.ts", "REFUSAL_COPY") - reworded, REFUSAL_COPY - reworded)
        assertEquals(emptyList<String>(), REFUSAL_COPY.values.filter { "passkey" in it })
    }

    @Test fun theChoicesAreTheWebConsoles() {
        val pairs = Regex("""value: "([^"]*)", label: "([^"]+)"""")
        fun options(path: String, name: String) = pairs
            .findAll(source(path).substringAfter("const $name").substringBefore("];"))
            .map { it.groupValues[1] to it.groupValues[2] }.toList()
        assertEquals(options("admin/src/pages/AuditPage.tsx", "ACTION_FILTERS"), ACTION_FILTERS)
        assertEquals(options("admin/src/pages/security/EntityLookupDialog.tsx", "REASONS"), LOOKUP_REASONS.toList())
        val kinds = source("admin/src/pages/security/ActivityTab.tsx").substringAfter("const KINDS = [").substringBefore("];")
        assertEquals(Regex(""""([^"]+)"""").findAll(kinds).map { it.groupValues[1] }.toList(), EVENT_KINDS)
    }

    @Test fun theLongSentencesAreTheWebConsoles() {
        val secure = source("admin/src/pages/security/SecureAccountDialog.tsx").replace("\" +\n  \"", "")
        listOf(PLANTED_NONE, PLANTED_FAILED, REISSUED_PHRASE_NOTE, CHANGES_STAY, CHANGES_INTRO, CHANGES_UNKNOWN).forEach { assertEquals(true, "\"$it\"" in secure) }
        assertEquals(true, FLOORS_NOTE in source("admin/src/pages/AuditPage.tsx"))
        val account = source("admin/src/pages/AccountPage.tsx")
        listOf(PASSWORD_CHANGED, PASSWORD_UNCONFIRMED).forEach { assertEquals(true, it in account) }
    }

    @Test fun aResetPasskeySaysTheSame() = assertEquals(true, RESET_DONE in source("admin/src/pages/AdminsPage.tsx"))

    @Test fun windowsReadAsInTheWebConsole() = assertEquals(
        listOf("30 s", "1 min", "1.5 min", "1 h", "24 h"),
        listOf(30, 60, 90, 3600, 86_400).map(::windowLabel),
    )
}
