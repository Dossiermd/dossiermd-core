package com.dossiermd.wear

import java.io.File
import javax.xml.parsers.DocumentBuilderFactory
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36])
class GeneratedLicencesTest {
    @Test fun `wear excludes only the phone font definitions and the CameraX override`() {
        val config = File("build.gradle.kts").readText()
            .substringAfter("val wearLicenceConfig =").substringBefore("into(layout.buildDirectory")
        val exclusions = Regex("exclude\\(([^)]*)\\)").find(config)!!.groupValues[1]
        val paths = Regex("\"([^\"]+)\"").findAll(exclusions).map { it.groupValues[1] }.toSet()
        assertEquals(setOf("libraries/hanken-grotesk.json", "libraries/newsreader.json",
            "libraries/camera-core.json", "licenses/hanken-grotesk-ofl.json", "licenses/newsreader-ofl.json"), paths)
        val fonts = setOf("hanken-grotesk.json", "newsreader.json", "camera-core.json")
        val shared = File("../licences/config/libraries").listFiles().orEmpty().map { it.name }.toSet() - fonts
        val copied = File("build/generated/licence-config/libraries").listFiles().orEmpty().map { it.name }.toSet()
        assertEquals("Every additional custom library notice must reach Wear", shared, copied)
    }

    @Test fun `resource shrinking keeps the generated licence inventory`() {
        val xml = DocumentBuilderFactory.newInstance().apply { isNamespaceAware = true }
            .newDocumentBuilder().parse(File("src/main/res/raw/keep.xml"))
        assertEquals("@raw/aboutlibraries,@raw/dossiermd_notice", xml.documentElement.getAttributeNS(
            "http://schemas.android.com/tools", "keep"))
    }

    @Test fun `the separate watch APK ships its own readable licence inventory`() {
        val context = RuntimeEnvironment.getApplication()
        val id = context.resources.getIdentifier("aboutlibraries", "raw", context.packageName)
        assertTrue(id != 0)
        val json = JSONObject(context.resources.openRawResource(id).bufferedReader().use { it.readText() })
        val libraries = json.getJSONArray("libraries")
        val ids = (0 until libraries.length()).map { libraries.getJSONObject(it).getString("uniqueId") }
        assertTrue(ids.contains("androidx.wear.tiles:tiles"))
        assertFalse(ids.contains("com.squareup.retrofit2:retrofit"))
        assertFalse(ids.any { it.startsWith("dossiermd:font-") })
        val supplemented = (0 until libraries.length()).map { libraries.getJSONObject(it) }
            .filter { library -> (0 until library.getJSONArray("licenses").length()).any {
                library.getJSONArray("licenses").getString(it) in listOf("MIT", "BSD-3-Clause")
            } }.map { "${it.getString("uniqueId")}:${it.getString("artifactVersion")}" }.toSet()
        assertEquals(setOf("org.checkerframework:checker-qual:3.42.0",
            "androidx.wear.protolayout:protolayout-external-protobuf:1.4.2"), supplemented)
        val licenses = json.getJSONObject("licenses")
        assertTrue(licenses.getJSONObject("Apache-2.0").getString("content").contains("Apache License"))
        for (key in licenses.keys()) {
            val licence = licenses.getJSONObject(key)
            if (key != "ASDKL") {
                assertTrue("Missing text for $key", licence.optString("content").isNotBlank())
            }
        }
        val launchers = context.packageManager.queryIntentActivities(
            android.content.Intent(android.content.Intent.ACTION_MAIN)
                .addCategory(android.content.Intent.CATEGORY_LAUNCHER).setPackage(context.packageName), 0)
        assertTrue("The watch has no launcher screen", launchers.isEmpty())
    }
}
