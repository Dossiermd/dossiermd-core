package com.dossiermd.ui

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.provider.OpenableColumns
import androidx.activity.ComponentActivity
import com.dossiermd.data.TokenStore
import kotlinx.coroutines.runBlocking
import okhttp3.Headers
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import retrofit2.Response

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class FileSavePathsTest {
    @get:Rule val fileProviderRoots = FileProviderRootsRule()
    private val id = "00000000-0000-0000-0000-000000000024"

    // An ACTIVITY context, as in production (a Compose `LocalContext`): `startActivity` from the
    // application context needs FLAG_ACTIVITY_NEW_TASK, a call the app never makes. See AuditExportTest.
    private fun activity(): Activity = Robolectric.buildActivity(ComponentActivity::class.java).setup().get()

    @Test fun activeBytesCannotReachPhotoDecoders() {
        assertFalse(hasRasterSignature("<svg onload='alert(1)'/>".toByteArray()))
        assertTrue(hasRasterSignature(byteArrayOf(0xff.toByte(), 0xd8.toByte(), 0xff.toByte())))
    }
    @Test fun prefixReadStopsBeforeTheRestOfTheFile() {
        val input = java.io.ByteArrayInputStream(ByteArray(FILE_SIGNATURE_BYTES + 17) { 65 })
        assertEquals(FILE_SIGNATURE_BYTES, readFileSignature(input).size)
        assertEquals(17, input.available())
    }
    @Test fun storedBinaryAndTypedRefusalsStayDistinct() {
        assertEquals("bin", classifyStoredFile("x.pdf", "application/octet-stream", "%PDF-1.7".toByteArray()).suffix)
        for ((code, message) in listOf("private_source" to "Private files cannot be shared or exported.", "file_scan_pending" to SCAN_PENDING_ERROR, "file_blocked" to SCAN_BLOCKED_ERROR)) {
            val body = """{"detail":{"code":"$code"}}""".toResponseBody("application/json".toMediaType())
            val error = retrofit2.HttpException(Response.error<Any>(if (code == "file_blocked") 410 else 409, body))
            assertEquals(message, exportDownloadFailure(error))
        }
    }

    @Test fun unrelatedExportErrorsKeepTheCanonicalMessage() {
        for ((status, detail, expected) in listOf(Triple(403, "read-only access", VIEW_ONLY_MESSAGE), Triple(429, "Slow down", "Slow down"))) {
            val body = """{"detail":"$detail"}""".toResponseBody("application/json".toMediaType())
            assertEquals(expected, exportDownloadFailure(retrofit2.HttpException(Response.error<Any>(status, body))))
        }
    }

    private fun assertShare(context: Activity, name: String, type: String, bytes: ByteArray) {
        val chooser = shadowOf(context).nextStartedActivity
        assertEquals(Intent.ACTION_CHOOSER, chooser.action)
        val share = chooser.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java)!!
        assertEquals(Intent.ACTION_SEND, share.action)
        assertEquals(type, share.type)
        val uri = share.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)!!
        context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)!!.use {
            assertTrue(it.moveToFirst()); assertEquals(name, it.getString(0))
        }
        assertArrayEquals(bytes, context.contentResolver.openInputStream(uri)!!.use { it.readBytes() })
        assertNull(shadowOf(context).nextStartedActivity)
    }

    @Test fun explicitInboxAndDicomFallbackShareCannotRestoreHostileSuffix() = runBlocking {
        val context = activity()
        val bytes = "<svg onload=\"alert('FS_EXEC')\"></svg>".toByteArray()
        try {
            for (name in listOf("result.svg", "result.html")) {
                openDownloaded(context, id, name, null) { bytes.toResponseBody("image/png".toMediaType()) }
                assertShare(context, "$id.bin", "application/octet-stream", bytes)
            }
        } finally { LocalPhi.cacheDir(context, "docs").listFiles()?.forEach { it.delete() } }
    }

    @Test fun generatedExportIgnoresHostileResponseHeader() = runBlocking {
        val context = activity()
        val bytes = "DMARC1\u0000\u0000synthetic".toByteArray()
        try {
            for (format in GeneratedFileFormat.entries) {
                val file = downloadZip(context, id, format, TokenStore(context), { true }) {
                    Response.success(bytes.toResponseBody("text/html".toMediaType()), Headers.headersOf("Content-Disposition", "attachment; filename=evil.html"))
                }
                assertNull(shadowOf(context).nextStartedActivity)
                shareExport(context, ReadyExport(id, file, format, ""), "Share export")
                assertShare(context, "$id.${format.suffix}", format.mime, bytes)
            }
        } finally { LocalPhi.cacheDir(context, "exports").listFiles()?.forEach { it.delete() } }
    }

    @Test fun theUnlockPageIsSharedAsBuilt() = runBlocking {
        assertEquals("Save the unlock page", DataPortabilityCopy.unlockAction)
        assertEquals("Archive ready — choose where to save or share it. It needs the unlock page to open, so save that page too.", DataPortabilityCopy.archiveReady(true))
        assertEquals("Archive ready — choose where to save or share it.", DataPortabilityCopy.archiveReady(false))
        val context = activity()
        val page = java.io.File("../../shared/dossiermd-unlock.html").readBytes()
        try {
            shareUnlockPage(context)
            assertShare(context, "dossiermd-unlock.html", "text/html", page)
        } finally { LocalPhi.cacheDir(context, "exports").listFiles()?.forEach { it.delete() } }
    }
}
