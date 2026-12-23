package com.dossiermd

import com.dossiermd.ui.*
import com.google.gson.JsonParser
import java.io.File
import org.junit.Assert.*
import org.junit.Test

class FileSafetyTest {
    @Test fun goldenPolicyAndSafeNamesMatchAllClients() {
        val fixtureNow = "2026-10-16T12:00:00Z"
        assertEquals("2026-10-16T12:00:00Z", fixtureNow)
        val expected = mapOf(
            "FS01_png" to listOf("image/png", "png", "image", "00000000-0000-0000-0000-000000000024.png"),
            "FS02_jpeg" to listOf("image/jpeg", "jpg", "image", "00000000-0000-0000-0000-000000000024.jpg"),
            "FS03_webp" to listOf("image/webp", "webp", "image", "00000000-0000-0000-0000-000000000024.webp"),
            "FS04_gif" to listOf("image/gif", "gif", "image", "00000000-0000-0000-0000-000000000024.gif"),
            "FS05_bmp" to listOf("image/bmp", "bmp", "image", "00000000-0000-0000-0000-000000000024.bmp"),
            "FS06_pdf" to listOf("application/pdf", "pdf", "pdf", "00000000-0000-0000-0000-000000000024.pdf"),
            "FS07_text" to listOf("text/plain", "txt", "text", "00000000-0000-0000-0000-000000000024.txt"),
            "FS08_docx" to listOf("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx", "docx", "00000000-0000-0000-0000-000000000024.docx"),
            "FS09_rtf" to listOf("application/rtf", "rtf", "rtf", "00000000-0000-0000-0000-000000000024.rtf"),
            "FS10_eml" to listOf("message/rfc822", "eml", "email", "00000000-0000-0000-0000-000000000024.eml"),
            "FS11_cda" to listOf("application/x-cdax", "cdax", "cda", "00000000-0000-0000-0000-000000000024.cdax"),
            "FS12_dicom" to listOf("application/dicom", "dcm", "dicom", "00000000-0000-0000-0000-000000000024.dcm"),
            "FS13_html_as_pdf" to listOf("application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"),
            "FS14_pdf_named_html" to listOf("application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"),
            "FS15_svg_named_png" to listOf("application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"),
            "FS16_vendor_plus_xml" to listOf("application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"),
            "FS17_js_named_txt" to listOf("application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"),
            "FS18_missing_type_pdf" to listOf("application/pdf", "pdf", "pdf", "00000000-0000-0000-0000-000000000024.pdf"),
            "FS19_octet_pdf" to listOf("application/pdf", "pdf", "pdf", "00000000-0000-0000-0000-000000000024.pdf"),
            "FS20_utf8_name" to listOf("application/pdf", "pdf", "pdf", "00000000-0000-0000-0000-000000000024.pdf"),
            "FS21_pdf_openaction_js" to listOf("application/pdf", "pdf", "pdf", "00000000-0000-0000-0000-000000000024.pdf"),
            "FS22_active_trailing_dot" to listOf("application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"),
            "FS23_legacy_conflict" to listOf("application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"),
            "FS24_empty_signature" to listOf("application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"),
            "FS25_mime_parameters" to listOf("application/pdf", "pdf", "pdf", "00000000-0000-0000-0000-000000000024.pdf"),
            "FS26_dicom_no_preamble" to listOf("application/dicom", "dcm", "dicom", "00000000-0000-0000-0000-000000000024.dcm"),
            "FS27_literal_html_text" to listOf("text/plain", "txt", "text", "00000000-0000-0000-0000-000000000024.txt"),
            "FS28_cda_lf" to listOf("application/x-cdax", "cdax", "cda", "00000000-0000-0000-0000-000000000024.cdax"),
            "FS29_cda_crlf" to listOf("application/x-cdax", "cdax", "cda", "00000000-0000-0000-0000-000000000024.cdax"),
            "FS30_heic" to listOf("image/heic", "heic", "unsupported", "00000000-0000-0000-0000-000000000024.heic"),
            "FS31_heic_no_type" to listOf("image/heic", "heic", "unsupported", "00000000-0000-0000-0000-000000000024.heic"),
            "FS32_heif_compatible_brand" to listOf("image/heic", "heic", "unsupported", "00000000-0000-0000-0000-000000000024.heic"),
            "FS33_avif_named_heic" to listOf("application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"),
            "FS34_heic_brand_outside_box" to listOf("application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"),
            "FS35_heic_minor_version" to listOf("application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"),
            "FS36_heic_named_jpg" to listOf("application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"),
        )
        val fixture = sequenceOf(File("../../tests/fixtures/file_safety/goldens.json"), File("../tests/fixtures/file_safety/goldens.json"))
            .first { it.exists() }
        val cases = JsonParser.parseString(fixture.readText()).asJsonArray
        assertEquals(expected.keys, cases.map { it.asJsonObject["id"].asString }.toSet())
        for (element in cases) {
            val c = element.asJsonObject
            val bytes = c["head_hex"].asString.chunked(2).map { it.toInt(16).toByte() }.toByteArray()
            val decision = classifyFile(c["filename"].asString, c["declared_type"].takeUnless { it.isJsonNull }?.asString, bytes)
            assertEquals(c["id"].asString, expected[c["id"].asString], listOf(decision.contentType, decision.suffix, decision.previewKind,
                safeFileName("00000000-0000-0000-0000-000000000024", decision)))
        }
    }
    // Shared with web fileSafety.test.ts and iOS FileSafetyTests.swift: only a canonical UUID names a file.
    @Test fun safeFileNameRefusesAnythingButAUuid() {
        assertEquals("00000000-0000-0000-0000-00000000002a.bin", safeFileName("00000000-0000-0000-0000-00000000002A", BINARY_SAFETY))
        for (id in listOf("../../escape", "doc-1", "", "00000000-0000-0000-0000-000000000024/../x", "00000000000000000000000000000024", "{00000000-0000-0000-0000-000000000024}")) {
            assertThrows(id, IllegalArgumentException::class.java) { safeFileName(id, BINARY_SAFETY) }
        }
    }
    @Test fun missingApprovalNeverOpensAFile() {
        assertFalse(isFileServable(null))
        assertFalse(isFileServable("unknown"))
        assertEquals(ScanGate.REMOVED, scanGate(null, true))
    }
    @Test fun prefixLimitAndPartialUtf8() {
        assertThrows(IllegalArgumentException::class.java) { classifyFile("x.txt", null, ByteArray(FILE_SIGNATURE_BYTES + 1)) }
        val bytes = ByteArray(FILE_SIGNATURE_BYTES) { 65 }; bytes[bytes.lastIndex] = 0xe2.toByte()
        assertEquals("text", classifyFile("x.txt", null, bytes).previewKind)
        assertEquals("unsupported", classifyFile("x.txt", null, bytes.takeLast(2).toByteArray()).previewKind)
    }
}
