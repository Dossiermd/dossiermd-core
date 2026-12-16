package com.dossiermd.wear

import java.io.File
import javax.xml.parsers.DocumentBuilderFactory
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Element

/**
 * Nothing in the watch's private storage may leave it through the OS: the same rule as the
 * phone's `BackupExclusionTest`. REGRESSION: the watch set `allowBackup="false"` only, which on
 * API 31+ does not stop a device-to-device transfer of the synced medication and reading caches.
 * A SOURCE read of the shipped resources.
 */
class WearBackupExclusionTest {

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

    /** Walk up to the `:wear` module directory. */
    private fun moduleFile(relative: String): File {
        var dir = File(".").absoluteFile
        repeat(8) {
            if (File(dir, "src/main/AndroidManifest.xml").isFile) return File(dir, relative)
            dir = dir.parentFile ?: return@repeat
        }
        error("could not find the :wear module dir from ${File(".").absolutePath}")
    }
}
