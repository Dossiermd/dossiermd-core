package com.dossiermd.ui

import android.content.ContentProvider
import android.content.ContentValues
import android.database.Cursor
import android.database.MatrixCursor
import android.net.Uri
import android.os.Bundle
import android.os.ParcelFileDescriptor
import android.provider.DocumentsContract
import com.dossiermd.data.ApiService
import com.dossiermd.data.DocumentOut
import kotlinx.coroutines.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody
import okio.Buffer
import okio.ForwardingSource
import okio.buffer
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileNotFoundException
import java.io.OutputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentDownloadCancellationTest {
    @Test fun accountChangeWhileNetworkStreamIsBlockedCannotWriteToSelectedFile() = runBlocking {
        val api = FakeApi()
        val repo = api.repository()
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val closed = AtomicBoolean(false)
        val owner = DownloadOwner()
        val stream = object : ForwardingSource(Buffer().writeUtf8("private medical content")) {
            override fun read(sink: Buffer, byteCount: Long): Long {
                entered.countDown()
                release.await(5, TimeUnit.SECONDS)
                return super.read(sink, byteCount)
            }
            override fun close() { closed.set(true); super.close() }
        }.buffer()
        repo.rebindApi(object : ApiService by repo.rawApi {
            override suspend fun documentContent(familyId: String, documentId: String) = object : ResponseBody() {
                override fun contentType() = "application/pdf".toMediaType()
                override fun contentLength() = 23L
                override fun source() = stream
            }
        })
        val file = File.createTempFile("document-cancelled-", ".pdf")
        val document = com.google.gson.Gson().fromJson(
            """{"id":"doc-1","member_id":"mem-1","filename":"report.pdf","content_type":"application/pdf","scan_status":"clean"}""",
            DocumentOut::class.java,
        )
        try {
            supervisorScope {
                val request = async(Dispatchers.IO) {
                    val context = RuntimeEnvironment.getApplication()
                    val prepared = prepareDocumentDownload(context, repo, FAMILY_ID, document, owner)
                    try { downloadDocument(context, prepared, Uri.fromFile(file), owner) } finally { prepared.file.delete() }
                }
                assertTrue("Download must reach the network stream", entered.await(5, TimeUnit.SECONDS))
                owner.invalidate()
                release.countDown()
                try {
                    request.await()
                    fail("An obsolete account cannot finish a download")
                } catch (_: CancellationException) { }
            }
            assertEquals(0L, file.length())
            assertTrue("Response stream closes after cancellation", closed.get())
        } finally {
            release.countDown()
            file.delete()
            api.stop()
        }
    }

    // A picker-returned (SAF) destination: its bytes go to [written] (or the provider's own file),
    // and the delete `DocumentsContract.deleteDocument` sends reaches [RecordingDocumentsProvider].
    private val destination = Uri.parse("content://$SAF_AUTHORITY/document/save-1")
    private val written = ByteArrayOutputStream()
    private val bytes = ByteArray(3 * DEFAULT_BUFFER_SIZE) { (it % 251).toByte() }

    /** [size] is the destination's COLUMN_SIZE before the copy: 0 for a document the picker just
     *  created, the old length for one the user chose to overwrite, null when the provider can't say. */
    private fun copyTo(output: OutputStream?, owner: DownloadOwner, size: Long? = 0L, file: File? = null): RecordingDocumentsProvider = runBlocking {
        val context = RuntimeEnvironment.getApplication()
        val provider = Robolectric.setupContentProvider(RecordingDocumentsProvider::class.java, SAF_AUTHORITY)
        provider.size = size
        provider.file = file
        output?.let { shadowOf(context.contentResolver).registerOutputStream(destination, it) }
        val staged = File.createTempFile("document-staged-", ".pdf").apply { writeBytes(bytes) }
        try {
            downloadDocument(context, PreparedDocumentDownload(staged, BINARY_SAFETY, "00000000-0000-0000-0000-000000000024.bin"), destination, owner)
        } catch (_: CancellationException) {
        } finally { staged.delete() }
        provider
    }

    /** The first chunk lands, then the owner goes: sign-out, or the screen left. */
    private fun stoppingAfterOneChunk(owner: DownloadOwner) = object : OutputStream() {
        override fun write(value: Int) = written.write(value)
        override fun write(buffer: ByteArray, offset: Int, length: Int) { written.write(buffer, offset, length); owner.invalidate() }
    }

    @Test fun aCopyStoppedPartWayDeletesThePartlyWrittenDestination() {
        val owner = DownloadOwner()
        val provider = copyTo(stoppingAfterOneChunk(owner), owner)
        assertEquals(DEFAULT_BUFFER_SIZE, written.size())
        assertEquals(listOf(destination), provider.deleted)
    }

    // Android 10+ DocumentsUI answers an overwrite confirm with the EXISTING document's uri: a
    // stopped copy must never delete the user's file, nor one whose size the provider can't report.
    @Test fun aCopyStoppedPartWayKeepsADocumentTheUserChoseToOverwrite() {
        for (size in listOf(4_096L, null)) {
            written.reset()
            val owner = DownloadOwner()
            val provider = copyTo(stoppingAfterOneChunk(owner), owner, size = size)
            assertEquals("size $size", DEFAULT_BUFFER_SIZE, written.size())
            assertTrue("size $size", provider.deleted.isEmpty())
        }
    }

    @Test fun aCompletedCopyKeepsItsDestination() {
        val provider = copyTo(written, DownloadOwner())
        assertArrayEquals(bytes, written.toByteArray())
        assertTrue(provider.deleted.isEmpty())
    }

    @Test fun aCompletedSaveOverALargerFileLeavesExactlyTheNewBytes() {
        val existing = File.createTempFile("document-existing-", ".bin").apply { writeBytes(ByteArray(5 * DEFAULT_BUFFER_SIZE) { 0x7F }) }
        try {
            val provider = copyTo(null, DownloadOwner(), size = existing.length(), file = existing)
            assertArrayEquals(bytes, existing.readBytes())
            assertTrue(provider.deleted.isEmpty())
        } finally { existing.delete() }
    }
}

private const val SAF_AUTHORITY = "com.dossiermd.test.documents"

/** Records `DocumentsContract.deleteDocument`, which is a `ContentResolver.call` of the hidden
 *  `METHOD_DELETE_DOCUMENT` ("android:deleteDocument") with the document under `EXTRA_URI` ("uri"),
 *  reports [size] as the document's COLUMN_SIZE, and serves [file] like a provider that truncates
 *  only on "wt" — some don't on "w". */
class RecordingDocumentsProvider : ContentProvider() {
    val deleted = mutableListOf<Uri>()
    var size: Long? = null
    var file: File? = null
    override fun call(method: String, arg: String?, extras: Bundle?): Bundle? {
        if (method == "android:deleteDocument") extras?.getParcelable("uri", Uri::class.java)?.let(deleted::add)
        return null
    }
    override fun onCreate() = true
    override fun query(uri: Uri, projection: Array<String>?, selection: String?, selectionArgs: Array<String>?, sortOrder: String?): Cursor =
        MatrixCursor(arrayOf(DocumentsContract.Document.COLUMN_SIZE)).apply { addRow(arrayOf<Any?>(size)) }
    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        val truncate = if ('t' in mode) ParcelFileDescriptor.MODE_TRUNCATE else 0
        return ParcelFileDescriptor.open(file ?: throw FileNotFoundException(uri.toString()),
            ParcelFileDescriptor.MODE_WRITE_ONLY or ParcelFileDescriptor.MODE_CREATE or truncate)
    }
    override fun getType(uri: Uri): String? = null
    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<String>?) = 0
    override fun update(uri: Uri, values: ContentValues?, selection: String?, selectionArgs: Array<String>?) = 0
}
