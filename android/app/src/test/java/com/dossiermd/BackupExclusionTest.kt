package com.dossiermd

import java.io.File
import javax.xml.parsers.DocumentBuilderFactory
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Element

/**
 * Nothing in private storage may leave the device through the OS (`sec-auth-storage-07` /
 * `sec-transport-ipc-05`).
 *
 * REGRESSION: `data_extraction_rules.xml` excluded only `offline_vault`, so on API 31+ a
 * device-to-device transfer — which `allowBackup="false"` does NOT stop — copied the
 * `mm_session` DataStore (plaintext refresh token, widget health snapshot, CGM credentials) to
 * the new phone. Both rule files must now exclude every domain wholesale (path "."), for both
 * cloud backup and device transfer, so a newly added file can never become transferable.
 *
 * A SOURCE read, like `PrivacyPostureTest`'s network-security-config check: the claim is about
 * the shipped resource as written.
 */
class BackupExclusionTest {

    private val domains = setOf(
        "root", "file", "database", "sharedpref", "external",
        "device_root", "device_file", "device_database", "device_sharedpref",
    )

    @Test
    fun extractionRulesExcludeEveryDomainForCloudBackupAndDeviceTransfer() {
        val doc = parse("src/main/res/xml/data_extraction_rules.xml")
        for (section in listOf("cloud-backup", "device-transfer")) {
            val nodes = doc.getElementsByTagName(section)
            assertEquals("exactly one <$section>", 1, nodes.length)
            assertExcludesEverything(nodes.item(0) as Element, section)
        }
    }

    @Test
    fun legacyFullBackupRulesExcludeEveryDomain() {
        val doc = parse("src/main/res/xml/backup_rules.xml")
        assertExcludesEverything(doc.documentElement, "full-backup-content")
    }

    @Test
    fun manifestStillPointsAtBothRuleFilesAndDisablesBackup() {
        // PREMISE: the rules only bind if the manifest names them.
        val manifest = moduleFile("src/main/AndroidManifest.xml").readText()
        assertTrue(manifest.contains("android:allowBackup=\"false\""))
        assertTrue(manifest.contains("android:dataExtractionRules=\"@xml/data_extraction_rules\""))
        assertTrue(manifest.contains("android:fullBackupContent=\"@xml/backup_rules\""))
    }

    private fun assertExcludesEverything(parent: Element, label: String) {
        assertEquals("<$label> must not <include> anything", 0, parent.getElementsByTagName("include").length)
        val excludes = parent.getElementsByTagName("exclude")
        val wholeDomains = (0 until excludes.length)
            .map { excludes.item(it) as Element }
            .filter { it.getAttribute("path") == "." }
            .map { it.getAttribute("domain") }
            .toSet()
        assertEquals("<$label> must exclude every domain wholesale", domains, wholeDomains)
    }

    private fun parse(relative: String) =
        DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(moduleFile(relative))

    /** Walk up to the `:app` module directory (same helper as `PrivacyPostureTest`). */
    private fun moduleFile(relative: String): File {
        var dir = File(".").absoluteFile
        repeat(8) {
            if (File(dir, "src/main/AndroidManifest.xml").isFile) return File(dir, relative)
            dir = dir.parentFile ?: return@repeat
        }
        error("could not find the :app module dir from ${File(".").absolutePath}")
    }
}
