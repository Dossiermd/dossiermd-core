package com.dossiermd.ui

import kotlinx.coroutines.CancellationException
import org.junit.Assert.*
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.io.OutputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference
import kotlin.concurrent.thread

class DocumentDownloadStreamTest {
    @Test fun ownerChangeDuringReadCannotWriteTheReturnedPrivateBytes() {
        val owner = DownloadOwner()
        val input = object : InputStream() {
            override fun read() = error("Buffered read required")
            override fun read(bytes: ByteArray, offset: Int, length: Int): Int {
                owner.invalidate() // A blocked provider returned after the old account was closed.
                bytes[offset] = 42
                return 1
            }
        }
        val output = ByteArrayOutputStream()
        try {
            copyDocumentDownload(input, output, owner, owner::ensureActive)
            fail("Obsolete bytes must never escape")
        } catch (_: CancellationException) { }
        assertEquals(0, output.size())
    }

    @Test fun aSlowDestinationNeverBlocksInvalidationOrLocalPhiAndOnlyTheInFlightChunkLands() {
        val owner = DownloadOwner()
        val writerEntered = CountDownLatch(1)
        val allowWrite = CountDownLatch(1)
        val invalidated = CountDownLatch(1)
        val phiLockFree = CountDownLatch(1)
        val failure = AtomicReference<Throwable?>()
        val bytes = ByteArray(3 * DEFAULT_BUFFER_SIZE) { (it % 251).toByte() }
        val sink = ByteArrayOutputStream()
        val output = object : OutputStream() {
            override fun write(value: Int) = sink.write(value)
            override fun write(buffer: ByteArray, offset: Int, length: Int) {
                writerEntered.countDown()
                check(allowWrite.await(5, TimeUnit.SECONDS))
                sink.write(buffer, offset, length)
            }
        }
        val writer = thread {
            try { copyDocumentDownload(ByteArrayInputStream(bytes), output, owner, owner::ensureActive) }
            catch (cause: Throwable) { failure.set(cause) }
        }
        try {
            assertTrue("chunk should reach the destination", writerEntered.await(5, TimeUnit.SECONDS))
            // The provider is still stuck in its write: invalidation (the main thread's onDispose)
            // and the app-wide LocalPhi publication lock must both stay free.
            thread { owner.invalidate(); invalidated.countDown() }
            thread { LocalPhi.withGeneration(LocalPhi.generation) {}; phiLockFree.countDown() }
            assertTrue("invalidation must not wait for a slow destination", invalidated.await(5, TimeUnit.SECONDS))
            assertTrue("a slow destination must not hold LocalPhi's lock", phiLockFree.await(5, TimeUnit.SECONDS))
        } finally {
            allowWrite.countDown()
        }
        writer.join(5_000)
        assertFalse("writer thread should finish", writer.isAlive)
        assertTrue(failure.get() is CancellationException)
        // Only the chunk already in flight; nothing read after the invalidation is written.
        assertArrayEquals(bytes.copyOf(DEFAULT_BUFFER_SIZE), sink.toByteArray())
    }

    @Test fun originalBinaryBytesSurviveMultipleChunks() {
        val bytes = ByteArray(32_001) { (it % 251).toByte() }
        val output = ByteArrayOutputStream()
        copyDocumentDownload(ByteArrayInputStream(bytes), output, DownloadOwner()) {}
        assertArrayEquals(bytes, output.toByteArray())
    }
}
