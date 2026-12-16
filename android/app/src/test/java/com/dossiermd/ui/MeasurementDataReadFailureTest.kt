package com.dossiermd.ui

import java.io.File
import org.junit.Assert.assertTrue
import org.junit.Test

class MeasurementDataReadFailureTest {
    @Test fun failedReadsAreHandledBeforeTheTableCanSayNoReadings() {
        val source = File("src/main/java/com/dossiermd/ui/MeasurementDataScreen.kt").readText()
        val failed = source.indexOf("if (readings?.isFailure == true || seriesReadings?.isFailure == true)")
        val empty = source.indexOf("if (rows.isEmpty())")
        assertTrue(failed >= 0 && failed < empty)
        assertTrue(source.contains("Couldn't load measurements"))
    }
}
