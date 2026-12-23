package com.dossiermd.operator

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Test

class ConsoleScreenTest {
    @Test fun theNoticesReadAsInTheWebConsole() {
        val source = File("../../admin/src/components/SecurityNotices.tsx").readText()
        val labels = source.substringAfter("NOTICE_LABELS").substringBefore("};")
        val web = Regex("""(\w+): "([^"]+)"""").findAll(labels).associate { it.groupValues[1] to it.groupValues[2] }
        assertEquals(web, NOTICE_LABELS)
    }

    @Test fun bytesReadAsInTheWebConsole() = assertEquals(
        listOf("0 B", "1023 B", "1.0 KB", "1.5 MB", "2.0 GB", "2048.0 TB"),
        listOf(0L, 1023L, 1024L, 1_572_864L, 2_147_483_648L, 1L shl 51).map(::formatBytes),
    )

    @Test fun anUnreadableTimeIsADash() = assertEquals("—", formatDateTime("soon"))
}
