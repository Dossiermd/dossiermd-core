package com.dossiermd.ui

import android.graphics.Color
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

/** Exercises Android's actual PDF native renderer. No UI, credentials or network are used. */
@RunWith(AndroidJUnit4::class)
class DocumentPreviewInstrumentedTest {
    private fun twoPagePdf(): ByteArray {
        val red = "1 0 0 rg 0 0 612 792 re f\n"
        val blue = "0 0 1 rg 0 0 612 792 re f\n"
        val objects = listOf(
            "<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Count 2 /Kids [3 0 R 4 0 R] >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << >> /Contents 5 0 R >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << >> /Contents 6 0 R >>",
            "<< /Length ${red.length} >>\nstream\n${red}endstream",
            "<< /Length ${blue.length} >>\nstream\n${blue}endstream",
        )
        val text = StringBuilder("%PDF-1.4\n")
        val offsets = objects.mapIndexed { index, body -> val offset = text.length; text.append("${index + 1} 0 obj\n$body\nendobj\n"); offset }
        val xref = text.length
        text.append("xref\n0 7\n0000000000 65535 f \n")
        offsets.forEach { text.append(it.toString().padStart(10, '0')).append(" 00000 n \n") }
        text.append("trailer\n<< /Size 7 /Root 1 0 R >>\nstartxref\n$xref\n%%EOF\n")
        return text.toString().toByteArray(Charsets.US_ASCII)
    }
    @Test fun pdfPreviewRendersRealDistinctPagesAndBoundsBitmap() {
        val file = File.createTempFile("document-test", ".pdf", androidx.test.platform.app.InstrumentationRegistry.getInstrumentation().targetContext.cacheDir)
        try {
            file.writeBytes(twoPagePdf())
            val first = renderDocumentPage(file, 0)
            val second = renderDocumentPage(file, 1)
            Assert.assertEquals(2, first.pageCount)
            Assert.assertEquals(Color.RED, first.bitmap.getPixel(20, 20))
            Assert.assertEquals(Color.BLUE, second.bitmap.getPixel(20, 20))
            Assert.assertTrue(first.bitmap.width <= 1200 && first.bitmap.height <= 1600)
        } finally { file.delete() }
    }
}
