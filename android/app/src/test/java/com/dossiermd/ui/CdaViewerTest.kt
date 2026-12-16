package com.dossiermd.ui

import java.io.File
import javax.xml.parsers.DocumentBuilder
import javax.xml.parsers.DocumentBuilderFactory
import javax.xml.parsers.ParserConfigurationException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Test

class CdaViewerTest {
    private val plainCda = """
        <?xml version="1.0" encoding="UTF-8"?>
        <ClinicalDocument xmlns="urn:hl7-org:v3"><title>Discharge summary</title>
        <component><structuredBody><component><section><title>Medications</title>
        <text>Aspirin 75 mg</text></section></component></structuredBody></component></ClinicalDocument>
    """.trimIndent().toByteArray()

    /** Android's built-in factory: the namespace and validation features only, every other one
     *  throws; parsing itself is the JVM's, with NO hardening applied, so the refusal in
     *  [cdaToText] is the only thing standing between an entity and the file system. */
    private class AndroidLikeFactory : DocumentBuilderFactory() {
        override fun setFeature(name: String, value: Boolean) {
            if (name != "http://xml.org/sax/features/namespaces" && name != "http://xml.org/sax/features/validation")
                throw ParserConfigurationException(name)
        }
        override fun getFeature(name: String): Boolean = throw ParserConfigurationException(name)
        override fun setAttribute(name: String, value: Any?) { throw IllegalArgumentException(name) }
        override fun getAttribute(name: String): Any { throw IllegalArgumentException(name) }
        override fun newDocumentBuilder(): DocumentBuilder = DocumentBuilderFactory.newInstance().also {
            it.isNamespaceAware = isNamespaceAware
            it.isExpandEntityReferences = true
        }.newDocumentBuilder()
    }

    @Test fun anAndroidStyleFactoryThatRefusesHardeningFeaturesStillParsesAPlainCda() {
        assertThrows(ParserConfigurationException::class.java) {
            AndroidLikeFactory().setFeature("http://apache.org/xml/features/disallow-doctype-decl", true)
        }
        assertEquals("Discharge summary\n\nMedications\nAspirin 75 mg", cdaToText(plainCda, ::AndroidLikeFactory))
    }

    @Test fun doctypeAndEntityDeclarationsAreRefusedBeforeAnyParserExists() {
        val secret = File.createTempFile("cda-secret", ".txt").apply { writeText("XXE-SENTINEL"); deleteOnExit() }
        for (xml in listOf(
            "<!DOCTYPE ClinicalDocument [<!ENTITY s SYSTEM \"${secret.toURI()}\">]>\n<ClinicalDocument><title>&s;</title></ClinicalDocument>",
            "<?xml version=\"1.0\"?>\n<!doctype ClinicalDocument>\n<ClinicalDocument><title>Lower case</title></ClinicalDocument>",
            "<ClinicalDocument><title>Stray</title><!ENTITY s \"y\"></ClinicalDocument>",
        )) {
            var built = false
            assertNull(xml, cdaToText(xml.toByteArray()) { built = true; AndroidLikeFactory() })
            assertFalse("no parser for $xml", built)
        }
    }

    @Test fun aDeclarationCannotHideInAnotherEncoding() {
        val secret = File.createTempFile("cda-secret", ".txt").apply { writeText("XXE-SENTINEL"); deleteOnExit() }
        val xxe = "<?xml version=\"1.0\" encoding=\"UTF-16\"?><!DOCTYPE ClinicalDocument [<!ENTITY s SYSTEM \"${secret.toURI()}\">]>" +
            "<ClinicalDocument><title>&s;</title></ClinicalDocument>"
        // Parsed from the same UTF-8 text the refusal scanned, so UTF-16's NULs can't parse.
        assertNull(cdaToText(xxe.toByteArray(Charsets.UTF_16), ::AndroidLikeFactory))
    }

    // Same vectors as web documents.test.ts and iOS CdaViewerTests.swift. A BOM-less UTF-16/UTF-32
    // file reads as UTF-8 with a NUL beside every ASCII byte, so its DOCTYPE never matches the scan.
    private fun entityDoc(encoding: String) = "<?xml version=\"1.0\" encoding=\"$encoding\"?>" +
        "<!DOCTYPE ClinicalDocument [<!ENTITY s \"XXE-SENTINEL\">]><ClinicalDocument><title>&s;</title></ClinicalDocument>"
    private fun dose(encoding: String) = "<?xml version=\"1.0\" encoding=\"$encoding\"?><ClinicalDocument><title>Dose</title>" +
        "<component><structuredBody><component><section><title>Medications</title><text>5 µg</text></section>" +
        "</component></structuredBody></component></ClinicalDocument>"

    @Test fun aBomLessUtf16OrUtf32FileIsRefusedBeforeAnyParserExists() {
        for (bytes in listOf(entityDoc("UTF-16").toByteArray(Charsets.UTF_16LE), entityDoc("UTF-32").toByteArray(Charsets.UTF_32BE))) {
            assertFalse(hasXmlDeclarations(String(bytes, Charsets.UTF_8)))
            assertNull(decodeCdaText(bytes))
            var built = false
            assertNull(cdaToText(bytes) { built = true; AndroidLikeFactory() })
            assertFalse("no parser for a NUL-padded file", built)
        }
    }

    @Test fun aNonUtf8CdaIsRefusedInsteadOfRenderingReplacementCharacters() {
        assertNull(cdaToText(dose("ISO-8859-1").toByteArray(Charsets.ISO_8859_1), ::AndroidLikeFactory))
        assertEquals("Dose\n\nMedications\n5 µg", cdaToText(dose("UTF-8").toByteArray(), ::AndroidLikeFactory))
    }

    @Test fun oneLeadingBomIsDroppedAndADeclaredEncodingCannotRereadTheScannedText() {
        assertEquals("<a/>", decodeCdaText(byteArrayOf(0xEF.toByte(), 0xBB.toByte(), 0xBF.toByte(), 0x3C, 0x61, 0x2F, 0x3E)))
        // Only one: a second BOM stays in the text.
        assertEquals("﻿<a/>", decodeCdaText(byteArrayOf(0xEF.toByte(), 0xBB.toByte(), 0xBF.toByte(), 0xEF.toByte(), 0xBB.toByte(), 0xBF.toByte(), 0x3C, 0x61, 0x2F, 0x3E)))
        val declared = "<?xml version=\"1.0\" encoding=\"UTF-16\"?><ClinicalDocument><title>Declared UTF-16</title></ClinicalDocument>"
        assertEquals("Declared UTF-16", cdaToText(declared.toByteArray(), ::AndroidLikeFactory))
    }

    @Test fun externalEntityFixtureIsRejected() {
        val xml = """
            <!DOCTYPE ClinicalDocument [<!ENTITY secret SYSTEM "file:///etc/passwd">]>
            <ClinicalDocument><title>&secret;</title></ClinicalDocument>
        """.trimIndent().toByteArray()
        assertNull(cdaToText(xml))
    }
}
